import csv
import gzip
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eventlens.panel import Panel


class InputSchemaTests(unittest.TestCase):
    def command(self, data, *arguments):
        return subprocess.run(
            [sys.executable, str(ROOT / "main.py"), "--data-dir", str(data),
             "--offline", "--no-serve", *arguments],
            capture_output=True, text=True, timeout=30,
        )

    def test_automatic_header_detection_and_ambiguity(self):
        with tempfile.TemporaryDirectory() as name:
            data = Path(name)
            auth = data / "auth.csv.gz"
            with gzip.open(auth, "wt", encoding="utf-8-sig") as file:
                file.write("Target;Username;Timestamp;Source Computer;Extra\nhost;alice;1;laptop;x\n")
            result = self.command(data, "--inspect-data")
            self.assertEqual(result.returncode, 0, result.stderr)
            found = json.loads(result.stdout)["auth"]
            self.assertTrue(found["header"])
            self.assertEqual(found["delimiter"], ";")
            self.assertEqual(found["columns"]["source_account"], "Username")
            self.assertEqual(found["columns"]["destination_host"], "Target")
            with gzip.open(auth, "wt") as file:
                file.write("Target;Username;Account;Timestamp;Source Computer\nhost;alice;other;1;laptop\n")
            result = self.command(data, "--inspect-data")
            self.assertEqual(result.returncode, 1)
            self.assertIn("columns.source_account", json.loads(result.stdout)["auth"]["problems"][0])

    def test_custom_source_metadata_and_numeric_features_through_panel(self):
        with tempfile.TemporaryDirectory() as name:
            data = Path(name)
            with (data / "access.tsv").open("w") as file:
                writer = csv.writer(file, delimiter="\t")
                writer.writerow(["when", "who", "where", "target", "ticket", "risk", "ignored"])
                for index in range(1100):
                    writer.writerow([1 + index * 6, "alice", "origin", f"host-{index % 2}",
                                     f"case-{index}", "nan" if index % 3 == 0 else "-2.25", "discard"])
            config = data / "eventlens.yml"
            config.write_text("""
dataset:
  files:
    auth: access.tsv
  formats:
    auth:
      columns:
        time: when
        source_account: who
        source_host: where
      extra: [ticket]
      features: [risk]
pipeline:
  trees: 4
  sample_size: 16
  reservoir_size: 32
""")
            output = data / "output"
            result = self.command(data, "--config", str(config), "--output-dir", str(output))
            self.assertEqual(result.returncode, 0, result.stderr)
            path = next(output.glob("*/report.json"))
            report = json.loads(path.read_text())
            self.assertEqual(report["auth"]["accepted"], 1100)
            self.assertEqual(report["authentication_numeric_features"], ["risk"])
            self.assertEqual(report["auth"]["numeric_fields"]["risk"],
                             {"valid": 733, "invalid": 367, "missing": 0})
            self.assertEqual(report["auth"]["input_schema"]["extra"], ["ticket", "risk"])
            panel = Panel(output)
            rows = panel.alerts(path.parent.name, {"detector": ["priority"]})["items"]
            self.assertTrue(rows)
            detail = panel.detail(path.parent.name, rows[0]["id"])
            self.assertIn(detail["event"]["numeric_context"][0], (None, -2.25))
            self.assertTrue(detail["additional_fields"]["ticket"].startswith("case-"))
            self.assertNotIn("ignored", detail["additional_fields"])
            database = output / ".snapshots" / report["input_snapshot"] / "events.sqlite"
            with sqlite3.connect(database) as db:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM source_extras").fetchone()[0], 1100)
                self.assertNotIn("ticket", {row[1] for row in db.execute("PRAGMA table_info(auth)")})


if __name__ == "__main__":
    unittest.main()
