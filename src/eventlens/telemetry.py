"""Process, DNS and flow tables, flow availability, the process GRU replay and per-window context."""
from collections import Counter, defaultdict, deque
from heapq import nsmallest
from itertools import groupby
from math import exp, log

from .events import Audit, read_rows
from .isolation import Reservoir


def nonnegative(value):
    if value is None:
        return None
    number = int(value)
    if not 0 <= number < 2**63:
        raise ValueError("out of range")
    return number


def window(time, origin):
    return origin + ((time - origin) // 300) * 300


def ingest_telemetry(connection, files, settings, origin, extras=None):
    audits = {}
    connection.executescript("""
        CREATE TABLE process (time INTEGER, host TEXT, token TEXT, action TEXT,
                              source_row INTEGER PRIMARY KEY);
        CREATE TABLE dns (start INTEGER, host TEXT, peer TEXT, available INTEGER);
        CREATE TABLE flow (start INTEGER, host TEXT, peer TEXT, port TEXT, available INTEGER,
                           incoming INTEGER, packets INTEGER, bytes INTEGER);
    """)
    for role in ("proc", "dns", "flows"):
        if role not in files:
            continue
        audit = Audit()
        audits[role] = audit
        with connection:
            rows = read_rows(files[role], role, settings, audit, extras)
            if role == "proc":
                connection.executemany("INSERT INTO process VALUES (?, ?, ?, ?, ?)", (
                    (time, host, token, action.casefold(), row)
                    for row, (time, _, host, token, action) in enumerate(rows, 1)
                ))
            elif role == "dns":
                connection.executemany("INSERT INTO dns VALUES (?, ?, ?, ?)", (
                    (window(time, origin), source, target, time) for time, source, target in rows
                ))
            else:
                connection.executemany("INSERT INTO flow VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                                       flow_records(rows, origin, audit, settings.flow_time, settings.interval))
    with connection:
        connection.execute("CREATE INDEX process_time ON process(time)")
        connection.execute("CREATE INDEX dns_start ON dns(start, host)")
        connection.execute("CREATE INDEX flow_start ON flow(start, host)")
    return {role: audit.as_dict() for role, audit in audits.items()}


def create_score_table(connection):
    connection.execute("""
        CREATE TABLE process_scores (
            start INTEGER, host TEXT, count INTEGER, maximum REAL, mean REAL, oov REAL,
            PRIMARY KEY (start, host)
        ) WITHOUT ROWID
    """)


def flow_records(rows, origin, audit, flow_time="start", interval=None):
    for line, row in enumerate(rows, 1):
        time, duration, source, source_port, target, target_port, _, packets, bytes_ = row
        try:
            available = time if flow_time == "end" else time + nonnegative(duration)
            packets, bytes_ = nonnegative(packets), nonnegative(bytes_)
            if not -(2**63) <= window(available, origin) < 2**63:
                raise ValueError("timestamp out of range")
        except (ValueError, TypeError):
            audit.accepted -= 1
            audit.reject(line, "invalid flow duration or counter")
            continue
        start = window(available, origin)
        if interval is not None and not interval[0] <= available < interval[1]:
            audit.accepted -= 1
            continue
        yield start, source, target, target_port, available, 0, packets, bytes_
        yield start, target, source, source_port, available, 1, packets, bytes_


class RollingProcesses:
    def __init__(self):
        self.contexts = defaultdict(lambda: deque(maxlen=32))
        self.last = {}

    def context(self, host, time):
        history = self.contexts[host]
        while history and history[0][0] < time - 21600:
            history.popleft()
        return tuple((token, delay) for _, token, delay in history)

    def update(self, host, time, tokens):
        previous = self.last.get(host, time)
        self.contexts[host].append((time, tuple(nsmallest(8, tokens)), time - previous))
        self.last[host] = time


def process_replay(connection, schedule, settings, work):
    from .models.gru import ProcessGRU
    from .models.optimization import temporal_holdout

    reservoir = Reservoir(settings.reservoir_size, settings.seed)
    history = RollingProcesses()
    boundaries = iter(schedule.model_cuts())
    cut = next(boundaries, None)
    model = None
    frequency = Counter()
    frequency_total = 0
    current_window = None
    examples = []
    summary = defaultdict(Counter)

    def flush(start):
        if not examples or model is None:
            return
        aggregates = defaultdict(lambda: [0, 0.0, 0.0, 0])
        phase = schedule.phase(start)
        for offset in range(0, len(examples), 128):
            batch = examples[offset:offset + 128]
            predictions = model.predictions([(context, token) for _, context, token in batch])
            for (host, _, token), (loss, correct, oov) in zip(batch, predictions):
                aggregate = aggregates[host]
                aggregate[0] += 1
                aggregate[1] = max(aggregate[1], loss)
                aggregate[2] += loss
                aggregate[3] += oov
                label = model.vocabulary.get(token, 1)
                reference_loss = -log((frequency[label] + 1) / frequency_total)
                summary[phase].update(count=1, nll=loss, baseline_nll=reference_loss,
                                      top1=correct, oov=oov)
        connection.executemany("INSERT INTO process_scores VALUES (?, ?, ?, ?, ?, ?)", (
            (start, host, count, maximum, total / count, unknown / count)
            for host, (count, maximum, total, unknown) in aggregates.items()
        ))
        examples.clear()

    with connection:
        records = connection.execute(
            "SELECT time, host, token FROM process WHERE action = 'start' ORDER BY time, source_row"
        )
        for time, block in groupby(records, lambda row: row[0]):
            start = window(time, schedule.origin)
            if start != current_window:
                flush(current_window)
                current_window = start
            while cut is not None and time >= cut:
                if len(reservoir.rows) >= 2:
                    fit, validation = temporal_holdout(reservoir.rows)
                    model = ProcessGRU.from_examples(fit, settings.seed)
                    model.fit(fit, validation=validation)
                    frequency = Counter(model.vocabulary.get(token, 1) for _, token in fit)
                    frequency_total = len(fit) + len(model.vocabulary) + 1
                    model.save(work / f"process_gru_{cut}.npz")
                cut = next(boundaries, None)
            pending = defaultdict(list)
            for _, host, token in block:
                context = history.context(host, time)
                if model is not None:
                    examples.append((host, context, token))
                if schedule.fit_start <= time < schedule.validation_start:
                    reservoir.add((time, (context, token)))
                pending[host].append(token)
            for host, tokens in pending.items():
                history.update(host, time, tokens)
        flush(current_window)
    return {
        phase: {
            "count": values["count"], "nll": values["nll"] / values["count"],
            "frequency_baseline_nll": values["baseline_nll"] / values["count"],
            "perplexity": exp(values["nll"] / values["count"]),
            "top1": values["top1"] / values["count"], "oov": values["oov"] / values["count"],
        }
        for phase, values in summary.items()
    }


CONTEXT_NAMES = (
    "process_count", "process_surprise_max", "process_surprise_mean", "process_oov_rate",
    "dns_queries", "dns_distinct_targets", "flow_out_count", "flow_in_count",
    "flow_out_bytes", "flow_in_bytes", "flow_distinct_peers",
)


class WindowContext:
    def __init__(self, connection, present, replay_scenario=None):
        self.connection = connection
        self.present = present
        self.replay_scenario = replay_scenario or {}

    def load(self, start):
        result = defaultdict(dict)
        queries = {
            "proc": (
                "SELECT host, count, maximum, mean, oov FROM process_scores WHERE start = ?",
                CONTEXT_NAMES[:4], (start,),
            ),
            "dns": (
                "SELECT host, COUNT(*), COUNT(DISTINCT peer) FROM dns WHERE start = ? GROUP BY host",
                CONTEXT_NAMES[4:6], (start,),
            ),
        }
        flow_predicate = "start = ?"
        flow_args = (start,)
        if self.replay_scenario.get("flow_delay_seconds") and start >= self.replay_scenario["from_second"]:
            boundary = self.replay_scenario["from_second"]
            delay = self.replay_scenario["flow_delay_seconds"]
            flow_predicate = "start BETWEEN ? AND ? AND available >= ? AND available >= ? AND available < ?"
            flow_args = (start - 300, start, boundary, start - delay, start + 300 - delay)
        queries["flows"] = (
                f"""SELECT host, SUM(incoming=0), SUM(incoming=1),
                   CASE WHEN COUNT(CASE WHEN incoming=0 THEN bytes END) > 0
                        THEN TOTAL(CASE WHEN incoming=0 THEN bytes END) END,
                   CASE WHEN COUNT(CASE WHEN incoming=1 THEN bytes END) > 0
                        THEN TOTAL(CASE WHEN incoming=1 THEN bytes END) END,
                   COUNT(DISTINCT peer)
                   FROM flow WHERE {flow_predicate} GROUP BY host""",
                CONTEXT_NAMES[6:], flow_args,
        )
        for role, (query, names, args) in queries.items():
            if role in self.present:
                for host, *values in self.connection.execute(query, args):
                    result[host].update(zip(names, values))
        return result
