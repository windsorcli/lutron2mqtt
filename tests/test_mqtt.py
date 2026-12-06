import asyncio
import ssl
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import aiomqtt
import pytest

from lutron2mqtt import mqtt
from lutron2mqtt.config import MqttSettings, TlsSettings
from lutron2mqtt.topics import Topics

SETTINGS = MqttSettings(
    host="broker.example",
    user="bridge",
    password_file=Path("/run/secrets/mqtt-password"),
    tls=TlsSettings(enabled=False),
)


def message(topic: str, payload: bytes, retain: bool = False) -> Any:
    return SimpleNamespace(topic=SimpleNamespace(value=topic), payload=payload, retain=retain)


class FakeClient:
    """Stands in for `aiomqtt.Client`. Records calls and delivers queued messages."""

    instances: list["FakeClient"] = []
    fail_connects = 0

    def __init__(self, **kwargs: Any) -> None:
        self.kwargs = kwargs
        self.published: list[tuple[str, bytes, bool]] = []
        self.subscribed: list[str] = []
        self.inbox: asyncio.Queue[Any] = asyncio.Queue()
        self.messages = self._messages()

    async def _messages(self) -> Any:
        while True:
            yield await self.inbox.get()

    async def __aenter__(self) -> "FakeClient":
        if FakeClient.fail_connects:
            FakeClient.fail_connects -= 1
            raise aiomqtt.MqttError("refused")
        FakeClient.instances.append(self)
        return self

    async def __aexit__(self, *exc: object) -> None:
        return None

    async def publish(self, topic: str, payload: bytes, qos: int = 0, retain: bool = False) -> None:
        self.published.append((topic, payload, retain))

    async def subscribe(self, topic: str, **kwargs: Any) -> None:
        self.subscribed.append(topic)


@pytest.fixture(autouse=True)
def fake_client(monkeypatch: pytest.MonkeyPatch) -> None:
    FakeClient.instances = []
    FakeClient.fail_connects = 0
    monkeypatch.setattr("lutron2mqtt.mqtt.aiomqtt.Client", FakeClient)
    monkeypatch.setattr("lutron2mqtt.mqtt.secret_files.mqtt_password", lambda settings: "pw")


class NoWait(mqtt.Backoff):
    def next(self) -> float:
        return 0.01


def make(**kwargs: Any) -> mqtt.Bridge:
    return mqtt.Bridge(SETTINGS, Topics(), backoff=NoWait(), **kwargs)


async def wait_for(check: Any) -> None:
    async with asyncio.timeout(5):
        while not check():
            await asyncio.sleep(0.005)


def test_backoff_stays_in_range_and_resets() -> None:
    backoff = mqtt.Backoff()
    delays = [backoff.next() for _ in range(12)]
    assert all(1.0 <= d <= 60.0 for d in delays)
    backoff.reset()
    assert backoff.next() == 1.0


def test_tls_context_error_names_no_path(tmp_path: Path) -> None:
    missing = tmp_path / "secret-name.pem"
    with pytest.raises(mqtt.CredentialError) as err:
        mqtt.tls_context(TlsSettings(ca_file=missing))
    assert "secret-name" not in str(err.value)


def test_tls_context_verifies() -> None:
    context = mqtt.tls_context(TlsSettings())
    assert context.verify_mode is ssl.CERT_REQUIRED
    assert context.check_hostname


def test_publish_keeps_the_last_payload_and_empty_removes() -> None:
    bridge = make()
    bridge.publish("t", "1")
    bridge.publish("t", "2")
    assert bridge._outbox == {"t": b"2"}
    bridge.publish("t", "")
    assert bridge._retained == {}


def test_publish_event_is_dropped_while_down() -> None:
    assert make().publish_event("t", "x") is False


async def test_session_publishes_online_subscribes_and_replays() -> None:
    bridge = make()
    bridge.publish("lutron2mqtt/2/power/state", "ON")
    task = asyncio.create_task(bridge.run())
    await wait_for(lambda: bridge.connected)
    client = FakeClient.instances[0]
    assert client.subscribed == ["lutron2mqtt/+/+/set"]
    assert client.kwargs["will"].topic == "lutron2mqtt/bridge/state"
    await wait_for(lambda: ("lutron2mqtt/2/power/state", b"ON", True) in client.published)
    assert client.published[0] == ("lutron2mqtt/bridge/state", b"online", True)
    assert bridge.publish_event("lutron2mqtt/4/button_2/action", "{}")
    await wait_for(lambda: ("lutron2mqtt/4/button_2/action", b"{}", False) in client.published)
    bridge.stop()
    await asyncio.wait_for(task, 5)
    assert client.published[-1] == ("lutron2mqtt/bridge/state", b"offline", True)


async def test_reconnect_replays_retained_state() -> None:
    changes: list[bool] = []
    bridge = make(on_connection=changes.append)
    bridge.publish("t", "v")
    FakeClient.fail_connects = 1
    task = asyncio.create_task(bridge.run())
    await wait_for(
        lambda: (
            bool(FakeClient.instances) and ("t", b"v", True) in FakeClient.instances[0].published
        )
    )
    assert changes == [True]
    bridge.stop()
    await asyncio.wait_for(task, 5)
    assert changes == [True, False]


async def test_commands_are_validated() -> None:
    bridge = make()
    task = asyncio.create_task(bridge.run())
    await wait_for(lambda: bridge.connected)
    inbox = FakeClient.instances[0].inbox
    for topic, payload, retain in [
        ("lutron2mqtt/5/power/set", b"ON", True),
        ("lutron2mqtt/bridge/power/set", b"ON", False),
        ("lutron2mqtt/5/power/set", b"\xff", False),
        ("lutron2mqtt/5/power/set", b"ON", False),
    ]:
        inbox.put_nowait(message(topic, payload, retain))
    command = await asyncio.wait_for(anext(bridge.commands()), 5)
    assert command == mqtt.Command("5", "power", "ON")
    assert bridge._commands.empty()
    bridge.stop()
    await asyncio.wait_for(task, 5)


async def test_homeassistant_birth_message_calls_back() -> None:
    online: list[str] = []
    bridge = make(homeassistant=True, on_homeassistant_online=lambda: online.append("x"))
    task = asyncio.create_task(bridge.run())
    await wait_for(lambda: bridge.connected)
    client = FakeClient.instances[0]
    assert "homeassistant/status" in client.subscribed
    client.inbox.put_nowait(message("homeassistant/status", b"offline"))
    client.inbox.put_nowait(message("homeassistant/status", b"online"))
    await wait_for(lambda: online == ["x"])
    bridge.stop()
    await asyncio.wait_for(task, 5)
