"""Group candidate windows into investigation episodes per (detector, account, source host)."""
from collections import Counter
from dataclasses import dataclass, field
import heapq

from .candidates import Candidate


@dataclass
class Episode:
    first: int
    end: int
    witness: tuple
    keys: set = field(default_factory=set)
    timeline: list = field(default_factory=list)
    destinations: set = field(default_factory=set)
    windows: int = 0


class Episodes:
    """Group ranked units before applying the daily budget."""

    window = 300
    gap = 600
    maximum_span = 3600

    def __init__(self, rankings):
        self.rankings = rankings
        self.period = None
        self.active = {}
        self.deadlines = []
        self.ready = Counter()

    def close(self, key, closed_at):
        episode = self.active.pop(key)
        detector, account, source = key
        score, event, evidence = episode.witness
        detail = {
            "account": account, "source_host": source, "first_window": episode.first,
            "last_window_end": episode.end, "available_at": closed_at,
            "destinations": sorted(episode.destinations), "windows": episode.windows,
            "timeline": episode.timeline,
        }
        candidate = Candidate(keys=episode.keys)
        candidate.update(detector, score, event, {**evidence, "episode": detail})
        self.rankings.add_window(episode.first, {event.destination_host: candidate})
        self.ready[detector] += 1

    def deadline(self, episode):
        return min(episode.end + self.gap, episode.first + self.maximum_span)

    def expire(self, time):
        while self.deadlines and self.deadlines[0][0] <= time:
            deadline, key = heapq.heappop(self.deadlines)
            episode = self.active.get(key)
            if episode is not None and deadline == self.deadline(episode):
                self.close(key, deadline)

    def add_window(self, start, candidates):
        schedule = self.rankings.schedule
        day = (start - schedule.origin) // 86400
        period = (schedule.phase(start), day)
        if self.period is not None and period != self.period:
            self.finish()
        self.period = period
        self.expire(start)
        for host, candidate in sorted(candidates.items()):
            for detector, alert in candidate.scores.items():
                score, event, _ = alert
                key = (detector, event.source_account, event.source_host)
                episode = self.active.get(key)
                if episode is None:
                    episode = self.active[key] = Episode(start, start + self.window, alert)
                was_new_window = not episode.timeline or episode.timeline[-1]["start"] != start
                if was_new_window:
                    episode.timeline.append({"start": start, "count": 0, "witnesses": []})
                entry = episode.timeline[-1]
                entry["count"] += 1
                if len(entry["witnesses"]) < 8:
                    entry["witnesses"].append({"destination": host, "time": event.time,
                                                "row": event.row_number, "result": event.result})
                episode.end = start + self.window
                episode.windows += 1
                episode.destinations.add(host)
                episode.keys.update(candidate.keys)
                if score > episode.witness[0]:
                    episode.witness = alert
                if was_new_window:
                    heapq.heappush(self.deadlines, (self.deadline(episode), key))

    def finish(self, observed_end=None):
        if self.period is None:
            return
        phase, day = self.period
        schedule = self.rankings.schedule
        limit = schedule.origin + (day + 1) * 86400
        phase_end = {"validation": schedule.test_start, "test": schedule.test_end}.get(phase)
        if phase_end is not None:
            limit = min(limit, phase_end)
        if observed_end is not None:
            limit = min(limit, observed_end)
        for key, episode in sorted(self.active.items()):
            self.close(key, min(limit, self.deadline(episode)))
        self.deadlines.clear()
        self.rankings.flush()
