from pathlib import Path

import pytest

from lutron2mqtt import config
from lutron2mqtt.config import ConfigError

FINGERPRINT = "ab" * 32

MINIMAL = f"""
mqtt:
  host: broker.local
  user: lutron2mqtt
  password_file: /run/secrets/mqtt/password
lutron:
  host: 192.0.2.10
  ca_file: /run/secrets/lutron/ca.crt
  cert_file: /run/secrets/lutron/client.crt
  key_file: /run/secrets/lutron/client.key
  hub_fingerprint: "{FINGERPRINT}"
"""


def test_minimal_config_uses_the_defaults() -> None:
    cfg = config.load_text(MINIMAL)
    assert cfg.mqtt.host == "broker.local"
    assert cfg.mqtt.effective_port == 8883
    assert cfg.mqtt.client_id == "lutron2mqtt"
    assert cfg.mqtt.password_file == Path("/run/secrets/mqtt/password")
    assert cfg.lutron.host == "192.0.2.10"
    assert cfg.lutron.port == 8081
    assert cfg.lutron.key_file == Path("/run/secrets/lutron/client.key")
    assert cfg.lutron.hub_fingerprint == FINGERPRINT
    assert cfg.metrics == config.MetricsSettings(enabled=False, port=9464)
    assert cfg.homeassistant == config.HomeAssistantSettings()
    assert cfg.base_topic == "lutron2mqtt"
    assert cfg.log_level == "info"


def test_full_config() -> None:
    cfg = config.load_text(
        MINIMAL.replace("host: broker.local", "host: broker\n  port: 1883\n  tls: {enabled: false}")
        + """
metrics: {enabled: true, port: 9100}
base_topic: home-lutron
homeassistant: {enabled: true, discovery_topic: ha, status_topic: ha/status}
log_level: debug
"""
    )
    assert cfg.mqtt.effective_port == 1883
    assert not cfg.mqtt.tls.enabled
    assert cfg.metrics.port == 9100
    assert cfg.base_topic == "home-lutron"
    assert cfg.homeassistant.discovery_topic == "ha"
    assert cfg.log_level == "debug"


def test_fingerprint_with_colons_and_capitals_is_normalized() -> None:
    colon = ":".join(["AB"] * 32)
    cfg = config.load_text(MINIMAL.replace(FINGERPRINT, colon))
    assert cfg.lutron.hub_fingerprint == FINGERPRINT


@pytest.mark.parametrize("value", ["abc", "zz" * 32, "ab" * 31])
def test_bad_fingerprint_is_rejected(value: str) -> None:
    with pytest.raises(ConfigError, match=r"lutron\.hub_fingerprint"):
        config.load_text(MINIMAL.replace(FINGERPRINT, value))


@pytest.mark.parametrize("key", ["host", "ca_file", "cert_file", "key_file", "hub_fingerprint"])
def test_each_required_lutron_setting_is_checked(key: str) -> None:
    lines = [ln for ln in MINIMAL.splitlines() if not ln.strip().startswith(f"{key}:")]
    text = "\n".join(ln for ln in lines)
    if key == "host":
        text = MINIMAL.replace("  host: 192.0.2.10\n", "")
    with pytest.raises(ConfigError, match=f"lutron.{key} is required"):
        config.load_text(text)


def test_missing_sections_are_rejected() -> None:
    with pytest.raises(ConfigError, match=r"mqtt\.host is required"):
        config.load_text("lutron: {}")
    with pytest.raises(ConfigError, match=r"lutron\.host is required"):
        config.load_text("mqtt: {host: b, user: u, password_file: /p}")


def test_secret_value_in_the_file_is_an_error_and_is_not_repeated() -> None:
    text = MINIMAL.replace("password_file: /run/secrets/mqtt/password", "password: hunter2")
    with pytest.raises(ConfigError, match=r"mqtt\.password is not a setting") as err:
        config.load_text(text)
    assert "hunter2" not in str(err.value)
    assert "*_file" in str(err.value)


def test_lutron_key_value_is_an_error() -> None:
    with pytest.raises(ConfigError, match=r"lutron\.key is not a setting"):
        config.load_text(MINIMAL + "  key: ---\n")


def test_unknown_key_is_rejected() -> None:
    with pytest.raises(ConfigError, match="not a setting"):
        config.load_text(MINIMAL + "extra: 1\n")


def test_user_and_password_file_go_together() -> None:
    with pytest.raises(ConfigError, match="set together"):
        config.load_text(MINIMAL.replace("  user: lutron2mqtt\n", ""))


@pytest.mark.parametrize("port", ["0", "70000", "true", '"8081"'])
def test_bad_lutron_port(port: str) -> None:
    with pytest.raises(ConfigError, match=r"lutron\.port"):
        config.load_text(MINIMAL + f"  port: {port}\n")


@pytest.mark.parametrize(
    "text",
    [
        "a: &x 1\nb: *x",
        "a: 1\na: 2",
        "- 1\n- 2",
        "mqtt: [",
        "base_topic: " + "x" * 5000,
    ],
)
def test_bad_yaml_is_rejected(text: str) -> None:
    with pytest.raises(ConfigError):
        config.load_text(text)


def test_bad_base_topic_and_log_level() -> None:
    with pytest.raises(ConfigError, match="base_topic"):
        config.load_text(MINIMAL + "base_topic: a/b\n")
    with pytest.raises(ConfigError, match="log_level"):
        config.load_text(MINIMAL + "log_level: trace\n")


def test_oversize_file_is_rejected() -> None:
    with pytest.raises(ConfigError, match="larger than"):
        config.load_text(b"#" * (config.MAX_FILE_BYTES + 1))


def test_load_reads_a_file(tmp_path: Path) -> None:
    path = tmp_path / "lutron2mqtt.yaml"
    path.write_text(MINIMAL)
    assert config.load(path).lutron.host == "192.0.2.10"


def test_load_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="cannot read the config file"):
        config.load(tmp_path / "none.yaml")
