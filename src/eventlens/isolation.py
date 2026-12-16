"""Isolation Forest (Liu, Ting and Zhou, 2008) and reservoir sampling, in pure Python."""
from dataclasses import dataclass
from math import ceil, log2
from random import Random

Vector = tuple[float, ...]


def expected_paths(max_size):
    corrections = [0.0, 0.0]
    harmonic = 0.0
    for size in range(2, max_size + 1):
        harmonic += 1 / (size - 1)
        corrections.append(2 * harmonic - 2 * (size - 1) / size)
    return tuple(corrections[:max_size + 1])


@dataclass(frozen=True, slots=True)
class Leaf:
    size: int


@dataclass(frozen=True, slots=True)
class Split:
    column: int
    threshold: float
    left: "Split | Leaf"
    right: "Split | Leaf"


def build_tree(rows, remaining_depth, random):
    if remaining_depth == 0 or len(rows) < 2:
        return Leaf(len(rows))
    columns = list(range(len(rows[0])))
    random.shuffle(columns)
    for column in columns:
        values = [row[column] for row in rows]
        low, high = min(values), max(values)
        if low == high:
            continue
        threshold = random.uniform(low, high)
        if threshold <= low:
            threshold = high
        left = [row for row in rows if row[column] < threshold]
        right = [row for row in rows if row[column] >= threshold]
        return Split(column, threshold,
                     build_tree(left, remaining_depth - 1, random),
                     build_tree(right, remaining_depth - 1, random))
    return Leaf(len(rows))


class Reservoir:
    def __init__(self, capacity, seed):
        self.capacity = capacity
        self.random = Random(seed)
        self.seen = 0
        self.rows: list[Vector] = []

    def add(self, row):
        index = self.slot()
        if index is not None:
            self.store(index, row)

    def slot(self):
        self.seen += 1
        if len(self.rows) < self.capacity:
            return len(self.rows)
        index = self.random.randrange(self.seen)
        return index if index < self.capacity else None

    def store(self, index, row):
        if index == len(self.rows):
            self.rows.append(row)
        else:
            self.rows[index] = row


class IsolationForest:
    def __init__(self, rows, *, trees, sample_size, seed):
        self.sample_size = min(sample_size, len(rows))
        if self.sample_size < 2:
            raise ValueError("The forest needs at least two vectors")
        random = Random(seed)
        depth = ceil(log2(self.sample_size))
        self.trees = tuple(
            build_tree(random.sample(rows, self.sample_size), depth, random)
            for _ in range(trees)
        )
        self.corrections = expected_paths(self.sample_size)

    def score(self, row):
        total = 0.0
        for node in self.trees:
            depth = 0
            while isinstance(node, Split):
                node = node.left if row[node.column] < node.threshold else node.right
                depth += 1
            total += depth + self.corrections[node.size]
        return 2 ** (-total / (len(self.trees) * self.corrections[self.sample_size]))
