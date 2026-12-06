"""A `HubAdapter` for tests that need no hub and no network."""

import asyncio
from dataclasses import dataclass

from lutron2mqtt.hub import (
    EventSink,
    HubUnavailableError,
    UnknownDeviceError,
    UnsupportedCommandError,
)
from lutron2mqtt.models import (
    ButtonEvent,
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


@dataclass(frozen=True)
class Command:
    """One command that the fake accepted."""

    name: str
    device_id: str
    level: int | None = None


class FakeHubAdapter:
    """Replays the events that a test gives it and records the commands that it takes.

    Call `open_session` to log in, `close_session` to lose the session, and `emit` for any
    event. `run` delivers the events in order and returns when `stop` is set.
    """

    def __init__(self, devices: tuple[Device, ...] = ()) -> None:
        """Start with no session and the devices that the first login reports."""
        self.devices = devices
        self.states: dict[str, ZoneState] = {}
        self.commands: list[Command] = []
        self.connected = False
        self._queue: asyncio.Queue[HubEvent] = asyncio.Queue()

    async def run(self, sink: EventSink, stop: asyncio.Event) -> None:
        """Send each queued event to `sink` until `stop` is set."""
        while not stop.is_set():
            getter = asyncio.ensure_future(self._queue.get())
            stopper = asyncio.ensure_future(stop.wait())
            done, pending = await asyncio.wait(
                {getter, stopper}, return_when=asyncio.FIRST_COMPLETED
            )
            for task in pending:
                task.cancel()
            if getter in done:
                await sink(getter.result())

    def emit(self, event: HubEvent) -> None:
        """Queue an event for `run`."""
        self._queue.put_nowait(event)

    def open_session(self) -> None:
        """Log in: queue `SessionUp` with the current devices and states."""
        self.connected = True
        info = SessionInfo(devices=self.devices, states=dict(self.states), leap_version="1.115")
        self.emit(SessionUp(info))

    def close_session(self) -> None:
        """Lose the session."""
        self.connected = False
        self.emit(SessionDown())

    def change_state(self, device_id: str, level: int) -> None:
        """Queue a state change, as the hub reports it."""
        state = ZoneState(level)
        self.states[device_id] = state
        self.emit(StateChanged(device_id, state))

    def press(self, event: ButtonEvent) -> None:
        """Queue a Pico button event."""
        self.emit(ButtonPressed(event))

    async def turn_on(self, device_id: str) -> None:
        """Record the command and report the new state."""
        self._device(device_id)
        self.commands.append(Command("turn_on", device_id))
        self.change_state(device_id, 100)

    async def turn_off(self, device_id: str) -> None:
        """Record the command and report the new state."""
        self._device(device_id)
        self.commands.append(Command("turn_off", device_id))
        self.change_state(device_id, 0)

    async def set_level(self, device_id: str, level: int) -> None:
        """Record the command and report the new state."""
        device = self._device(device_id)
        if device.type is not DeviceType.DIMMER:
            raise UnsupportedCommandError("only a dimmer takes a level")
        if not 0 <= level <= 100:
            raise UnsupportedCommandError("level must be 0 to 100")
        self.commands.append(Command("set_level", device_id, level))
        self.change_state(device_id, level)

    def _device(self, device_id: str) -> Device:
        if not self.connected:
            raise HubUnavailableError("no LEAP session")
        for device in self.devices:
            if device.id == device_id:
                if device.type not in (DeviceType.SWITCH, DeviceType.DIMMER):
                    raise UnsupportedCommandError("the device takes no power command")
                return device
        raise UnknownDeviceError(device_id)
