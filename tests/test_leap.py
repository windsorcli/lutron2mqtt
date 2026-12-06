import asyncio
import functools
import logging
import socket
import stat
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Any

import pytest

from lutron2mqtt import __main__ as cli
from lutron2mqtt import leap
from lutron2mqtt.config import LutronSettings
from lutron2mqtt.hub import (
    HubError,
    HubUnavailableError,
    UnknownDeviceError,
    UnsupportedCommandError,
)
from lutron2mqtt.models import (
    ButtonEvent,
    ButtonEventType,
    ButtonPressed,
    DeviceType,
    HubEvent,
    SessionDown,
    SessionUp,
    StateChanged,
    ZoneState,
)
from tests.fakes.leap_server import FakeLeapServer, Pki, make_pki

TIMEOUT = 10


@pytest.fixture(autouse=True)
def no_reconnect_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("pylutron_caseta.smartbridge.RECONNECT_DELAY", 0)


@pytest.fixture
def pki(tmp_path: Path) -> Pki:
    return make_pki(tmp_path / "pki")


@pytest.fixture
async def server(pki: Pki) -> AsyncIterator[FakeLeapServer]:
    hub = FakeLeapServer(pki)
    await hub.start()
    yield hub
    await hub.close()


def settings(pki: Pki, port: int, fingerprint: str | None = None) -> LutronSettings:
    return LutronSettings(
        host="127.0.0.1",
        ca_file=pki.ca_file,
        cert_file=pki.cert_file,
        key_file=pki.key_file,
        hub_fingerprint=fingerprint or pki.fingerprint,
        port=port,
    )


class Bridge:
    """Run an adapter in the background and collect its events."""

    def __init__(self, adapter: leap.LeapHubAdapter) -> None:
        self.adapter = adapter
        self.events: asyncio.Queue[HubEvent] = asyncio.Queue()
        self.stop = asyncio.Event()
        self.task: asyncio.Task[None] | None = None

    async def __aenter__(self) -> "Bridge":
        self.task = asyncio.create_task(self.adapter.run(self.events.put, self.stop))
        return self

    async def __aexit__(self, *exc: object) -> None:
        self.stop.set()
        assert self.task is not None
        await asyncio.wait_for(self.task, TIMEOUT)

    async def next(self) -> HubEvent:
        return await asyncio.wait_for(self.events.get(), TIMEOUT)

    async def session_up(self) -> SessionUp:
        event = await self.next()
        assert isinstance(event, SessionUp)
        return event


def adapter(
    pki: Pki, server: FakeLeapServer, sleeps: list[float] | None = None, **kwargs: Any
) -> leap.LeapHubAdapter:
    record = [] if sleeps is None else sleeps

    async def sleep(delay: float) -> None:
        record.append(delay)
        await asyncio.sleep(0.01)

    return leap.LeapHubAdapter(settings(pki, server.port, **kwargs), sleep=sleep, rand=lambda: 1.0)


async def until(check: Callable[[], bool]) -> None:
    async with asyncio.timeout(TIMEOUT):
        while not check():
            await asyncio.sleep(0.01)


async def test_session_up_lists_the_devices_and_states(pki: Pki, server: FakeLeapServer) -> None:
    async with Bridge(adapter(pki, server)) as bridge:
        info = (await bridge.session_up()).info
    devices = {d.id: d for d in info.devices}
    assert {k: d.type for k, d in devices.items()} == {
        "1": DeviceType.OTHER,
        "2": DeviceType.DIMMER,
        "3": DeviceType.SWITCH,
        "4": DeviceType.PICO,
        "5": DeviceType.FAN,
        "6": DeviceType.SHADE,
        "7": DeviceType.OTHER,
    }
    assert devices["2"].name == "Main Lights"
    assert devices["2"].area == "Kitchen"
    assert devices["2"].serial == "1000"
    assert devices["3"].area is None
    assert devices["4"].buttons == (2, 3, 4)
    assert devices["2"].buttons == ()
    assert info.states == {"2": ZoneState(40), "3": ZoneState(0)}
    assert info.leap_version == "1.115"


