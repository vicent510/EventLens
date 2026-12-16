"""Daily top-K rankings and budget-constrained recall.

``Rankings`` keeps, for each detector and (phase, day) period, a bounded min-heap with the
highest-scoring candidates. When the period closes it counts how many labelled keys fall
inside the first K positions for every review budget K. Ties are broken by insertion order,
which follows window end and destination host, so the ranking is fully deterministic.
"""
from collections import Counter
from dataclasses import asdict
from hashlib import blake2b
import heapq
import json

from .schedule import DAY, WINDOW


class Rankings:
    def __init__(self, stream, schedule, budgets):
        self.stream = stream
        self.schedule = schedule
        self.budgets = budgets
        self.current_period = None
        self.heaps = {}
        self.sequence = 0
        self.phase_stats = {}
        self.days = []
        self.window_counts = Counter()
        self.cutpoints = {}
        self.window_recovery = Counter()
        self.reviewed = Counter()
        self.delays = {}
        self.samples = {}

    def add_window(self, start, candidates):
        day = (start - self.schedule.origin) // DAY
        phase = self.schedule.phase(start)
        period = (phase, day)
        if period != self.current_period:
            self.flush()
            self.current_period = period
        for host, candidate in sorted(candidates.items()):
            self.sequence += 1
            for detector, (score, event, evidence) in candidate.scores.items():
                self.window_counts[detector] += 1
                heap = self.heaps.setdefault(detector, [])
                rank = (score, -self.sequence)
                item = (rank, (day, phase, start, host), event, evidence, candidate.keys)
                if len(heap) < self.budgets[-1]:
                    heapq.heappush(heap, item)
                elif rank > heap[0][0]:
                    heapq.heapreplace(heap, item)

    def flush(self):
        for detector, heap in self.heaps.items():
            phase, day = self.current_period
            recovered = Counter()
            recovered_windows = Counter()
            ordered = sorted(heap, reverse=True)
            for position, (rank, prefix, event, evidence, keys) in enumerate(
                ordered, start=1,
            ):
                day, phase, start, host = prefix
                stats = self.phase_stats.setdefault((phase, detector), Counter())
                for budget in self.budgets:
                    if position <= budget:
                        stats[budget] += len(keys)
                        recovered[budget] += len(keys)
                        recovered_windows[budget] += bool(keys)
                        self.reviewed[phase, detector, budget] += 1
                        if keys and "episode" in evidence:
                            delays = self.delays.setdefault((phase, detector, budget), [])
                            delays.extend(evidence["episode"]["available_at"] - key[0] for key in keys)
                if self.stream is not None:
                    row = {
                        "day": day, "phase": phase, "rank": position,
                        "destination_host": host, "window_start": start,
                        "window_end": evidence.get("episode", {}).get("last_window_end", start + WINDOW),
                        "detector": detector, "score": rank[0], "event": asdict(event), "evidence": evidence,
                    }
                    self.stream.write(json.dumps(row, ensure_ascii=False) + "\n")
                    if phase == "test" and not keys and "episode" in evidence:
                        episode = evidence["episode"]
                        identity = (episode["account"], episode["source_host"], start)
                        digest = blake2b(repr(identity).encode(), digest_size=8).digest()
                        sample = self.samples.setdefault(detector, [])
                        heapq.heappush(sample, (-int.from_bytes(digest), identity, row))
                        if len(sample) > 20:
                            heapq.heappop(sample)
            self.days.append({
                "day": day, "phase": phase, "detector": detector,
                "candidate_windows": self.window_counts[detector],
                "recovered_by_budget": dict(recovered),
                "recovered_windows_by_budget": dict(recovered_windows),
            })
            for budget in self.budgets:
                self.window_recovery[phase, detector, budget] += recovered_windows[budget]
            budget = min(self.budgets, key=lambda value: (abs(value - 50), value))
            if len(ordered) >= budget:
                self.cutpoints.setdefault(detector, []).append(ordered[budget - 1][0][0])
        self.heaps.clear()
        self.window_counts.clear()

    def coverage(self, labels, matched):
        references = Counter(self.schedule.phase(key[0]) for key in labels)
        eligible = Counter(self.schedule.phase(key[0]) for key in matched)
        reference_windows = Counter()
        by_day = Counter()
        for time, _, _, _ in labels:
            by_day[self.schedule.phase(time), (time - self.schedule.origin) // DAY] += 1
        matched_by_day = Counter(
            (self.schedule.phase(time), (time - self.schedule.origin) // DAY) for time, _, _, _ in matched
        )
        all_windows = {
            ((time - self.schedule.origin) // WINDOW, destination)
            for time, _, _, destination in labels
        }
        for slot, _ in all_windows:
            reference_windows[self.schedule.phase(self.schedule.origin + slot * WINDOW)] += 1
        detector_days = {(row["phase"], row["detector"], row["day"]): row for row in self.days}
        result = []
        periods = set(self.phase_stats)
        observed = {detector for _, detector in periods}
        periods.update((phase, detector) for phase in ("validation", "test", "stability")
                       if references[phase] for detector in observed)
        for phase, detector in sorted(periods):
            stats = self.phase_stats.get((phase, detector), Counter())
            labelled_days = [(day, count) for (period, day), count in by_day.items() if period == phase]
            matched_days = [(day, count) for (period, day), count in matched_by_day.items() if period == phase]
            for budget in self.budgets:
                # A reviewer picking `budget` candidates uniformly at random each day finds a
                # matched key with probability min(1, budget / candidates of that day).
                random_expected = sum(
                    count * min(1.0, budget / candidates) if (candidates := detector_days.get(
                        (phase, detector, day), {}).get("candidate_windows", 0)) else 0.0
                    for day, count in matched_days
                )
                recalls = [
                    detector_days.get((phase, detector, day), {}).get("recovered_by_budget", {}).get(budget, 0) / count
                    for day, count in labelled_days
                ]
                result.append({
                    "phase": phase, "detector": detector, "budget": budget,
                    "recovered": stats[budget], "reference_keys": references[phase],
                    "matched_keys": eligible[phase],
                    "coverage": stats[budget] / references[phase] if references[phase] else None,
                    "coverage_given_match": stats[budget] / eligible[phase] if eligible[phase] else None,
                    "macro_day_coverage": sum(recalls) / len(recalls) if recalls else None,
                    "reference_windows": reference_windows[phase],
                    "recovered_windows": self.window_recovery[phase, detector, budget],
                    "reviewed_windows": self.reviewed[phase, detector, budget],
                    "random_expected_recovered": round(random_expected, 3),
                })
        return result
