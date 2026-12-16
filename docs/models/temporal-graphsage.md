# C · Lateral movement with a temporal GraphSAGE-style model

**Question.** Given the relationships observed in the last 24 hours, is it plausible that this
account, coming from this source host, connects to this destination?
**Scored unit.** One authentication (account, source, destination).
**Code.** [`src/eventlens/models/graph.py`](../../src/eventlens/models/graph.py)

## Why a graph

Rarity and Isolation Forest look at one event and a few counters. Lateral movement is relational:
an account that suddenly reaches a host *outside its usual neighbourhood*, through a source that
never talked to that part of the network, is suspicious even if each individual counter looks
ordinary. GraphSAGE (Hamilton, Ying & Leskovec, 2017) learns **inductive** node representations by
aggregating neighbour features, so it works for hosts and accounts that did not exist at training
time, which is essential in a network that changes every day.

## The temporal graph

* **Nodes** are accounts and hosts (separate identifier spaces).
* **Edges.** Only successful `LogOn` authentications create edges, because a ticket request or a
  failure is not evidence of an established relationship. Each authentication updates three
  directed relations and their three reverses, each with its own parameters:
  account → source, account → destination, source → destination, and back.
* **Time.** Every edge keeps its last-seen time and a decayed support count
  `count ← count·exp(−Δt/86400) + 1`. Only edges seen in `[t − 24 h, t)` are visible to a query
  at `t`. Each node keeps at most 64 neighbours per relation (least recently seen evicted), which
  bounds memory on hub nodes such as domain controllers.
* **Causality.** All authentications of second `t` are scored before any of them is added to the
  graph; a test asserts that an edge is invisible in its own second.

## Node features and aggregation

Each node has a 15-value descriptor: node type (2), a "has recent relations" flag, and for each of
the 6 relations `log1p(number of neighbours)` and `log1p(total decayed support)`.

For a query at `t` the neighbourhood of a node is a `7 × 15` tensor: its own descriptor plus, for
each relation `r`, the weighted mean of up to 8 most recent neighbours,

```math
m_r = \frac{\sum_u w_u\, x_u}{\sum_u w_u}, \qquad w_u = \log(1 + \text{support}_u)\, e^{-(t - \text{last}_u)/21600}
```

Empty relations stay at zero. Node descriptors and neighbourhoods are cached per query second.

## Model

| Block | Shape | Operation |
| --- | --- | --- |
| Relational aggregation | 7 channels × 15 → 16 | `h = ReLU(Σ_r m_r W_r)`, one matrix per relation plus one for the node itself |
| Residual projection | 16 → 16 | `h' = ReLU(h W_p) + h` |
| Link decoder | 3 × 16 → 16 → 1 | concatenation of account, source and destination embeddings, ReLU, logit |

This is a one-hop, relation-typed GraphSAGE-mean aggregator (close to an R-GCN layer) with a
residual MLP and a link-prediction head. The forward pass is batched with `einsum` over
`(batch, role, channel, feature)`.

**Score.** `softplus(−logit) = −log σ(logit)`: the surprise of the observed link under the model.

## Training: contrastive link prediction

During the fit period a reservoir stores pairs of graph snapshots: the observed
`(account, source, destination)` and the same account and source with a **contrast destination**,
a host already known to the graph and not contacted by that account and source in the same second
(so a true positive of the same block is never used as a negative). The loss is binary
cross-entropy, observed = 1 and contrast = 0, minimised with Adam (lr 3e‑3, weight decay 1e‑4,
gradient clipping) for up to 5 epochs with early stopping on the last 15 % of the reservoir in
time. The model is retrained from scratch at every chronological cut.

## Backpropagation, by hand

`GraphSAGE.loss_and_gradients` derives every gradient explicitly:

```text
δlogit      = (σ(logit) − y) / batch
δdecoder    = δlogit · Woutᵀ ⊙ 1[decoder > 0]
δprojected  = δdecoder · Wdecᵀ  (reshaped to roles)
δh          = δprojected + (δprojected ⊙ 1[h' > h]) · Wpᵀ     (residual + ReLU branch)
δh          = δh ⊙ 1[h > 0]
δW_r        = Σ_batch,role  m_r ⊗ δh                          (einsum "bard,bah->rdh")
```

## Verification

`tests/test_models.py::test_graph_gradient_and_snapshot` checks that an edge is not visible in
its own second but is one second later, that relations of a new destination are empty, and
compares the analytical gradient of the decoder with a finite difference.

## Limitations

The model is deliberately small (hidden size 16, one hop) so that it trains in seconds on a CPU
inside the replay. A second hop, attention over neighbours or learned temporal encodings would be
natural extensions; the contrastive objective and the causal graph would stay the same.
