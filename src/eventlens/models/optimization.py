"""Numerically stable activations, Adam with decoupled weight decay, early stopping and temporal holdout."""
import numpy as np


def sigmoid(values):
    return 1 / (1 + np.exp(-np.clip(values, -60, 60)))


def log_softmax(values):
    shifted = values - values.max(axis=-1, keepdims=True)
    return shifted - np.log(np.exp(shifted).sum(axis=-1, keepdims=True))


class Adam:
    def __init__(self, parameters, rate, decay=1e-4):
        self.parameters = parameters
        self.rate = rate
        self.decay = decay
        self.first = {name: np.zeros_like(value) for name, value in parameters.items()}
        self.second = {name: np.zeros_like(value) for name, value in parameters.items()}
        self.step = 0

    def update(self, gradients):
        self.step += 1
        norm = np.sqrt(sum(np.sum(np.square(grad)) for grad in gradients.values()))
        scale = 1 / max(1.0, float(norm))
        for name, gradient in gradients.items():
            gradient = gradient * scale
            first, second = self.first[name], self.second[name]
            first *= 0.9
            first += 0.1 * gradient
            second *= 0.999
            second += 0.001 * np.square(gradient)
            estimate = first / (1 - 0.9 ** self.step)
            variance = second / (1 - 0.999 ** self.step)
            value = self.parameters[name]
            value *= 1 - self.rate * self.decay
            value -= self.rate * estimate / (np.sqrt(variance) + 1e-8)


class EarlyStopping:
    def __init__(self, parameters, patience=2):
        self.parameters = parameters
        self.patience = patience
        self.pending = 0
        self.best = float("inf")
        self.snapshot = None

    def observe(self, loss):
        if loss < self.best - 1e-5:
            self.best = loss
            self.snapshot = {name: value.copy() for name, value in self.parameters.items()}
            self.pending = 0
        else:
            self.pending += 1
        return self.pending >= self.patience

    def restore(self):
        if self.snapshot is not None:
            for name, value in self.snapshot.items():
                self.parameters[name][...] = value


def temporal_holdout(rows):
    ordered = sorted(rows, key=lambda row: row[0])
    if len(ordered) < 16:
        return [row for _, row in ordered], []
    boundary = ordered[min(len(ordered) - 1, len(ordered) * 85 // 100)][0]
    fit = [row for time, row in ordered if time < boundary]
    validation = [row for time, row in ordered if time >= boundary]
    if len(fit) < 8:
        return [row for _, row in ordered], []
    return fit, validation
