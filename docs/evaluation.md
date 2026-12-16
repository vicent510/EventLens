# Evaluation protocol

The headline question is operational:

> **How many known attacker authentications appear in the alerts an analyst can actually review
> each day?**

Accuracy, ROC-AUC or F1 over all events answer a different question. With a handful of positive
windows among hundreds of thousands, a detector can have an excellent AUC and still bury every
attack below the first thousand alerts of the day. EventLens therefore ranks candidates per day
and measures **recall of labelled keys within the top K**, for review budgets
`K ∈ {10, 50, 100}` (configurable).

## Chronological split

No random split is ever used: random splits leak future behaviour (the same campaign in train and
test, profiles computed with future events) and inflate results.

| Period | Role |
| --- | --- |
| Warm-up | Build historical state only; nothing is scored |
| Fit | Collect training samples for the base models; base models are refitted at each cut; the fusion model is fitted on out-of-sample windows |
| Validation | Choose the number of boosting rounds, the operating threshold and the detector the panel opens with |
| Test | Frozen evaluation: models, calibration and choices no longer change |
| Stability | After the test period (LANL only): alert volume and drift, no labels |

The historical state (counters, graph, process contexts) keeps advancing across period
boundaries, exactly as it would in production; what is frozen at each boundary are the learned
parameters, vocabularies, bins and calibration references.

### LANL calendar

Days are counted from zero; intervals are half-open. The third column counts unique red-team keys
by timestamp before matching.

| Days | Use | Keys |
| --- | --- | ---: |
| `[0, 1)` | Warm-up | 0 |
| `[1, 8)` | Fit base models (cut 1 at day 8) | 50 |
| `[8, 11)` | First out-of-sample block for fusion (cut 2 at day 11) | 278 |
| `[11, 14)` | Second out-of-sample block for fusion | 284 |
| `[14, 26)` | Validation | 57 |
| `[26, 30)` | Test | 46 |
| `[30, 58)` | Stability | 0 |

### Any other dataset

For other data the cuts are proportional to the observed authentication range and aligned to
5-minute windows: about 10 % warm-up, validation from 70 %, test from 85 %, with the two fusion
cuts at the middle and three quarters of the fit period. Boundaries can also be set explicitly
in seconds with `pipeline.cutoffs`, and `--benchmark START:END` evaluates independent intervals,
each with its own warm-up, fit, validation and test.

## Metrics

For every day, detector and budget K, candidates are sorted by score (ties: earlier window, then
host) and the top K are "reviewed".

| Metric | Definition |
| --- | --- |
| **End-to-end recall @ K** | Unique keys inside the top K of their day ÷ unique keys in the label file for the period. Includes losses from parsing and matching. |
| **Recall given match** | Same numerator ÷ keys that matched an authentication. Separates ranking quality from data coverage. |
| **Macro-day recall** | Mean of daily recall over the days that have labels. Prevents one heavy day from dominating. |
| **Window recall** | Known-positive windows recovered ÷ known-positive windows. Keys clustered in one window count once. |
| **Random reviewer baseline** | Expected keys recovered by picking K candidates uniformly at random each day: `Σ_d keys_d · min(1, K / N_d)`, with `N_d` the candidates of the day. |
| **Episode recall and delay** | Same budget in episodes (below), plus the median time from each recovered key to the moment its episode becomes available. |
| **Process model quality** | NLL, perplexity, top‑1 and OOV rate of the GRU next to a smoothed frequency baseline. |
| **Graph model quality** | Held-out contrastive loss of each GraphSAGE version. |
| **Cost** | Snapshot, process replay and authentication replay time; snapshot size. |

Every row of `coverage` in `report.json` keeps numerators and denominators, so zero recall on a
period with few labels is visible as `0 / 4`, not hidden as a percentage.

### Why the random baseline matters

In the LANL benchmark the four-hour test period contains 61 570 candidate windows and 127 keys.
Reviewing 50 windows at random would find 0.10 keys on average; the fusion model finds 36. Without
the baseline, "28 % recall" sounds modest. Next to it, the figure reads as what it is: about 370
times more attacker activity found for the same analyst effort.

## Episodes

Analysts investigate stories, not isolated windows. Before the daily budget is applied, each
detector's windows are grouped into episodes keyed by `(account, source host)` of the
representative authentication. An episode closes after 10 minutes without a new window, 60
minutes after it started, or at the end of the day or period. Its score is the maximum of its
windows; its keys are the union of their keys. The report includes `episode_coverage` (same
budgets in episode units), `episode_workload` (windows vs. episodes per detector) and the median
detection delay.

## Causal calibration

Isolation Forest, GraphSAGE and the burst signal live on different scales. Before they are
combined, each is mapped to a percentile of its own recent history:

* Each channel keeps a 1 024-bin histogram on `[0, 1]` (GraphSAGE is first mapped with
  `1 − exp(−score)`).
* A window is converted using only windows that closed **before** it, and is added afterwards.
* The percentile is the mid-rank of its bin; it is only produced after 128 observations (before
  that the raw score is used and the percentile feature is missing).
* Histograms reset at each model cut and freeze at the start of the test period.

The **combined priority** detector is the maximum calibrated signal of a window (with the rarity
rule as a fallback when only one weak signal exists). It needs no labels, which makes it the
default ranking for datasets without enough positives to train the fusion model.

## Selection rules (fixed before looking at the test set)

* Fusion is trained only with at least `fusion_min_positives = 20` positive windows.
* Boosting rounds and the operating threshold are chosen on validation (see
  [gradient boosting](models/gradient-boosting.md#model-selection-on-validation)).
* The panel opens with the detector that recovers the most keys on validation at the budget
  closest to 50 (ties: macro-day recall, then a fixed order from simplest to most complex). If
  validation recovers nothing, the combined priority is used.
* The report labels the test outcome as `higher_observed_coverage`,
  `baseline_matched_or_better` (the rarity rule is as good or better) or
  `insufficient_test_labels`. A result that favours the simple baseline is reported as such.

## Overfitting controls

| Risk | Control |
| --- | --- |
| Memorising hosts or accounts of the red team | Raw identifiers are never features; they only index history |
| Learning the calendar of the exercise | No absolute date; only relative hour of day |
| Stacking leakage | Fusion sees only forward, out-of-sample base scores |
| Scaler/vocabulary leakage | Bins, vocabularies and calibration fitted inside each block |
| Network capacity | Small embeddings and hidden sizes, weight decay, gradient clipping, early stopping on a *later* time slice |
| Tree capacity | Depth 3, minimum leaf size, shrinkage, number of trees selected on validation |
| Indirect test-set tuning | Candidate configurations, metric and budget are fixed before running test; any change made after looking at test turns those numbers into exploratory ones |

## Robustness

See [robustness](robustness.md): feature-level stress tests on the frozen fusion model and
replays with perturbed raw telemetry (lost events, sensor gaps, delayed flows) compared against a
clean control run.
