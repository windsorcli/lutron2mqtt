"""Command-line entry point.

`lutron2mqtt run` serves the bridge. `lutron2mqtt pair` pairs with the hub once.
`lutron2mqtt health --live` and `--ready` read the heartbeat file and exit 0 on a pass.
"""

import argparse
import asyncio
import os
import signal
import sys
from collections.abc import Callable, Sequence
from importlib import metadata
from pathlib import Path

from lutron2mqtt import config, health, leap, logs
from lutron2mqtt.hub import HubAdapter
from lutron2mqtt.metrics import MetricsServer, Registry
from lutron2mqtt.mqtt import Bridge
from lutron2mqtt.runtime import BridgeLike, Runtime
from lutron2mqtt.topics import Topics


def version() -> str:
    """Return the version from `LUTRON2MQTT_VERSION`, else the package metadata, else 0.0.0."""
    stamped = os.environ.get("LUTRON2MQTT_VERSION")
    if stamped:
        return stamped
    try:
        return metadata.version("lutron2mqtt")
    except metadata.PackageNotFoundError:
        return "0.0.0"


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="lutron2mqtt", description="Lutron Caséta to MQTT bridge."
    )
    sub = parser.add_subparsers(dest="command", required=True)

    run = sub.add_parser("run", help="Serve the bridge until SIGTERM.")
    run.add_argument(
        "--config",
        type=Path,
        default=config.DEFAULT_PATH,
        help=f"Read the settings from this YAML file (default: {config.DEFAULT_PATH}).",
    )

    pair = sub.add_parser("pair", help="Pair with the hub and write the pairing files.")
    pair.add_argument("--host", required=True, help="The IP address or host name of the hub.")
    pair.add_argument("--out", type=Path, required=True, help="Write the pairing files here.")

    check = sub.add_parser("health", help="Check the heartbeat file of a running bridge.")
    mode = check.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true", help="Pass when the bridge runs.")
    mode.add_argument(
        "--ready", action="store_true", help="Pass when the bridge runs and MQTT is up."
    )
    return parser


async def serve(cfg: config.Config, hub: HubAdapter) -> None:
    """Run the bridge for `cfg` with `hub` until SIGTERM or SIGINT."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for name in (signal.SIGTERM, signal.SIGINT):
        loop.add_signal_handler(name, stop.set)
    topics = Topics(
        cfg.base_topic, cfg.homeassistant.discovery_topic, cfg.homeassistant.status_topic
    )

    def make_bridge(
        on_homeassistant: Callable[[], None], on_connection: Callable[[bool], None]
    ) -> BridgeLike:
        return Bridge(
            cfg.mqtt,
            topics,
            homeassistant=cfg.homeassistant.enabled,
            on_homeassistant_online=on_homeassistant,
            on_connection=on_connection,
        )

    registry = Registry(version())
    server = MetricsServer(registry, cfg.metrics.port) if cfg.metrics.enabled else None
    if server is not None:
        server.start()
    try:
        runtime = Runtime(cfg, hub, make_bridge, registry, version(), health.default_path())
        await runtime.run(stop)
    finally:
        if server is not None:
            server.stop()


def run(path: Path, hub: HubAdapter | None = None) -> int:
    """Load the settings, then serve until SIGTERM."""
    try:
        cfg = config.load(path)
    except config.ConfigError as err:
        print(f"lutron2mqtt: {err}", file=sys.stderr)
        return 2
    logs.setup(cfg.log_level)
    asyncio.run(serve(cfg, hub or leap.LeapHubAdapter(cfg.lutron)))
    return 0


def pair(host: str, out: Path) -> int:
    """Pair with the hub at `host` and write the pairing files to `out`."""

    def ready() -> None:
        print("Press the small button on the back of the hub now.", flush=True)

    try:
        result = asyncio.run(leap.pair(host, out, ready))
    except Exception as err:
        print(f"lutron2mqtt: pairing failed: {type(err).__name__}", file=sys.stderr)
        return 1
    for name in (leap.CA_FILE, leap.CERT_FILE, leap.KEY_FILE, leap.FINGERPRINT_FILE):
        print(f"Wrote {out / name}")
    print(f"Hub fingerprint: {result.fingerprint}")
    print(f"LEAP version: {result.leap_version or 'unknown'}")
    print("Store these files in your secret store. Do not commit them to git.")
    print("Mount them in the bridge and set the `lutron.*` paths in the config file.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command in `argv` and return the exit code."""
    args = _parser().parse_args(argv)
    if args.command == "health":
        return 0 if health.check(health.default_path(), ready=args.ready) else 1
    if args.command == "pair":
        return pair(args.host, args.out)
    return run(args.config)


if __name__ == "__main__":
    sys.exit(main())
