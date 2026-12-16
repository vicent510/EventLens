# A · Isolation Forest for anomalous authentications

**Question.** Is this authentication unusual for its account, source and destination, given
everything observable before it?
**Scored unit.** One authentication. **Code.** [`src/eventlens/isolation.py`](../../src/eventlens/isolation.py)

## Idea

Isolation Forest (Liu, Ting & Zhou, 2008) does not model what is normal; it measures how easy a
point is to *isolate*. Random axis-parallel cuts separate rare points in a few steps, while
points in dense regions need many. Averaged over many random trees, a short path length means
an anomaly. It needs no labels, it scales linearly and it is robust to irrelevant dimensions,
which makes it a good first unsupervised detector on a mixed vector of counts, flags and
one-hot categories.

## Algorithm as implemented

**Training sample.** During the fit period every authentication vector enters a reservoir
sampler (`Reservoir`, Algorithm R, capacity `reservoir_size = 4096`), giving a uniform sample
of an unbounded stream in constant memory. Each tree draws `ψ = 256` rows without replacement
from that reservoir.

**Tree construction** (`build_tree`):

1. Shuffle the columns and pick the first one that is not constant in the node.
2. Draw a threshold uniformly in `[min, max)` of that column; split into `x < threshold` and
   `x ≥ threshold`.
3. Stop at a single row, when every column is constant, or at depth `ceil(log2 ψ)`; a leaf
   stores its size.

**Path length correction.** A leaf that still holds `n` rows stands for a subtree that was not
built. Its expected extra depth is the average path length of an unsuccessful search in a
binary search tree:

```math
c(n) = 2H(n-1) - \frac{2(n-1)}{n}, \qquad H(k) = \sum_{i=1}^{k} \frac{1}{i}, \qquad c(0)=c(1)=0
```

`expected_paths` precomputes `c(n)` for every possible leaf size with an exact harmonic sum.

**Score.** With `h_t(x)` the depth reached in tree `t` plus `c(size of the leaf)`:

```math
s(x) = 2^{-\frac{\mathbb{E}_t[h_t(x)]}{c(\psi)}}
```

`s → 1` means very easy to isolate, `s ≈ 0.5` means average and `s → 0` means deep in a dense
region. Scores are memoised (`lru_cache`), because identical vectors are frequent in
authentication logs.

## Retraining schedule

The forest is rebuilt at every chronological cut from the reservoir of the fit period seen so
far (an expanding window), with `trees = 128` by default. Each version is saved as JSON
(`isolation_forest_<cut>.json`), with every split, so any score can be audited offline.

## From event scores to windows

Each candidate window keeps the maximum forest score among its authentications and that
authentication as evidence. Before entering the fusion model or the combined priority, the raw
score is converted to a percentile by the causal calibration described in
[evaluation](../evaluation.md#causal-calibration).

## Verification

`tests/test_authentication.py::test_isolation_paths_and_scores` checks:

* `c(2) = 1` and the harmonic implementation of `c(n)`;
* on 31 identical points and one outlier, the outlier gets a strictly higher score;
* two forests with the same seed give bit-identical scores.

## Design notes

* Thresholds are uniform in the *transformed* range. Counts enter as `log1p` so that a jump from
  1 to 10 is as separable as one from 100 to 1000, which matches how analysts reason about
  activity.
* One-hot categories with dedicated *missing* and *unknown* positions let the forest isolate,
  for example, NTLM network logons from a workstation that normally only uses Kerberos.
* Isolation Forest is a *rarity* detector. Legitimate but rare behaviour (an administrator's
  first visit to a server) also isolates quickly. This is why it is one signal among several and
  not the final ranking.
