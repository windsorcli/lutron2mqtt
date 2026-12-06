"""The hub adapter for LEAP, built on pylutron-caseta.

This is the only module that imports pylutron-caseta. The adapter opens TLS to the hub
itself and accepts the connection only when the SHA-256 of the hub certificate matches
`lutron.hub_fingerprint`. The library logs LEAP payloads, so this module removes the
arguments from each library log record.
"""

import asyncio
import functools
import hashlib
import hmac
import logging
import os
import random
import ssl
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final, cast

from pylutron_caseta import (
    BUTTON_STATUS_LONG_HOLD,
    BUTTON_STATUS_MULTITAP,
    BUTTON_STATUS_PRESSED,
    BUTTON_STATUS_RELEASED,
    RA3_OCCUPANCY_SENSOR_DEVICE_TYPES,
    BridgeDisconnectedError,
    BridgeResponseError,
)
from pylutron_caseta.leap import LeapProtocol
from pylutron_caseta.pairing import async_pair
from pylutron_caseta.smartbridge import Smartbridge

from lutron2mqtt.config import DEFAULT_LEAP_PORT, LutronSettings
from lutron2mqtt.hub import (
    EventSink,
    HubError,
    HubUnavailableError,
    UnknownDeviceError,
    UnsupportedCommandError,
)
from lutron2mqtt.models import (
    ButtonEvent,
    ButtonEventType,
    ButtonPressed,
    Device,
    DeviceType,
    HubEvent,
    SessionDown,
    SessionInfo,
    SessionUp,
    StateChanged,
    ZoneState,
)

CONNECT_TIMEOUT: Final = 5.0
MAX_BACKOFF: Final = 60.0
STREAM_LIMIT: Final = 2**18
CA_FILE: Final = "ca.crt"
CERT_FILE: Final = "client.crt"
KEY_FILE: Final = "client.key"
FINGERPRINT_FILE: Final = "hub.sha256"

_LOG = logging.getLogger(__name__)
_LIBRARY: Final = "pylutron_caseta"

# The LEAP device types per kind; the library keeps these tables private.
_DIMMER_TYPES: Final = frozenset(
    {
        "ColorTune",
        "Dimmed",
        "DivaSmartDimmer",
        "InLineDimmer",
        "PlugInDimmer",
        "PowPak0-10V",
        "SpectrumTune",
        "SunnataDimmer",
        "TempInWallPaddleDimmer",
        "WallDimmer",
        "WallDimmerWithPreset",
        "WhiteTune",
    }
)
_SWITCH_TYPES: Final = frozenset(
    {
        "CCO",
        "DivaSmartSwitch",
        "InLineSwitch",
        "KeypadLED",
        "OutdoorPlugInSwitch",
        "PlugInSwitch",
        "PowPakSwitch",
        "SunnataSwitch",
        "Switched",
        "TempInWallPaddleSwitch",
        "WallSwitch",
    }
)
_FAN_TYPES: Final = frozenset({"CasetaFanSpeedController", "FanSpeed", "MaestroFanSpeedController"})
_SHADE_TYPES: Final = frozenset(
    {
        "OpenCloseStop",
        "PalladiomWireFreeShade",
        "QsWirelessHorizontalSheerBlind",
        "QsWirelessShade",
        "QsWirelessWoodBlind",
        "RightDrawDrape",
        "SerenaEssentialsRollerShade",
        "SerenaHoneycombShade",
        "SerenaRollerShade",
        "SerenaTiltOnlyWoodBlind",
        "Shade",
        "Tilt",
        "TriathlonEssentialsRollerShade",
        "TriathlonHoneycombShade",
        "TriathlonRollerShade",
        "TriathlonTiltOnlyWoodBlind",
    }
)
_PICO_TYPES: Final = frozenset(
    {
        "PaddleSwitchPico",
        "Pico1Button",
        "Pico2Button",
        "Pico2ButtonRaiseLower",
        "Pico3Button",
        "Pico3ButtonRaiseLower",
        "Pico4Button",
        "Pico4Button2Group",
        "Pico4ButtonScene",
        "Pico4ButtonZone",
    }
)
_OCCUPANCY_TYPES: Final = frozenset(RA3_OCCUPANCY_SENSOR_DEVICE_TYPES)
_POWER_TYPES: Final = (DeviceType.SWITCH, DeviceType.DIMMER)
_BUTTON_EVENTS: Final = {
    BUTTON_STATUS_PRESSED: ButtonEventType.PRESS,
    BUTTON_STATUS_RELEASED: ButtonEventType.RELEASE,
    BUTTON_STATUS_MULTITAP: ButtonEventType.MULTI_TAP,
    BUTTON_STATUS_LONG_HOLD: ButtonEventType.LONG_HOLD,
}


