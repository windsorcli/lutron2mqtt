import asyncio

import pytest

from lutron2mqtt.hub import (
    HubAdapter,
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
    SessionUp,
    StateChanged,
    ZoneState,
)
from tests.fakes.fake_hub import Command, FakeHubAdapter

DIMMER = Device("2", "SN-0002", "Hall", DeviceType.DIMMER, area="Upstairs")
SWITCH = Device("3", "SN-0003", "Porch", DeviceType.SWITCH)
PICO = Device("4", "SN-0004", "Remote", DeviceType.PICO, buttons=(2, 3, 4))


def make() -> FakeHubAdapter:
    return FakeHubAdapter((DIMMER, SWITCH, PICO))


async def collect(hub: FakeHubAdapter, count: int) -> list[HubEvent]:
    events: list[HubEvent] = []
    stop = asyncio.Event()

    async def sink(event: HubEvent) -> None:
        events.append(event)
        if len(events) == count:
            stop.set()

    await asyncio.wait_for(hub.run(sink, stop), timeout=2)
    return events


def test_fake_matches_the_protocol() -> None:
    adapter: HubAdapter = make()
    assert adapter is not None


async def test_events_arrive_in_order() -> None:
    hub = make()
    hub.open_session()
    hub.change_state("2", 40)
    hub.press(ButtonEvent("4", 2, ButtonEventType.PRESS))
    hub.close_session()
    events = await collect(hub, 4)
    assert isinstance(events[0], SessionUp)
    assert events[0].info.devices == (DIMMER, SWITCH, PICO)
    assert events[1] == StateChanged("2", ZoneState(40))
    assert events[2] == ButtonPressed(ButtonEvent("4", 2, ButtonEventType.PRESS))
    assert events[3] == SessionDown()


async def test_commands_are_recorded_and_change_state() -> None:
    hub = make()
    hub.open_session()
    await hub.turn_on("3")
    await hub.set_level("2", 30)
    await hub.turn_off("2")
    assert hub.commands == [
        Command("turn_on", "3"),
        Command("set_level", "2", 30),
        Command("turn_off", "2"),
    ]
    assert hub.states == {"3": ZoneState(100), "2": ZoneState(0)}


async def test_commands_fail_without_a_session() -> None:
    with pytest.raises(HubUnavailableError):
        await make().turn_on("3")


async def test_commands_reject_bad_targets() -> None:
    hub = make()
    hub.open_session()
    with pytest.raises(UnknownDeviceError):
        await hub.turn_on("99")
    with pytest.raises(UnsupportedCommandError):
        await hub.turn_on("4")
    with pytest.raises(UnsupportedCommandError):
        await hub.set_level("3", 50)
    with pytest.raises(UnsupportedCommandError):
        await hub.set_level("2", 101)
