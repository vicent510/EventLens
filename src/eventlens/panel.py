"""Loopback HTTP API and review store behind the triage interface, with CSRF and DNS-rebinding protection."""
from contextlib import closing
import csv
from datetime import datetime
from functools import lru_cache
from hashlib import sha256
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from io import StringIO
import json
from pathlib import Path
import re
import secrets
import sqlite3
from urllib.parse import parse_qs, urlsplit

STATIC = Path(__file__).with_name("web")
RUN_ID = re.compile(r"[0-9a-f]{32}")
ALERT_ID = re.compile(r"[0-9a-f]{24}")
STATES = {
    "new": {"reviewing"},
    "reviewing": {"closed", "escalated"},
    "escalated": {"closed"},
    "closed": {"reviewing"},
}


class NotFound(Exception):
    pass


class Conflict(Exception):
    pass


class ReviewStore:
    def __init__(self, path):
        self.path = path
        with closing(sqlite3.connect(path)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            db.execute("""
                CREATE TABLE IF NOT EXISTS reviews (
                    id INTEGER PRIMARY KEY, run_id TEXT NOT NULL, alert_id TEXT NOT NULL,
                    state TEXT NOT NULL, note TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )
            """)
            columns = {row[1] for row in db.execute("PRAGMA table_info(reviews)")}
            if "disposition" not in columns:
                db.execute("ALTER TABLE reviews ADD COLUMN disposition TEXT")
            db.execute("CREATE INDEX IF NOT EXISTS review_alert ON reviews(run_id, alert_id, id)")
            db.commit()

    def history(self, run_id, alert_id):
        with closing(sqlite3.connect(self.path)) as db:
            db.row_factory = sqlite3.Row
            return [dict(row) for row in db.execute(
                """SELECT state, note, created_at, disposition FROM reviews
                   WHERE run_id = ? AND alert_id = ? ORDER BY id""", (run_id, alert_id),
            )]

    def states(self, run_id):
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute("""
                SELECT alert_id, state FROM reviews WHERE id IN (
                    SELECT MAX(id) FROM reviews WHERE run_id = ? GROUP BY alert_id
                )
            """, (run_id,))
            return dict(rows)

    def summary(self, run_id, alert_ids):
        counts = {}
        elapsed = []
        opened = {}
        with closing(sqlite3.connect(self.path)) as db:
            rows = db.execute(
                "SELECT alert_id,state,disposition,created_at FROM reviews WHERE run_id = ? ORDER BY id",
                (run_id,),
            )
            latest = {}
            for alert, state, disposition, timestamp in rows:
                if alert not in alert_ids:
                    continue
                time = datetime.fromisoformat(timestamp)
                if state == "reviewing":
                    opened[alert] = time
                latest[alert] = (state, disposition, time)
        for alert, (state, disposition, time) in latest.items():
            if state == "closed":
                kind = disposition or "unclassified"
                counts[kind] = counts.get(kind, 0) + 1
                if alert in opened:
                    elapsed.append((time - opened[alert]).total_seconds())
        classified = sum(value for key, value in counts.items() if key != "unclassified")
        return {
            "sample_size": len(alert_ids), "reviewed": len(latest), "closed": sum(counts.values()),
            "dispositions": counts,
            "mean_elapsed_seconds": sum(elapsed) / len(elapsed) if elapsed else None,
            "investigable_share": counts.get("investigable", 0) / classified if classified else None,
        }

    def update(self, run_id, alert_id, state, note, disposition=None):
        if not isinstance(state, str) or not isinstance(note, str) or not 1 <= len(note.strip()) <= 2000:
            raise ValueError("Provide a state and a note of 1 to 2000 characters")
        allowed = {"expected_activity", "investigable", "insufficient_evidence", "duplicate"}
        if disposition is not None and (
            state != "closed" or not isinstance(disposition, str) or disposition not in allowed
        ):
            raise ValueError("Invalid closing disposition")
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("""
                SELECT state FROM reviews WHERE run_id = ? AND alert_id = ?
                ORDER BY id DESC LIMIT 1
            """, (run_id, alert_id)).fetchone()
            current = row[0] if row else "new"
            if state not in STATES[current]:
                raise Conflict("Transition not allowed from the current state")
            db.execute("INSERT INTO reviews(run_id,alert_id,state,note,disposition) VALUES (?,?,?,?,?)",
                       (run_id, alert_id, state, note.strip(), disposition))


@lru_cache(maxsize=4)
def alerts_for(path):
    if not path.is_file():
        return {}
    with path.open(encoding="utf-8") as stream:
        result = {}
        for line in stream:
            alert = json.loads(line)
            identity = json.dumps([
                alert["detector"], alert["phase"], alert["window_start"], alert["destination_host"],
            ])
            episode = alert.get("evidence", {}).get("episode")
            if episode:
                identity += json.dumps([episode["account"], episode["source_host"], "episode"])
            alert_id = sha256(identity.encode()).hexdigest()[:24]
            alert["id"] = alert_id
            result[alert_id] = alert
        return result


class Panel:
    def __init__(self, root):
        self.root = root.resolve()
        self.reviews = ReviewStore(self.root / "reviews.sqlite")
        self.token = secrets.token_urlsafe(32)

    def run_dir(self, run_id):
        if not RUN_ID.fullmatch(run_id):
            raise NotFound()
        path = self.root / run_id
        if path.is_symlink() or not (path / "report.json").is_file():
            raise NotFound()
        return path

    def runs(self, selected):
        if selected:
            paths = [self.run_dir(selected)]
        else:
            paths = sorted(
                (p for p in self.root.iterdir()
                 if RUN_ID.fullmatch(p.name) and not p.is_symlink() and (p / "report.json").is_file()),
                key=lambda p: p.stat().st_mtime, reverse=True,
            )
        return [json.loads((path / "report.json").read_text(encoding="utf-8")) for path in paths]

    def filtered_alerts(self, run_id, filters):
        filename = {"episodes": "episodes.jsonl", "sample": "review_sample.jsonl"}.get(
            filters.get("view", [""])[0], "alerts.jsonl",
        )
        path = self.run_dir(run_id) / filename
        alerts = alerts_for(path)
        states = self.reviews.states(run_id)

        def option(key, default=""):
            return filters.get(key, [default])[0]

        detector, phase, state = option("detector"), option("phase"), option("state")
        host = option("host").casefold()
        selected = [
            {**alert, "state": states.get(alert_id, "new")}
            for alert_id, alert in alerts.items()
            if (not detector or alert["detector"] == detector)
            and (not phase or alert["phase"] == phase)
            and (not host or host in alert["destination_host"].casefold()
                 or host in alert["event"]["source_account"].casefold()
                 or any(host in value.casefold()
                        for value in alert.get("evidence", {}).get("episode", {}).get("destinations", ())))
            and (not state or state == states.get(alert_id, "new"))
        ]
        selected.sort(key=lambda alert: (alert["rank"], -alert["day"], alert["destination_host"], alert["id"]))
        return selected

    def alerts(self, run_id, filters):
        page = max(1, int(filters.get("page", ["1"])[0]))
        selected = self.filtered_alerts(run_id, filters)
        return {"items": selected[(page - 1) * 50:page * 50], "count": len(selected), "page": page}

    def export(self, run_id, filters):
        rows = self.filtered_alerts(run_id, filters)
        output = StringIO()
        writer = csv.writer(output)
        columns = ("id", "day", "phase", "rank", "detector", "destination_host",
                   "window_start", "window_end", "state")
        writer.writerow(["run_id", *columns])
        for row in rows:
            writer.writerow([run_id, *[csv_value(row.get(field)) for field in columns]])
        return output.getvalue().encode("utf-8")

    def detail(self, run_id, alert_id):
        if not ALERT_ID.fullmatch(alert_id):
            raise NotFound()
        path = self.run_dir(run_id)
        alert = alerts_for(path / "alerts.jsonl").get(alert_id)
        if alert is None:
            alert = alerts_for(path / "episodes.jsonl").get(alert_id)
        if alert is None:
            raise NotFound()
        history = self.reviews.history(run_id, alert_id)
        return {
            **alert, "state": history[-1]["state"] if history else "new",
            "history": history, "csrf": self.token,
            "additional_fields": self.additional_fields(path, alert["event"].get("row_number")),
        }

    def additional_fields(self, path, source_row):
        if source_row is None:
            return {}
        report = json.loads((path / "report.json").read_text(encoding="utf-8"))
        schema = report.get("auth", {}).get("input_schema", {})
        snapshot = report.get("input_snapshot", "")
        if not schema.get("extra") or not re.fullmatch(r"[a-f0-9]{64}", snapshot):
            return {}
        database = self.root / ".snapshots" / snapshot / "events.sqlite"
        if not database.is_file():
            return {}
        with closing(sqlite3.connect(database.as_uri() + "?mode=ro", uri=True)) as db:
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='source_extras'").fetchone():
                return {}
            row = db.execute(
                "SELECT content FROM source_extras WHERE role = 'auth' AND source_row = ?", (source_row,),
            ).fetchone()
        return json.loads(row[0]) if row else {}


def csv_value(value):
    if isinstance(value, str) and value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def handler_for(panel):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):
            pass

        def send(self, payload, content_type, status=HTTPStatus.OK, filename=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(payload)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            if filename:
                self.send_header("Content-Disposition", f'attachment; filename="{filename}"')
            self.send_header("Content-Security-Policy",
                             "default-src 'self'; style-src 'self'; frame-ancestors 'none'; base-uri 'none'")
            self.end_headers()
            self.wfile.write(payload)

        def send_json(self, data, status=HTTPStatus.OK):
            self.send(json.dumps(data, ensure_ascii=False).encode(), "application/json; charset=utf-8", status)

        def check_host(self):
            port = self.server.server_port
            if self.headers.get("Host") not in {f"127.0.0.1:{port}", f"localhost:{port}"}:
                self.send_json({"error": "Host not allowed"}, HTTPStatus.FORBIDDEN)
                return False
            return True

        def do_GET(self):
            if not self.check_host():
                return
            url = urlsplit(self.path)
            query = parse_qs(url.query)
            parts = url.path.strip("/").split("/")
            static = {
                "/": ("index.html", "text/html"),
                "/style.css": ("style.css", "text/css"),
                "/app.js": ("app.js", "text/javascript"),
            }
            try:
                if url.path in static:
                    name, mime = static[url.path]
                    self.send((STATIC / name).read_bytes(), f"{mime}; charset=utf-8")
                elif parts == ["api", "runs"]:
                    self.send_json(panel.runs(query.get("run", [""])[0]))
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "alerts":
                    self.send_json(panel.alerts(parts[2], query))
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "alerts.csv":
                    self.send(panel.export(parts[2], query), "text/csv; charset=utf-8",
                              filename="eventlens-alerts.csv")
                elif len(parts) == 4 and parts[:2] == ["api", "runs"] and parts[3] == "review-summary":
                    path = panel.run_dir(parts[2]) / "review_sample.jsonl"
                    self.send_json(panel.reviews.summary(parts[2], alerts_for(path)))
                elif len(parts) == 5 and parts[:2] == ["api", "runs"] and parts[3] == "alerts":
                    self.send_json(panel.detail(parts[2], parts[4]))
                else:
                    raise NotFound()
            except NotFound:
                self.send_json({"error": "Resource not found"}, HTTPStatus.NOT_FOUND)
            except ValueError:
                self.send_json({"error": "Invalid parameters"}, HTTPStatus.BAD_REQUEST)

        def do_POST(self):
            if not self.check_host():
                return
            parts = urlsplit(self.path).path.strip("/").split("/")
            if len(parts) != 6 or parts[:2] != ["api", "runs"] or parts[3] != "alerts" or parts[5] != "reviews":
                self.send_json({"error": "Resource not found"}, HTTPStatus.NOT_FOUND)
                return
            origin = f"http://{self.headers['Host']}"
            token = self.headers.get("X-Review-Token", "")
            if self.headers.get("Origin") != origin or not secrets.compare_digest(token, panel.token):
                self.send_json({"error": "Unauthorized request"}, HTTPStatus.FORBIDDEN)
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                if not 0 < length <= 16384:
                    raise ValueError("Invalid review size")
                data = json.loads(self.rfile.read(length))
                if not isinstance(data, dict):
                    raise ValueError("Invalid review")
                panel.detail(parts[2], parts[4])
                panel.reviews.update(parts[2], parts[4], data.get("state"), data.get("note"),
                                     data.get("disposition"))
                self.send_json(panel.detail(parts[2], parts[4]), HTTPStatus.CREATED)
            except NotFound:
                self.send_json({"error": "Alert not found"}, HTTPStatus.NOT_FOUND)
            except Conflict as error:
                self.send_json({"error": str(error)}, HTTPStatus.CONFLICT)
            except (ValueError, UnicodeError) as error:
                self.send_json({"error": str(error)}, HTTPStatus.BAD_REQUEST)

    return Handler


def serve(root, run_id, port):
    panel = Panel(root)
    with ThreadingHTTPServer(("127.0.0.1", port), handler_for(panel)) as server:
        print(f"Panel: http://127.0.0.1:{server.server_port}/?run={run_id}", flush=True)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
