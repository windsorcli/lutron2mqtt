"""Prometheus metrics and the `GET /metrics` listener.

The event loop updates the registry, and the listener thread reads it. A label holds a
version, a device ID, or a command result. It never holds a secret.
"""

import threading
from collections.abc import Iterator
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Final

RESULTS: Final = ("accepted", "rejected", "rate_limited")
CONTENT_TYPE: Final = "text/plain; version=0.0.4; charset=utf-8"

_HELP: Final = {
    "lutron2mqtt_build_info": ("gauge", "The bridge version. The value is always 1."),
    "lutron2mqtt_mqtt_connected": ("gauge", "1 when the MQTT session is up, else 0."),
    "lutron2mqtt_hub_connected": ("gauge", "1 when the LEAP session is up, else 0."),
    "lutron2mqtt_hub_reconnects_total": ("counter", "Connects to the hub after the first."),
    "lutron2mqtt_commands_total": ("counter", "Set messages for a device, by result."),
    "lutron2mqtt_button_events_total": ("counter", "Pico button events."),
}

type Labels = tuple[tuple[str, str], ...]


def _escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(labels: Labels) -> str:
    if not labels:
        return ""
    return "{" + ",".join(f'{k}="{_escape(v)}"' for k, v in labels) + "}"


class Registry:
    """The metric values of the bridge. All methods are thread-safe."""

    def __init__(self, version: str) -> None:
        """Make a registry with `lutron2mqtt_build_info` set for `version`."""
        self._lock = threading.Lock()
        self._values: dict[str, dict[Labels, float]] = {name: {} for name in _HELP}
        self._values["lutron2mqtt_build_info"][(("version", version),)] = 1
        self._values["lutron2mqtt_mqtt_connected"][()] = 0
        self._values["lutron2mqtt_hub_connected"][()] = 0
        self._values["lutron2mqtt_hub_reconnects_total"][()] = 0

    def set_mqtt_connected(self, connected: bool) -> None:
        """Set the MQTT session gauge."""
        with self._lock:
            self._values["lutron2mqtt_mqtt_connected"][()] = int(connected)

    def set_hub_connected(self, connected: bool) -> None:
        """Set the LEAP session gauge."""
        with self._lock:
            self._values["lutron2mqtt_hub_connected"][()] = int(connected)

    def count_hub_reconnect(self) -> None:
        """Count one connect to the hub after the first."""
        self._inc("lutron2mqtt_hub_reconnects_total", ())

    def count_button_event(self, device_id: str) -> None:
        """Count one Pico button event."""
        self._inc("lutron2mqtt_button_events_total", (("device_id", device_id),))

    def count_command(self, device_id: str, result: str) -> None:
        """Count one set message of a device with its result."""
        if result not in RESULTS:
            raise ValueError("unknown command result")
        self._inc("lutron2mqtt_commands_total", (("device_id", device_id), ("result", result)))

    def value(self, metric: str, **labels: str) -> float:
        """Return one value, or 0 when the series does not exist."""
        with self._lock:
            for key, value in self._values[metric].items():
                if dict(key) == labels:
                    return value
        return 0

    def render(self) -> bytes:
        """Return all metrics in the Prometheus text format."""
        with self._lock:
            return "".join(self._lines()).encode("utf-8")

    def _lines(self) -> Iterator[str]:
        for metric, (kind, text) in _HELP.items():
            yield f"# HELP {metric} {text}\n# TYPE {metric} {kind}\n"
            for labels, value in sorted(self._values[metric].items()):
                yield f"{metric}{_labels(labels)} {value:g}\n"

    def _inc(self, metric: str, labels: Labels) -> None:
        with self._lock:
            series = self._values[metric]
            series[labels] = series.get(labels, 0) + 1


class _Handler(BaseHTTPRequestHandler):
    server_version = "lutron2mqtt"
    sys_version = ""
    registry: Registry

    def do_GET(self) -> None:
        if self.path.split("?", 1)[0] != "/metrics":
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        body = self.registry.render()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", CONTENT_TYPE)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: object) -> None:
        """Write no access log."""


class MetricsServer:
    """The HTTP listener that serves `GET /metrics` from a daemon thread."""

    def __init__(self, registry: Registry, port: int, host: str = "") -> None:
        """Bind the listener. Port 0 picks a free port."""
        handler = type("Handler", (_Handler,), {"registry": registry})
        self._server = ThreadingHTTPServer((host, port), handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(
            target=self._server.serve_forever, name="metrics", daemon=True
        )

    @property
    def port(self) -> int:
        """The bound port."""
        return int(self._server.server_address[1])

    def start(self) -> None:
        """Serve requests in the background."""
        self._thread.start()

    def stop(self) -> None:
        """Stop serving and close the socket."""
        if self._thread.is_alive():
            self._server.shutdown()
        self._server.server_close()
