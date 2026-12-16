# D · Telemetry fusion with from-scratch gradient boosting

**Question.** Which host and 5-minute window should an analyst look at first?
**Scored unit.** Candidate `(destination host, window)`.
**Code.** [`src/eventlens/models/boosting.py`](../../src/eventlens/models/boosting.py),
`ReplayModels` in [`src/eventlens/pipeline.py`](../../src/eventlens/pipeline.py)

## Input vector (24 features)

| Group | Features |
| --- | --- |
| Authentication | `log1p` authentications in the window, rarity level, recent destinations, source fan-out, destination fan-in, destination distinct accounts, `log1p` recency |
| Base detectors | raw Isolation Forest, GraphSAGE and burst scores, and their causal percentiles |
| Processes (GRU) | starts scored, max and mean surprise, OOV rate on the destination |
| DNS | queries and distinct resolved hosts of the destination |
| Flows | outgoing/incoming counts and bytes, distinct peers of the destination |

Missing values stay `NaN`: the booster learns where they should go. Identifiers, dates and
anything derived from labels are never features.

## Learning with partial labels

Known positive windows are rare and the rest are *unlabelled*, not *negative*. The booster is
trained on all known positive windows and a reservoir sample of unlabelled windows, with class
weights that give both groups the same total weight (`0.5 / n_pos` and `0.5 / n_unl`, rescaled to
the sample size). The output is used as a relative priority, not as a calibrated probability.

## Algorithm

Logistic loss with predictions `q_i = σ(F(x_i))` gives first and second derivatives

```math
g_i = w_i (q_i - y_i), \qquad h_i = w_i\, q_i (1 - q_i)
```

**Binning.** Each feature is discretised once into at most 32 quantile bins of the training data
(duplicated edges collapse). Bin 0 is reserved for missing values.

**Split search.** For each node, gradient and hessian histograms are built with `np.bincount`,
then a cumulative sum sweeps every threshold in O(bins). For each threshold the missing bin is
tried on **both** sides, and a pure *missing vs. present* split is also evaluated. The gain of a
split is

```math
\text{gain} = \frac{G_L^2}{H_L + \lambda} + \frac{G_R^2}{H_R + \lambda} - \frac{(G_L + G_R)^2}{H_L + H_R + \lambda}
```

with `λ = 1`, at least 8 rows per leaf and depth 3. **Leaf values** are the Newton step
`−G / (H + λ)`, shrunk by a learning rate of 0.1. Prediction routes raw values through the stored
thresholds (`x < threshold`) and sends `NaN` in the learned direction, exactly matching the
binned training rule.

This is the same second-order formulation as XGBoost and LightGBM (histogram split finding,
learned default direction for missing values), written in about 150 lines of NumPy.

## Stacking without leakage: forward-chained out-of-sample scores

If the booster were trained on base-model scores computed by models that had already seen those
same events, it would learn to trust overfitted signals. EventLens trains the base models on an
expanding window and lets each version score only the **next** block:

```mermaid
flowchart TD
    F1["Base I · fit on [fit start, cut 1)"] --> P1["Score windows of [cut 1, cut 2)"]
    F2["Base II · fit on [fit start, cut 2)"] --> P2["Score windows of [cut 2, validation)"]
    P1 --> S["Fit D on these out-of-sample windows"]
    P2 --> S
    F3["Base III · fit on [fit start, validation)"] --> V["Validation: choose the number of trees, operating threshold, preferred detector"]
    S --> V
    V --> FR["Freeze everything"]
    FR --> T["Test"]
    FR --> E["Stability (after test)"]
```

Percentile calibration is also reset at each cut, because a retrained model produces a different
score distribution.

## Model selection on validation

The booster is trained with `boosting_rounds = 40`. On validation, prefixes of 10, 20 and 40
trees are ranked on the same candidates and the one that recovers the most known keys at the
budget closest to 50 alerts per day is kept (ties go to the smaller model). The **operating
threshold** for a streaming queue is the median, over validation days, of the score of the 50th
alert of the day; in test, the report counts how many windows would have crossed it each day
(`operating_replay`).

## Ablations (`profile: research`)

The booster is retrained with the same sample, seed and capacity without processes, without DNS,
without flows, and with authentication features only. `fusion_ablations` in the report compares
their recall with the full model on the same candidates, which measures what each telemetry
source actually contributes.

## Verification

`tests/test_models.py` checks that a split can separate two ordered groups while routing missing
values correctly, that a constant column can still be split on *missing vs. present*, and that an
end-to-end replay trains the booster, its ablations and the stress tests.
