import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import pytest

from lutron2mqtt import config
from lutron2mqtt.metrics import Registry
from lutron2mqtt.models import ButtonEvent, ButtonEventType, Device, DeviceType
from lutron2mqtt.mqtt import Command
from lutron2mqtt.runtime import BURST, Runtime, TokenBucket
from tests.fakes.fake_bridge import FakeBridge
from tests.fakes.fake_hub import FakeHubAdapter

DEVICES = (
    Device("2", "SN2", "Porch", DeviceType.SWITCH),
    Device("3", "SN3", "Lamp", DeviceType.DIMMER, "Den"),
    Device("4", "SN4", "Remote", DeviceType.PICO, None, (2,)),
)


def make_config(homeassistant: bool = False) -> config.Config:
    return config.load_text(
        "mqtt: {host: broker.example, user: u, password_file: /p}\n"
        "lutron: {host: 192.0.2.10, ca_file: /a, cert_file: /b, key_file: /c,"
        f" hub_fingerprint: {'ab' * 32}}}\n"
        f"homeassistant: {{enabled: {str(homeassistant).lower()}}}\n"
    )


class Rig:
    def __init__(self, homeassistant: bool = False, heartbeat: Path | None = None) -> None:
        self.hub = FakeHubAdapter(DEVICES)
        self.bridge = FakeBridge()
        self.registry = Registry("1.0.0")
        self.runtime = Runtime(
            make_config(homeassistant),
            self.hub,
            lambda on_ha, on_conn: self.bridge,
            self.registry,
            "1.0.0",
            heartbeat,
        )
        self.stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        self.task = asyncio.create_task(self.runtime.run(self.stop))

    async def settle(self) -> None:
        for _ in range(20):
            await asyncio.sleep(0)

    async def finish(self) -> None:
        self.stop.set()
        assert self.task is not None
        await asyncio.wait_for(self.task, 5)


@pytest.fixture
async def rig() -> AsyncIterator[Rig]:
    r = Rig()
    await r.start()
    yield r
    if r.task and not r.task.done():
        await r.finish()


async def test_login_publishes_state_devices_and_availability(rig: Rig) -> None:
    rig.hub.states = {
        "2": rig.hub.states.get("2") or __import__("lutron2mqtt.models").models.ZoneState(100)
    }
    rig.hub.open_session()
    await rig.settle()
    got = rig.bridge.retained
    assert got["lutron2mqtt/2/power/state"] == "ON"
    assert "lutron2mqtt/2/brightness/state" not in got
    assert got["lutron2mqtt/hub/availability"] == "online"
    assert json.loads(got["lutron2mqtt/bridge/info"])["hub_connected"] is True
    assert [d["type"] for d in json.loads(got["lutron2mqtt/bridge/devices"])] == [
        "switch",
        "dimmer",
        "pico",
    ]
    assert rig.registry.value("lutron2mqtt_hub_connected") == 1


async def test_state_change_of_a_dimmer_publishes_both_keys(rig: Rig) -> None:
    rig.hub.open_session()
    rig.hub.change_state("3", 40)
    await rig.settle()
    assert rig.bridge.retained["lutron2mqtt/3/power/state"] == "ON"
    assert rig.bridge.retained["lutron2mqtt/3/brightness/state"] == "40"
    rig.hub.change_state("3", 0)
    await rig.settle()
    assert rig.bridge.retained["lutron2mqtt/3/power/state"] == "OFF"
    assert rig.bridge.retained["lutron2mqtt/3/brightness/state"] == "0"


async def test_session_down_marks_the_hub_offline_and_counts_reconnects(rig: Rig) -> None:
    rig.hub.open_session()
    rig.hub.close_session()
    await rig.settle()
    assert rig.bridge.retained["lutron2mqtt/hub/availability"] == "offline"
    assert rig.registry.value("lutron2mqtt_hub_connected") == 0
    rig.hub.open_session()
    await rig.settle()
    assert rig.registry.value("lutron2mqtt_hub_reconnects_total") == 1


