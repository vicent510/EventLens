"""A candidate is one destination host in one 5-minute window, with the best score per detector."""
from dataclasses import dataclass, field


@dataclass
class Candidate:
    scores: dict = field(default_factory=dict)
    keys: set = field(default_factory=set)
    graph: dict = field(default_factory=dict)
    count: int = 0

    def update(self, detector, score, event, evidence):
        current = self.scores.get(detector)
        if current is None or score > current[0]:
            self.scores[detector] = score, event, evidence

