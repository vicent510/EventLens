"""Causal conversion of heterogeneous detector scores into percentiles of their recent history."""
from itertools import accumulate


class ScoreCalibration:
    """Bounded empirical score distributions for completed candidate windows."""

    bins = 1024
    minimum = 128

    def __init__(self):
        self.histograms = {}
        self.references = {}

    def index(self, score):
        return min(self.bins - 1, max(0, int(score * self.bins)))

    def percentile(self, channel, score):
        edges = self.references.get(channel)
        if edges is None:
            return None
        index = self.index(score)
        below = edges[index - 1] if index else 0
        # A midrank assigns equal weight to all scores in a quantized bin.
        return (below + 0.5 * (edges[index] - below)) / edges[-1]

    def observe_window(self, rows):
        changed = set()
        for row in rows:
            for channel, score in row.items():
                if channel not in self.histograms:
                    self.histograms[channel] = [0] * self.bins
                histogram = self.histograms[channel]
                histogram[self.index(score)] += 1
                changed.add(channel)
        for channel in changed:
            edges = tuple(accumulate(self.histograms[channel]))
            if edges[-1] >= self.minimum:
                self.references[channel] = edges
