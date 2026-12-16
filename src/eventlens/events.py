"""Parsing of raw rows into typed events, with a per-reason rejection audit and ordered-prefix skipping."""
from collections import Counter
import csv
from dataclasses import dataclass, field, replace
from datetime import datetime
import gzip
from itertools import chain
import json
from math import isfinite
from zoneinfo import ZoneInfo

from .config import SourceFormat
from .input_schema import layout

KEY_FIELDS = ("time", "source_account", "source_host", "destination_host")
AUTH_FIELDS = (
    "time", "source_account", "destination_account", "source_host",
    "destination_host", "authentication_type", "logon_type", "orientation", "result",
)
EVENT_COLUMNS = (
    "time", "source_account", "source_host", "destination_host", "authentication_type",
    "logon_type", "orientation", "result", "row_number",
)
TELEMETRY_FIELDS = {
    "proc": ("time", "account", "host", "process", "action"),
    "dns": ("time", "source_host", "destination_host"),
    "flows": ("time", "duration", "source_host", "source_port", "destination_host",
              "destination_port", "protocol", "packets", "bytes"),
}
REQUIRED_FIELDS = {
    "proc": ("time", "host", "process", "action"),
    "dns": TELEMETRY_FIELDS["dns"],
    "flows": ("time", "duration", "source_host", "destination_host"),
}


@dataclass
class Audit:
    accepted: int = 0
    rejected: Counter = field(default_factory=Counter)
    examples: list = field(default_factory=list)
    input_schema: dict = field(default_factory=dict)
    numeric_fields: dict = field(default_factory=dict)

    def reject(self, line, reason):
        self.rejected[reason] += 1
        if len(self.examples) < 20:
            self.examples.append({"line": line, "reason": reason})

    def as_dict(self):
        return {
            "accepted": self.accepted,
            "rejected": dict(self.rejected),
            "examples": self.examples,
            "input_schema": self.input_schema,
            "numeric_fields": {name: dict(counts) for name, counts in self.numeric_fields.items()},
        }


@dataclass(frozen=True, slots=True)
class Event:
    time: int
    source_account: str
    source_host: str
    destination_host: str
    authentication_type: str | None
    logon_type: str | None
    orientation: str | None
    result: str | None
    row_number: int
    numeric_context: tuple[float | None, ...] = ()

    @property
    def key(self):
        return (self.time, self.source_account, self.source_host, self.destination_host)