async def test_button_events_are_not_retained(rig: Rig) -> None:
    rig.hub.open_session()
    rig.hub.press(ButtonEvent("4", 2, ButtonEventType.LONG_HOLD))
    await rig.settle()
    assert rig.bridge.events == [("lutron2mqtt/4/button_2/action", '{"event_type":"long_hold"}')]
    assert "lutron2mqtt/4/button_2/action" not in rig.bridge.retained
    assert rig.registry.value("lutron2mqtt_button_events_total", device_id="4") == 1


@pytest.mark.parametrize(
    ("command", "expected"),
    [
        (Command("2", "power", "ON"), ("turn_on", None)),
        (Command("2", "power", "OFF"), ("turn_off", None)),
        (Command("3", "brightness", "35"), ("set_level", 35)),
        (Command("3", "brightness", "0"), ("turn_off", None)),
    ],
)
async def test_commands_reach_the_hub(
    rig: Rig, command: Command, expected: tuple[str, int | None]
) -> None:
    rig.hub.open_session()
    await rig.settle()
    rig.bridge.send(command)
    await rig.settle()
    [sent] = rig.hub.commands
    assert (sent.name, sent.level) == expected
    assert (
        rig.registry.value(
            "lutron2mqtt_commands_total", device_id=command.device_id, result="accepted"
        )
        == 1
    )


@pytest.mark.parametrize(
    "command",
    [
        Command("9", "power", "ON"),
        Command("4", "power", "ON"),
        Command("2", "brightness", "50"),
        Command("2", "power", "maybe"),
        Command("3", "brightness", "101"),
    ],
)
async def test_bad_commands_are_rejected(rig: Rig, command: Command) -> None:
    rig.hub.open_session()
    await rig.settle()
    rig.bridge.send(command)
    await rig.settle()
    assert rig.hub.commands == []


async def test_a_command_with_no_session_is_rejected(rig: Rig) -> None:
    rig.hub.open_session()
    await rig.settle()
    rig.hub.connected = False
    rig.bridge.send(Command("2", "power", "ON"))
    await rig.settle()
    assert rig.registry.value("lutron2mqtt_commands_total", device_id="2", result="rejected") == 1


async def test_commands_are_rate_limited(rig: Rig) -> None:
    rig.hub.open_session()
    await rig.settle()
    results = [
        await rig.runtime.handle_command(Command("2", "power", "ON")) for _ in range(int(BURST) + 5)
    ]
    assert results.count("accepted") == int(BURST)
    assert results.count("rate_limited") == 5


def test_token_bucket_refills() -> None:
    now = [0.0]
    bucket = TokenBucket(1.0, 1.0, lambda: now[0])
    assert bucket.take()
    assert not bucket.take()
    now[0] = 1.0
    assert bucket.take()


async def test_discovery_only_when_enabled() -> None:
    off = Rig(homeassistant=False)
    on = Rig(homeassistant=True)
    for r in (off, on):
        await r.start()
        r.hub.open_session()
        await r.settle()
    assert not any(t.startswith("homeassistant/") for t in off.bridge.retained)
    assert "homeassistant/light/lutron2mqtt/3_power/config" in on.bridge.retained
    assert "homeassistant/event/lutron2mqtt/4_button_2/config" in on.bridge.retained
    on.bridge.retained.clear()
    on.runtime.republish_discovery()
    assert len(on.bridge.retained) == 3
    for r in (off, on):
        await r.finish()


async def test_shutdown_marks_hub_offline_and_stops_the_bridge(tmp_path: Path) -> None:
    beat = tmp_path / "beat.json"
    r = Rig(heartbeat=beat)
    await r.start()
    r.hub.open_session()
    await r.settle()
    assert beat.exists()
    await r.finish()
    assert r.bridge.stopped.is_set()
    assert r.bridge.retained["lutron2mqtt/hub/availability"] == "offline"
    assert not beat.exists()
