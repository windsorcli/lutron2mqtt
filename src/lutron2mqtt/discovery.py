"""Home Assistant discovery messages and the retained bridge topics."""

import json
from dataclasses import dataclass
from typing import Final

from lutron2mqtt.models import ButtonEventType, Device, DeviceType, SessionInfo
from lutron2mqtt.topics import Topics

ORIGIN_NAME: Final = "lutron2mqtt"
POWER_TYPES: Final = (DeviceType.SWITCH, DeviceType.DIMMER)
EVENT_TYPES: Final = [t.value for t in ButtonEventType]


@dataclass(frozen=True)
class Message:
    """A retained MQTT message that the runtime publishes."""

    topic: str
    payload: str


def _dump(payload: object) -> str:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True)


def info_payload(version: str, leap_version: str | None, hub_connected: bool) -> str:
    """Return the JSON of `<base>/bridge/info`."""
    return _dump({"version": version, "leap_version": leap_version, "hub_connected": hub_connected})


def devices_payload(devices: tuple[Device, ...]) -> str:
    """Return the JSON of `<base>/bridge/devices`, with every device type."""
    return _dump(
        [
            {
                "id": d.id,
                "type": d.type.value,
                "name": d.full_name,
                "hub_name": d.name,
                "area": d.area,
                "exposes": _exposes(d),
            }
            for d in devices
        ]
    )


def _exposes(device: Device) -> list[dict[str, object]]:
    """Return the settings of a device, as a subset of the Zigbee2MQTT exposes format."""
    state: dict[str, object] = {
        "type": "binary",
        "name": "state",
        "property": "power",
        "value_on": "ON",
        "value_off": "OFF",
        "access": 7,
    }
    if device.type is DeviceType.SWITCH:
        return [{"type": "switch", "features": [state]}]
    if device.type is DeviceType.DIMMER:
        brightness: dict[str, object] = {
            "type": "numeric",
            "name": "brightness",
            "property": "brightness",
            "value_min": 0,
            "value_max": 100,
            "access": 7,
        }
        return [{"type": "light", "features": [state, brightness]}]
    return []


def _device_info(device: Device) -> dict[str, object]:
    info: dict[str, object] = {
        "identifiers": [f"{ORIGIN_NAME}_{device.serial}"],
        "name": device.full_name,
        "manufacturer": "Lutron",
    }
    if device.area:
        info["suggested_area"] = device.area
    return info


def _common(topics: Topics, version: str, device: Device, key: str) -> dict[str, object]:
    return {
        "unique_id": f"{topics.base}_{device.serial}_{key}",
        "name": None if key == "power" else key,
        "has_entity_name": True,
        "device": _device_info(device),
        "origin": {"name": ORIGIN_NAME, "sw_version": version},
        "availability": [
            {"topic": topics.bridge_state},
            {"topic": topics.hub_availability},
        ],
        "availability_mode": "all",
    }


def _switch(
    topics: Topics, version: str, device: Device
) -> list[tuple[str, str, dict[str, object]]]:
    payload = _common(topics, version, device, "power")
    payload.update(
        state_topic=topics.state(device.id, "power"),
        command_topic=topics.command(device.id, "power"),
        payload_on="ON",
        payload_off="OFF",
    )
    return [("switch", "power", payload)]


def _dimmer(
    topics: Topics, version: str, device: Device
) -> list[tuple[str, str, dict[str, object]]]:
    payload = _common(topics, version, device, "power")
    payload.update(
        state_topic=topics.state(device.id, "power"),
        command_topic=topics.command(device.id, "power"),
        payload_on="ON",
        payload_off="OFF",
        brightness_state_topic=topics.state(device.id, "brightness"),
        brightness_command_topic=topics.command(device.id, "brightness"),
        brightness_scale=100,
    )
    return [("light", "power", payload)]


def _buttons(
    topics: Topics, version: str, device: Device
) -> list[tuple[str, str, dict[str, object]]]:
    entities = []
    for button in device.buttons:
        key = f"button_{button}"
        payload = _common(topics, version, device, key)
        payload.update(
            state_topic=topics.action(device.id, button),
            event_types=EVENT_TYPES,
            value_template="{{ value_json.event_type }}",
        )
        entities.append(("event", key, payload))
    return entities


def _entities(
    topics: Topics, version: str, device: Device
) -> list[tuple[str, str, dict[str, object]]]:
    match device.type:
        case DeviceType.SWITCH:
            return _switch(topics, version, device)
        case DeviceType.DIMMER:
            return _dimmer(topics, version, device)
        case DeviceType.PICO:
            return _buttons(topics, version, device)
        case _:
            return []


def device_messages(topics: Topics, version: str, device: Device) -> list[Message]:
    """Return the discovery messages of one device. Fans and shades have none."""
    return [
        Message(topics.discovery(component, device.id, key), _dump(payload))
        for component, key, payload in _entities(topics, version, device)
    ]


def session_messages(topics: Topics, version: str, info: SessionInfo) -> list[Message]:
    """Return the discovery messages of all devices of one login."""
    return [m for d in info.devices for m in device_messages(topics, version, d)]


def removals(topics: Topics, version: str, device: Device) -> list[Message]:
    """Return empty messages that remove the entities of a device that left the hub."""
    return [Message(m.topic, "") for m in device_messages(topics, version, device)]
