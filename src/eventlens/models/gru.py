"""GRU next-process model with hand-written backpropagation through time."""
from collections import Counter

import numpy as np

from .optimization import Adam, EarlyStopping, log_softmax, sigmoid


class ProcessGRU:
    """Predicts a process token using only earlier batches from its host."""

    def __init__(self, vocabulary, seed, embedding=16, hidden=32, steps=16, bag_size=8):
        self.vocabulary = {token: index for index, token in enumerate(vocabulary, 2)}
        self.steps = steps
        self.hidden = hidden
        self.bag_size = bag_size
        self.random = np.random.default_rng(seed)
        size = len(vocabulary) + 2
        self.params = {
            "embedding": self.matrix(size, embedding),
            "output": self.matrix(hidden, size - 1),
            "bias": np.zeros(size - 1, dtype=np.float32),
        }
        for gate in ("r", "z", "n"):
            self.params[f"x_{gate}"] = self.matrix(embedding + 1, hidden)
            self.params[f"h_{gate}"] = self.matrix(hidden, hidden)
            self.params[f"b_{gate}"] = np.zeros(hidden, dtype=np.float32)

    @classmethod
    def from_examples(cls, examples, seed, max_vocab=256):
        counts = Counter(token for _, token in examples)
        vocabulary = sorted(counts, key=lambda token: (-counts[token], token))[:max_vocab]
        return cls(vocabulary, seed)

    def matrix(self, rows, columns):
        return self.random.normal(0, rows ** -0.5, (rows, columns)).astype(np.float32)

    def encode(self, sequences):
        ids = np.zeros((len(sequences), self.steps, self.bag_size), dtype=np.int32)
        delays = np.zeros(ids.shape[:2], dtype=np.float32)
        for row, sequence in enumerate(sequences):
            first_column = self.steps - min(self.steps, len(sequence))
            for column, (tokens, delay) in enumerate(sequence[-self.steps:], first_column):
                bag = (tokens,) if isinstance(tokens, str) else tokens[:self.bag_size]
                ids[row, column, :len(bag)] = [self.vocabulary.get(token, 1) for token in bag]
                delays[row, column] = np.log1p(delay) / 10
        return ids, delays

    def forward(self, ids, delays):
        p = self.params
        state = np.zeros((len(ids), self.hidden), dtype=np.float32)
        tape = []
        for i in range(ids.shape[1]):
            tokens = ids[:, i]
            members = tokens != 0
            counts = members.sum(axis=1, keepdims=True)
            mask = counts > 0
            weights = members / np.maximum(1, counts)
            embedded = np.einsum("bkh,bk->bh", p["embedding"][tokens], weights).astype(np.float32)
            x = np.concatenate((embedded, delays[:, i, None]), axis=1)
            reset = sigmoid(x @ p["x_r"] + state @ p["h_r"] + p["b_r"])
            update = sigmoid(x @ p["x_z"] + state @ p["h_z"] + p["b_z"])
            candidate = np.tanh(x @ p["x_n"] + (reset * state) @ p["h_n"] + p["b_n"])
            tape.append((tokens, weights, mask, x, state, reset, update, candidate))
            state = np.where(mask, update * state + (1 - update) * candidate, state)
        return log_softmax(state @ p["output"] + p["bias"]), state, tape

    def loss_and_gradients(self, examples):
        ids, delays = self.encode([sequence for sequence, _ in examples])
        labels = np.array([self.vocabulary.get(token, 1) - 1 for _, token in examples])
        log_prob, state, tape = self.forward(ids, delays)
        rows = np.arange(len(examples))
        dlogits = np.exp(log_prob)
        dlogits[rows, labels] -= 1
        dlogits /= len(examples)
        p = self.params
        gradients = {name: np.zeros_like(value) for name, value in p.items()}
        gradients["output"] = state.T @ dlogits
        gradients["bias"] = dlogits.sum(axis=0)
        dh = dlogits @ p["output"].T
        for tokens, weights, mask, x, previous, reset, update, candidate in reversed(tape):
            active = dh * mask
            dn = active * (1 - update) * (1 - candidate ** 2)
            dz = active * (previous - candidate) * update * (1 - update)
            drh = dn @ p["h_n"].T
            dr = drh * previous * reset * (1 - reset)
            dx = np.zeros_like(x)
            for gate, derivative, recurrent in (
                ("n", dn, reset * previous), ("r", dr, previous), ("z", dz, previous),
            ):
                gradients[f"x_{gate}"] += x.T @ derivative
                gradients[f"h_{gate}"] += recurrent.T @ derivative
                gradients[f"b_{gate}"] += derivative.sum(axis=0)
                dx += derivative @ p[f"x_{gate}"].T
            np.add.at(gradients["embedding"], tokens, dx[:, None, :-1] * weights[:, :, None])
            dh = (dh * ~mask + active * update + drh * reset
                  + dr @ p["h_r"].T + dz @ p["h_z"].T)
        return float(-log_prob[rows, labels].mean()), gradients

    def fit(self, examples, epochs=5, batch_size=64, validation=()):
        optimizer = Adam(self.params, 0.004)
        stop = EarlyStopping(self.params)
        for _ in range(epochs):
            # Keep order of events out of the optimizer without changing their contexts.
            order = self.random.permutation(len(examples))
            for start in range(0, len(order), batch_size):
                batch = [examples[i] for i in order[start:start + batch_size]]
                _, gradients = self.loss_and_gradients(batch)
                optimizer.update(gradients)
            if validation:
                total = 0.0
                for start in range(0, len(validation), batch_size):
                    total += sum(loss for loss, _, _ in self.predictions(validation[start:start + batch_size]))
                if stop.observe(total / len(validation)):
                    break
        stop.restore()
        return stop.best if validation else None

    def predictions(self, examples):
        ids, delays = self.encode([sequence for sequence, _ in examples])
        probabilities, _, _ = self.forward(ids, delays)
        for row, (_, token) in zip(probabilities, examples):
            label = self.vocabulary.get(token, 1) - 1
            yield float(-row[label]), bool(row[label] == row.max()), label == 0

    def save(self, path):
        tokens = np.array(list(self.vocabulary), dtype=str)
        np.savez_compressed(path, tokens=tokens, steps=self.steps, bag_size=self.bag_size, **self.params)
