"""The types that the hub adapter and the MQTT layer share.

The hub adapter produces these values from the LEAP data of the hub. The MQTT layer
reads them and never imports the LEAP library.
"""

from dataclasses import dataclass, field
from enum import StrEnum


class DeviceType(StrEnum):
    """The kind of a device, as the bridge sorts it."""

    SWITCH = "switch"
    DIMMER = "dimmer"
    PICO = "pico"
    FAN = "fan"
    SHADE = "shade"
    OCCUPANCY_SENSOR = "occupancy_sensor"
    OTHER = "other"


class ButtonEventType(StrEnum):
    """The event types of a Pico button. The value is the `event_type` of the payload."""

    PRESS = "press"
    RELEASE = "release"
    MULTI_TAP = "multi_tap"
    LONG_HOLD = "long_hold"


@dataclass(frozen=True)
class Device:
    """One device that the hub reports.

    `id` is the LEAP device ID, as text. `serial` is the serial number of the device, and
    it stays the same when the user pairs the device again. `area` is None when the hub
    gives no area. `buttons` holds the button numbers of a Pico and is empty for any
    other type. `name` is the name from the hub.
    """

    id: str
    serial: str
    name: str
    type: DeviceType
    area: str | None = None
    buttons: tuple[int, ...] = ()

    @property
    def full_name(self) -> str:
        """Return `<area> <name>`, or `name` when the device has no area."""
        return f"{self.area} {self.name}" if self.area else self.name


@dataclass(frozen=True)
class ZoneState:
    """The state of a switch or a dimmer.

    `level` is 0 to 100. A switch has level 0 or 100. `on` is true when `level` is above 0.
    """

    level: int

    def __post_init__(self) -> None:
        """Reject a level outside 0 to 100."""
        if isinstance(self.level, bool) or not 0 <= self.level <= 100:
            raise ValueError("level must be an integer from 0 to 100")

    @property
    def on(self) -> bool:
        """True when the level is above 0."""
        return self.level > 0


@dataclass(frozen=True)
class ButtonEvent:
    """One event of a Pico button. It is not a state and the MQTT layer does not retain it."""

    device_id: str
    button: int
    type: ButtonEventType


@dataclass(frozen=True)
class SessionInfo:
    """What the hub adapter knows after a login."""

    devices: tuple[Device, ...]
    states: dict[str, ZoneState] = field(default_factory=dict)
    leap_version: str | None = None


@dataclass(frozen=True)
class SessionUp:
    """The LEAP session is up and the login is complete.

    `info.states` holds the status of each switch and dimmer that the hub reported at login.
    """

    info: SessionInfo


@dataclass(frozen=True)
class SessionDown:
    """The LEAP session ended. The adapter connects again by itself."""


@dataclass(frozen=True)
class StateChanged:
    """A switch or a dimmer changed state."""

    device_id: str
    state: ZoneState


@dataclass(frozen=True)
class ButtonPressed:
    """A Pico button event."""

    event: ButtonEvent


HubEvent = SessionUp | SessionDown | StateChanged | ButtonPressed