def timestamp(value, format_name, timezone=None):
    if format_name == "iso8601":
        dt = datetime.fromisoformat(value)
        if dt.utcoffset() is None:
            if timezone is None:
                raise ValueError("ISO 8601 timestamps need a time zone")
            zone = ZoneInfo(timezone)
            naive = dt
            dt = naive.replace(tzinfo=zone)
            if dt.utcoffset() != naive.replace(tzinfo=zone, fold=1).utcoffset():
                raise ValueError("ambiguous local timestamps require an explicit offset")
        return int(dt.timestamp() // 1)
    number = int(value)
    if format_name == "relative_seconds" and number < 0:
        raise ValueError("negative relative time")
    return number // 1000 if format_name == "unix_milliseconds" else number


def source_schema(path, role, settings):
    fields = AUTH_FIELDS if role == "auth" else TELEMETRY_FIELDS.get(role, KEY_FIELDS)
    required = REQUIRED_FIELDS.get(role, KEY_FIELDS)
    spec = settings.formats.get(role, SourceFormat())
    if spec.delimiter is None and path.name.endswith((".tsv", ".tsv.gz")):
        spec = replace(spec, delimiter="\t")
    unknown = spec.columns.keys() - set(fields)
    if unknown:
        raise ValueError(f"{path}: unknown mapping: {', '.join(sorted(unknown))}")
    opener = gzip.open if path.suffix == ".gz" else open
    return fields, required, spec, opener


def inspect_source(path, role, settings):
    fields, required, spec, opener = source_schema(path, role, settings)
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        return {**layout(stream, fields, required, spec).summary(),
                "timestamp_format": spec.timestamp_format or settings.timestamp_format}


def skip_ordered_prefix(stream, delimiter, first, divisor, path):
    """Skip lines whose leading integer timestamp precedes ``first`` without full CSV parsing.

    Used only for headerless, time-ordered inputs whose first column is a numeric timestamp
    (the LANL layout). Returns the number of skipped physical lines and an iterator that
    starts at the first line inside the interval, so original row numbers are preserved.
    """
    skipped = 0
    previous = None
    for line in stream:
        try:
            value = int(line.split(delimiter, 1)[0]) // divisor
        except ValueError:
            return skipped, chain((line,), stream)
        if previous is not None and value < previous:
            raise ValueError(f"{path}:{skipped + 1} breaks the declared time order")
        previous = value
        if value >= first:
            return skipped, chain((line,), stream)
        skipped += 1
    return skipped, iter(())


def read_rows(path, role, settings, audit, extras=None):
    fields, required, spec, opener = source_schema(path, role, settings)
    with opener(path, "rt", encoding="utf-8-sig", newline="") as stream:
        resolved = layout(stream, fields, required, spec)
        time_format = spec.timestamp_format or settings.timestamp_format
        audit.input_schema = {**resolved.summary(), "timestamp_format": time_format}
        audit.numeric_fields = {name: Counter(valid=0, invalid=0, missing=0) for name in resolved.features}
        if resolved.problems:
            raise ValueError(f"{path}: " + " | ".join(resolved.problems))
        skipped = 0
        lines = stream
        if (settings.interval is not None and settings.ordered_input and role != "flows"
                and not resolved.header and resolved.indexes.get("time") == 0
                and time_format in ("relative_seconds", "unix_seconds", "unix_milliseconds")):
            divisor = 1000 if time_format == "unix_milliseconds" else 1
            skipped, lines = skip_ordered_prefix(stream, resolved.delimiter, settings.interval[0], divisor, path)
        reader = csv.reader(lines, delimiter=resolved.delimiter, strict=True)
        if resolved.header:
            next(reader, None)
        indexes = resolved.indexes
        columns = EVENT_COLUMNS if role == "auth" else fields
        null_values = set(settings.null_values)
        previous_time = None
        while True:
            line = skipped + reader.line_num + 1
            try:
                row = next(reader)
            except StopIteration:
                break
            except csv.Error:
                audit.reject(line, "invalid CSV")
                continue
            if len(row) != resolved.width:
                audit.reject(line, "wrong number of columns")
                continue
            values = {}
            for name, column in indexes.items():
                value = row[column].strip()
                values[name] = None if value in null_values else value
            if any(not values[field] for field in required):
                audit.reject(line, "incomplete identity fields")
                continue
            try:
                values["time"] = timestamp(values["time"], time_format, settings.timezone)
            except (ValueError, OverflowError, OSError):
                audit.reject(line, "invalid timestamp")
                continue
            if not -(2**63) <= values["time"] < 2**63:
                audit.reject(line, "timestamp out of range")
                continue
            if settings.interval is not None:
                first, last = settings.interval
                time = values["time"]
                if settings.ordered_input:
                    if previous_time is not None and time < previous_time:
                        raise ValueError(f"{path}:{line} breaks the declared time order")
                    previous_time = time
                    if time >= last:
                        break
                if role != "flows" and not first <= time < last:
                    continue
            values["row_number"] = line
            audit.accepted += 1
            if audit.accepted % 5_000_000 == 0:
                print(f"{path.name}: {audit.accepted:,} valid rows", flush=True)
            if extras is not None and resolved.extra:
                context = {name: row[index] for name, index in resolved.extra.items()
                           if row[index].strip() not in null_values}
                for name, counts in audit.numeric_fields.items():
                    if name not in context:
                        counts["missing"] += 1
                    elif numeric(context[name]) is None:
                        counts["invalid"] += 1
                    else:
                        counts["valid"] += 1
                if context:
                    extras.add(role, line, context)
            yield tuple(values.get(column) for column in columns)


def ingest(connection, path, settings, audit, extras=None):
    connection.execute("""
        CREATE TABLE auth (
            time INTEGER NOT NULL, account TEXT NOT NULL, source TEXT NOT NULL,
            destination TEXT NOT NULL, method TEXT, logon TEXT, orientation TEXT,
            result TEXT, source_row INTEGER PRIMARY KEY
        )
    """)
    with connection:
        connection.executemany("INSERT INTO auth VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                               read_rows(path, "auth", settings, audit, extras))
        connection.execute("CREATE INDEX auth_time ON auth(time, source_row)")
    return connection.execute("SELECT MIN(time), MAX(time) FROM auth").fetchone()


class InputExtras:
    def __init__(self, connection):
        self.connection = connection
        self.buffer = []
        self.created = False

    def add(self, role, line, context):
        self.buffer.append((role, line, json.dumps(context, ensure_ascii=False)))
        if len(self.buffer) >= 1024:
            self.flush()

    def flush(self):
        if not self.buffer:
            return
        if not self.created:
            self.connection.execute("""
                CREATE TABLE source_extras (
                    role TEXT, source_row INTEGER, content TEXT NOT NULL,
                    PRIMARY KEY (role, source_row)
                ) WITHOUT ROWID
            """)
            self.created = True
        self.connection.executemany("INSERT INTO source_extras VALUES (?, ?, ?)", self.buffer)
        self.buffer.clear()


def numeric(value):
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if isfinite(result) else None


def replay(connection, features=()):
    if features and connection.execute(
        "SELECT 1 FROM normalized.sqlite_master WHERE type='table' AND name='source_extras'"
    ).fetchone():
        rows = connection.execute("""
            SELECT a.*, e.content FROM auth a LEFT JOIN normalized.source_extras e
            ON e.role = 'auth' AND e.source_row = a.source_row ORDER BY a.time, a.source_row
        """)
        for *row, payload in rows:
            context = json.loads(payload) if payload else {}
            yield Event(*row, tuple(numeric(context.get(name)) for name in features))
        return
    rows = connection.execute("SELECT * FROM auth ORDER BY time, source_row")
    for row in rows:
        yield Event(*row, (None,) * len(features))
