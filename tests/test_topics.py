import pytest

from lutron2mqtt.topics import PayloadError, Topics, decode_payload, parse_level, parse_power

T = Topics()


def test_topic_names() -> None:
    assert T.bridge_state == "lutron2mqtt/bridge/state"
    assert T.state("5", "power") == "lutron2mqtt/5/power/state"
    assert T.action("5", 2) == "lutron2mqtt/5/button_2/action"
    assert T.discovery("light", "5", "power") == "homeassistant/light/lutron2mqtt/5_power/config"


def test_parse_command_topic() -> None:
    assert T.parse_command_topic("lutron2mqtt/5/brightness/set") == ("5", "brightness")


@pytest.mark.parametrize(
    "topic",
    [
        "lutron2mqtt/bridge/power/set",
        "lutron2mqtt/hub/power/set",
        "lutron2mqtt/5/color/set",
        "lutron2mqtt/5/power/state",
        "other/5/power/set",
        "lutron2mqtt/5/power/set/x",
        "lutron2mqtt/a b/power/set",
    ],
)
def test_bad_command_topic(topic: str) -> None:
    with pytest.raises(PayloadError):
        T.parse_command_topic(topic)


@pytest.mark.parametrize("data", [b"", b"x" * 257, b"\xff", b"a\x00b", b"a\nb"])
def test_bad_payload(data: bytes) -> None:
    with pytest.raises(PayloadError):
        decode_payload(data)


def test_parse_power() -> None:
    assert parse_power("ON") is True
    assert parse_power("OFF") is False
    with pytest.raises(PayloadError):
        parse_power("on")


@pytest.mark.parametrize(("text", "level"), [("0", 0), ("42", 42), ("100", 100)])
def test_parse_level(text: str, level: int) -> None:
    assert parse_level(text) == level


@pytest.mark.parametrize("text", ["101", "-1", "1.5", "", "abc", "1000", "٣"])
def test_bad_level(text: str) -> None:
    with pytest.raises(PayloadError):
        parse_level(text)
