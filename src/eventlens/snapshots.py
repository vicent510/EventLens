"""Content-addressed SQLite snapshot of the normalised inputs, built once and published atomically."""
from contextlib import closing
from dataclasses import asdict
from hashlib import sha256
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory

from .events import Audit, InputExtras, ingest, read_rows
from .telemetry import ingest_telemetry

SCHEMA_VERSION = 4


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def snapshot(settings, sources):
    root = settings.output_dir / ".snapshots"
    root.mkdir(parents=True, exist_ok=True)
    identity = {
        "schema_version": 3 if sources.profile == "lanl" else SCHEMA_VERSION, "profile": sources.profile,
        "inputs": sources.digests, "timestamp_format": settings.timestamp_format,
        "formats": {role: asdict(value) for role, value in settings.formats.items()},
        "null_values": settings.null_values,
        "timezone": settings.timezone, "flow_time": settings.flow_time,
    }
    if settings.interval is not None:
        identity["interval"] = settings.interval
        identity["ordered_input"] = settings.ordered_input
    snapshot_id = sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    destination = root / snapshot_id
    lock_path = root / f"{snapshot_id}.lock"
    with closing(sqlite3.connect(lock_path, timeout=120)) as lock:
        lock.execute("BEGIN IMMEDIATE")
        if not (destination / "manifest.json").is_file():
            build_snapshot(settings, sources, root, destination, identity)
    manifest = json.loads((destination / "manifest.json").read_text(encoding="utf-8"))
    return destination, manifest


def build_snapshot(settings, sources, root, destination, identity):
    auth_audit = Audit()
    label_audit = Audit()
    with TemporaryDirectory(prefix=".import-", dir=root) as temporary:
        work = Path(temporary)
        print(f"Reading {sources.files['auth']}", flush=True)
        with closing(sqlite3.connect(work / "events.sqlite")) as connection:
            extras = InputExtras(connection)
            first, last = ingest(connection, sources.files["auth"], settings, auth_audit, extras)
            if first is None:
                raise ValueError(f"No usable authentication rows: {auth_audit.as_dict()}")
            origin = settings.interval[0] if settings.interval else 1 if sources.profile == "lanl" else first
            telemetry = ingest_telemetry(connection, sources.files, settings, origin, extras)
            with connection:
                connection.execute("""
                    CREATE TABLE reference (
                        time INTEGER, account TEXT, source TEXT, destination TEXT,
                        PRIMARY KEY (time, account, source, destination)
                    ) WITHOUT ROWID
                """)
                if "labels" in sources.files:
                    connection.executemany("INSERT OR IGNORE INTO reference VALUES (?, ?, ?, ?)",
                        read_rows(sources.files["labels"], "labels", settings, label_audit, extras))
                extras.flush()
                references = connection.execute("SELECT COUNT(*) FROM reference").fetchone()[0]
        write_json(work / "manifest.json", {
            **identity, "first": first, "last": last, "auth": auth_audit.as_dict(),
            "labels": label_audit.as_dict(), "unique_label_keys": references,
            "telemetry": telemetry,
        })
        work.replace(destination)
