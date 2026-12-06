"""Reads of the secret files that each `*_file` setting names."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Final

from lutron2mqtt.config import LutronSettings, MqttSettings

MAX_SECRET_BYTES: Final = 16 * 1024


@dataclass(frozen=True)
class LutronFiles:
    """The content of the three pairing files. `key` is a secret: never log it."""

    ca: bytes
    cert: bytes
    key: bytes = field(repr=False)


class SecretError(ValueError):
    """A secret file cannot be read. The message never holds the secret."""


def read_text(path: Path, name: str) -> str:
    """Return the text of the file at `path`, without the trailing line break.

    The bridge calls this before each connect, so a new secret takes effect at the next
    connect. `name` is the setting, for the error message.
    """
    try:
        with path.open("rb") as f:
            data = f.read(MAX_SECRET_BYTES + 1)
    except OSError as err:
        raise SecretError(f"cannot read {name}: {type(err).__name__}") from None
    if len(data) > MAX_SECRET_BYTES:
        raise SecretError(f"{name} is larger than {MAX_SECRET_BYTES} bytes")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise SecretError(f"{name} is not UTF-8") from None
    text = text.rstrip("\r\n")
    if not text:
        raise SecretError(f"{name} is empty")
    return text


def read_bytes(path: Path, name: str) -> bytes:
    """Return the content of the file at `path`. `name` is the setting, for the error."""
    try:
        with path.open("rb") as f:
            data = f.read(MAX_SECRET_BYTES + 1)
    except OSError as err:
        raise SecretError(f"cannot read {name}: {type(err).__name__}") from None
    if len(data) > MAX_SECRET_BYTES:
        raise SecretError(f"{name} is larger than {MAX_SECRET_BYTES} bytes")
    if not data:
        raise SecretError(f"{name} is empty")
    return data


def mqtt_password(settings: MqttSettings) -> str | None:
    """Read the MQTT password file again. Return None when the settings name no file."""
    if settings.password_file is None:
        return None
    return read_text(settings.password_file, "mqtt.password_file")


def lutron_files(settings: LutronSettings) -> LutronFiles:
    """Read the CA, the client certificate, and the client key again."""
    return LutronFiles(
        ca=read_bytes(settings.ca_file, "lutron.ca_file"),
        cert=read_bytes(settings.cert_file, "lutron.cert_file"),
        key=read_bytes(settings.key_file, "lutron.key_file"),
    )
