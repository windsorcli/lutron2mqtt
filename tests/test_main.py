from pathlib import Path

import pytest

from lutron2mqtt import __main__ as cli
from lutron2mqtt import health


def test_run_reports_a_config_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("nope: 1\n")
    assert cli.main(["run", "--config", str(path)]) == 2
    assert "not a setting" in capsys.readouterr().err


def test_run_is_a_stub(tmp_path: Path) -> None:
    path = tmp_path / "ok.yaml"
    path.write_text(
        "mqtt: {host: b, user: u, password_file: /p}\n"
        "lutron: {host: 192.0.2.10, ca_file: /a, cert_file: /b, key_file: /c,"
        f" hub_fingerprint: {'ab' * 32}}}\n"
    )
    assert cli.main(["run", "--config", str(path)]) == cli.EXIT_NOT_BUILT


def test_pair_is_a_stub(tmp_path: Path) -> None:
    assert cli.main(["pair", "--host", "192.0.2.10", "--out", str(tmp_path)]) == cli.EXIT_NOT_BUILT


def test_pair_needs_host_and_out() -> None:
    with pytest.raises(SystemExit):
        cli.main(["pair"])


def test_a_command_is_required() -> None:
    with pytest.raises(SystemExit):
        cli.main([])


def test_health_follows_the_heartbeat(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    path = tmp_path / "heartbeat.json"
    monkeypatch.setattr(health, "default_path", lambda: path)
    assert cli.main(["health", "--live"]) == 1
    health.write(path, mqtt_connected=False)
    assert cli.main(["health", "--live"]) == 0
    assert cli.main(["health", "--ready"]) == 1
    health.write(path, mqtt_connected=True)
    assert cli.main(["health", "--ready"]) == 0
