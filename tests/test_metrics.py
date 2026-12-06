import urllib.error
import urllib.request

import pytest

from lutron2mqtt.metrics import MetricsServer, Registry


def test_render_has_every_metric() -> None:
    reg = Registry("1.2.3")
    reg.set_mqtt_connected(True)
    reg.count_command("5", "accepted")
    reg.count_button_event("7")
    text = reg.render().decode()
    assert 'lutron2mqtt_build_info{version="1.2.3"} 1' in text
    assert "lutron2mqtt_mqtt_connected 1" in text
    assert 'lutron2mqtt_commands_total{device_id="5",result="accepted"} 1' in text
    assert 'lutron2mqtt_button_events_total{device_id="7"} 1' in text
    assert "lutron2mqtt_hub_reconnects_total 0" in text


def test_unknown_result_is_an_error() -> None:
    with pytest.raises(ValueError, match="result"):
        Registry("1").count_command("5", "bogus")


def test_label_values_are_escaped() -> None:
    reg = Registry("1")
    reg.count_button_event('a"b\\c')
    assert 'device_id="a\\"b\\\\c"' in reg.render().decode()


def test_server_serves_only_metrics() -> None:
    server = MetricsServer(Registry("1"), 0, "127.0.0.1")
    server.start()
    try:
        base = f"http://127.0.0.1:{server.port}"
        with urllib.request.urlopen(f"{base}/metrics") as r:  # noqa: S310
            assert b"lutron2mqtt_build_info" in r.read()
        with pytest.raises(urllib.error.HTTPError) as err:
            urllib.request.urlopen(f"{base}/other")  # noqa: S310
        assert err.value.code == 404
    finally:
        server.stop()
