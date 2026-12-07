from pathlib import Path

import pytest

from lutron2mqtt import __main__ as cli
from lutron2mqtt import health, leap


def test_run_reports_a_config_error(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("nope: 1\n")
    assert cli.main(["run", "--config", str(path)]) == 2
    assert "not a setting" in capsys.readouterr().err


def test_run_rejects_a_bad_config(tmp_path: Path) -> None:
    path = tmp_path / "bad.yaml"
    path.write_text("mqtt: {}\n")
    assert cli.main(["run", "--config", str(path)]) == 2


def test_pair_reports_a_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    async def refuse(host: str, ready: object) -> dict[str, str]:
        raise ConnectionRefusedError("192.0.2.10 refused")

    monkeypatch.setattr(leap, "async_pair", refuse)
    assert cli.main(["pair", "--host", "192.0.2.10", "--out", str(tmp_path)]) == 1
    err = capsys.readouterr().err
    assert "pairing failed: ConnectionRefusedError" in err
    assert "192.0.2.10" not in err
    assert list(tmp_path.iterdir()) == []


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


def test_version_prefers_the_stamped_value(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LUTRON2MQTT_VERSION", "1.2.3")
    assert cli.version() == "1.2.3"