async def test_a_wrong_fingerprint_sends_nothing(
    pki: Pki, server: FakeLeapServer, caplog: pytest.LogCaptureFixture
) -> None:
    sleeps: list[float] = []
    async with Bridge(adapter(pki, server, sleeps, fingerprint="00" * 32)) as bridge:
        await until(lambda: len(server.connections) >= 2)
    assert all(conn.received == 0 for conn in server.connections)
    assert bridge.events.empty()
    assert sleeps
    events = [getattr(r, "event", None) for r in caplog.records]
    assert "leap_fingerprint_mismatch" in events


async def test_events_follow_the_login(pki: Pki, server: FakeLeapServer) -> None:
    async with Bridge(adapter(pki, server)) as bridge:
        await bridge.session_up()
        server.push_zone(1, 75)
        assert await bridge.next() == StateChanged("2", ZoneState(75))
        server.push_button("101", "Press")
        server.push_button("102", "LongHold")
        server.push_button("103", "Unknown")
        server.push_button("103", "MultiTap")
        server.push_button("101", "Release")
        assert await bridge.next() == ButtonPressed(ButtonEvent("4", 2, ButtonEventType.PRESS))
        assert await bridge.next() == ButtonPressed(ButtonEvent("4", 3, ButtonEventType.LONG_HOLD))
        assert await bridge.next() == ButtonPressed(ButtonEvent("4", 4, ButtonEventType.MULTI_TAP))
        assert await bridge.next() == ButtonPressed(ButtonEvent("4", 2, ButtonEventType.RELEASE))


async def test_a_drop_ends_the_session_and_a_new_login_starts_one(
    pki: Pki, server: FakeLeapServer
) -> None:
    sleeps: list[float] = []
    async with Bridge(adapter(pki, server, sleeps)) as bridge:
        await bridge.session_up()
        server.push_during_login = (1, 77)
        server.drop()
        assert await bridge.next() == SessionDown()
        info = (await bridge.session_up()).info
        assert info.states["2"] == ZoneState(77)
        server.push_zone(2, 100)
        assert await bridge.next() == StateChanged("3", ZoneState(100))
    assert sleeps == []
    assert len(server.connections) == 2


async def test_the_backoff_grows_and_a_login_resets_it(pki: Pki, server: FakeLeapServer) -> None:
    sleeps: list[float] = []
    server.refuse_next = 2
    async with Bridge(adapter(pki, server, sleeps)) as bridge:
        await bridge.session_up()
        assert sleeps == [1.0, 2.0]
        server.drop()
        assert await bridge.next() == SessionDown()
        await bridge.session_up()
    assert sleeps == [1.0, 2.0]


async def test_commands_go_to_the_zone(pki: Pki, server: FakeLeapServer) -> None:
    async with Bridge(adapter(pki, server)) as bridge:
        await bridge.session_up()
        await bridge.adapter.turn_on("2")
        assert await bridge.next() == StateChanged("2", ZoneState(100))
        await bridge.adapter.set_level("2", 0)
        assert await bridge.next() == StateChanged("2", ZoneState(0))
        await bridge.adapter.turn_on("3")
        await bridge.adapter.turn_off("3")
    levels = [(zone, body["Command"]["Parameter"][0]["Value"]) for zone, body in server.commands]
    assert levels == [(1, 100), (1, 0), (2, 100), (2, 0)]
    assert {body["Command"]["CommandType"] for _, body in server.commands} == {"GoToLevel"}


async def test_a_command_rejects_a_bad_target(pki: Pki, server: FakeLeapServer) -> None:
    hub = adapter(pki, server)
    with pytest.raises(HubUnavailableError):
        await hub.turn_on("2")
    async with Bridge(hub) as bridge:
        await bridge.session_up()
        with pytest.raises(UnknownDeviceError):
            await hub.turn_on("99")
        with pytest.raises(UnsupportedCommandError):
            await hub.set_level("3", 50)
        with pytest.raises(UnsupportedCommandError):
            await hub.turn_on("4")
        with pytest.raises(UnsupportedCommandError):
            await hub.turn_on("7")
        for level in (-1, 101, True, 5.5):
            with pytest.raises(UnsupportedCommandError):
                await hub.set_level("2", level)  # type: ignore[arg-type]
    with pytest.raises(HubUnavailableError):
        await hub.turn_on("2")
    assert server.commands == []


