import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eventlens.calibration import ScoreCalibration
from eventlens.events import Event
from eventlens.features import burst_score, feature_stream
from eventlens.isolation import IsolationForest, expected_paths
from eventlens.pipeline import make_schedule


class AuthenticationTests(unittest.TestCase):
    def test_behavior_counts_distinct_new_peers_from_previous_seconds(self):
        events = [
            Event(time, "U", "A", host, None, None, None, None, row)
            for row, (time, host) in enumerate(((1, "X"), (1, "X"), (1, "Y"), (2, "Z"), (602, "Z")))
        ]
        evidence = [row[3] for row in feature_stream(events, 1)]
        self.assertEqual([row["source_novel_destinations_10m"] for row in evidence], [0, 0, 0, 2, 1])
        self.assertGreater(burst_score(evidence[3]), burst_score(evidence[4]))

    def test_calibration_updates_only_from_observed_windows(self):
        calibration = ScoreCalibration()
        self.assertIsNone(calibration.percentile("graph", 0.1))
        calibration.observe_window([{"graph": 0.2}] * 128)
        self.assertEqual(calibration.percentile("graph", 0.1), 0.0)
        self.assertEqual(calibration.percentile("graph", 0.2), 0.5)
        self.assertEqual(calibration.percentile("graph", 0.3), 1.0)

    def test_same_second_and_expiration(self):
        def event(time, row):
            return Event(time, "U", "A", "B", "NTLM", "Network", "LogOn", "Success", row)

        observations = [event(1, 1), event(1, 2), event(601, 3), event(1202, 4)]
        values = list(feature_stream(observations, 1))
        self.assertEqual([row[3]["account_destination_count_7d"] for row in values], [0, 0, 2, 3])
        self.assertEqual([row[3]["account_distinct_destinations_10m"] for row in values], [0, 0, 1, 0])

    def test_isolation_paths_and_scores(self):
        rows = [(0.0,)] * 31 + [(10.0,)]
        forest = IsolationForest(rows, trees=16, sample_size=32, seed=10)
        self.assertEqual(expected_paths(2), (0.0, 0.0, 1.0))
        self.assertGreater(forest.score((10.0,)), forest.score((0.0,)))
        repeated = IsolationForest(rows, trees=16, sample_size=32, seed=10)
        self.assertEqual(forest.score((10.0,)), repeated.score((10.0,)))

    def test_expiring_cursor_matches_exact_long_window(self):
        events = [
            Event(time, "U", "A", "B", "NTLM", "Network", "LogOn", "Success", i)
            for i, time in enumerate((1, 1, 2, 604801, 604802, 604803, 1209603))
        ]
        rows = [event.key for event in events]
        expected = list(feature_stream(events, 1))
        self.assertEqual(list(feature_stream(events, 1, rows)), expected)
        self.assertEqual([entry[3]["account_destination_count_7d"] for entry in expected],
                         [0, 0, 2, 3, 2, 2, 1])

    def test_short_local_schedule(self):
        self.assertEqual(make_schedule(44, 60, "local").phase(44), "test")

    def test_main_with_local_data_and_labels(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            data = root / "data"
            data.mkdir()
            rows = [
                f"{time},alice,alice,laptop,server,NTLM,Network,LogOn,Success"
                for time in range(1, 3002, 150)
            ]
            rows += ["2701,alice,alice,laptop,new,NTLM,Network,LogOn,Success", "bad,row"]
            (data / "auth.csv").write_text("\n".join(reversed(rows)) + "\n", encoding="utf-8")
            (data / "redteam.csv").write_text("2701,alice,laptop,new\n" * 2, encoding="utf-8")
            output = root / "output"
            command = [
                sys.executable, str(ROOT / "main.py"), "--data-dir", str(data),
                "--output-dir", str(output), "--offline", "--no-serve",
            ]
            result = subprocess.run(command, capture_output=True, text=True, timeout=20)
            self.assertEqual(result.returncode, 0, result.stderr)
            artifacts = next(path for path in output.iterdir() if not path.name.startswith("."))
            report = json.loads((artifacts / "report.json").read_text())
            self.assertEqual(report["profile"], "local")
            self.assertEqual(report["auth"]["rejected"], {"wrong number of columns": 1})
            self.assertEqual(report["unique_label_keys"], 1)
            self.assertEqual(report["matched_label_keys"], 1)
            self.assertEqual(report["detectors"], ["behavior", "graphsage", "isolation_forest", "priority", "rarity"])
            self.assertTrue((artifacts / "isolation_forest.json").is_file())
            alerts = [json.loads(line) for line in (artifacts / "alerts.jsonl").read_text().splitlines()]
            self.assertTrue(any(row["destination_host"] == "new" for row in alerts))
            self.assertNotIn("labels", alerts[0])
            self.assertEqual(
                [r["recovered"] for r in report["coverage"] if r["phase"] == "test"],
                [1] * 15,
            )


if __name__ == "__main__":
    unittest.main()
