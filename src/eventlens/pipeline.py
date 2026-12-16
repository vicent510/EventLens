"""End-to-end orchestration of one EventLens run.

``run`` builds (or reuses) the normalised SQLite snapshot, replays processes and
authentications in event-time order, retrains the base models at every chronological cut,
fits the fusion booster on out-of-sample predictions, evaluates every detector under a
daily review budget and publishes all artefacts atomically in ``artifacts/<run_id>/``.
"""
from collections import Counter
from contextlib import closing
from dataclasses import asdict, replace
from functools import lru_cache
from itertools import groupby
import json
from math import exp, log1p
from pathlib import Path
import sqlite3
from statistics import median
from tempfile import TemporaryDirectory
from time import perf_counter
from uuid import uuid4

from .calibration import ScoreCalibration
from .candidates import Candidate
from .config import SourceFormat
from .episodes import Episodes
from .events import replay
from .features import burst_score, feature_stream
from .isolation import IsolationForest, Reservoir
from .rankings import Rankings
from .replay_scenarios import compare_replays, install_scenario
from .robustness import compare, perturb, scenarios
from .schedule import DAY, WINDOW, Schedule, make_schedule
from .snapshots import snapshot, write_json
from .telemetry import CONTEXT_NAMES, WindowContext, create_score_table, process_replay

__all__ = ("FUSION_FEATURES", "Rankings", "Schedule", "make_schedule", "run")


FUSION_FEATURES = (
    "auth_count", "novelty", "recent_destinations", "source_fanout", "destination_fanin",
    "destination_accounts", "account_destination_recency", "isolation", "graph",
    "behavior", "isolation_percentile", "graph_percentile", "behavior_percentile",
) + CONTEXT_NAMES


