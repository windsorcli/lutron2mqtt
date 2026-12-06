"""The topic layout and the payload checks of the bridge."""

import re
from dataclasses import dataclass
from typing import Final

MAX_PAYLOAD_BYTES: Final = 256
RESERVED: Final = frozenset({"bridge", "hub"})

_ID_RE: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_KEY_RE: Final = re.compile(r"(power|brightness)")
_LEVEL_RE: Final = re.compile(r"[0-9]{1,3}")


class PayloadError(ValueError):
    """A topic or a payload is not valid."""


@dataclass(frozen=True)
class Topics:
    """The topic names, built from the base topic and the Home Assistant settings."""

    base: str = "lutron2mqtt"
    discovery_prefix: str = "homeassistant"
    status_topic: str = "homeassistant/status"

    @property
    def bridge_state(self) -> str:
        """The topic of the bridge availability and last will."""
        return f"{self.base}/bridge/state"

    @property
    def bridge_info(self) -> str:
        """The topic of the version and hub connection state."""
        return f"{self.base}/bridge/info"

    @property
    def bridge_devices(self) -> str:
        """The topic of the device list."""
        return f"{self.base}/bridge/devices"

    @property
    def hub_availability(self) -> str:
        """The topic of the LEAP session state."""
        return f"{self.base}/hub/availability"

    @property
    def set_filter(self) -> str:
        """The subscription filter of all commands."""
        return f"{self.base}/+/+/set"

    def state(self, device_id: str, key: str) -> str:
        """Return the state topic of a device key."""
        return f"{self.base}/{device_id}/{key}/state"

    def command(self, device_id: str, key: str) -> str:
        """Return the command topic of a device key."""
        return f"{self.base}/{device_id}/{key}/set"

    def action(self, device_id: str, button: int) -> str:
        """Return the event topic of a Pico button."""
        return f"{self.base}/{device_id}/button_{button}/action"

    def discovery(self, component: str, device_id: str, key: str) -> str:
        """Return the discovery topic of one entity."""
        return f"{self.discovery_prefix}/{component}/{self.base}/{device_id}_{key}/config"

    def parse_command_topic(self, topic: str) -> tuple[str, str]:
        """Return the device ID and the key of a command topic, or raise `PayloadError`."""
        parts = topic.split("/")
        if len(parts) != 4 or parts[0] != self.base or parts[3] != "set":
            raise PayloadError("not a command topic")
        device_id, key = parts[1], parts[2]
        if device_id in RESERVED or not _ID_RE.fullmatch(device_id):
            raise PayloadError("invalid device ID")
        if not _KEY_RE.fullmatch(key):
            raise PayloadError("unknown key")
        return device_id, key


def decode_payload(data: bytes) -> str:
    """Return the text of a payload, or raise `PayloadError`."""
    if not data or len(data) > MAX_PAYLOAD_BYTES:
        raise PayloadError("payload size is not valid")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise PayloadError("payload is not UTF-8") from None
    if not text.isprintable():
        raise PayloadError("payload has control characters")
    return text


def parse_power(text: str) -> bool:
    """Return True for `ON` and False for `OFF`."""
    if text == "ON":
        return True
    if text == "OFF":
        return False
    raise PayloadError("power must be ON or OFF")


def parse_level(text: str) -> int:
    """Return a level from 0 to 100."""
    if not _LEVEL_RE.fullmatch(text) or int(text) > 100:
        raise PayloadError("level must be 0 to 100")
    return int(text)
