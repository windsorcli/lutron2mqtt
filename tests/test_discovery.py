import json

from lutron2mqtt import discovery
from lutron2mqtt.models import Device, DeviceType, SessionInfo
from lutron2mqtt.topics import Topics

T = Topics()
SWITCH = Device("2", "SN2", "Porch", DeviceType.SWITCH, "Outside")
DIMMER = Device("3", "SN3", "Lamp", DeviceType.DIMMER, "Den")
PICO = Device("4", "SN4", "Remote", DeviceType.PICO, None, (2, 3))
FAN = Device("5", "SN5", "Fan", DeviceType.FAN)
POWER_EXPOSE = {
    "type": "binary",
    "name": "state",
    "property": "power",
    "value_on": "ON",
    "value_off": "OFF",
    "access": 7,
}


def body(message: discovery.Message) -> dict[str, object]:
    return json.loads(message.payload)  # type: ignore[no-any-return]


def test_switch_is_one_switch_entity() -> None:
    [msg] = discovery.device_messages(T, "1", SWITCH)
    assert msg.topic == "homeassistant/switch/lutron2mqtt/2_power/config"
    doc = body(msg)
    assert doc["unique_id"] == "lutron2mqtt_SN2_power"
    assert doc["command_topic"] == "lutron2mqtt/2/power/set"
    assert doc["availability_mode"] == "all"
    assert doc["availability"] == [
        {"topic": "lutron2mqtt/bridge/state"},
        {"topic": "lutron2mqtt/hub/availability"},
    ]
    assert doc["device"] == {
        "identifiers": ["lutron2mqtt_SN2"],
        "name": "Outside Porch",
        "manufacturer": "Lutron",
        "suggested_area": "Outside",
    }


def test_dimmer_is_one_light_with_brightness() -> None:
    [msg] = discovery.device_messages(T, "1", DIMMER)
    doc = body(msg)
    assert msg.topic.startswith("homeassistant/light/")
    assert doc["brightness_scale"] == 100
    assert doc["brightness_command_topic"] == "lutron2mqtt/3/brightness/set"
    assert doc["brightness_state_topic"] == "lutron2mqtt/3/brightness/state"


def test_pico_has_one_event_entity_for_each_button() -> None:
    messages = discovery.device_messages(T, "1", PICO)
    assert [m.topic for m in messages] == [
        "homeassistant/event/lutron2mqtt/4_button_2/config",
        "homeassistant/event/lutron2mqtt/4_button_3/config",
    ]
    doc = body(messages[0])
    assert doc["event_types"] == ["press", "release", "multi_tap", "long_hold"]
    assert doc["state_topic"] == "lutron2mqtt/4/button_2/action"
    assert "command_topic" not in doc
    assert "suggested_area" not in doc["device"]  # type: ignore[operator]


def test_a_fan_has_no_entity() -> None:
    assert discovery.device_messages(T, "1", FAN) == []


def test_removals_are_empty_messages_on_the_same_topics() -> None:
    assert [(m.topic, m.payload) for m in discovery.removals(T, "1", SWITCH)] == [
        ("homeassistant/switch/lutron2mqtt/2_power/config", "")
    ]


def test_devices_payload_lists_every_type() -> None:
    doc = json.loads(discovery.devices_payload((SWITCH, FAN)))
    assert [d["type"] for d in doc] == ["switch", "fan"]
    assert doc[0] == {
        "id": "2",
        "type": "switch",
        "name": "Outside Porch",
        "hub_name": "Porch",
        "area": "Outside",
        "exposes": [{"type": "switch", "features": [POWER_EXPOSE]}],
    }


def test_devices_payload_exposes_a_light_for_a_dimmer() -> None:
    [doc] = json.loads(discovery.devices_payload((DIMMER,)))
    assert doc["exposes"] == [
        {
            "type": "light",
            "features": [
                POWER_EXPOSE,
                {
                    "type": "numeric",
                    "name": "brightness",
                    "property": "brightness",
                    "value_min": 0,
                    "value_max": 100,
                    "access": 7,
                },
            ],
        }
    ]


def test_devices_payload_has_empty_exposes_for_other_types() -> None:
    docs = json.loads(discovery.devices_payload((PICO, FAN)))
    assert [d["exposes"] for d in docs] == [[], []]


def test_devices_payload_keeps_the_hub_name_without_an_area() -> None:
    [doc] = json.loads(discovery.devices_payload((PICO,)))
    assert doc["name"] == "Remote"
    assert doc["hub_name"] == "Remote"
    assert doc["area"] is None


def test_discovery_device_name_has_no_area_prefix_without_an_area() -> None:
    [msg, _] = discovery.device_messages(T, "1", PICO)
    assert body(msg)["device"]["name"] == "Remote"  # type: ignore[index]


def test_session_messages_cover_all_devices() -> None:
    info = SessionInfo(devices=(SWITCH, DIMMER, PICO, FAN))
    assert len(discovery.session_messages(T, "1", info)) == 4
