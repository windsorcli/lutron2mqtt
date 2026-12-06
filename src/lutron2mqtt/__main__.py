"""Command-line entry point.

`lutron2mqtt run` serves the bridge. `lutron2mqtt pair` pairs with the hub once.
`lutron2mqtt health --live` and `--ready` read the heartbeat file and exit 0 on a pass.
`run` and `pair` are stubs until the LEAP client and the MQTT layer exist.
"""

import argparse
import sys
from collections.abc import Sequence
from importlib import metadata
from pathlib import Path

from lutron2mqtt import config, health, logs

EXIT_NOT_BUILT = 70


def version() -> str:
    """Return the installed version of the bridge."""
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


def run(path: Path) -> int:
    """Load the settings, then serve until SIGTERM."""
    try:
        cfg = config.load(path)
    except config.ConfigError as err:
        print(f"lutron2mqtt: {err}", file=sys.stderr)
        return 2
    logs.setup(cfg.log_level)
    print("lutron2mqtt: run is not built yet", file=sys.stderr)
    return EXIT_NOT_BUILT


def pair(host: str, out: Path) -> int:
    """Pair with the hub at `host` and write the pairing files to `out`."""
    print(f"lutron2mqtt: pair is not built yet (host {host}, out {out})", file=sys.stderr)
    return EXIT_NOT_BUILT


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
