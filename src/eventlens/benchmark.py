"""Evaluate several independent time intervals and keep a resumable index of completed runs."""
from dataclasses import asdict, replace
from hashlib import sha256
import json
from uuid import uuid4

from .pipeline import EVALUATION_VERSION, run
from .snapshots import write_json


def parse_interval(value):
    first, separator, last = value.partition(":")
    if not separator:
        raise ValueError("Each benchmark interval must use the START:END format")
    start, stop = int(first), int(last)
    if start >= stop:
        raise ValueError("The interval start must precede its end")
    return start, stop


def benchmark(settings, sources, intervals):
    if len(set(intervals)) != len(intervals):
        raise ValueError("Benchmark intervals must be distinct")
    if settings.cutoffs and len(intervals) > 1:
        raise ValueError("Absolute cutoffs require a single benchmark interval")
    identity = {
        "settings": asdict(replace(settings, interval=None)), "sources": sources.digests,
        "profile": sources.profile, "evaluation_version": EVALUATION_VERSION,
    }
    prefix = json.dumps(identity, default=str, sort_keys=True)
    job = sha256(f"{prefix}:{intervals}".encode()).hexdigest()[:32]
    root = settings.output_dir / ".benchmarks"
    root.mkdir(parents=True, exist_ok=True)
    index = root / f"{job}.json"
    blocks = []
    for start, stop in intervals:
        run_id = sha256(f"{prefix}:{start}:{stop}".encode()).hexdigest()[:32]
        report_path = settings.output_dir / run_id / "report.json"
        if not report_path.is_file():
            run(replace(settings, interval=(start, stop)), sources, run_id=run_id)
        report = json.loads(report_path.read_text(encoding="utf-8"))
        blocks.append({
            "interval": [start, stop], "run_id": run_id, "coverage": report["coverage"],
            "episode_coverage": report["episode_coverage"], "runtime": report["runtime"],
        })
        temporary = root / f".{job}-{uuid4().hex}.tmp"
        write_json(temporary, {"version": EVALUATION_VERSION, "blocks": blocks,
                               "complete": len(blocks) == len(intervals)})
        temporary.replace(index)
    return index
