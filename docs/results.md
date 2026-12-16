# Results

All numbers are **out-of-sample**: they come from the test period of a chronological split,
after every model, threshold and selection rule was frozen on earlier data (see
[evaluation protocol](evaluation.md)). The reports behind every table are in [`reports/`](reports/),
and the figures can be regenerated from them with `scripts/make_figures.py`.

## 1. Synthetic demo

`python main.py --demo` builds the dataset described in [data](data.md#synthetic-demonstration-data)
and reproduces these numbers exactly.

| Item | Value |
| --- | --- |
| Telemetry | 110 546 authentications, 114 927 process events, 25 590 DNS queries, 25 234 flows |
| Labels | 141 red-team keys from 10 campaigns, all matched |
| Split | warm-up day 0 · fit days 1–7 (cuts on days 4 and 5.5) · validation days 7–8.5 · test days 8.5–10 |
| Fusion training | 53 out-of-sample positive windows, 4 096 unlabelled windows; 10 trees selected on validation |
| Test | 40 keys in 36 windows; 1 317 and 2 370 candidate windows on the two test days |
| Runtime | 49 s end to end on one laptop core (snapshot 1 s, process replay 19 s, authentication replay 29 s) |

### Recall under a daily review budget (windows)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/demo-recall-dark.svg">
  <img src="assets/demo-recall-light.svg" alt="Test-period recall per detector at 10 and 50 alerts per day">
</picture>

| Detector | Keys @ 10 | Keys @ 50 | Keys @ 100 | Macro-day recall @ 10 | Windows @ 50 |
| --- | ---: | ---: | ---: | ---: | ---: |
| **Fusion (boosting)** | **21 / 40** | **40 / 40** | 40 / 40 | 0.57 | 36 / 36 |
| Combined priority | 18 / 40 | 27 / 40 | 30 / 40 | 0.48 | 24 / 36 |
| New-destination bursts | 17 / 40 | 30 / 40 | 30 / 40 | 0.43 | 27 / 36 |
| Isolation Forest | 17 / 40 | 18 / 40 | 19 / 40 | 0.43 | 15 / 36 |
| Temporal GraphSAGE | 10 / 40 | 15 / 40 | 21 / 40 | 0.26 | 14 / 36 |
| Historical rarity (rule) | 12 / 40 | 24 / 40 | 29 / 40 | 0.31 | 21 / 36 |
| *Random reviewer (expected)* | *0.2* | *1.1* | *2.2* | — | — |

### Recall in episodes

Grouping windows by `(account, source host)` before applying the budget is the single largest
gain in the demo: a campaign that touches ten hosts becomes one or two items in the queue.

| Detector | Keys @ 10 episodes/day | Keys @ 50 episodes/day | Median delay @ 10 |
| --- | ---: | ---: | ---: |
| **Fusion (boosting)** | **40 / 40** | 40 / 40 | 23 min |
| Historical rarity (rule) | 36 / 40 | 37 / 40 | 23 min |
| New-destination bursts | 33 / 40 | 38 / 40 | 28 min |
| Combined priority | 32 / 40 | 34 / 40 | 29 min |
| Isolation Forest | 32 / 40 | 32 / 40 | 29 min |
| Temporal GraphSAGE | 17 / 40 | 32 / 40 | 25 min |

The delay is measured from each attacker authentication to the moment its episode closes and can
be emitted (up to 10 minutes of inactivity or 60 minutes of span).

### Process model

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/demo-gru-dark.svg">
  <img src="assets/demo-gru-light.svg" alt="GRU negative log-likelihood 1.76 versus 2.58 for the frequency baseline in every period">
</picture>

| Period | Starts scored | GRU NLL | Frequency NLL | Perplexity | Top‑1 |
| --- | ---: | ---: | ---: | ---: | ---: |
| Fit (out of sample, after first cut) | 24 757 | 1.76 | 2.59 | 5.8 | 39 % |
| Validation | 11 674 | 1.77 | 2.63 | 5.8 | 39 % |
| Test | 13 021 | 1.76 | 2.58 | 5.8 | 40 % |

The gap is stable from validation to test, which suggests that the GRU learned host routines and
did not overfit them.

### Robustness of the frozen fusion model (test)

| Scenario | Keys @ 10 | Keys @ 50 | Δ recall @ 50 |
| --- | ---: | ---: | ---: |
| Clean | 21 | 40 | — |
| DNS outage | 21 | 40 | 0.00 |
| Flow byte noise ±20 % | 21 | 40 | 0.00 |
| Process telemetry outage | 21 | 30 | **−0.25** |

The model relies on process surprise: the attacker tooling on destination hosts is what
separates campaigns from the administrators' legitimate fan-out. Losing the process sensor
degrades the ranking, but it still finds three quarters of the keys at 50 alerts per day, because
missing values have a learned default path.

### Operating threshold

With the threshold fixed on validation (the median score of the 50th daily alert), a streaming
queue would have emitted 28 and 70 alerts on the two test days, containing 14 and 26 attacker
keys respectively.

### Reading these numbers honestly

The demo's attacks are deliberately recognisable and its benign population is small, so perfect
recall at 50 alerts per day is expected. What the demo does show is that the pieces work
together: models trained on the past rank future attacks far above chance; fusion beats every
individual signal; episodes compress the workload; and the robustness tests expose which sensor
the model depends on.

## 2. LANL benchmark

Reproduce with `python main.py --config configs/lanl-day7-8.yml --no-serve` (about one hour on one
CPU core). The full report is in [`reports/lanl-day7-8.json`](reports/lanl-day7-8.json).

### Setup

The red team in the LANL release is active on a few days. Day 8 is the busiest one, with
about 270 keys spread from 09:00 to 23:00. The benchmark uses days 7 and 8. Base models learn
from about 31 hours of history, the fusion model learns from the first hours of day-8 activity,
and the last four hours are a frozen test.

| Item | Value |
| --- | --- |
| Telemetry (days 7–8) | 38 768 958 authentications · 15 069 508 process events · 136 543 DNS queries · 15 569 298 flows |
| Labels | 274 unique red-team keys in the interval, 262 matched to an authentication (the other 12 stay in the denominator) |
| Split | warm-up day 7 00:00–02:00 · base fit from 02:00 · cuts at day 8 09:00 and 13:00 · validation 17:00–20:00 · **test 20:00–24:00** |
| Fusion training | 91 out-of-sample positive windows and 4 096 unlabelled windows (09:00–17:00); 40 trees selected on validation |
| Validation | 39 keys, 51 901 candidate windows |
| **Test** | **127 keys (120 matched) in 116 windows, among 61 570 candidate windows** |
| Cost | 62 min wall clock on one core, 580 MB peak RAM. Snapshot 11 min (5.5 GB SQLite), process replay 7 min, authentication replay 44 min |

The review budget applies per period and day. Here the test period is four hours long, so
"50 alerts" means 50 alerts for those four hours, picked out of 61 570 candidates.

### Recall under a review budget (windows)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/lanl-recall-dark.svg">
  <img src="assets/lanl-recall-light.svg" alt="LANL test recall per detector at 10 and 50 alerts: fusion 8 and 36 of 127 keys, the best single detector 6 and 10, a random reviewer 0.02 and 0.10">
</picture>

| Detector | Keys @ 10 | Keys @ 50 | Keys @ 100 |
| --- | ---: | ---: | ---: |
| **Fusion (boosting)** | **8 / 127** | **36 / 127** | **49 / 127** |
| Historical rarity (rule) | 6 / 127 | 10 / 127 | 10 / 127 |
| Isolation Forest | 0 / 127 | 7 / 127 | 9 / 127 |
| New-destination bursts | 0 / 127 | 0 / 127 | 2 / 127 |
| Temporal GraphSAGE | 0 / 127 | 0 / 127 | 0 / 127 |
| Combined priority | 0 / 127 | 0 / 127 | 0 / 127 |
| *Random reviewer (expected)* | *0.02* | *0.10* | *0.20* |

With 50 alerts, fusion recovers **28 % of the attacker authentications**, about **370 times** what
random review would find with the same effort. Every unsupervised signal on its own is weak at the
window level, because the top of each list fills up with benign activity that happens to be
rare. Among the top 50 test windows, all 50 of the burst signal and 47 of the combined priority
come from machine accounts. The 50 burst windows belong to only **three** machine accounts
(`C1640$`, `C528$`, `C1065$`) that fan out to many hosts.

### Recall in episodes

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/lanl-episodes-dark.svg">
  <img src="assets/lanl-episodes-light.svg" alt="LANL test recall in episodes: fusion 63 and 99 of 127 keys at 10 and 50 episodes, new-destination bursts 35 and 102">
</picture>

| Detector | Keys @ 10 episodes | Keys @ 50 episodes | Keys @ 100 episodes | Median delay @ 50 |
| --- | ---: | ---: | ---: | ---: |
| **Fusion (boosting)** | **63 / 127** | 99 / 127 | 107 / 127 | 18 min |
| **New-destination bursts** | 35 / 127 | **102 / 127** | **117 / 127** | 18 min |
| Combined priority | 0 / 127 | 23 / 127 | 32 / 127 | 16 min |
| Historical rarity (rule) | 13 / 127 | 13 / 127 | 23 / 127 | 17 min |
| Isolation Forest | 0 / 127 | 10 / 127 | 16 / 127 | 14 min |
| Temporal GraphSAGE | 0 / 127 | 0 / 127 | 0 / 127 | — |
| *Random reviewer (expected)* | *0.03* | *0.15* | *0.30* | — |

This is the most important operational result. Grouping windows by `(account, source host)` turns
the same detectors into a usable queue. With only 10 episodes to review in four hours, fusion
surfaces half of the attacker authentications. With 50, it surfaces 78 %, and the label-free burst
signal reaches 80 %. Grouping helps so much because a noisy benign source fills dozens of
window slots on its own. In the burst ranking above, three machine accounts take all 50 slots;
as episodes they take three. Lateral movement, by contrast, is naturally one account moving from
one host to many, so its windows merge into a few high-priority episodes.

### What each source contributes (fusion ablations, test)

The booster is retrained without each group of features, using the same sample, seed and capacity.

| Variant | Keys @ 10 | Keys @ 50 | Keys @ 100 |
| --- | ---: | ---: | ---: |
| Full fusion | 8 | 36 | 49 |
| Without DNS | 8 | 36 | 49 |
| Without flows | 8 | 37 | 48 |
| Without processes | 3 | 24 | 34 |
| Authentication only | 0 | 25 | 39 |

The process GRU supplies most of the gain over authentication-only fusion. DNS adds nothing in this
interval, and it is very sparse: 136 k queries in two days against 39 M authentications. Flows
add nothing either.

### Robustness of the frozen fusion model (test)

| Scenario | Keys @ 50 | Δ recall @ 50 |
| --- | ---: | ---: |
| Clean | 36 | — |
| DNS outage | 36 | 0.0 pp |
| Flow outage | 38 | +1.6 pp |
| Flow byte noise ±5 / ±20 / ±50 % | 37 | +0.8 pp |
| Process telemetry outage | 17 | **−15.0 pp** |
| GraphSAGE signal outage | 15 | **−16.5 pp** |

The fusion model depends on two signals: process surprise and the graph score. GraphSAGE recovers
nothing *on its own*, yet removing it halves the fusion's recall. Its score separates attacker
links from benign novelty once it is combined with the authentication context. This is the
practical argument for fusion over picking a single best detector.

### Process model

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="assets/lanl-gru-dark.svg">
  <img src="assets/lanl-gru-light.svg" alt="LANL GRU negative log-likelihood 2.18 versus 3.17 for the frequency baseline on test">
</picture>

| Period | Starts scored | GRU NLL | Frequency NLL | Perplexity | Top‑1 | OOV |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Fit (out of sample, after the first cut) | 2 845 401 | 2.79 | 3.52 | 16.3 | 33 % | 3.9 % |
| Validation | 586 868 | 2.31 | 3.27 | 10.1 | 45 % | 3.4 % |
| Test | 640 724 | 2.18 | 3.17 | 8.8 | 49 % | 2.4 % |

On 640 k unseen process starts the GRU is about 1 nat better per start than the frequency baseline,
which means it assigns the observed process **2.7 times** more probability. It also improves as it
is retrained with more history.

### Operating threshold

The validation threshold is the median score of the 50th alert. In streaming mode it would have
emitted **88 alerts** during the four test hours, and **44 of them were red-team authentications**.

### Limitations of this benchmark

* **Same exercise, later hours.** The fusion model learned from day-8 morning activity and was
  tested on day-8 evening activity of the same red-team exercise. Identifiers are not features, but
  the behaviour patterns come from the same operation. This measures a realistic SOC situation: the
  first hops are confirmed and the model hunts the rest. It does not measure detection of a new,
  unseen campaign. The full 58-day protocol, with tests on days 26–29, is the experiment for that.
* **Short history.** Base models see only about 31 hours, so 7-day rarity features never have a
  complete window. The longer protocol gives them full history.
* **Partial labels.** Unlabelled windows are not verified negatives. Some top-ranked unlabelled
  alerts could be undocumented red-team or administrative activity, so these figures are a lower
  bound on precision-related quantities.
* **One interval.** 127 keys on one evening are a single sample. Confidence intervals need more
  independent intervals, which `--benchmark` supports.