class HubConnectError(ConnectionError):
    """A connection to the hub failed. The message holds no secret and no address."""


@dataclass(frozen=True)
class PairResult:
    """What `pair` learned about the hub."""

    fingerprint: str
    leap_version: str | None


class _ScrubArgs(logging.Filter):
    """Remove the arguments of a record, because the library passes LEAP payloads."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.args = ()
        return True


_SCRUB: Final = _ScrubArgs()


def quiet_library_logs() -> None:
    """Drop the library DEBUG records and the payloads in the records that remain."""
    root_level = logging.getLogger().getEffectiveLevel()
    logging.getLogger(_LIBRARY).setLevel(max(logging.INFO, root_level))
    for name, logger in list(logging.root.manager.loggerDict.items()):
        if isinstance(logger, logging.Logger) and (
            name == _LIBRARY or name.startswith(_LIBRARY + ".")
        ):
            logger.addFilter(_SCRUB)


def _retrieve(future: "asyncio.Future[Any]") -> None:
    if not future.cancelled():
        future.exception()


class _Bridge(Smartbridge):  # type: ignore[misc]
    """A `Smartbridge` that reports each completed login to the adapter."""

    def __init__(
        self,
        connect: Callable[[], Awaitable[LeapProtocol]],
        on_connect: Callable[[], None],
        on_disconnect: Callable[[], None],
        on_login: Callable[["_Bridge", str | None], None],
    ) -> None:
        super().__init__(connect, on_connect, on_disconnect)
        self._on_login = on_login

    def start(self) -> "asyncio.Task[None]":
        """Start the monitor task. The task ends only when the bridge cannot go on."""
        self._login_completed.add_done_callback(_retrieve)
        task: asyncio.Task[None] = asyncio.get_running_loop().create_task(self._monitor())
        self._monitor_task = task
        return task

    async def stop(self) -> None:
        """Cancel the tasks of the bridge and wait for them to end."""
        tasks = [t for t in (self._monitor_task, self._ping_task, self._login_task) if t]
        await self.close()
        if tasks:
            await asyncio.wait(tasks)
        for task in tasks:
            _retrieve(task)

    async def _login(self) -> None:
        try:
            await super()._login()
            task = asyncio.current_task()
            if task is not None and task.cancelling():
                return
            version = await self._leap_version()
            self._on_login(self, version)
        except Exception as err:
            _LOG.warning(
                "The LEAP login failed", extra={"event": "leap_login_failed", "error": _name(err)}
            )
            if self._leap is not None:
                self._leap.close()

    async def _ping(self) -> None:
        # The library closes the connection before it raises, so the error needs no handler.
        try:
            await super()._ping()
        except Exception:  # noqa: S110
            pass

    async def _leap_version(self) -> str | None:
        try:
            response = await self._request("ReadRequest", "/server/1/status/ping")
            version = response.Body["PingResponse"]["LEAPVersion"]
        except (BridgeResponseError, TimeoutError, KeyError, TypeError):
            return None
        return None if version is None else str(version)


class LeapHubAdapter:
    """The `HubAdapter` that talks LEAP to a Caséta hub."""

    def __init__(
        self,
        settings: LutronSettings,
        *,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rand: Callable[[], float] = random.random,
    ) -> None:
        """Keep the settings of the hub. `sleep` and `rand` set the connect backoff."""
        self._settings = settings
        self._sleep = sleep
        self._rand = rand
        self._failures = 0
        self._up = False
        self._bridge: _Bridge | None = None
        self._devices: dict[str, Device] = {}
        self._buttons: dict[str, tuple[str, int]] = {}
        self._queue: asyncio.Queue[HubEvent] = asyncio.Queue()

    async def run(self, sink: EventSink, stop: asyncio.Event) -> None:
        """Keep the session up and send each event to `sink` until `stop` is set."""
        quiet_library_logs()
        self._queue = asyncio.Queue()
        while not stop.is_set():
            bridge = _Bridge(self._open, self._on_connect, self._on_disconnect, self._on_login)
            self._bridge = bridge
            monitor = bridge.start()
            try:
                await self._pump(sink, stop, monitor)
            finally:
                self._bridge = None
                await bridge.stop()
            if stop.is_set():
                break
            err = None if monitor.cancelled() else monitor.exception()
            _LOG.error(
                "The LEAP monitor stopped",
                extra={"event": "leap_monitor_stopped", "error": _name(err)},
            )
            await self._drain(sink, stop)
            self._failures += 1
        self._up = False

    async def turn_on(self, device_id: str) -> None:
        """Turn a switch or a dimmer on."""
        await self._send(self._target(device_id, _POWER_TYPES), device_id, 100)

    async def turn_off(self, device_id: str) -> None:
        """Turn a switch or a dimmer off."""
        await self._send(self._target(device_id, _POWER_TYPES), device_id, 0)

    async def set_level(self, device_id: str, level: int) -> None:
        """Set the level of a dimmer, from 0 to 100."""
        bridge = self._target(device_id, (DeviceType.DIMMER,))
        if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 100:
            raise UnsupportedCommandError("level must be an integer from 0 to 100")
        await self._send(bridge, device_id, level)

    def _target(self, device_id: str, types: tuple[DeviceType, ...]) -> _Bridge:
        bridge = self._bridge
        if bridge is None or not self._up:
            raise HubUnavailableError("no LEAP session")
        device = self._devices.get(device_id)
        if device is None:
            raise UnknownDeviceError(device_id)
        if device.type not in types:
            raise UnsupportedCommandError(
                f"a {device.type.value} device does not take this command"
            )
        return bridge

    async def _send(self, bridge: _Bridge, device_id: str, level: int) -> None:
        try:
            await bridge.set_value(device_id, level)
        except TimeoutError:
            raise HubError("the hub did not answer the command") from None
        except (BridgeDisconnectedError, OSError) as err:
            raise HubUnavailableError(f"the LEAP session ended: {_name(err)}") from None
        except BridgeResponseError as err:
            raise HubError(f"the hub refused the command: {_status(err)}") from None

    async def _pump(
        self, sink: EventSink, stop: asyncio.Event, monitor: "asyncio.Task[None]"
    ) -> None:
        stopper = asyncio.ensure_future(stop.wait())
        try:
            while True:
                getter = asyncio.ensure_future(self._queue.get())
                done, _ = await asyncio.wait(
                    {getter, stopper, monitor}, return_when=asyncio.FIRST_COMPLETED
                )
                if stopper in done:
                    getter.cancel()
                    return
                if getter in done:
                    await sink(getter.result())
                    continue
                getter.cancel()
                return
        finally:
            stopper.cancel()

    async def _drain(self, sink: EventSink, stop: asyncio.Event) -> None:
        while not self._queue.empty() and not stop.is_set():
            await sink(self._queue.get_nowait())
        if self._up and not stop.is_set():
            self._up = False
            await sink(SessionDown())
        self._up = False

    async def _open(self) -> LeapProtocol:
        if self._failures > 0:
            exponent = min(self._failures - 1, 6)
            await self._sleep(max(1.0, self._rand() * min(MAX_BACKOFF, 2.0**exponent)))
        self._failures += 1
        s = self._settings
        context = await asyncio.to_thread(_settings_context, s)
        try:
            reader, writer, fingerprint = await _connect(s.host, s.port, context)
        except (OSError, TimeoutError) as err:
            _LOG.warning(
                "Cannot connect to the hub",
                extra={"event": "leap_connect_failed", "error": _name(err)},
            )
            raise HubConnectError(f"cannot connect to lutron.host: {_name(err)}") from None
        if not hmac.compare_digest(fingerprint, s.hub_fingerprint):
            writer.close()
            _LOG.error(
                "The hub certificate does not match lutron.hub_fingerprint",
                extra={"event": "leap_fingerprint_mismatch"},
            )
            raise HubConnectError("the hub certificate does not match lutron.hub_fingerprint")
        return LeapProtocol(reader, writer)

    def _on_connect(self) -> None:
        self._up = False

    def _on_disconnect(self) -> None:
        if self._up:
            self._up = False
            _LOG.warning("The LEAP session is down", extra={"event": "leap_session_down"})
            self._queue.put_nowait(SessionDown())

    def _on_login(self, bridge: _Bridge, version: str | None) -> None:
        areas = cast(dict[str, dict[str, Any]], bridge.areas)
        raw_devices = cast(dict[str, dict[str, Any]], bridge.devices)
        raw_buttons = cast(dict[str, dict[str, Any]], bridge.buttons)
        kinds = {str(d["device_id"]): _kind(d) for d in raw_devices.values()}
        buttons: dict[str, tuple[str, int]] = {}
        for button_id, raw in raw_buttons.items():
            parent = str(raw.get("parent_device"))
            if kinds.get(parent) is DeviceType.PICO:
                buttons[str(button_id)] = (parent, int(raw["button_number"]))
        devices: dict[str, Device] = {}
        states: dict[str, ZoneState] = {}
        for raw in raw_devices.values():
            device = _device(raw, kinds, areas, buttons)
            devices[device.id] = device
            level = _level(raw)
            if device.type in _POWER_TYPES and level is not None:
                states[device.id] = ZoneState(level)
            if device.type in _POWER_TYPES:
                bridge.add_subscriber(
                    device.id, functools.partial(self._on_zone, bridge, device.id)
                )
        for button_id in buttons:
            bridge.add_button_subscriber(button_id, functools.partial(self._on_button, button_id))
        self._devices = devices
        self._buttons = buttons
        self._failures = 0
        self._up = True
        _LOG.info("The LEAP session is up", extra={"event": "leap_session_up", "version": version})
        info = SessionInfo(devices=tuple(devices.values()), states=states, leap_version=version)
        self._queue.put_nowait(SessionUp(info))

    def _on_zone(self, bridge: _Bridge, device_id: str) -> None:
        if not self._up:
            return
        raw = cast(dict[str, dict[str, Any]], bridge.devices).get(device_id)
        level = None if raw is None else _level(raw)
        if level is not None:
            self._queue.put_nowait(StateChanged(device_id, ZoneState(level)))

    def _on_button(self, button_id: str, event_type: str) -> None:
        button = self._buttons.get(button_id)
        kind = _BUTTON_EVENTS.get(event_type)
        if not self._up or button is None or kind is None:
            return
        self._queue.put_nowait(ButtonPressed(ButtonEvent(button[0], button[1], kind)))


async def pair(
    host: str, out: Path, ready: Callable[[], None], *, port: int = DEFAULT_LEAP_PORT
) -> PairResult:
    """Pair with the hub at `host` and write the pairing files and the fingerprint to `out`.

    `ready` runs when the hub waits for a press of its button. The key file gets mode
    0600. The fingerprint connection sends no LEAP message. The files in `out` change
    only after the fingerprint connection succeeds.
    """
    quiet_library_logs()
    data = await async_pair(host, ready)
    out.mkdir(parents=True, exist_ok=True)
    files = {
        CA_FILE: (data["ca"], 0o644),
        CERT_FILE: (data["cert"], 0o644),
        KEY_FILE: (data["key"], 0o600),
    }
    staged = {name: out / f".{name}.new" for name in (*files, FINGERPRINT_FILE)}
    try:
        for name, (text, mode) in files.items():
            _write(staged[name], text, mode)
        context = await asyncio.to_thread(
            _tls_context, staged[CA_FILE], staged[CERT_FILE], staged[KEY_FILE]
        )
        _, writer, fingerprint = await _connect(host, port, context)
        writer.close()
        _write(staged[FINGERPRINT_FILE], fingerprint + "\n", 0o644)
        for name, path in staged.items():
            path.replace(out / name)
    finally:
        for path in staged.values():
            path.unlink(missing_ok=True)
    version = data.get("version")
    return PairResult(fingerprint, None if version is None else str(version))


def _write(path: Path, text: str, mode: int) -> None:
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, mode)
    os.fchmod(fd, mode)
    with os.fdopen(fd, "w", encoding="ascii") as f:
        f.write(text)


def _tls_context(ca: Path, cert: Path, key: Path) -> ssl.SSLContext:
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.check_hostname = False
    context.load_verify_locations(ca)
    context.load_cert_chain(cert, key)
    return context


def _settings_context(s: LutronSettings) -> ssl.SSLContext:
    try:
        context = _tls_context(s.ca_file, s.cert_file, s.key_file)
    except (OSError, ValueError) as err:
        raise HubConnectError(
            f"cannot load lutron.ca_file, lutron.cert_file, or lutron.key_file: {_name(err)}"
        ) from None
    return context


async def _connect(
    host: str, port: int, context: ssl.SSLContext
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter, str]:
    async with asyncio.timeout(CONNECT_TIMEOUT):
        reader, writer = await asyncio.open_connection(
            host, port, ssl=context, server_hostname="", limit=STREAM_LIMIT
        )
    ssl_object = writer.get_extra_info("ssl_object")
    der = ssl_object.getpeercert(binary_form=True) if ssl_object is not None else None
    if not der:
        writer.close()
        raise HubConnectError("the hub sent no certificate")
    return reader, writer, hashlib.sha256(der).hexdigest()


def _kind(raw: dict[str, Any]) -> DeviceType:
    leap_type = raw.get("type")
    has_zone = raw.get("zone") is not None
    if leap_type in _DIMMER_TYPES:
        return DeviceType.DIMMER if has_zone else DeviceType.OTHER
    if leap_type in _SWITCH_TYPES:
        return DeviceType.SWITCH if has_zone else DeviceType.OTHER
    if leap_type in _FAN_TYPES:
        return DeviceType.FAN
    if leap_type in _SHADE_TYPES:
        return DeviceType.SHADE
    if leap_type in _PICO_TYPES:
        return DeviceType.PICO
    if leap_type in _OCCUPANCY_TYPES:
        return DeviceType.OCCUPANCY_SENSOR
    return DeviceType.OTHER


def _device(
    raw: dict[str, Any],
    kinds: dict[str, DeviceType],
    areas: dict[str, dict[str, Any]],
    buttons: dict[str, tuple[str, int]],
) -> Device:
    device_id = str(raw["device_id"])
    kind = kinds[device_id]
    area_id = raw.get("area")
    area = areas.get(area_id, {}).get("name") if area_id is not None else None
    serial = raw.get("serial")
    numbers = sorted(n for parent, n in buttons.values() if parent == device_id)
    return Device(
        id=device_id,
        serial="" if serial is None else str(serial),
        name=str(raw.get("device_name") or raw.get("name") or device_id),
        type=kind,
        area=None if area is None else str(area),
        buttons=tuple(numbers) if kind is DeviceType.PICO else (),
    )


def _level(raw: dict[str, Any]) -> int | None:
    level = raw.get("current_state")
    if isinstance(level, bool) or not isinstance(level, int) or not 0 <= level <= 100:
        return None
    return level


def _status(err: BridgeResponseError) -> str:
    code = getattr(err.code, "code", None)
    return "no status" if code is None else f"status {code}"


def _name(err: BaseException | None) -> str | None:
    return None if err is None else type(err).__name__
