"""Time-decayed typed account/host graph and a GraphSAGE-style relational link model."""
from collections import OrderedDict, defaultdict
from math import exp, log1p
from random import Random

import numpy as np

from .optimization import Adam, EarlyStopping, sigmoid

RELATIONS = (
    ("account", "source"), ("account", "destination"), ("source", "destination"),
    ("source", "account"), ("destination", "account"), ("destination", "source"),
)
DIMENSION = 3 + 2 * len(RELATIONS)


class TemporalGraph:
    def __init__(self, seed, *, horizon=86400, degree_cap=64):
        self.adjacency = defaultdict(dict)
        self.horizon = horizon
        self.degree_cap = degree_cap
        self.random = Random(seed)
        self.hosts = []
        self.known_hosts = set()
        self.query_time = None
        self.node_cache = {}
        self.neighborhood_cache = {}

    @staticmethod
    def nodes(account, source, destination):
        return {"account": ("account", account), "source": ("host", source),
                "destination": ("host", destination)}

    def observe(self, event):
        if event.result is None or event.result.casefold() != "success":
            return
        if event.orientation is None or event.orientation.casefold() != "logon":
            return
        nodes = self.nodes(event.source_account, event.source_host, event.destination_host)
        for host in (event.source_host, event.destination_host):
            if host not in self.known_hosts:
                self.known_hosts.add(host)
                self.hosts.append(host)
        for relation, (role, other_role) in enumerate(RELATIONS):
            node, neighbor = nodes[role], nodes[other_role]
            if node == neighbor:
                continue
            neighbors = self.adjacency[node].setdefault(relation, OrderedDict())
            time, count = neighbors.pop(neighbor, (0, 0))
            age = event.time - time
            count = count * exp(-age / self.horizon) if age < self.horizon else 0
            neighbors[neighbor] = (event.time, count + 1)
            if len(neighbors) > self.degree_cap:
                neighbors.popitem(last=False)

    def relations(self, node, time):
        for relation, neighbors in self.adjacency.get(node, {}).items():
            active = [
                (neighbor, last, count)
                for neighbor, (last, count) in reversed(neighbors.items())
                if time - self.horizon <= last < time
            ]
            if active:
                yield relation, active

    def features(self, node, time):
        self.prepare_query(time)
        if node in self.node_cache:
            return self.node_cache[node]
        values = np.zeros(DIMENSION, dtype=np.float32)
        values[0] = node[0] == "account"
        values[1] = node[0] == "host"
        for relation, neighbors in self.relations(node, time):
            values[2] = 1
            index = 3 + 2 * relation
            values[index] = log1p(len(neighbors))
            values[index + 1] = log1p(sum(count for _, _, count in neighbors))
        self.node_cache[node] = values
        return values

    def prepare_query(self, time):
        if self.query_time != time:
            self.query_time = time
            self.node_cache.clear()
            self.neighborhood_cache.clear()

    def neighborhood(self, node, time):
        self.prepare_query(time)
        if node in self.neighborhood_cache:
            return self.neighborhood_cache[node]
        center = self.features(node, time)
        channels = np.zeros((len(RELATIONS), DIMENSION), dtype=np.float32)
        for relation, neighbors in self.relations(node, time):
            total = 0.0
            for neighbor, last, count in neighbors[:8]:
                weight = log1p(count) * exp(-(time - last) / 21600)
                channels[relation] += weight * self.features(neighbor, time)
                total += weight
            channels[relation] /= total
        result = np.concatenate((center[None, :], channels), axis=0)
        self.neighborhood_cache[node] = result
        return result

    def snapshot(self, event, destination=None):
        nodes = self.nodes(event.source_account, event.source_host,
                           event.destination_host if destination is None else destination)
        return np.stack([self.neighborhood(node, event.time) for node in nodes.values()])

    def evidence(self, event):
        nodes = self.nodes(event.source_account, event.source_host, event.destination_host)
        result = []
        for role, node in nodes.items():
            for relation, neighbors in self.relations(node, event.time):
                for neighbor, last, count in neighbors[:2]:
                    result.append({
                        "node": node[1], "neighbor": neighbor[1], "role": role,
                        "relation": " → ".join(RELATIONS[relation]), "last_seen": last,
                        "decayed_support": round(count, 3),
                    })
        return result[:12]

    def contrast(self, excluded):
        if len(self.hosts) <= len(excluded) and self.known_hosts <= excluded:
            return None
        for _ in range(12):
            if not self.hosts:
                return None
            candidate = self.random.choice(self.hosts)
            if candidate not in excluded:
                return candidate
        return next((host for host in self.hosts if host not in excluded), None)