async def test_a_refused_command_raises_a_hub_error(pki: Pki, server: FakeLeapServer) -> None:
    async with Bridge(adapter(pki, server)) as bridge:
        await bridge.session_up()
        server.command_reply = "400 BadRequest"
        with pytest.raises(HubError) as info:
            await bridge.adapter.turn_on("2")
    assert type(info.value) is HubError
    assert "status 400" in str(info.value)


async def test_a_silent_hub_times_out(
    pki: Pki, server: FakeLeapServer, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("pylutron_caseta.smartbridge.REQUEST_TIMEOUT", 0.2)
    async with Bridge(adapter(pki, server)) as bridge:
        await bridge.session_up()
        server.command_reply = "hang"
        with pytest.raises(HubError) as info:
            await bridge.adapter.turn_on("2")
    assert type(info.value) is HubError


async def test_a_drop_during_a_command_makes_the_hub_unavailable(
    pki: Pki, server: FakeLeapServer
) -> None:
    async with Bridge(adapter(pki, server)) as bridge:
        await bridge.session_up()
        server.command_reply = "drop"
        with pytest.raises(HubUnavailableError):
            await bridge.adapter.turn_on("2")
        assert await bridge.next() == SessionDown()
        await bridge.session_up()


def fake_async_pair(pki: Pki) -> Callable[[str, Callable[[], None]], Any]:
    async def async_pair(host: str, ready: Callable[[], None]) -> dict[str, Any]:
        ready()
        return {
            "ca": pki.ca_file.read_text(),
            "cert": pki.cert_file.read_text(),
            "key": pki.key_file.read_text(),
            "version": 1.115,
        }

    return async_pair


async def test_pair_writes_the_files_and_the_fingerprint(
    pki: Pki, server: FakeLeapServer, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leap, "async_pair", fake_async_pair(pki))
    out = tmp_path / "out"
    calls: list[str] = []
    result = await leap.pair("127.0.0.1", out, lambda: calls.append("ready"), port=server.port)
    assert calls == ["ready"]
    assert result == leap.PairResult(pki.fingerprint, "1.115")
    assert (out / "hub.sha256").read_text() == pki.fingerprint + "\n"
    assert (out / "client.key").read_text() == pki.key_file.read_text()
    assert stat.S_IMODE((out / "client.key").stat().st_mode) == 0o600
    assert stat.S_IMODE((out / "client.crt").stat().st_mode) == 0o644
    assert sorted(p.name for p in out.iterdir()) == sorted(
        ["ca.crt", "client.crt", "client.key", "hub.sha256"]
    )
    await until(lambda: len(server.connections) == 1)
    assert server.connections[0].received == 0


async def test_a_failed_pair_keeps_the_old_files(
    pki: Pki, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(leap, "async_pair", fake_async_pair(pki))
    out = tmp_path / "out"
    out.mkdir()
    names = ["ca.crt", "client.crt", "client.key", "hub.sha256"]
    for name in names:
        (out / name).write_text(f"old {name}")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    with pytest.raises(OSError):
        await leap.pair("127.0.0.1", out, lambda: None, port=port)
    assert sorted(p.name for p in out.iterdir()) == names
    for name in names:
        assert (out / name).read_text() == f"old {name}"


async def test_the_pair_command_prints_no_key(
    pki: Pki,
    server: FakeLeapServer,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(leap, "async_pair", fake_async_pair(pki))
    monkeypatch.setattr(leap, "pair", functools.partial(leap.pair, port=server.port))
    out = tmp_path / "out"
    code = await asyncio.to_thread(cli.main, ["pair", "--host", "127.0.0.1", "--out", str(out)])
    assert code == 0
    printed = capsys.readouterr().out
    assert "Press the small button" in printed
    assert pki.fingerprint in printed
    assert "1.115" in printed
    assert "PRIVATE KEY" not in printed
    assert pki.key_file.read_text().splitlines()[1] not in printed


def test_library_logs_lose_their_arguments(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.DEBUG)
    library = logging.getLogger("pylutron_caseta.leap")
    leap.quiet_library_logs()
    library.debug("sending %s", "payload-one")
    library.error("Was not expecting message with tag %s: %s", "tag", "payload-two")
    assert "payload" not in caplog.text
    assert [r.levelno for r in caplog.records if r.name == library.name] == [logging.ERROR]