class ReplayModels:
    def __init__(self, settings, schedule, work):
        from .models.graph import TemporalGraph

        self.settings = settings
        self.schedule = schedule
        self.work = work
        self.graph = TemporalGraph(settings.seed)
        self.auth_sample = Reservoir(settings.reservoir_size, settings.seed)
        self.graph_sample = Reservoir(settings.reservoir_size, settings.seed + 1)
        self.unlabelled = Reservoir(settings.reservoir_size, settings.seed + 2)
        self.positives = []
        self.pending_cuts = iter(schedule.model_cuts())
        self.cut = next(self.pending_cuts, None)
        self.forest_score = None
        self.graph_model = None
        self.fusion_model = None
        self.selected_rounds = None
        self.validation_rankings = Rankings(None, schedule, settings.budgets)
        self.validation_positive_keys = 0
        self.operating_threshold = None
        self.operating_counts = Counter()
        self.operating_key_counts = Counter()
        self.versions = []
        self.scenarios = scenarios(settings.profile)
        self.stress_rankings = Rankings(None, schedule, settings.budgets)
        self.calibration = ScoreCalibration()
        self.ablations = {}
        self.ablation_rankings = Rankings(None, schedule, settings.budgets)

    def advance(self, time):
        from .models.boosting import HistogramBooster
        from .models.graph import GraphSAGE
        from .models.optimization import temporal_holdout

        if time >= self.schedule.test_start:
            self.select_fusion()
        while self.cut is not None and time >= self.cut:
            cut = self.cut
            self.calibration = ScoreCalibration()
            version = {"cut": cut, "auth_rows": len(self.auth_sample.rows),
                       "graph_pairs": len(self.graph_sample.rows)}
            if len(self.auth_sample.rows) >= 2:
                forest = IsolationForest(
                    self.auth_sample.rows, trees=self.settings.trees,
                    sample_size=self.settings.sample_size, seed=self.settings.seed,
                )
                path = self.work / ("isolation_forest.json" if cut == self.schedule.validation_start
                                    else f"isolation_forest_{cut}.json")
                path.write_text(json.dumps({
                    "schema_version": 1, "sample_size": forest.sample_size,
                    "numeric_input_columns": self.settings.formats.get("auth", SourceFormat()).features,
                    "trees": [asdict(tree) for tree in forest.trees],
                }), encoding="utf-8")
                self.forest_score = lru_cache(maxsize=16384)(forest.score)
            if len(self.graph_sample.rows) >= 2:
                self.graph_model = GraphSAGE(self.settings.seed)
                fit, validation = temporal_holdout(self.graph_sample.rows)
                version["graph_validation_loss"] = self.graph_model.fit(fit, validation=validation)
                self.graph_model.save(self.work / f"graphsage_{cut}.npz")
            if cut == self.schedule.validation_start:
                positives, contrast = self.positives, self.unlabelled.rows
                version["fusion_positive_windows"] = len(positives)
                version["fusion_unlabelled_windows"] = len(contrast)
                if len(positives) >= self.settings.fusion_min_positives and len(contrast) >= 8:
                    self.fusion_model = HistogramBooster(rounds=self.settings.boosting_rounds)
                    self.fusion_model.fit(positives + contrast,
                                          [1] * len(positives) + [0] * len(contrast))
                    if self.settings.profile == "research":
                        self.fit_ablations(HistogramBooster, positives, contrast)
            self.versions.append(version)
            self.cut = next(self.pending_cuts, None)

    def fit_ablations(self, booster, positives, contrast):
        examples = positives + contrast
        labels = [1] * len(positives) + [0] * len(contrast)
        groups = {
            "without_process": ("process_",), "without_dns": ("dns_",),
            "without_flows": ("flow_",), "authentication_only": ("process_", "dns_", "flow_"),
        }
        for name, prefixes in groups.items():
            dropped = [index for index, field in enumerate(FUSION_FEATURES) if field.startswith(prefixes)]
            if not any(row[index] == row[index] for row in examples for index in dropped):
                continue
            kept = tuple(index for index in range(len(FUSION_FEATURES)) if index not in dropped)
            model = booster(rounds=self.settings.boosting_rounds)
            model.fit([tuple(row[index] for index in kept) for row in examples], labels)
            self.ablations[name] = (model, kept)

    def select_fusion(self):
        if self.fusion_model is None or self.selected_rounds is not None:
            return
        self.validation_rankings.flush()
        self.selected_rounds = self.settings.boosting_rounds
        if self.validation_positive_keys:
            budget = min(self.settings.budgets, key=lambda value: (abs(value - 50), value))
            choices = [
                (counts[budget], -int(name))
                for (phase, name), counts in self.validation_rankings.phase_stats.items()
                if phase == "validation"
            ]
            if choices:
                self.selected_rounds = -max(choices)[1]
        self.fusion_model.trees = self.fusion_model.trees[:self.selected_rounds]
        for name, (model, kept) in self.ablations.items():
            model.trees = model.trees[:self.selected_rounds]
            model.save(self.work / f"fusion_{name}.json", [FUSION_FEATURES[index] for index in kept])
        self.fusion_model.save(self.work / "fusion.json", FUSION_FEATURES)
        cutpoints = self.validation_rankings.cutpoints.get(str(self.selected_rounds), [])
        if cutpoints:
            self.operating_threshold = median(cutpoints)

    def update_training(self, event, vector, excluded):
        if not self.schedule.fit_start <= event.time < self.schedule.validation_start:
            return
        self.auth_sample.add(vector)
        slot = self.graph_sample.slot()
        if slot is not None:
            negative = self.graph.contrast(excluded)
            if negative is not None:
                self.graph_sample.store(slot, (event.time, (self.graph.snapshot(event),
                                             self.graph.snapshot(event, negative))))

    def summarize(self, start, candidates, contexts, rankings):
        if not candidates:
            return
        graph_candidates = [
            (candidate, *witness)
            for candidate in candidates.values()
            for witness in {entry[1].row_number: entry for entry in candidate.graph.values()}.values()
        ]
        if self.graph_model and graph_candidates:
            for offset in range(0, len(graph_candidates), 128):
                batch = graph_candidates[offset:offset + 128]
                scores = self.graph_model.scores([snapshot for _, snapshot, _, _ in batch])
                for (candidate, _, event, evidence), value in zip(batch, scores):
                    candidate.update("graphsage", float(value), event, evidence)
        context = contexts.load(start)
        feature_rows = []
        calibration_rows = []
        for host, candidate in candidates.items():
            baseline, event, evidence = candidate.scores["rarity"]
            known = context.get(host, {})
            iso = candidate.scores.get("isolation_forest", (float("nan"),))[0]
            graph = candidate.scores.get("graphsage", (float("nan"),))[0]
            behavior = candidate.scores["behavior"][0]
            channels = {
                name: value for name, value in (
                    ("isolation", iso), ("graph", 1 - exp(-graph)), ("behavior", behavior),
                ) if value == value
            }
            percentiles = {name: self.calibration.percentile(name, value) for name, value in channels.items()}
            calibration_rows.append(channels)
            recency = evidence["account_destination_recency_s"]
            vector = (
                log1p(candidate.count), *baseline,
                log1p(evidence["source_distinct_destinations_10m"]),
                log1p(evidence["destination_distinct_sources_10m"]),
                log1p(evidence["destination_distinct_accounts_10m"]),
                log1p(recency) if recency is not None else float("nan"), iso, graph, behavior,
                *(percentiles[name] if percentiles.get(name) is not None else float("nan")
                  for name in ("isolation", "graph", "behavior")),
            ) + tuple(
                log1p(known[name]) if known.get(name) is not None else float("nan")
                for name in CONTEXT_NAMES
            )
            if start < self.schedule.validation_start:
                if self.forest_score or self.graph_model:
                    if candidate.keys:
                        self.positives.append(vector)
                    else:
                        self.unlabelled.add(vector)
                continue
            feature_rows.append(vector)
            signals = [percentiles[name] if percentiles[name] is not None else value
                       for name, value in channels.items()]
            evidence = {**evidence, "signals": {
                name: (score if isinstance(score, float) else list(score))
                for name, (score, _, _) in candidate.scores.items()
            }, "telemetry": known, "authentication_count": candidate.count,
                "signal_percentiles": {name: value for name, value in percentiles.items() if value is not None},
                "graph_relations": candidate.scores.get("graphsage", (None, None, {}))[2].get("graph_relations", [])}
            representative = max(channels, key=lambda name: (
                percentiles[name] if percentiles[name] is not None else channels[name]
            ))
            detector = {"isolation": "isolation_forest", "graph": "graphsage", "behavior": "behavior"}[representative]
            if len(signals) == 1 and not behavior:
                signals.append((baseline[0] + (1 - exp(-baseline[1]))) / 3)
                detector = "rarity"
            _, selected_event, selected_evidence = candidate.scores[detector]
            candidate.update("priority", max(signals), selected_event, {**evidence, **selected_evidence})
        if start < self.schedule.test_start:
            self.calibration.observe_window(calibration_rows)
        if start >= self.schedule.validation_start:
            if self.fusion_model is not None:
                phase = self.schedule.phase(start)
                if phase == "validation":
                    rounds = self.settings.boosting_rounds
                    checkpoints = sorted({max(1, rounds // divisor) for divisor in (1, 2, 4)})
                    predictions = self.fusion_model.predict_prefixes(feature_rows, checkpoints)
                    alternatives = {host: Candidate(keys=candidate.keys) for host, candidate in candidates.items()}
                    self.validation_positive_keys += sum(len(candidate.keys) for candidate in candidates.values())
                    for count, values in predictions.items():
                        for (host, candidate), value in zip(candidates.items(), values):
                            _, event, evidence = candidate.scores["priority"]
                            alternatives[host].update(str(count), float(value), event, evidence)
                    self.validation_rankings.add_window(start, alternatives)
                    margin = predictions[rounds]
                else:
                    margin = self.fusion_model.predict(feature_rows)
                for candidate, value in zip(candidates.values(), margin):
                    _, event, evidence = candidate.scores["priority"]
                    candidate.update("fusion", float(value), event, evidence)
                    if phase in ("test", "stability") and self.operating_threshold is not None:
                        day = (start - self.schedule.origin) // DAY
                        key = (phase, day)
                        self.operating_counts[key] += value >= self.operating_threshold
                        if value >= self.operating_threshold:
                            self.operating_key_counts[key] += len(candidate.keys)
                if self.schedule.phase(start) in ("test", "stability"):
                    self.evaluate_robustness(start, candidates, feature_rows)
                self.evaluate_ablations(start, candidates, feature_rows)
            rankings.add_window(start, candidates)

    def evaluate_ablations(self, start, candidates, rows):
        if not self.ablations:
            return
        alternatives = {host: Candidate(keys=candidate.keys) for host, candidate in candidates.items()}
        for name, (model, kept) in self.ablations.items():
            values = model.predict([tuple(row[index] for index in kept) for row in rows])
            for (host, candidate), value in zip(candidates.items(), values):
                _, event, evidence = candidate.scores["fusion"]
                alternatives[host].update(name, float(value), event, evidence)
        self.ablation_rankings.add_window(start, alternatives)

    def evaluate_robustness(self, start, candidates, feature_rows):
        alternatives = {host: Candidate(keys=candidate.keys) for host, candidate in candidates.items()}
        for scenario in self.scenarios:
            data = [
                perturb(vector, FUSION_FEATURES, scenario, seed=self.settings.seed, start=start, host=host)
                for host, vector in zip(candidates, feature_rows)
            ]
            for (host, candidate), value in zip(candidates.items(), self.fusion_model.predict(data)):
                _, event, evidence = candidate.scores["fusion"]
                alternatives[host].update(scenario.name, float(value), event, evidence)
        self.stress_rankings.add_window(start, alternatives)


def score(connection, schedule, settings, labels, stream, work, telemetry, replay_scenario=None):
    rankings = Rankings(stream, schedule, settings.budgets)
    with (work / "episodes.jsonl").open("w", encoding="utf-8") as episode_stream:
        episodes = Episodes(Rankings(episode_stream, schedule, settings.budgets))
        return replay_scores(connection, schedule, settings, labels, rankings, episodes, work,
                             telemetry, replay_scenario)


def replay_scores(connection, schedule, settings, labels, rankings, episodes, work,
                  telemetry, replay_scenario):
    contexts = WindowContext(connection, telemetry, replay_scenario)
    models = ReplayModels(settings, schedule, work)
    current_window = None
    candidates = {}
    first_cut = schedule.model_cuts()[0]
    matched = set()
    processed = 0
    expiring = connection.execute(
        "SELECT time, account, source, destination FROM auth ORDER BY time, source_row",
    )
    custom_features = settings.formats.get("auth", SourceFormat()).features
    stream_rows = feature_stream(replay(connection, custom_features), schedule.origin, expiring)
    for time, block in groupby(stream_rows, lambda row: row[0].time):
        start = schedule.origin + ((time - schedule.origin) // WINDOW) * WINDOW
        if start != current_window:
            if current_window is not None:
                models.summarize(current_window, candidates, contexts, rankings)
                if current_window >= schedule.validation_start:
                    episodes.add_window(current_window, candidates)
            current_window = start
            candidates = {}
        models.advance(time)
        events = list(block)
        destinations = {}
        for event, _, _, _ in events:
            destinations.setdefault((event.source_account, event.source_host), set()).add(event.destination_host)
        for event, vector, baseline, evidence in events:
            processed += 1
            if processed % 5_000_000 == 0:
                print(f"Replay: {processed:,} authentications up to second {time}", flush=True)
            key = event.key
            is_reference = key in labels
            if is_reference:
                matched.add(key)
            models.update_training(event, vector, destinations[(event.source_account, event.source_host)])
            if time < first_cut:
                continue
            candidate = candidates.setdefault(event.destination_host, Candidate())
            candidate.count += 1
            if is_reference:
                candidate.keys.add(key)
            event_scores = {"rarity": baseline, "behavior": burst_score(evidence)}
            if models.forest_score is not None:
                event_scores["isolation_forest"] = models.forest_score(vector)
            if models.graph_model:
                improved = [name for name, value in event_scores.items()
                            if name not in candidate.scores or value > candidate.scores[name][0]]
                if improved:
                    witness = (models.graph.snapshot(event), event,
                               {**evidence, "graph_relations": models.graph.evidence(event)})
                    for name in improved:
                        candidate.graph[name] = witness
            for name, value in event_scores.items():
                candidate.update(name, value, event, evidence)
        for event, _, _, _ in events:
            models.graph.observe(event)
    if current_window is not None:
        models.summarize(current_window, candidates, contexts, rankings)
        if current_window >= schedule.validation_start:
            episodes.add_window(current_window, candidates)
        episodes.finish(current_window + WINDOW)
    models.select_fusion()
    rankings.flush()
    models.stress_rankings.flush()
    models.ablation_rankings.flush()
    write_json(work / "calibration.json", {
        "bins": ScoreCalibration.bins, "min_windows": ScoreCalibration.minimum,
        "frozen_at": schedule.test_start, "histograms": models.calibration.histograms,
    })
    coverage = rankings.coverage(labels, matched)
    episode_coverage = episodes.rankings.coverage(labels, matched)
    for row in episode_coverage:
        key = (row["phase"], row["detector"], row["budget"])
        delays = episodes.rankings.delays.get(key, [])
        row["median_detection_delay_seconds"] = median(delays) if delays else None
        row["reviewed_episodes"] = row.pop("reviewed_windows")
        row["recovered_episodes"] = row.pop("recovered_windows")
        del row["reference_windows"]
    budget = min(settings.budgets, key=lambda value: (abs(value - 50), value))
    available = {detector for _, detector in rankings.phase_stats}
    preference = ("rarity", "behavior", "priority", "isolation_forest", "graphsage", "fusion")
    validation = {
        row["detector"]: row for row in coverage
        if row["phase"] == "validation" and row["budget"] == budget and row["recovered"]
    }
    preferred = max(
        validation,
        key=lambda name: (validation[name]["recovered"], validation[name]["macro_day_coverage"],
                          -preference.index(name)),
        default="priority" if "priority" in available else "rarity",
    )
    with (work / "review_sample.jsonl").open("w", encoding="utf-8") as sample:
        for _, _, row in sorted(episodes.rankings.samples.get(preferred, []), reverse=True):
            sample.write(json.dumps(row, ensure_ascii=False) + "\n")
    test = {row["detector"]: row for row in coverage if row["phase"] == "test" and row["budget"] == budget}
    selected, baseline = test.get(preferred), test.get("rarity")
    if not selected or not baseline or selected["coverage"] is None:
        benchmark_status = "insufficient_test_labels"
    elif selected["recovered"] > baseline["recovered"]:
        benchmark_status = "higher_observed_coverage"
    else:
        benchmark_status = "baseline_matched_or_better"
    return {
        "fit_events": models.auth_sample.seen,
        "authentication_numeric_features": custom_features,
        "sample_rows": len(models.auth_sample.rows),
        "matched_label_keys": len(matched),
        "detectors": sorted({detector for _, detector in rankings.phase_stats}),
        "model_versions": models.versions,
        "fusion_selected_rounds": models.selected_rounds,
        "coverage": coverage,
        "episode_coverage": episode_coverage,
        "episodes": sum(episodes.ready.values()),
        "episode_workload": [
            {"detector": name, "episodes": count, "windows": sum(
                row["candidate_windows"] for row in rankings.days if row["detector"] == name
            )}
            for name, count in sorted(episodes.ready.items())
        ],
        "fusion_ablations": models.ablation_rankings.coverage(labels, matched),
        "benchmark": {"budget": budget, "preferred_detector": preferred, "status": benchmark_status,
                      "selection": "validation" if validation else "fallback"},
        "calibration": {"bins": ScoreCalibration.bins, "min_windows": ScoreCalibration.minimum,
                        "frozen_at": schedule.test_start,
                        "observations": {name: sum(values) for name, values in models.calibration.histograms.items()}},
        "daily_ranking": rankings.days,
        "operating_threshold": models.operating_threshold,
        "operating_replay": [
            {"phase": phase, "day": day, "emitted": int(count),
             "recovered": models.operating_key_counts[(phase, day)]}
            for (phase, day), count in sorted(models.operating_counts.items())
        ],
        "robustness": compare(coverage, models.stress_rankings.coverage(labels, matched)),
        "robustness_scope": "frozen_fusion_window_features",

    }


EVALUATION_VERSION = 4


def run(settings, sources, *, validate_only=False, scenario=None, control=None, run_id=None):
    started = perf_counter()
    settings.output_dir.mkdir(parents=True, exist_ok=True)
    data_dir, manifest = snapshot(settings, sources)
    run_id = run_id or uuid4().hex
    destination = settings.output_dir / run_id
    schedule = make_schedule(manifest["first"], manifest["last"], sources.profile, settings.interval)
    if settings.cutoffs:
        schedule = replace(schedule, **settings.cutoffs, default_lanl=False)
        limits = [schedule.origin, schedule.fit_start, schedule.validation_start, schedule.test_start]
        if schedule.test_end is not None:
            limits.append(schedule.test_end)
        if (limits != sorted(limits) or schedule.test_start <= schedule.validation_start
                or (schedule.test_end is not None and schedule.test_end <= schedule.test_start)
                or any((value - schedule.origin) % WINDOW for value in limits)):
            raise ValueError("Cutoffs must be ordered and aligned with the start of a window")
        first, second = schedule.fusion_start, schedule.fusion_second
        if ((second is not None and first is None)
                or (first is not None and not schedule.fit_start < first < schedule.validation_start)
                or (second is not None and not first < second < schedule.validation_start)
                or any((value - schedule.origin) % WINDOW for value in (first, second) if value is not None)):
            raise ValueError("Fusion cutoffs must be aligned and inside the fit period")
    telemetry = manifest["telemetry"]
    report = {
        **manifest,
        "run_id": run_id, "input_snapshot": data_dir.name,
        "status": "validated" if validate_only else "scored",
        "evaluation_version": EVALUATION_VERSION,
        # File names only: absolute paths would leak local details when a report is shared.
        "files": {role: path.name for role, path in sources.files.items()},
        "sha256": sources.digests,
        "settings": {
            "timestamp_format": settings.timestamp_format,
            "formats": {role: asdict(value) for role, value in settings.formats.items()},
            "null_values": list(settings.null_values),
            "seed": settings.seed, "trees": settings.trees,
            "sample_size": settings.sample_size, "reservoir_size": settings.reservoir_size,
            "budgets": list(settings.budgets), "profile": settings.profile,
            "fusion_min_positives": settings.fusion_min_positives,
            "boosting_rounds": settings.boosting_rounds,
        },
        "schedule": asdict(schedule),
        "runtime": {"snapshot_seconds": perf_counter() - started,
                    "snapshot_bytes": (data_dir / "events.sqlite").stat().st_size},
        "missing_telemetry": [role for role in ("proc", "dns", "flows") if role not in sources.files],
    }
    if control:
        # Reject incomparable inputs before running another full replay.
        compare_replays(control, {**report, "coverage": []})
    with TemporaryDirectory(prefix=".run-", dir=settings.output_dir) as temporary:
        work = Path(temporary)
        if not validate_only:
            with closing(sqlite3.connect(work / "scores.sqlite", uri=True)) as connection:
                connection.execute("ATTACH DATABASE ? AS normalized",
                                   ((data_dir / "events.sqlite").as_uri() + "?mode=ro",))
                if scenario:
                    report["replay_scenario"] = install_scenario(
                        connection, scenario, schedule, settings.seed, telemetry,
                    )
                labels = set(connection.execute("SELECT * FROM reference"))
                create_score_table(connection)
                if telemetry.get("proc", {}).get("accepted", 0):
                    print("Training and scoring process sequences", flush=True)
                    phase_start = perf_counter()
                    report["process_metrics"] = process_replay(connection, schedule, settings, work)
                    report["runtime"]["process_seconds"] = perf_counter() - phase_start
                print("Replaying authentications and building the daily ranking", flush=True)
                phase_start = perf_counter()
                with (work / "alerts.jsonl").open("w", encoding="utf-8") as stream:
                    report.update(score(connection, schedule, settings, labels, stream, work, telemetry,
                                        report.get("replay_scenario")))
                report["runtime"]["auth_replay_seconds"] = perf_counter() - phase_start
        # Intermediate per-window process scores are not part of the published run.
        (work / "scores.sqlite").unlink(missing_ok=True)
        if control:
            report["replay_comparison"] = compare_replays(control, report)
        report["runtime"]["total_seconds"] = perf_counter() - started
        write_json(work / "report.json", report)
        try:
            work.replace(destination)
        except OSError:
            if not (destination / "report.json").is_file():
                raise
    return destination
