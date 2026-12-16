"""Second-order histogram gradient boosting with learned routing of missing values."""
from dataclasses import asdict, dataclass
import json

import numpy as np

from .optimization import sigmoid


@dataclass
class Node:
    value: float
    feature: int | None = None
    threshold: float | None = None
    missing_left: bool = True
    left: "Node | None" = None
    right: "Node | None" = None


class HistogramBooster:
    def __init__(self, *, rounds=40, depth=3, bins=32, rate=0.1, min_leaf=8, penalty=1.0):
        self.rounds = rounds
        self.depth = depth
        self.bins = bins
        self.rate = rate
        self.min_leaf = min_leaf
        self.penalty = penalty
        self.trees = []
        self.base = 0.0

    def _gain(self, gradient, hessian):
        return gradient ** 2 / (hessian + self.penalty)

    def _tree(self, x, grad, hess, rows, depth):
        total_g, total_h = float(grad[rows].sum()), float(hess[rows].sum())
        node = Node(-total_g / (total_h + self.penalty))
        if depth == 0 or len(rows) < 2 * self.min_leaf:
            return node
        best_gain = 1e-10
        best = None
        for feature, edges in enumerate(self.edges):
            bins = x[rows, feature]
            missing = bins == 0
            missing_count = np.count_nonzero(missing)
            if self.min_leaf <= missing_count <= len(rows) - self.min_leaf:
                missing_g = float(grad[rows[missing]].sum())
                missing_h = float(hess[rows[missing]].sum())
                gain = (self._gain(missing_g, missing_h)
                        + self._gain(total_g - missing_g, max(0, total_h - missing_h))
                        - self._gain(total_g, total_h))
                if gain > best_gain:
                    best_gain, best = gain, (feature, None, True)
            if not len(edges):
                continue
            count = np.bincount(bins, minlength=len(edges) + 2)
            grad_bins = np.bincount(bins, weights=grad[rows], minlength=len(count))
            hess_bins = np.bincount(bins, weights=hess[rows], minlength=len(count))
            for missing_left in (True, False):
                offset = 0 if missing_left else 1
                counts = count[offset:-1].cumsum()
                gradients = grad_bins[offset:-1].cumsum()
                hessians = hess_bins[offset:-1].cumsum()
                gains = (self._gain(gradients, hessians)
                         + self._gain(total_g - gradients, np.maximum(0, total_h - hessians))
                         - self._gain(total_g, total_h))
                if missing_left:
                    gains = gains[1:]
                    counts = counts[1:]
                gains[(counts < self.min_leaf) | (len(rows) - counts < self.min_leaf)] = -np.inf
                cut = int(gains.argmax())
                if gains[cut] > best_gain:
                    best_gain = gains[cut]
                    best = feature, cut, missing_left
        if best is None:
            return node
        feature, cut, missing_left = best
        values = x[rows, feature]
        left = values == 0 if cut is None else np.where(values == 0, missing_left, values <= cut + 1)
        node.feature = feature
        node.threshold = None if cut is None else float(self.edges[feature][cut])
        node.missing_left = missing_left
        node.left = self._tree(x, grad, hess, rows[left], depth - 1)
        node.right = self._tree(x, grad, hess, rows[~left], depth - 1)
        return node

    @staticmethod
    def _add_prediction(node, x, indexes, out, rate):
        if node.feature is None:
            out[indexes] += rate * node.value
            return
        values = x[indexes, node.feature]
        left = np.isnan(values) if node.threshold is None else np.where(
            np.isnan(values), node.missing_left, values < node.threshold,
        )
        HistogramBooster._add_prediction(node.left, x, indexes[left], out, rate)
        HistogramBooster._add_prediction(node.right, x, indexes[~left], out, rate)

    def fit(self, x, labels):
        x = np.asarray(x, dtype=np.float64)
        labels = np.asarray(labels, dtype=np.float64)
        self.trees.clear()
        if len(x) != len(labels) or not np.any(labels == 1) or not np.any(labels == 0):
            raise ValueError("Boosting needs both positive and contrast windows")
        weights = np.where(labels == 1, 0.5 / labels.sum(), 0.5 / (len(labels) - labels.sum())) * len(labels)
        self.edges = []
        discretized = np.zeros(x.shape, dtype=np.int16)
        for column, values in enumerate(x.T):
            finite = values[np.isfinite(values)]
            quantiles = np.linspace(0, 1, self.bins + 1)[1:-1]
            edges = np.unique(np.quantile(finite, quantiles)) if len(finite) else np.array([])
            edges = edges[edges > finite.min()] if len(finite) else edges
            self.edges.append(edges)
            discretized[:, column] = np.where(np.isnan(values), 0, 1 + np.searchsorted(edges, values, side="right"))
        rows = np.arange(len(labels))
        margin = np.full(len(rows), self.base)
        for _ in range(self.rounds):
            predicted = sigmoid(margin)
            root = self._tree(discretized, (predicted - labels) * weights,
                              predicted * (1 - predicted) * weights, rows, self.depth)
            self.trees.append(root)
            self._add_prediction(root, x, rows, margin, self.rate)

    def predict_prefixes(self, x, rounds):
        x = np.asarray(x, dtype=np.float64)
        margin = np.full(len(x), self.base)
        rows = np.arange(len(x))
        checkpoints = set(rounds)
        last = max(checkpoints)
        results = {}
        for index, tree in enumerate(self.trees, start=1):
            self._add_prediction(tree, x, rows, margin, self.rate)
            if index in checkpoints:
                results[index] = margin.copy()
            if index == last:
                break
        return results

    def predict(self, x, rounds=None):
        length = len(self.trees) if rounds is None else rounds
        return self.predict_prefixes(x, (length,))[length]

    def save(self, path, feature_names):
        path.write_text(json.dumps({
            "schema_version": 1, "features": feature_names, "rate": self.rate,
            "base": self.base, "trees": [asdict(tree) for tree in self.trees],
        }), encoding="utf-8")
