import json
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from eventlens.events import Audit, Event
from eventlens.models.boosting import HistogramBooster
from eventlens.models.graph import GraphSAGE, TemporalGraph
from eventlens.models.gru import ProcessGRU
from eventlens.robustness import Scenario, perturb
from eventlens.telemetry import WindowContext, flow_records, window


class ModelTests(unittest.TestCase):
    def assert_gradient(self, model, objective, parameter, index):
        _, gradients = objective()
        weights = model.params[parameter]
        original = float(weights[index])
        epsilon = 0.001
        weights[index] = original + epsilon
        plus, _ = objective()
        weights[index] = original - epsilon
        minus, _ = objective()
        weights[index] = original
        self.assertAlmostEqual(float(gradients[parameter][index]), (plus - minus) / (2 * epsilon), places=3)

    def test_gru_gradient_and_learnable_sequence(self):
        sequences = [((("A", 1), ("B", 2)), "C")] * 16
        model = ProcessGRU.from_examples(sequences, 16)
        self.assert_gradient(model, lambda: model.loss_and_gradients(sequences), "b_n", (2,))
        error = next(model.predictions(sequences))[0]
        model.fit(sequences, epochs=20, batch_size=8)
        self.assertLess(next(model.predictions(sequences))[0], error / 2)

    def test_graph_gradient_and_snapshot(self):
        event = Event(100, "alice", "alpha", "beta", "NTLM", "Network", "LogOn", "Success", 1)
        graph = TemporalGraph(2)
        graph.observe(event)
        same_second = graph.snapshot(event)
        self.assertFalse(same_second[:, 1:, :].any())
        future = Event(101, "alice", "alpha", "beta", "NTLM", "Network", "LogOn", "Success", 2)
        observed = graph.snapshot(future)
        self.assertTrue(observed[:, 1:, :].any())
        graphs = np.stack([observed, graph.snapshot(future, "new")])
        labels = np.array([1.0, 0.0], dtype=np.float32)
        model = GraphSAGE(2)
        self.assert_gradient(model, lambda: model.loss_and_gradients(graphs, labels), "decoder", (0, 0))

    def test_boosting_split_supports_missing_and_two_ordered_groups(self):
        rows = np.array([[0.0]] * 20 + [[1.0]] * 20 + [[np.nan]] * 10)
        values = np.array([0] * 20 + [1] * 20 + [0] * 10)
        model = HistogramBooster(rounds=10, min_leaf=4)
        model.fit(rows, values)
        before, after, missing = model.predict([[0], [1], [float("nan")]])
        self.assertLess(before, after)
        self.assertLess(missing, after)

    def test_flow_completion_and_reproducible_noise(self):
        audit = Audit(accepted=1)
        entries = list(flow_records([(299, "3", "a", "1", "b", "443", "6", "5", "500")], 1, audit))
        self.assertEqual([entry[0] for entry in entries], [301, 301])
        self.assertEqual(window(300, 1), 1)
        columns = ("flow_out_bytes", "dns_queries")
        args = ([np.log1p(500), 2], columns, Scenario("test", "flow_volume", 0.2))
        one = perturb(*args, seed=13, start=1, host="a")
        self.assertEqual(one, perturb(*args, seed=13, start=1, host="a"))
        self.assertAlmostEqual(one[1], 2)
        self.assertGreaterEqual(np.expm1(one[0]) + 0.001, 400)
        self.assertLessEqual(np.expm1(one[0]) - 0.001, 600)

    def test_delayed_flow_moves_once_and_keeps_unknown_byte_volume(self):
        with sqlite3.connect(":memory:") as connection:
            connection.execute("CREATE TABLE flow(start, host, peer, port, available, incoming, packets, bytes)")
            connection.executemany("INSERT INTO flow VALUES (?, 'host', 'peer', '443', ?, 0, 1, ?)",
                                   [(1, 295, 17), (301, 590, None), (301, 305, 23)])
            reader = WindowContext(connection, {"flows"}, {"from_second": 301, "flow_delay_seconds": 30})
            self.assertEqual(reader.load(1)["host"]["flow_out_bytes"], 17)
            self.assertEqual(reader.load(301)["host"]["flow_out_bytes"], 23)
            moved = reader.load(601)["host"]
            self.assertEqual(moved["flow_out_count"], 1)
            self.assertIsNone(moved["flow_out_bytes"])

    def test_boosting_can_split_constant_observations_from_missing(self):
        booster = HistogramBooster(rounds=5, min_leaf=4)
        booster.fit([[2.0]] * 10 + [[np.nan]] * 10, [1] * 10 + [0] * 10)
        observed, missing = booster.predict([[2.0], [np.nan]])
        self.assertGreater(observed, missing)

    def test_complete_replay_trains_all_models(self):
        with tempfile.TemporaryDirectory() as name:
            root = Path(name)
            auth, processes, dns, flows, labels = [], [], [], [], []
            for slot in range(40):
                time = 1 + slot * 300
                for index in range(10):
                    host = f"host-{index}"
                    auth.append(f"{time},user-{index % 3},user-{index % 3},origin,{host},NTLM,Network,LogOn,Success")
                    processes.extend([f"{time},user,{host},editor,Start",
                                      f"{time + 1},user,{host},indexer,Start"])
                    dns.append(f"{time},{host},resolver")
                    flows.append(f"{time},1,{host},N1,router,443,6,3,{500 + index}")
                    if index in (2, 4):
                        labels.append(f"{time},user-{index % 3},origin,{host}")
            for name, rows in zip(("auth", "proc", "dns", "flows", "redteam"), (auth, processes, dns, flows, labels)):
                (root / f"{name}.csv").write_text("\n".join(rows) + "\n")
            configuration = root / "example.yml"
            configuration.write_text(
                "dataset:\n  mode: local\npipeline:\n  profile: research\n  sample_size: 16\n"
                "  reservoir_size: 64\n  trees: 8\n  fusion_min_positives: 2\n  boosting_rounds: 4\n"
            )
            command = [
                sys.executable, str(ROOT / "main.py"), "--config", str(configuration),
                 "--data-dir", str(root), "--output-dir", str(root / "output"),
                 "--no-serve", "--offline",
            ]
            subprocess.run(command, check=True, capture_output=True, timeout=30)
            run_dir = next(path for path in (root / "output").iterdir() if not path.name.startswith("."))
            report = json.loads((run_dir / "report.json").read_text())
            self.assertEqual(report["detectors"],
                             ["behavior", "fusion", "graphsage", "isolation_forest", "priority", "rarity"])
            self.assertEqual(report["matched_label_keys"], len(labels))
            self.assertEqual(report["process_metrics"]["test"]["count"], 120)
            self.assertTrue((run_dir / "fusion.json").is_file())
            self.assertTrue((run_dir / "fusion_without_dns.json").is_file())
            self.assertTrue(report["episode_coverage"])
            self.assertTrue((run_dir / "review_sample.jsonl").is_file())
            self.assertTrue(all(row["episodes"] <= row["windows"] for row in report["episode_workload"]))
            self.assertEqual(len(report["robustness"]), 24)
            self.assertFalse(report["missing_telemetry"])
            alerts = [json.loads(row) for row in (run_dir / "alerts.jsonl").read_text().splitlines()]
            sample = next(row for row in alerts if row["detector"] == "fusion")
            self.assertEqual(sample["evidence"]["telemetry"]["flow_out_count"], 1)
            self.assertGreater(sample["evidence"]["telemetry"]["process_count"], 0)
            subprocess.run(command + ["--scenario", "dns-gap-30m", "--compare-run", run_dir.name],
                           check=True, capture_output=True, timeout=30)
            perturbed = next(path for path in (root / "output").iterdir()
                             if not path.name.startswith(".") and path != run_dir)
            stress = json.loads((perturbed / "report.json").read_text())
            self.assertEqual(stress["input_snapshot"], report["input_snapshot"])
            self.assertEqual(stress["replay_comparison"]["control_run"], run_dir.name)
            self.assertTrue(stress["replay_comparison"]["deltas"])
            self.assertTrue(stress["replay_comparison"]["episode_deltas"])
            self.assertTrue(stress["replay_comparison"]["ablation_deltas"])
            self.assertEqual((perturbed / "fusion.json").read_bytes(), (run_dir / "fusion.json").read_bytes())
            stress_alerts = [json.loads(row) for row in (perturbed / "alerts.jsonl").read_text().splitlines()]
            test_alerts = [row for row in stress_alerts if row["phase"] == "test" and row["detector"] == "fusion"]
            self.assertTrue(test_alerts)
            self.assertFalse(any("dns_queries" in row["evidence"]["telemetry"] for row in test_alerts))

            arguments = command + ["--benchmark", "1:6001", "--benchmark", "6001:12001"]
            subprocess.run(arguments, check=True, capture_output=True, timeout=30)
            checkpoint = next((root / "output" / ".benchmarks").glob("*.json"))
            history = json.loads(checkpoint.read_text())
            self.assertTrue(history["complete"])
            self.assertEqual(len(history["blocks"]), 2)
            ids = [block["run_id"] for block in history["blocks"]]
            for run_id in ids:
                block = json.loads((root / "output" / run_id / "report.json").read_text())
                self.assertEqual(block["auth"]["accepted"], 200)
            repeated = subprocess.run(arguments, check=True, capture_output=True, timeout=30)
            self.assertNotIn(b"Replaying", repeated.stdout)


if __name__ == "__main__":
    unittest.main()
