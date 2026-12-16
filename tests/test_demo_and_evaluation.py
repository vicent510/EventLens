import gzip
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eventlens.candidates import Candidate
from eventlens.config import Settings
from eventlens.events import Audit, Event, read_rows, skip_ordered_prefix
from eventlens.rankings import Rankings
from eventlens.schedule import make_schedule
from eventlens.synthetic import Generator, generate


def settings(**overrides):
    values = dict(
        data_dir=Path("."), output_dir=Path("."), mode="local", offline=True,
        timestamp_format="relative_seconds", null_values=("?", ""), files={}, formats={},
        seed=1, trees=4, sample_size=16, reservoir_size=32, budgets=(1, 2),
    )
    values.update(overrides)
    return Settings(**values)


class IngestionTests(unittest.TestCase):
    def test_ordered_prefix_skip_keeps_physical_row_numbers(self):
        with tempfile.TemporaryDirectory() as name:
            path = Path(name) / "auth.txt.gz"
            rows = [f"{time},U@D,U@D,A,B,NTLM,Network,LogOn,Success" for time in (1, 5, 10, 10, 20, 30)]
            with gzip.open(path, "wt") as stream:
                stream.write("\n".join(rows) + "\n")
            fast = settings(interval=(10, 30), ordered_input=True)
            slow = settings(interval=(10, 30), ordered_input=False)
            fast_rows = list(read_rows(path, "auth", fast, Audit()))
            slow_rows = list(read_rows(path, "auth", slow, Audit()))
            self.assertEqual(fast_rows, slow_rows)
            self.assertEqual([row[-1] for row in fast_rows], [3, 4, 5])

    def test_prefix_skip_rejects_unordered_input(self):
        stream = io.StringIO("5,a\n3,b\n9,c\n")
        with self.assertRaises(ValueError):
            skip_ordered_prefix(stream, ",", 8, 1, "auth")


class EvaluationTests(unittest.TestCase):
    def test_random_baseline_uses_daily_candidates_and_budget(self):
        schedule = make_schedule(1, 6 * 86400, "local")
        rankings = Rankings(None, schedule, (1, 2))
        start = schedule.test_start
        key = (start + 10, "U", "A", "B")
        candidates = {}
        for index in range(4):
            event = Event(start + 10, "U", "A", f"H{index}", None, None, None, None, index)
            candidate = Candidate(keys={key} if index == 0 else set())
            candidate.update("rarity", float(index), event, {})
            candidates[f"H{index}"] = candidate
        rankings.add_window(start, candidates)
        rankings.flush()
        rows = {row["budget"]: row for row in rankings.coverage({key}, {key}) if row["phase"] == "test"}
        self.assertEqual(rows[1]["recovered"], 0)
        self.assertEqual(rows[1]["random_expected_recovered"], 0.25)
        self.assertEqual(rows[2]["random_expected_recovered"], 0.5)


class SyntheticDataTests(unittest.TestCase):
    def test_generator_is_deterministic_and_labels_are_authentications(self):
        first = Generator(seed=3, days=10, users=12).generate()
        second = Generator(seed=3, days=10, users=12).generate()
        self.assertEqual(first.auth, second.auth)
        keys = {(row[0], row[1], row[3], row[4]) for row in first.auth}
        self.assertTrue(first.labels)
        self.assertTrue(all(label in keys for label in first.labels))

    def test_demo_dataset_runs_end_to_end(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            counts = generate(root / "data", days=10, users=16)
            self.assertGreater(counts["redteam"], 50)
            config = root / "small.yml"
            config.write_text("pipeline:\n  trees: 16\n  reservoir_size: 512\n  boosting_rounds: 8\n")
            command = [sys.executable, str(ROOT / "main.py"), "--data-dir", str(root / "data"),
                       "--config", str(config), "--output-dir", str(root / "out"), "--no-serve", "--offline"]
            subprocess.run(command, check=True, capture_output=True, timeout=300)
            report = json.loads(next((root / "out").glob("*/report.json")).read_text())
            self.assertEqual(report["matched_label_keys"], report["unique_label_keys"])
            self.assertIn("fusion", report["detectors"])
            test = [row for row in report["coverage"] if row["phase"] == "test" and row["budget"] == 50]
            self.assertTrue(test)
            self.assertTrue(all("random_expected_recovered" in row for row in test))


if __name__ == "__main__":
    unittest.main()
