from dataclasses import replace
from hashlib import sha256
from io import BytesIO, StringIO
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eventlens.config import Settings
from eventlens.panel import Panel, handler_for
from eventlens.sources import confirm_download, resolve, transfer


class Response(BytesIO):
    def __init__(self, value, status, headers):
        super().__init__(value)
        self.status = status
        self.headers = headers


class Request(BytesIO):
    def makefile(self, mode, buffering=None):
        return self

    def sendall(self, value):
        self.response.extend(value)


class OperationalTests(unittest.TestCase):
    def test_resumes_validated_range_and_publishes(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "auth.txt.gz"
            content = b"example content"
            url = "https://example.test/data"
            path.with_suffix(".gz.part").write_bytes(content[:7])
            path.with_suffix(".gz.part.json").write_text(json.dumps({"url": url, "etag": '"stable"'}))
            response = Response(content[7:], 206, {
                "ETag": '"stable"', "Content-Range": f"bytes 7-{len(content) - 1}/{len(content)}",
            })
            with patch("eventlens.sources.urlopen", return_value=response) as download:
                transfer(url, path, len(content), sha256(content).hexdigest())
            self.assertEqual(download.call_args.args[0].get_header("Range"), "bytes=7-")
            self.assertEqual(path.read_bytes(), content)
            self.assertFalse(path.with_suffix(".gz.part").exists())

    def test_missing_lanl_release_requires_confirmation(self):
        with tempfile.TemporaryDirectory() as name:
            settings = Settings(
                data_dir=Path(name) / "datasets", output_dir=Path(name), mode="auto", offline=False,
                timestamp_format="relative_seconds", null_values=("?", ""), files={}, formats={},
                seed=1, trees=4, sample_size=16, reservoir_size=32, budgets=(10,),
            )
            with patch("eventlens.sources.download") as download, \
                    patch("eventlens.sources.sys.stdin", StringIO("")):
                with self.assertRaisesRegex(ValueError, "--yes"):
                    resolve(settings)
                download.assert_not_called()
            with self.assertRaisesRegex(ValueError, "cancelled"):
                confirm_download(["auth"], settings, ask=lambda prompt: "n")
            confirm_download(["auth"], settings, ask=lambda prompt: "y")
            with patch("eventlens.sources.download", return_value=settings.data_dir / "x") as download:
                resolve(replace(settings, assume_yes=True))
            self.assertEqual(download.call_count, 5)

    def test_panel_reads_alert_and_saves_revision_with_origin_token(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            run_id = "1" * 32
            folder = root / run_id
            folder.mkdir()
            (folder / "report.json").write_text(json.dumps({"run_id": run_id}))
            (folder / "alerts.jsonl").write_text(json.dumps({
                "detector": "fusion", "phase": "test", "window_start": 301, "rank": 1,
                "destination_host": "server", "day": 0, "event": {"source_account": "user"},
            }) + "\n")
            panel = Panel(root)

            def send(method, path, body=b"", headers=None):
                values = {"Host": "127.0.0.1:8765", "Content-Length": str(len(body)), **(headers or {})}
                head = "".join(f"{key}: {value}\r\n" for key, value in values.items())
                request = Request(f"{method} {path} HTTP/1.1\r\n{head}\r\n".encode() + body)
                request.response = bytearray()
                handler_for(panel)(request, ("127.0.0.1", 0), SimpleNamespace(server_port=8765))
                metadata, content = bytes(request.response).split(b"\r\n\r\n", 1)
                return int(metadata.split()[1]), json.loads(content)

            base = f"/api/runs/{run_id}/alerts"
            status, body = send("GET", base)
            self.assertEqual(status, 200)
            alert_id = body["items"][0]["id"]
            body = json.dumps({"state": "reviewing", "note": "Check the source host"}).encode()
            self.assertEqual(send("POST", f"{base}/{alert_id}/reviews", body)[0], 403)
            status, updated = send("POST", f"{base}/{alert_id}/reviews", body, {
                "Origin": "http://127.0.0.1:8765", "X-Review-Token": panel.token,
            })
            self.assertEqual(status, 201)
            self.assertEqual(updated["state"], "reviewing")
            self.assertEqual(updated["history"][0]["note"], "Check the source host")
            export = panel.export(run_id, {"state": ["reviewing"]}).decode()
            self.assertIn("run_id,id,day,phase,rank,detector,destination_host", export)
            self.assertIn("server", export)
            self.assertNotIn("server", panel.export(run_id, {"state": ["closed"]}).decode())
            closing = json.dumps({"state": "closed", "note": "Escalated to incident response",
                                  "disposition": "investigable"}).encode()
            status, final = send("POST", f"{base}/{alert_id}/reviews", closing, {
                "Origin": "http://127.0.0.1:8765", "X-Review-Token": panel.token,
            })
            self.assertEqual(status, 201)
            self.assertEqual(final["history"][-1]["disposition"], "investigable")
            self.assertEqual(panel.reviews.summary(run_id, {alert_id})["investigable_share"], 1)


if __name__ == "__main__":
    unittest.main()
