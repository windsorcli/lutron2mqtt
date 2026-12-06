from pathlib import Path

import pytest

from lutron2mqtt import config, secrets
from lutron2mqtt.secrets import SecretError


def test_read_text_strips_the_trailing_line_break(tmp_path: Path) -> None:
    path = tmp_path / "password"
    path.write_text("example-password\n")
    assert secrets.read_text(path, "mqtt.password_file") == "example-password"


def test_read_text_reads_the_file_again_each_time(tmp_path: Path) -> None:
    path = tmp_path / "password"
    path.write_text("one")
    assert secrets.read_text(path, "x") == "one"
    path.write_text("two")
    assert secrets.read_text(path, "x") == "two"


def test_errors_name_the_setting_and_not_the_content(tmp_path: Path) -> None:
    with pytest.raises(SecretError, match="mqtt.password_file"):
        secrets.read_text(tmp_path / "missing", "mqtt.password_file")
    empty = tmp_path / "empty"
    empty.write_text("\n")
    with pytest.raises(SecretError, match="is empty"):
        secrets.read_text(empty, "mqtt.password_file")
    big = tmp_path / "big"
    big.write_bytes(b"x" * (secrets.MAX_SECRET_BYTES + 1))
    with pytest.raises(SecretError, match="larger than"):
        secrets.read_text(big, "mqtt.password_file")
    bad = tmp_path / "bad"
    bad.write_bytes(b"\xff\xfe")
    with pytest.raises(SecretError, match="not UTF-8"):
        secrets.read_text(bad, "mqtt.password_file")


def test_mqtt_password_is_none_without_a_file() -> None:
    tls = config.TlsSettings(cert_file=Path("c"), key_file=Path("k"))
    assert secrets.mqtt_password(config.MqttSettings(host="b", tls=tls)) is None


def test_mqtt_password_reads_the_file(tmp_path: Path) -> None:
    path = tmp_path / "password"
    path.write_text("example-password\n")
    settings = config.MqttSettings(host="b", user="u", password_file=path)
    assert secrets.mqtt_password(settings) == "example-password"


def test_lutron_files_read_all_three(tmp_path: Path) -> None:
    for name, body in (("ca", b"CA"), ("cert", b"CERT"), ("key", b"KEY")):
        (tmp_path / name).write_bytes(body)
    settings = config.LutronSettings(
        host="192.0.2.10",
        ca_file=tmp_path / "ca",
        cert_file=tmp_path / "cert",
        key_file=tmp_path / "key",
        hub_fingerprint="ab" * 32,
    )
    files = secrets.lutron_files(settings)
    assert (files.ca, files.cert, files.key) == (b"CA", b"CERT", b"KEY")
    assert "KEY" not in repr(files)


def test_lutron_files_error_names_the_setting(tmp_path: Path) -> None:
    settings = config.LutronSettings(
        host="192.0.2.10",
        ca_file=tmp_path / "missing",
        cert_file=tmp_path / "cert",
        key_file=tmp_path / "key",
        hub_fingerprint="ab" * 32,
    )
    with pytest.raises(SecretError, match=r"lutron\.ca_file"):
        secrets.lutron_files(settings)
