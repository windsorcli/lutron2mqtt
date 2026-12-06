"""The bridge loop: hub events to MQTT topics, and `set` messages to the hub."""

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Callable
from pathlib import Path
from typing import Final, Protocol

from lutron2mqtt import discovery, health
from lutron2mqtt.config import Config
from lutron2mqtt.hub import HubAdapter, HubError
from lutron2mqtt.metrics import Registry
from lutron2mqtt.models import (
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
from lutron2mqtt.mqtt import Command
from lutron2mqtt.topics import PayloadError, Topics, parse_level, parse_power

log = logging.getLogger(__name__)

RATE: Final = 5.0
BURST: Final = 10.0


class BridgeLike(Protocol):
    """The part of `mqtt.Bridge` that the runtime uses."""

    @property
    def connected(self) -> bool:
        """True while a session with the broker is up."""
        ...

    def publish(self, topic: str, payload: str) -> None:
        """Queue a retained message."""
        ...

    def publish_event(self, topic: str, payload: str) -> bool:
        """Queue a message with retain off."""
        ...

    def commands(self) -> AsyncIterator[Command]:
        """Yield each valid `set` message."""
        ...

    def stop(self) -> None:
        """Publish `offline` and end `run`."""
        ...

    async def run(self) -> None:
        """Keep the MQTT session up until `stop`."""
        ...


BridgeFactory = Callable[[Callable[[], None], Callable[[bool], None]], BridgeLike]


class TokenBucket:
    """A rate limit that refills `rate` tokens each second, up to `burst`."""

    def __init__(self, rate: float, burst: float, clock: Callable[[], float] = time.monotonic):
        """Start full."""
        self._rate = rate
        self._burst = burst
        self._clock = clock
        self._tokens = burst
        self._stamp = clock()

    def take(self) -> bool:
        """Take one token. Return False when none is left."""
        now = self._clock()
        self._tokens = min(self._burst, self._tokens + (now - self._stamp) * self._rate)
        self._stamp = now
        if self._tokens < 1:
            return False
        self._tokens -= 1
        return True


class Runtime:
    """Connects one hub adapter to one MQTT bridge."""

    def __init__(
        self,
        config: Config,
        hub: HubAdapter,
        make_bridge: BridgeFactory,
        registry: Registry,
        version: str,
        heartbeat: Path | None = None,
    ) -> None:
        """Make the runtime. `run` starts it."""
        self._config = config
        self._hub = hub
        self._registry = registry
        self._version = version
        self._heartbeat = heartbeat
        self._topics = Topics(
            config.base_topic,
            config.homeassistant.discovery_topic,
            config.homeassistant.status_topic,
        )
        self._bridge = make_bridge(self.republish_discovery, registry.set_mqtt_connected)
        self._info: SessionInfo | None = None
        self._sessions = 0
        self._buckets: dict[str, TokenBucket] = {}

    def republish_discovery(self) -> None:
        """Publish the discovery messages again, for example after Home Assistant restarts."""
        if self._config.homeassistant.enabled and self._info is not None:
            for message in discovery.session_messages(self._topics, self._version, self._info):
                self._bridge.publish(message.topic, message.payload)

    async def on_event(self, event: HubEvent) -> None:
        """Publish the effect of one hub event."""
        match event:
            case SessionUp(info):
                self._session_up(info)
            case SessionDown():
                self._session_down()
            case StateChanged(device_id, state):
                self._publish_state(self._device(device_id), state)
            case ButtonPressed(button):
                self._button(button.device_id, button.button, button.type.value)

    async def handle_command(self, command: Command) -> str:
        """Run one `set` message. Return `accepted`, `rejected`, or `rate_limited`."""
        device = self._device(command.device_id)
        if device is None or device.type not in discovery.POWER_TYPES:
            log.warning("set for an unknown device", extra={"event": "command_rejected"})
            return "rejected"
        bucket = self._buckets.setdefault(device.id, TokenBucket(RATE, BURST))
        if not bucket.take():
            return self._count(device.id, "rate_limited")
        try:
            await self._send(device, command)
        except (PayloadError, HubError) as err:
            log.warning(
                "set rejected",
                extra={
                    "event": "command_rejected",
                    "device_id": device.id,
                    "error": type(err).__name__,
                },
            )
            return self._count(device.id, "rejected")
        return self._count(device.id, "accepted")

    async def run(self, stop: asyncio.Event) -> None:
        """Serve until `stop` is set. Publish `offline` before the MQTT session ends."""
        tasks = [
            asyncio.create_task(self._bridge.run()),
            asyncio.create_task(self._hub.run(self.on_event, stop)),
            asyncio.create_task(self._serve_commands()),
            asyncio.create_task(self._beat()),
        ]
        waiter = asyncio.create_task(stop.wait())
        try:
            await asyncio.wait({*tasks, waiter}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            stop.set()
            await self._shutdown(tasks, waiter)

    def _device(self, device_id: str) -> Device | None:
        if self._info is None:
            return None
        return next((d for d in self._info.devices if d.id == device_id), None)

    def _count(self, device_id: str, result: str) -> str:
        self._registry.count_command(device_id, result)
        return result

    async def _send(self, device: Device, command: Command) -> None:
        if command.key == "power":
            if parse_power(command.value):
                await self._hub.turn_on(device.id)
            else:
                await self._hub.turn_off(device.id)
        elif device.type is DeviceType.DIMMER:
            level = parse_level(command.value)
            if level == 0:
                await self._hub.turn_off(device.id)
            else:
                await self._hub.set_level(device.id, level)
        else:
            raise PayloadError("a switch has no brightness")

    def _session_up(self, info: SessionInfo) -> None:
        old = {d.id: d for d in self._info.devices} if self._info else {}
        self._info = info
        if self._sessions:
            self._registry.count_hub_reconnect()
        self._sessions += 1
        self._registry.set_hub_connected(True)
        self._bridge.publish(self._topics.bridge_devices, discovery.devices_payload(info.devices))
        for device in info.devices:
            state = info.states.get(device.id)
            if state is not None:
                self._publish_state(device, state)
        if self._config.homeassistant.enabled:
            for gone in set(old) - {d.id for d in info.devices}:
                for message in discovery.removals(self._topics, self._version, old[gone]):
                    self._bridge.publish(message.topic, message.payload)
            self.republish_discovery()
        self._publish_hub(info.leap_version, True)

    def _session_down(self) -> None:
        self._registry.set_hub_connected(False)
        leap = self._info.leap_version if self._info else None
        self._publish_hub(leap, False)

    def _publish_hub(self, leap_version: str | None, connected: bool) -> None:
        self._bridge.publish(
            self._topics.bridge_info,
            discovery.info_payload(self._version, leap_version, connected),
        )
        self._bridge.publish(self._topics.hub_availability, "online" if connected else "offline")

    def _publish_state(self, device: Device | None, state: ZoneState) -> None:
        if device is None or device.type not in discovery.POWER_TYPES:
            return
        self._bridge.publish(self._topics.state(device.id, "power"), "ON" if state.on else "OFF")
        if device.type is DeviceType.DIMMER:
            self._bridge.publish(self._topics.state(device.id, "brightness"), str(state.level))

    def _button(self, device_id: str, button: int, event_type: str) -> None:
        self._registry.count_button_event(device_id)
        self._bridge.publish_event(
            self._topics.action(device_id, button), f'{{"event_type":"{event_type}"}}'
        )

    async def _serve_commands(self) -> None:
        async for command in self._bridge.commands():
            await self.handle_command(command)

    async def _beat(self) -> None:
        path = self._heartbeat
        if path is None:
            await asyncio.Event().wait()
            return
        while True:
            health.write(path, mqtt_connected=self._bridge.connected)
            await asyncio.sleep(health.INTERVAL)

    async def _shutdown(
        self, tasks: list["asyncio.Task[None]"], waiter: "asyncio.Task[bool]"
    ) -> None:
        waiter.cancel()
        bridge_task, hub_task, *rest = tasks
        for task in rest:
            task.cancel()
        self._bridge.publish(self._topics.hub_availability, "offline")
        await asyncio.gather(hub_task, return_exceptions=True)
        self._bridge.stop()
        await asyncio.gather(bridge_task, waiter, *rest, return_exceptions=True)
        if self._heartbeat is not None:
            health.remove(self._heartbeat)
        for task in tasks:
            if task.done() and not task.cancelled() and (error := task.exception()) is not None:
                raise error
