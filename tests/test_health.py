from pathlib import Path

from lutron2mqtt import health


def test_missing_file_fails(tmp_path: Path) -> None:
    assert not health.check(tmp_path / "none", ready=False)


def test_fresh_file_passes_live_and_ready_needs_mqtt(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    health.write(path, mqtt_connected=False, now=100.0)
    assert health.check(path, ready=False, now=101.0)
    assert not health.check(path, ready=True, now=101.0)
    health.write(path, mqtt_connected=True, now=100.0)
    assert health.check(path, ready=True, now=101.0)


def test_stale_file_fails(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    health.write(path, mqtt_connected=True, now=100.0)
    assert not health.check(path, ready=False, now=100.0 + health.MAX_AGE + 1)


def test_bad_content_fails(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    for body in (b"", b"[]", b'{"ts": true, "mqtt": true}', b"\xff"):
        path.write_bytes(body)
        assert not health.check(path, ready=False)


def test_remove(tmp_path: Path) -> None:
    path = tmp_path / "hb"
    health.write(path, mqtt_connected=True)
    health.remove(path)
    assert not path.exists()
