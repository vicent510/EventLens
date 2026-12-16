"""Command-line interface: ``python main.py`` or the installed ``eventlens`` command."""
import argparse
import json
from pathlib import Path
import sqlite3
import sys
import zlib

from .benchmark import benchmark, parse_interval
from .config import load_settings
from .events import inspect_source
from .pipeline import run
from .replay_scenarios import REPLAYS
from .sources import discover, resolve

DEMO_FOLDER = "demo-data"


def main(root):
    parser = argparse.ArgumentParser(
        description="EventLens · multi-source detection and triage of suspicious authentication activity")
    parser.add_argument("--config", type=Path, help="YAML file with local settings")
    parser.add_argument("--data-dir", type=Path, help="Folder with your own data")
    parser.add_argument("--demo", action="store_true",
                        help="Generate a synthetic 10-day dataset with injected attacks and analyse it")
    parser.add_argument("--output-dir", type=Path, help="Folder where runs are published")
    parser.add_argument("--offline", action="store_true", help="Use local files only (no downloads)")
    parser.add_argument("--yes", "-y", action="store_true",
                        help="Download missing LANL files without asking (non-interactive use)")
    parser.add_argument("--inspect-data", action="store_true",
                        help="Show the detected input schema without importing data")
    parser.add_argument("--validate-only", action="store_true", help="Validate authentication and label files only")
    parser.add_argument("--benchmark", action="append", metavar="START:END",
                        help="Evaluate a full time interval, reusing intervals already published")
    parser.add_argument("--scenario", choices=REPLAYS, help="Perturb the data from the start of the test period")
    parser.add_argument("--compare-run", metavar="ID", help="Compare the scenario against a clean control run")
    parser.add_argument("--serve-run", metavar="ID", help="Open a published run in the triage panel")
    parser.add_argument("--port", type=int, default=8765, help="Port of the local panel")
    parser.add_argument("--no-serve", action="store_true", help="Exit after publishing the report (batch mode)")
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    if args.scenario and (args.validate_only or args.serve_run):
        parser.error("--scenario requires a scoring run")
    if args.compare_run and not args.scenario:
        parser.error("--compare-run is used together with --scenario")
    if args.benchmark and (args.scenario or args.validate_only or args.serve_run):
        parser.error("--benchmark requires a clean run")
    if args.demo and (args.data_dir or args.config or args.serve_run):
        parser.error("--demo uses its own data; do not combine it with --data-dir, --config or --serve-run")
    if args.inspect_data and (args.benchmark or args.scenario or args.validate_only or args.serve_run):
        parser.error("--inspect-data runs on its own")
    try:
        if args.demo:
            from .synthetic import generate

            args.data_dir = root / DEMO_FOLDER
            if not (args.data_dir / "redteam.txt.gz").is_file():
                print(f"Generating synthetic telemetry in {args.data_dir}", flush=True)
                counts = generate(args.data_dir)
                print("Rows: " + ", ".join(f"{name} {count:,}" for name, count in counts.items()), flush=True)
        settings = load_settings(root, args)
        if args.inspect_data:
            files = discover(settings)
            if not files:
                raise ValueError(f"No sources recognised in {settings.data_dir}; check dataset.files")
            report = {
                role: {"file": str(path), **inspect_source(path, role, settings)}
                for role, path in files.items()
            }
            print(json.dumps(report, indent=2, ensure_ascii=False))
            return int("auth" not in report or any(source["problems"] for source in report.values()))
        if args.serve_run:
            from .panel import NotFound, Panel, serve

            try:
                Panel(settings.output_dir).run_dir(args.serve_run)
            except NotFound as error:
                raise ValueError(f"Run {args.serve_run} does not exist") from error
            serve(settings.output_dir, args.serve_run, args.port)
            return 0
        sources = resolve(settings)
        if args.benchmark:
            path = benchmark(settings, sources, [parse_interval(value) for value in args.benchmark])
            print(f"Benchmark: {path}")
            return 0
        control = None
        if args.compare_run:
            from .panel import RUN_ID

            if not RUN_ID.fullmatch(args.compare_run):
                raise ValueError("Invalid control run identifier")
            directory = settings.output_dir / args.compare_run
            if directory.is_symlink():
                raise ValueError("The control path is not a published run")
            control = json.loads((directory / "report.json").read_text(encoding="utf-8"))
        destination = run(settings, sources, validate_only=args.validate_only, scenario=args.scenario,
                          control=control)
    except (OSError, ValueError, TypeError, sqlite3.Error, zlib.error, EOFError) as error:
        print(f"EventLens: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("EventLens: run interrupted", file=sys.stderr)
        return 130
    print(f"Report: {destination / 'report.json'}")
    if not args.validate_only:
        print(f"Alerts: {destination / 'alerts.jsonl'}")
        if not args.no_serve:
            from .panel import serve

            try:
                serve(settings.output_dir, destination.name, args.port)
            except OSError as error:
                print(f"EventLens: the panel could not start: {error}", file=sys.stderr)
                return 1
    return 0


def entrypoint():
    """Console script entry point: the working directory plays the role of the project root."""
    return main(Path.cwd())
