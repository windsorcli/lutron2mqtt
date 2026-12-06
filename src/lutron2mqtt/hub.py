"""The hub adapter interface.

The hub adapter is the only module that imports pylutron-caseta. The MQTT layer talks to
the hub through `HubAdapter` alone.
"""

import asyncio
from collections.abc import Awaitable, Callable
from typing import Protocol

from lutron2mqtt.models import HubEvent

EventSink = Callable[[HubEvent], Awaitable[None]]


class HubError(Exception):
    """A command to the hub failed."""


class HubUnavailableError(HubError):
    """The LEAP session is down, so the adapter cannot send the command."""


class UnknownDeviceError(HubError):
    """The device ID is not a device that the hub reported."""


class UnsupportedCommandError(HubError):
    """The device cannot take the command, for example a level for a switch."""


class HubAdapter(Protocol):
    """The connection to the hub, as the MQTT layer sees it.

    `run` owns the whole life of the LEAP session: it connects, logs in, reconnects with
    backoff after a loss, and returns only when `stop` is set. It calls `sink` in order,
    one event at a time, and waits for the call to return before the next event. After
    each login it sends `SessionUp` first, with the devices and the zone states. When a
    session ends it sends `SessionDown`. A Pico event that happens while the session is
    down is lost.

    The command methods take the LEAP device ID. `set_level` takes 0 to 100, and 0 turns
    the device off. They raise `HubUnavailableError` when no session is up,
    `UnknownDeviceError` for an ID that the last login did not list, and
    `UnsupportedCommandError` when the device cannot take the command. They return when
    the hub accepts the command. The new state arrives later as a `StateChanged` event.
    """

    async def run(self, sink: EventSink, stop: asyncio.Event) -> None:
        """Keep the session up and send each event to `sink` until `stop` is set."""
        ...

    async def turn_on(self, device_id: str) -> None:
        """Turn a switch or a dimmer on."""
        ...

    async def turn_off(self, device_id: str) -> None:
        """Turn a switch or a dimmer off."""
        ...

    async def set_level(self, device_id: str, level: int) -> None:
        """Set the level of a dimmer, from 0 to 100."""
        ...
