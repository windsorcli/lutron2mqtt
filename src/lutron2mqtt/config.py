"""The YAML config file that `--config` names.

The file is untrusted input. The loader reads at most `MAX_FILE_BYTES`, parses with the
safe YAML loader, and rejects anchors, aliases, duplicate keys, unknown keys, and values
of the wrong type. The file holds no secret value: each secret is a `*_file` path.
Error messages name the setting and never repeat its value.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Final, Literal, cast

import yaml

DEFAULT_PATH: Final = Path("/run/config/lutron2mqtt.yaml")
MAX_FILE_BYTES: Final = 64 * 1024
MAX_YAML_EVENTS: Final = 2_000
MAX_YAML_DEPTH: Final = 6
MAX_TEXT: Final = 1024
LOG_LEVELS: Final = ("debug", "info", "warning", "error")
DEFAULT_LEAP_PORT: Final = 8081

_BASE_RE: Final = re.compile(r"[A-Za-z0-9_-]{1,64}")
_KEY_RE: Final = re.compile(r"[A-Za-z0-9_.-]{1,64}")
_CONTROL_RE: Final = re.compile(r"[\x00-\x1f\x7f]")
_FINGERPRINT_RE: Final = re.compile(r"[0-9a-f]{64}")
_SECRET_NAMES: Final = frozenset({"password", "pass", "key", "token", "secret", "jwt"})


class ConfigError(ValueError):
    """The config file cannot be read or is not valid."""


@dataclass(frozen=True)
class TlsSettings:
    """The `mqtt.tls.*` settings."""

    enabled: bool = True
    ca_file: Path | None = None
    cert_file: Path | None = None
    key_file: Path | None = None

    def __post_init__(self) -> None:
        """Reject a certificate without its key, and TLS files with TLS off."""
        if (self.cert_file is None) != (self.key_file is None):
            raise ValueError("mqtt.tls.cert_file and mqtt.tls.key_file must be set together")
        if not self.enabled and (self.ca_file or self.cert_file):
            raise ValueError("mqtt.tls files need mqtt.tls.enabled: true")


@dataclass(frozen=True)
class MqttSettings:
    """The `mqtt.*` settings."""

    host: str
    port: int | None = None
    transport: Literal["tcp", "websockets"] = "tcp"
    ws_path: str = "/mqtt"
    user: str | None = None
    password_file: Path | None = None
    client_id: str = "lutron2mqtt"
    tls: TlsSettings = field(default_factory=TlsSettings)
    keepalive: int = 60

    def __post_init__(self) -> None:
        """Reject settings that cannot make a connection."""
        if not self.ws_path.startswith("/"):
            raise ValueError("mqtt.ws_path must start with /")
        if (self.user is None) != (self.password_file is None):
            raise ValueError("mqtt.user and mqtt.password_file must be set together")
        if self.user is None and self.tls.cert_file is None:
            raise ValueError(
                "mqtt.user and mqtt.password_file are required without a client certificate"
            )

    @property
    def effective_port(self) -> int:
        """The `port` setting, or 8883 with TLS and 1883 without TLS."""
        if self.port is not None:
            return self.port
        return 8883 if self.tls.enabled else 1883


@dataclass(frozen=True)
class LutronSettings:
    """The `lutron.*` settings. The three files come from the `pair` command."""

    host: str
    ca_file: Path
    cert_file: Path
    key_file: Path
    hub_fingerprint: str
    port: int = DEFAULT_LEAP_PORT


@dataclass(frozen=True)
class MetricsSettings:
    """The `metrics.*` settings."""

    enabled: bool = False
    port: int = 9464


@dataclass(frozen=True)
class HomeAssistantSettings:
    """The `homeassistant.*` settings."""

    enabled: bool = False
    discovery_topic: str = "homeassistant"
    status_topic: str = "homeassistant/status"


@dataclass(frozen=True)
class Config:
    """The validated config file."""

    mqtt: MqttSettings
    lutron: LutronSettings
    metrics: MetricsSettings = field(default_factory=MetricsSettings)
    homeassistant: HomeAssistantSettings = field(default_factory=HomeAssistantSettings)
    base_topic: str = "lutron2mqtt"
    log_level: str = "info"


def load(path: Path) -> Config:
    """Read and validate the config file at `path`."""
    try:
        with path.open("rb") as f:
            data = f.read(MAX_FILE_BYTES + 1)
    except OSError as err:
        raise ConfigError(f"cannot read the config file {path}: {type(err).__name__}") from None
    return load_text(data)


def load_text(data: str | bytes) -> Config:
    """Parse and validate the text of a config file."""
    if isinstance(data, bytes):
        if len(data) > MAX_FILE_BYTES:
            raise ConfigError(f"the config file is larger than {MAX_FILE_BYTES} bytes")
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            raise ConfigError("the config file is not UTF-8") from None
    else:
        text = data
    if len(text.encode("utf-8", "surrogatepass")) > MAX_FILE_BYTES:
        raise ConfigError(f"the config file is larger than {MAX_FILE_BYTES} bytes")
    doc = _section(_parse_yaml(text), "the config file")
    return _build(doc)


def _parse_yaml(text: str) -> object:
    try:
        _check_events(text)
        _check_keys(yaml.compose(text, Loader=yaml.SafeLoader))
        return yaml.safe_load(text)
    except ConfigError:
        raise
    except (yaml.YAMLError, ValueError, RecursionError) as err:
        raise ConfigError(f"the config file is not valid YAML: {type(err).__name__}") from None


def _check_events(text: str) -> None:
    depth = 0
    for count, event in enumerate(yaml.parse(text, Loader=yaml.SafeLoader), 1):
        if count > MAX_YAML_EVENTS:
            raise ConfigError("the config file has too many YAML nodes")
        if isinstance(event, yaml.AliasEvent) or getattr(event, "anchor", None) is not None:
            raise ConfigError("the config file must not use YAML anchors or aliases")
        if isinstance(event, (yaml.MappingStartEvent, yaml.SequenceStartEvent)):
            depth += 1
            if depth > MAX_YAML_DEPTH:
                raise ConfigError("the config file nests too deeply")
        elif isinstance(event, (yaml.MappingEndEvent, yaml.SequenceEndEvent)):
            depth -= 1


def _check_keys(node: yaml.Node | None) -> None:
    if isinstance(node, yaml.MappingNode):
        seen: set[str] = set()
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode):
                raise ConfigError("a key in the config file must be text")
            if key.value in seen:
                raise ConfigError(f"the config file has the key {_name(key.value)} more than once")
            seen.add(key.value)
            _check_keys(value)
    elif isinstance(node, yaml.SequenceNode):
        for item in node.value:
            _check_keys(item)


def _name(key: object) -> str:
    text = str(key)
    return repr(text if len(text) <= 64 else text[:64] + "...")


def _section(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict) or not all(isinstance(k, str) for k in value):
        raise ConfigError(f"{where} must be a mapping with text keys")
    return cast(dict[str, object], value)


def _only(doc: dict[str, object], allowed: tuple[str, ...], prefix: str) -> None:
    for key in doc:
        if key in allowed:
            continue
        where = prefix + key if _KEY_RE.fullmatch(key) else _name(prefix + key)
        if key.lower() in _SECRET_NAMES:
            raise ConfigError(
                f"{where} is not a setting: put each secret in a file and set its *_file path"
            )
        raise ConfigError(f"{where} is not a setting")


def _bool(value: object, where: str) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(f"{where} must be true or false")
    return value


def _port(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 < value < 65536:
        raise ConfigError(f"{where} must be an integer from 1 to 65535")
    return value


def _text(value: object, where: str) -> str:
    if not isinstance(value, str) or not value or len(value) > MAX_TEXT:
        raise ConfigError(f"{where} must be text of 1 to {MAX_TEXT} characters")
    if _CONTROL_RE.search(value):
        raise ConfigError(f"{where} must not have a control character")
    return value


def _path(value: object, where: str) -> Path:
    return Path(_text(value, where))


def _optional[T](
    doc: dict[str, object], key: str, where: str, parse: Callable[[object, str], T]
) -> T | None:
    value = doc.get(key)
    return None if value is None else parse(value, where)


def _topic(value: object, where: str) -> str:
    text = _text(value, where)
    if any(not level for level in text.split("/")) or "+" in text or "#" in text:
        raise ConfigError(f"{where} must be a topic with no empty level and no wildcard")
    return text


def _tls(doc: dict[str, object]) -> TlsSettings:
    _only(doc, ("enabled", "ca_file", "cert_file", "key_file"), "mqtt.tls.")
    return TlsSettings(
        enabled=_bool(doc.get("enabled", True), "mqtt.tls.enabled"),
        ca_file=_optional(doc, "ca_file", "mqtt.tls.ca_file", _path),
        cert_file=_optional(doc, "cert_file", "mqtt.tls.cert_file", _path),
        key_file=_optional(doc, "key_file", "mqtt.tls.key_file", _path),
    )


def _transport(value: object, where: str) -> Literal["tcp", "websockets"]:
    if value == "tcp":
        return "tcp"
    if value == "websockets":
        return "websockets"
    raise ConfigError(f"{where} must be tcp or websockets")


def _mqtt(doc: dict[str, object]) -> MqttSettings:
    allowed = ("host", "port", "transport", "ws_path", "user", "password_file", "client_id")
    _only(doc, (*allowed, "tls"), "mqtt.")
    if "host" not in doc:
        raise ConfigError("mqtt.host is required")
    tls = _tls(_section(doc.get("tls", {}), "mqtt.tls"))
    try:
        return MqttSettings(
            host=_text(doc["host"], "mqtt.host"),
            port=_optional(doc, "port", "mqtt.port", _port),
            transport=_transport(doc.get("transport", "tcp"), "mqtt.transport"),
            ws_path=_text(doc.get("ws_path", "/mqtt"), "mqtt.ws_path"),
            user=_optional(doc, "user", "mqtt.user", _text),
            password_file=_optional(doc, "password_file", "mqtt.password_file", _path),
            client_id=_text(doc.get("client_id", "lutron2mqtt"), "mqtt.client_id"),
            tls=tls,
        )
    except ConfigError:
        raise
    except ValueError as err:
        raise ConfigError(str(err)) from None


def _fingerprint(value: object, where: str) -> str:
    text = _text(value, where).replace(":", "").lower()
    if not _FINGERPRINT_RE.fullmatch(text):
        raise ConfigError(f"{where} must be a SHA-256 fingerprint of 64 hex digits")
    return text


def _lutron(doc: dict[str, object]) -> LutronSettings:
    required = ("host", "ca_file", "cert_file", "key_file", "hub_fingerprint")
    _only(doc, (*required, "port"), "lutron.")
    for key in required:
        if key not in doc:
            raise ConfigError(f"lutron.{key} is required")
    return LutronSettings(
        host=_text(doc["host"], "lutron.host"),
        port=_port(doc.get("port", DEFAULT_LEAP_PORT), "lutron.port"),
        ca_file=_path(doc["ca_file"], "lutron.ca_file"),
        cert_file=_path(doc["cert_file"], "lutron.cert_file"),
        key_file=_path(doc["key_file"], "lutron.key_file"),
        hub_fingerprint=_fingerprint(doc["hub_fingerprint"], "lutron.hub_fingerprint"),
    )


def _metrics(doc: dict[str, object]) -> MetricsSettings:
    _only(doc, ("enabled", "port"), "metrics.")
    return MetricsSettings(
        enabled=_bool(doc.get("enabled", False), "metrics.enabled"),
        port=_port(doc.get("port", 9464), "metrics.port"),
    )


def _homeassistant(doc: dict[str, object]) -> HomeAssistantSettings:
    _only(doc, ("enabled", "discovery_topic", "status_topic"), "homeassistant.")
    return HomeAssistantSettings(
        enabled=_bool(doc.get("enabled", False), "homeassistant.enabled"),
        discovery_topic=_topic(
            doc.get("discovery_topic", "homeassistant"), "homeassistant.discovery_topic"
        ),
        status_topic=_topic(
            doc.get("status_topic", "homeassistant/status"), "homeassistant.status_topic"
        ),
    )


def _base_topic(value: object, where: str) -> str:
    if not isinstance(value, str) or not _BASE_RE.fullmatch(value):
        raise ConfigError(f"{where} must be 1 to 64 letters, digits, _ or -")
    return value


def _log_level(value: object, where: str) -> str:
    if not isinstance(value, str) or value not in LOG_LEVELS:
        raise ConfigError(f"{where} must be one of {', '.join(LOG_LEVELS)}")
    return value


def _build(doc: dict[str, object]) -> Config:
    _only(doc, ("mqtt", "lutron", "metrics", "base_topic", "homeassistant", "log_level"), "")
    if "mqtt" not in doc:
        raise ConfigError("mqtt.host is required")
    if "lutron" not in doc:
        raise ConfigError("lutron.host is required")
    return Config(
        mqtt=_mqtt(_section(doc["mqtt"], "mqtt")),
        lutron=_lutron(_section(doc["lutron"], "lutron")),
        metrics=_metrics(_section(doc.get("metrics", {}), "metrics")),
        homeassistant=_homeassistant(_section(doc.get("homeassistant", {}), "homeassistant")),
        base_topic=_base_topic(doc.get("base_topic", "lutron2mqtt"), "base_topic"),
        log_level=_log_level(doc.get("log_level", "info"), "log_level"),
    )
