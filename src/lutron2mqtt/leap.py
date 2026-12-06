"""The hub adapter for LEAP, built on pylutron-caseta. The LEAP client replaces the stubs."""

import asyncio

from lutron2mqtt.config import LutronSettings
from lutron2mqtt.hub import EventSink


class LeapHubAdapter:
    """The `HubAdapter` that talks LEAP to a Caséta hub."""

    def __init__(self, settings: LutronSettings) -> None:
        """Keep the settings of the hub."""
        self._settings = settings

    async def run(self, sink: EventSink, stop: asyncio.Event) -> None:
        """Keep the session up and send each event to `sink` until `stop` is set."""
        raise NotImplementedError("the LEAP client is not built yet")

    async def turn_on(self, device_id: str) -> None:
        """Turn a switch or a dimmer on."""
        raise NotImplementedError("the LEAP client is not built yet")

    async def turn_off(self, device_id: str) -> None:
        """Turn a switch or a dimmer off."""
        raise NotImplementedError("the LEAP client is not built yet")

    async def set_level(self, device_id: str, level: int) -> None:
        """Set the level of a dimmer, from 0 to 100."""
        raise NotImplementedError("the LEAP client is not built yet")
