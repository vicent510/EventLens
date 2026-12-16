<div align="center">

# EventLens

**Multi-source detection and triage of lateral movement in enterprise telemetry**

Authentications · Process starts · DNS · Network flows → one ranked, explainable triage queue

![Python](https://img.shields.io/badge/python-3.11%2B-3776AB?logo=python&logoColor=white)
![Dependencies](https://img.shields.io/badge/runtime%20deps-NumPy%20%2B%20PyYAML-4c9a2a)
![Models](https://img.shields.io/badge/models-from%20scratch-8a2be2)
![License](https://img.shields.io/badge/license-MIT-blue)

</div>

EventLens replays months of enterprise logs second by second, learns what normal looks like for
every account and host, and tells a security analyst **which host and five-minute window to
investigate first**. It combines four models: an Isolation Forest, a GRU over process
sequences, a temporal GraphSAGE-style link model and gradient-boosted fusion. All four are
**implemented from scratch in NumPy, with hand-derived gradients verified against finite
differences**. They are evaluated on the
[LANL cyber-security dataset](https://csr.lanl.gov/data/cyber1/) under a strictly causal,
leak-free protocol that answers an operational question:

> *How many real attacker authentications land in the alerts an analyst can review each day?*

<p align="center">
  <img src="docs/assets/triage-panel.png" alt="EventLens triage panel: ranked episodes on the left, the evidence of a lateral-movement hop on the right" width="900">
</p>

## Highlights

| | |
| --- | --- |
| **Fundamentals, not wrappers** | Isolation Forest with exact path-length correction, a GRU with hand-written backpropagation through time, relation-typed graph aggregation with contrastive link prediction, second-order histogram boosting with learned missing-value routing, and an AdamW optimiser. Gradients are checked numerically in the test suite. |
| **Leak-free by construction** | An event-time replay scores every second against state built strictly *before* it. Flows count only when their totals exist (`start + duration`). Base models are refitted on an expanding window and the fusion model only sees their **forward, out-of-sample** scores. The test period is frozen. |
| **Metrics a SOC can act on** | Recall of labelled keys within the top‑K alerts per day (K = 10, 50, 100), reported per day and per episode, with detection delay and an explicit **random-reviewer baseline**. No AUC, which is meaningless when fewer than 1 in 100 000 authentications are malicious. |
| **Multi-source fusion** | Authentication rarity, new-destination bursts, process surprise, DNS breadth and flow volume per host and window, causally calibrated into percentiles and fused by boosting. |
| **Robustness testing** | Source outages, volume noise, lost events, sensor gaps and delayed flows, replayed against a clean control run. |
| **Hardened local panel** | Loopback only, DNS-rebinding protection, Origin check plus per-process CSRF token, strict CSP, no `innerHTML`, and an append-only review trail. |
| **Bring your own data** | Header detection, column aliases, explicit mappings, four timestamp formats, per-row rejection audit, and only authentication logs are required. |
| **Reproducible** | Content-addressed snapshots, seeded everything, atomic publication of runs, and a deterministic synthetic demo that runs in under a minute. |

## Quick start

```bash
git clone https://github.com/vicent510/EventLens.git && cd EventLens
python main.py --demo
```

`main.py` checks for Python ≥ 3.11, creates an isolated `.venv` with the two pinned dependencies
if they are missing, generates a 10-day synthetic enterprise with ten injected
lateral-movement campaigns, trains and evaluates all models (about 45 s on a laptop) and opens the
triage panel at `http://127.0.0.1:8765`.

Other ways to run it:

```bash
python main.py                                       # LANL: offers to download + verify the 10.5 GB release (--yes to skip the question), full 58-day protocol (long)
python main.py --config configs/lanl-day7-8.yml --no-serve   # the published two-day LANL benchmark
python main.py --data-dir ./my-logs --inspect-data   # check how your exports are recognised
python main.py --data-dir ./my-logs                  # analyse your own telemetry
python main.py --serve-run <run_id>                  # reopen a published run
python main.py --data-dir ./my-logs --scenario dns-gap-30m --compare-run <run_id>   # robustness replay
```

Prefer a package? `pip install -e .` provides the same CLI as `eventlens`. Every option is
listed in [`eventlens.example.yml`](eventlens.example.yml).

## How it works

```mermaid
flowchart LR
    subgraph S["Telemetry"]
        AU["Authentications"]
        PR["Processes"]
        DN["DNS"]
        FL["Flows"]
    end
    AU & PR & DN & FL --> SN[("Validated, indexed<br/>SQLite snapshot")]
    SN --> RP["Event-time replay<br/>score before update"]
    RP --> A["A · Isolation Forest<br/>rare authentications"]
    RP --> B["B · GRU<br/>surprising processes"]
    RP --> C["C · Temporal GraphSAGE<br/>implausible links"]
    RP --> H["Rarity rule and<br/>new-destination bursts"]
    A & B & C & H --> W["Candidate: destination host<br/>× 5-minute window"]
    DN & FL -.-> W
    W --> CAL["Causal percentile calibration"]
    CAL --> D["D · Gradient-boosted fusion<br/>(trained on out-of-sample scores)"]
    D --> Q["Daily top-K queue<br/>windows and episodes"]
    Q --> UI["Triage panel"]
```

| Model | Question it answers | Learning signal | Details |
| --- | --- | --- | --- |
| **A · Isolation Forest** | Is this logon unusual for this account, source and destination? | Unsupervised isolation of a 37-feature vector | [docs](docs/models/isolation-forest.md) |
| **B · Process GRU** | Was this process start expected on this host? | Self-supervised next-process prediction | [docs](docs/models/process-gru.md) |
| **C · Temporal GraphSAGE** | Is this account → host link plausible given the last 24 h of relationships? | Contrastive link prediction on a typed, time-decayed graph | [docs](docs/models/temporal-graphsage.md) |
| **D · Boosted fusion** | Which host and window should be investigated first? | Partial labels, balanced positives vs. unlabelled | [docs](docs/models/gradient-boosting.md) |

Two transparent baselines run alongside them: a **historical rarity rule** (a pair never seen in
seven days) and a **new-destination burst** score (a source suddenly touching hosts it never
contacted, relative to its usual volume).

## Results

### Real data: LANL red-team benchmark

Days 7–8 of the LANL release: 39 M authentications, 15 M process events and 16 M flows. Base
models learn from 31 hours of history and the fusion model from the first hours of red-team
activity. The last four hours of day 8 are a **frozen test**: 127 attacker authentication keys
hidden among **61 570 candidate windows**. The benchmark is reproducible with
`python main.py --config configs/lanl-day7-8.yml` (about 1 h on one core, 580 MB RAM).

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/lanl-episodes-dark.svg">
  <img src="docs/assets/lanl-episodes-light.svg" alt="LANL test recall in episodes: fusion recovers 63 of 127 attacker keys with 10 episodes reviewed and 99 with 50; a random reviewer 0.03 and 0.15">
</picture>

| Reviewed in the 4-hour test | Fusion | Best single detector | Random reviewer |
| --- | ---: | ---: | ---: |
| 10 episodes | **63 / 127 keys (50 %)** | 35 (bursts) | 0.03 |
| 50 episodes | 99 / 127 (78 %) | **102 (bursts)** | 0.15 |
| 50 windows (no grouping) | **36 / 127 (28 %)** | 10 (rarity rule) | 0.10 |

* **Fusion beats every single signal**, and at the window level it recovers about 370 times what
  random review finds with the same effort. In the ablations, the process GRU carries most of the
  gain. GraphSAGE recovers nothing on its own, yet removing its score from fusion halves recall:
  weak signals become strong when combined.
* **Episodes are the biggest operational win.** The top 50 windows of the burst detector come from
  just three benign machine accounts. Grouping by `(account, source)` collapses them, and the
  label-free burst signal then reaches 80 % recall with 50 episodes. Median time to detection is
  about 18 minutes.
* **The GRU predicts the next process 2.7× better than frequency** on 640 k unseen process starts
  (NLL 2.18 vs 3.17, top‑1 49 %).
* **Honest caveat:** training and test hours belong to the same red-team exercise. This models a SOC
  that has confirmed the first hops and hunts the rest; it does not measure detection of a new,
  unseen campaign. [Details and all limitations](docs/results.md#limitations-of-this-benchmark).

### Synthetic demo (`python main.py --demo`)

Ten days and 120 users, with backup sweeps, roaming administrators and a software rollout as benign
confounders. The test covers the last 1.5 days and holds 40 attacker keys.

| Detector | Keys @ 10 alerts/day | Keys @ 50 alerts/day | Keys @ 10 episodes/day |
| --- | ---: | ---: | ---: |
| **Fusion (boosting)** | **21 / 40** | **40 / 40** | **40 / 40** |
| New-destination bursts | 17 / 40 | 30 / 40 | 33 / 40 |
| Historical rarity (rule) | 12 / 40 | 24 / 40 | 36 / 40 |
| *Random reviewer (expected)* | *0.22* | *1.1* | *0.30* |

The demo's attacks are textbook. It shows that the pieces work together end to end, not how the
system performs on a real network: that is what the LANL benchmark is for.

Full tables, figures, ablations and robustness results: **[docs/results.md](docs/results.md)**.

## What it looks for

EventLens ranks *behaviour*, not signatures. The evidence it scores maps to the following
[MITRE ATT&CK](https://attack.mitre.org/) techniques:

| Evidence in EventLens | Typical techniques |
| --- | --- |
| First-time account → host and source → host pairs, bursts of new destinations | [T1021](https://attack.mitre.org/techniques/T1021/) Remote Services, [T1018](https://attack.mitre.org/techniques/T1018/) Remote System Discovery |
| Valid accounts used from unusual sources, NTLM network logons where Kerberos is the norm | [T1078](https://attack.mitre.org/techniques/T1078/) Valid Accounts, [T1550.002](https://attack.mitre.org/techniques/T1550/002/) Pass the Hash |
| Links that are implausible given the recent account–host graph | [TA0008](https://attack.mitre.org/tactics/TA0008/) Lateral Movement |
| Surprising process starts on the destination host | [T1569.002](https://attack.mitre.org/techniques/T1569/002/) Service Execution, [T1003](https://attack.mitre.org/techniques/T1003/) OS Credential Dumping |
| Unusual flow volume and peers around the access | [T1570](https://attack.mitre.org/techniques/T1570/) Lateral Tool Transfer, [TA0009](https://attack.mitre.org/tactics/TA0009/) Collection |

## Documentation

| Document | Content |
| --- | --- |
| [Architecture](docs/architecture.md) | Modules, run lifecycle, snapshot and artefact formats, determinism |
| [Data and input contract](docs/data.md) | LANL release, verified download, using your own exports, label matching, synthetic data |
| [Temporal pipeline](docs/temporal-pipeline.md) | Common clock, causality, flow availability, incremental state, every feature |
| [Isolation Forest](docs/models/isolation-forest.md) · [Process GRU](docs/models/process-gru.md) · [Temporal GraphSAGE](docs/models/temporal-graphsage.md) · [Gradient boosting](docs/models/gradient-boosting.md) | Theory, the exact implementation, hand-derived gradients, verification |
| [Evaluation protocol](docs/evaluation.md) | Chronological split, forward-chained stacking, metrics, episodes, calibration, overfitting controls |
| [Robustness](docs/robustness.md) | Stress tests and perturbed replays |
| [Triage panel and security](docs/triage-panel.md) | Workflow, API, review state machine, hardening |
| [Results](docs/results.md) | Demo and LANL results, ablations, robustness, cost |
| [Design decisions](docs/design-decisions.md) | Trade-offs, limitations, future work |

## Project layout

```text
EventLens/
├── main.py                  # launcher: environment check, isolated venv, CLI
├── configs/                 # reproducible benchmark configurations
├── eventlens.example.yml    # every configuration option, documented
├── src/eventlens/
│   ├── cli.py · config.py   # interface and validated configuration
│   ├── sources.py           # discovery, verified and resumable LANL download
│   ├── input_schema.py · events.py · snapshots.py · telemetry.py   # ingestion and storage
│   ├── features.py          # incremental, strictly causal authentication state
│   ├── isolation.py         # model A
│   ├── models/              # GRU (B), temporal graph (C), boosting (D), optimiser
│   ├── schedule.py · pipeline.py · rankings.py · episodes.py · calibration.py   # replay and evaluation
│   ├── robustness.py · replay_scenarios.py · benchmark.py
│   ├── synthetic.py         # synthetic enterprise with injected attacks
│   ├── panel.py             # hardened local API
│   └── web/                 # triage interface (HTML, CSS, vanilla JS)
├── scripts/make_figures.py  # result figures and tables from a report.json
├── tests/                   # unit, gradient-check and end-to-end tests
└── docs/                    # design, models, evaluation, results; reports/ holds the published run reports
```

## Testing

```bash
python -m unittest discover -s tests -v
```

The 24 tests take about 13 seconds. They cover gradient checks for the GRU and graph model,
Isolation Forest path lengths, boosting splits with missing values, same-second causality and
7-day expiry, flow availability, header detection and mappings, resumable downloads, the panel's
CSRF and state machine, the download confirmation, perturbed replays against a control, interval
benchmarks, the random baseline and a full synthetic run. CI runs lint, tests on Python 3.11–3.13 and the demo.

## References

* A. D. Kent. *Comprehensive, Multi-Source Cyber-Security Events.* Los Alamos National Laboratory, 2015. [doi:10.17021/1179829](https://doi.org/10.17021/1179829)
* F. T. Liu, K. M. Ting, Z.-H. Zhou. *Isolation Forest.* ICDM 2008. [doi:10.1109/ICDM.2008.17](https://doi.org/10.1109/ICDM.2008.17)
* K. Cho et al. *Learning Phrase Representations using RNN Encoder–Decoder for Statistical Machine Translation.* EMNLP 2014. [aclanthology.org/D14-1179](https://aclanthology.org/D14-1179/)
* W. Hamilton, R. Ying, J. Leskovec. *Inductive Representation Learning on Large Graphs.* NeurIPS 2017. [paper](https://proceedings.neurips.cc/paper_files/paper/2017/hash/5dd9db5e033da9c6fb5ba83c7a7ebea9-Abstract.html)
* T. Chen, C. Guestrin. *XGBoost: A Scalable Tree Boosting System.* KDD 2016. [doi:10.1145/2939672.2939785](https://doi.org/10.1145/2939672.2939785)
* G. Ke et al. *LightGBM: A Highly Efficient Gradient Boosting Decision Tree.* NeurIPS 2017. [paper](https://proceedings.neurips.cc/paper_files/paper/2017/hash/6449f44a102fde848669bdd9eb6b76fa-Abstract.html)
* I. Loshchilov, F. Hutter. *Decoupled Weight Decay Regularization.* ICLR 2019. [arXiv:1711.05101](https://arxiv.org/abs/1711.05101)

## License

[MIT](LICENSE). The LANL dataset is distributed by Los Alamos National Laboratory under its own
terms and is not included in this repository.
