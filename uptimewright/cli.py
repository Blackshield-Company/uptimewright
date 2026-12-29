from __future__ import annotations

import argparse
import sqlite3
import sys
import time
from pathlib import Path

from uptimewright import __version__
from uptimewright.build import build_site
from uptimewright.checks import run_checks
from uptimewright.config import ConfigError, example_config_text, load_config
from uptimewright.serve import serve
from uptimewright.store import Store, StoreError


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return dispatch(args)
    except ConfigError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except FileNotFoundError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except (OSError, sqlite3.Error, StoreError, ValueError, OverflowError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("stopped", file=sys.stderr)
        return 130


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uptimewright",
        description="Self-hosted uptime checks and static status pages.",
    )
    parser.add_argument("-V", "--version", action="version", version=f"uptimewright {__version__}")
    commands = parser.add_subparsers(dest="cmd", required=True)

    check = commands.add_parser("check", help="run configured checks and store results")
    add_config(check)
    check.add_argument("--strict", action="store_true", help="exit 1 if any check is down")

    build = commands.add_parser("build", help="write the static status page and JSON feed")
    add_config(build)

    preview = commands.add_parser("serve", help="preview a built status page")
    add_config(preview)
    preview.add_argument("--dir", dest="directory", help="directory to serve instead of the config output")
    preview.add_argument("-H", "--host", default="127.0.0.1", help="bind address (default: 127.0.0.1)")
    preview.add_argument("-p", "--port", type=int, default=8080, help="bind port (default: 8080)")

    init = commands.add_parser("init", help="write an example config")
    add_config(init)
    init.add_argument("--force", action="store_true", help="overwrite an existing config")

    commands.add_parser("version", help="print the version")
    return parser


def add_config(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "-c",
        "--config",
        default="uptimewright.json",
        help="path to config JSON (default: uptimewright.json)",
    )


def dispatch(args: argparse.Namespace) -> int:
    if args.cmd == "version":
        print(f"uptimewright {__version__}")
        return 0
    if args.cmd == "init":
        return cmd_init(args)
    if args.cmd == "check":
        return cmd_check(args)
    if args.cmd == "build":
        return cmd_build(args)
    if args.cmd == "serve":
        return cmd_serve(args)
    print("error: unknown command", file=sys.stderr)
    return 2


def cmd_init(args: argparse.Namespace) -> int:
    path = Path(args.config)
    if path.exists() and not args.force:
        print(f"error: {path} already exists", file=sys.stderr)
        return 2
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with path.open("w" if args.force else "x", encoding="utf-8") as handle:
            handle.write(example_config_text())
    except FileExistsError:
        print(f"error: {path} already exists", file=sys.stderr)
        return 2
    print(f"wrote {path}", flush=True)
    return 0


def cmd_check(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    results = run_checks(config["checks"])
    now = time.time()
    with Store(config["db"]) as store:
        for check, result in zip(config["checks"], results):
            store.record(check, result)
        store.prune(now - config["retention_days"] * 86400)
    down = 0
    for check, result in zip(config["checks"], results):
        if not result["ok"]:
            down += 1
        state = "ok" if result["ok"] else "down"
        print(
            f"[{state}] {check['name']} {result['message']} {format_latency(result.get('latency_ms'))}",
            flush=True,
        )
    print(f"{len(results)} checks, {down} down", flush=True)
    if args.strict and down:
        return 1
    return 0


def cmd_build(args: argparse.Namespace) -> int:
    config = load_config(args.config)
    out = build_site(config)
    print(f"wrote {out / 'index.html'}", flush=True)
    print(f"wrote {out / 'status.json'}", flush=True)
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    if args.port < 0 or args.port > 65535:
        print("error: port must be between 0 and 65535", file=sys.stderr)
        return 2
    if args.directory:
        directory = args.directory
    else:
        directory = load_config(args.config)["output"]
    return serve(directory, args.host, args.port)


def format_latency(value: float | None) -> str:
    if value is None:
        return "-"
    if value < 10:
        return f"{value:.1f}ms"
    return f"{value:.0f}ms"


if __name__ == "__main__":
    raise SystemExit(main())
