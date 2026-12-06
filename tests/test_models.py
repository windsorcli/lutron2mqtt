import pytest

from lutron2mqtt.models import ButtonEventType, ZoneState


@pytest.mark.parametrize("level", [-1, 101, True])
def test_zone_state_rejects_a_bad_level(level: int) -> None:
    with pytest.raises(ValueError, match="level"):
        ZoneState(level)


def test_zone_state_on_follows_the_level() -> None:
    assert ZoneState(1).on
    assert not ZoneState(0).on


def test_event_type_values_are_the_payload_names() -> None:
    assert [t.value for t in ButtonEventType] == ["press", "release", "multi_tap", "long_hold"]
