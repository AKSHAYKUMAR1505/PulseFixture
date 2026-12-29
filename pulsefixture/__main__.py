"""Local CLI entry point; demo is fully offline."""
import argparse
import json
from . import __version__
from .core import Probe, Store, run_check
from .live import bounded_probe, target_for_live
from dataclasses import asdict
import sys
from .gate import evaluate, read_fixture


def demo():
    store = Store(":memory:")
    try:
        monitor_id = store.add_monitor("https://example.com/")
        outcomes = iter([
            Probe(200, 54.1), Probe(None, 500, "TimeoutError"), Probe(503, 50.4),
            Probe(503, 49.4), Probe(503, 48.3), Probe(200, 52.6),
        ])
        for _ in range(4):
            result = run_check(store, monitor_id, attempt=2, probe=lambda *_: next(outcomes), sleeper=lambda _: None)
            print(json.dumps(result))
        print("Events:", [event["kind"] for event in store.events(monitor_id)])
    finally:
        store.close()


def main():
    parser = argparse.ArgumentParser(prog="pulsefixture", description="PulseFixture local-first monitoring toolkit")
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    parser.add_argument("--db", default="pulsefixture.sqlite3")
    subs = parser.add_subparsers(dest="command", required=True)
    subs.add_parser("demo", help="Offline simulation; sends no network traffic")
    live = subs.add_parser("probe", help="One authorized public HTTPS HEAD request; not saved")
    live.add_argument("url")
    live.add_argument("--confirm-authorized", action="store_true", required=True)
    live.add_argument("--timeout", type=float, default=5)
    gate = subs.add_parser("gate", help="Evaluate a fixture or one explicitly authorized HTTPS probe")
    source = gate.add_mutually_exclusive_group(required=True)
    source.add_argument("--fixture", help="Offline JSON result; never sends traffic")
    source.add_argument("--url", help="One user-authorized public HTTPS HEAD endpoint")
    gate.add_argument("--confirm-authorized", action="store_true")
    gate.add_argument("--timeout", type=float, default=5)
    gate.add_argument("--max-latency-ms", type=float, required=True)
    gate.add_argument("--expect-status", type=int, action="append", default=[])
    serve = subs.add_parser("serve", help="Local simulated dashboard (requires dashboard extra)")
    serve.add_argument("--port", type=int, default=8000)
    add = subs.add_parser("add", help="Register authorized site (does not connect)")
    add.add_argument("url")
    for name in ("check", "history", "events"):
        sub = subs.add_parser(name)
        sub.add_argument("id", type=int)
    args = parser.parse_args()
    if args.command == "demo":
        demo()
        return
    if args.command == "probe":
        try:
            target_for_live(args.url)
            print(json.dumps(asdict(bounded_probe(args.url, args.timeout)), indent=2))
        except ValueError as exc:
            parser.error(str(exc))
        return
    if args.command == "gate":
        # Validate policy before considering any external request.
        try:
            evaluate(Probe(200, 0), max_latency_ms=args.max_latency_ms,
                     expected=tuple(args.expect_status))
            if args.url:
                if not args.confirm_authorized:
                    parser.error("--url requires --confirm-authorized")
                outcome = bounded_probe(args.url, args.timeout)
                mode = "authorized_live_head"
            else:
                if args.confirm_authorized:
                    parser.error("--confirm-authorized is only for --url")
                outcome = read_fixture(args.fixture)
                mode = "offline_fixture"
            result = evaluate(outcome, max_latency_ms=args.max_latency_ms,
                              expected=tuple(args.expect_status))
            print(json.dumps({"mode": mode, **result}, allow_nan=False))
            return 0 if result["passed"] else 1
        except (ValueError, OSError, OverflowError) as exc:
            parser.error(str(exc))
    if args.command == "serve":
        if not 1 <= args.port <= 65535:
            parser.error("Port must be between 1 and 65535")
        try:
            import uvicorn
            from .api import create_app
        except ImportError:
            parser.error("Install pulsefixture[dashboard] to run the dashboard")
        uvicorn.run(create_app(args.db), host="127.0.0.1", port=args.port,
                    workers=1)
        return
    store = Store(args.db)
    try:
        if args.command == "add":
            print(store.add_monitor(args.url))
        elif args.command == "check":
            print(json.dumps(run_check(store, args.id, attempt=1, probe=lambda *_: Probe(200, 25.0, "simulated")), indent=2))
        elif args.command == "history":
            print(json.dumps(store.history(args.id), indent=2))
        else:
            print(json.dumps(store.events(args.id), indent=2))
    finally:
        store.close()


if __name__ == "__main__":
    sys.exit(main())
