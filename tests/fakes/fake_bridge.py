"""A `BridgeLike` for tests that need no broker."""

import asyncio
from collections.abc import AsyncIterator

from lutron2mqtt.mqtt import Command


class FakeBridge:
    """Records what the runtime publishes and yields the commands that a test queues."""

    def __init__(self, connected: bool = True) -> None:
        """Start with an empty record."""
        self.connected = connected
        self.retained: dict[str, str] = {}
        self.events: list[tuple[str, str]] = []
        self.stopped = asyncio.Event()
        self._commands: asyncio.Queue[Command] = asyncio.Queue()

    def publish(self, topic: str, payload: str) -> None:
        """Keep the last payload of the topic."""
        self.retained[topic] = payload

    def publish_event(self, topic: str, payload: str) -> bool:
        """Record the event."""
        self.events.append((topic, payload))
        return self.connected

    def send(self, command: Command) -> None:
        """Queue a command for the runtime."""
        self._commands.put_nowait(command)

    async def commands(self) -> AsyncIterator[Command]:
        """Yield the queued commands."""
        while True:
            yield await self._commands.get()

    def stop(self) -> None:
        """Record the stop."""
        self.stopped.set()

    async def run(self) -> None:
        """Return after `stop`."""
        await self.stopped.wait()