class GraphSAGE:
    """Relation-specific weighted neighborhood aggregation and a link decoder."""

    def __init__(self, seed, hidden=16):
        self.random = np.random.default_rng(seed)
        self.params = {
            "relations": self.weight((len(RELATIONS) + 1, DIMENSION, hidden), DIMENSION),
            "project": self.weight((hidden, hidden), hidden),
            "decoder": self.weight((3 * hidden, hidden), 3 * hidden),
            "output": self.weight((hidden, 1), hidden),
            "bias": np.zeros(1, dtype=np.float32),
        }

    def weight(self, shape, fan_in):
        return self.random.normal(0, fan_in ** -0.5, shape).astype(np.float32)

    def forward(self, graphs):
        p = self.params
        summed = np.einsum("bard,rdh->bah", graphs, p["relations"], optimize=True)
        hidden = np.maximum(0, summed)
        projected = np.maximum(0, hidden @ p["project"]) + hidden
        features = projected.reshape(len(graphs), -1)
        decoder = np.maximum(0, features @ p["decoder"])
        logits = (decoder @ p["output"] + p["bias"]).ravel()
        return logits, (hidden, projected, features, decoder)

    def loss_and_gradients(self, graphs, labels):
        logits, (hidden, projected, features, decoder) = self.forward(graphs)
        p = self.params
        gradient = ((sigmoid(logits) - labels) / len(labels))[:, None]
        ddecoder = (gradient @ p["output"].T) * (decoder > 0)
        dprojected = (ddecoder @ p["decoder"].T).reshape(projected.shape)
        dhidden_projected = dprojected * (projected > hidden)
        dhidden = (dprojected + dhidden_projected @ p["project"].T) * (hidden > 0)
        gradients = {
            "output": decoder.T @ gradient,
            "bias": gradient.sum(axis=0),
            "decoder": features.T @ ddecoder,
            "project": hidden.reshape(-1, hidden.shape[-1]).T
                       @ dhidden_projected.reshape(-1, hidden.shape[-1]),
            "relations": np.einsum("bard,bah->rdh", graphs, dhidden, optimize=True),
        }
        loss = np.logaddexp(0, logits) - labels * logits
        return float(loss.mean()), gradients

    def fit(self, examples, epochs=5, batch_size=64, validation=()):
        optimizer = Adam(self.params, 0.003)
        stop = EarlyStopping(self.params)
        for _ in range(epochs):
            order = self.random.permutation(len(examples))
            for start in range(0, len(order), batch_size):
                pairs = [examples[i] for i in order[start:start + batch_size]]
                graphs = np.stack([graph for pair in pairs for graph in pair])
                labels = np.tile([1.0, 0.0], len(pairs)).astype(np.float32)
                _, gradients = self.loss_and_gradients(graphs, labels)
                optimizer.update(gradients)
            if validation:
                total = 0.0
                for start in range(0, len(validation), batch_size):
                    batch = validation[start:start + batch_size]
                    graphs = np.stack([graph for pair in batch for graph in pair])
                    logits, _ = self.forward(graphs)
                    signs = np.tile([-1, 1], len(batch))
                    total += float(np.logaddexp(0, signs * logits).sum())
                if stop.observe(total / (2 * len(validation))):
                    break
        stop.restore()
        return stop.best if validation else None

    def scores(self, graphs):
        logits, _ = self.forward(np.stack(graphs))
        return np.logaddexp(0, -logits)

    def save(self, path):
        np.savez_compressed(path, **self.params)
