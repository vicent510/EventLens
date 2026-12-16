# Architecture

EventLens is a single Python package (`src/eventlens`) driven by one command. A run reads raw
telemetry, normalises it into an indexed SQLite snapshot, replays every event in event-time
order, trains and scores four models without ever looking at the future, evaluates them under
a fixed daily review budget and publishes an immutable run folder that the triage panel serves.

```mermaid
flowchart LR
    subgraph INPUTS["LANL release or your own exports"]
        AU["Authentications"]
        PR["Process starts"]
        DN["DNS"]
        FL["Network flows"]
        RT["Known-bad keys (optional)"]
    end

    AU --> IN["Read, validate, normalise"]
    PR --> IN
    DN --> IN
    FL --> IN
    RT --> IN
    IN --> SN[("SQLite snapshot<br/>content-addressed")]
    SN --> GRU["B · Process GRU<br/>(process replay)"]
    GRU --> PS[("Process scores<br/>per host × window")]
    SN --> RE["Authentication replay<br/>strictly causal state"]
    RE --> R0["Rarity rule"]
    RE --> BH["New-destination bursts"]
    RE --> A["A · Isolation Forest"]
    RE --> C["C · Temporal GraphSAGE"]
    R0 --> W["Candidate = destination host × 5-min window"]
    BH --> W
    A --> W
    C --> W
    PS --> W
    SN -. "DNS and flow summaries" .-> W
    W --> CAL["Causal percentile calibration"]
    CAL --> P["Combined priority"]
    CAL --> D["D · Gradient-boosted fusion"]
    RT -. "labels only for fitting D<br/>and for evaluation" .-> D
    P --> EV["Daily top-K evaluation<br/>windows and episodes"]
    D --> EV
    EV --> OUT[("artifacts/&lt;run_id&gt;/")]
    OUT --> UI["Local triage panel and API"]
```

## Modules

| Module | Responsibility |
| --- | --- |
| `main.py` | Thin launcher. Checks the Python version, creates an isolated `.venv` with the pinned dependencies if they are missing (guarded by an SQLite lock so parallel launches do not race) and hands over to the CLI. |
| `cli.py` | Argument parsing, mutually exclusive modes (`--demo`, `--inspect-data`, `--validate-only`, `--benchmark`, `--scenario`, `--serve-run`). |
| `config.py` | Factory defaults → `eventlens.yml` / `--config` → command-line flags. Unknown keys are rejected with their name; every value is type-checked before any data is read. |
| `sources.py` | Discovers input files, recognises the LANL release by size and SHA-256, and downloads missing LANL files with a resumable, verified transfer. |
| `input_schema.py` | Header detection (`,` `;` tab `\|`), alias resolution, explicit column mappings and positional fallback. |
| `events.py` | Row parsing, typed nulls, timestamp formats, rejection audit, fast skipping of time-ordered prefixes. |
| `snapshots.py` | Builds the normalised SQLite snapshot once per input identity and publishes it atomically. |
| `telemetry.py` | Process, DNS and flow tables, flow availability, process replay with the GRU and per-window context queries. |
| `features.py` | Incremental authentication history: 10-minute and 7-day counters with exact expiry, the Isolation Forest vector and the burst signal. |
| `isolation.py` | Isolation Forest and the reservoir sampler. |
| `models/` | Process GRU, temporal graph and GraphSAGE-style model, histogram gradient boosting, Adam/early stopping. |
| `schedule.py` | Chronological split into warm-up, fit, validation, test and stability periods; model cut points. |
| `pipeline.py` | The replay loop, model retraining at each cut, candidate summarisation, fusion selection, report assembly. |
| `rankings.py` | Bounded daily top-K heaps, recall under budget, random-reviewer baseline. |
| `episodes.py` | Groups candidate windows into investigation episodes before the budget is applied. |
| `calibration.py` | Causal histogram calibration of heterogeneous scores into percentiles. |
| `robustness.py`, `replay_scenarios.py` | Feature-level stress tests and raw-data replay perturbations. |
| `benchmark.py` | Independent evaluation of several time intervals with a resumable index. |
| `panel.py`, `web/` | Loopback HTTP API, review store and the vanilla HTML/CSS/JS triage interface. |
| `synthetic.py` | Deterministic synthetic enterprise with injected lateral-movement campaigns (`--demo`). |

## Run lifecycle

```mermaid
flowchart TD
    A["python main.py"] --> B["Resolve configuration and environment"]
    B --> C["Discover files and identify the profile"]
    C --> D{"LANL profile with<br/>missing files?"}
    D -->|yes| E["Download, resume, verify SHA-256"]
    D -->|no| F["Snapshot exists for this input identity?"]
    E --> F
    F -->|no| G["Parse, validate and normalise into SQLite"]
    F -->|yes| H["Reuse snapshot"]
    G --> H
    H --> I["Process replay: train GRU at each cut, score starts"]
    I --> J["Authentication replay: features, A, C, bursts, rarity"]
    J --> K["Fit fusion on out-of-sample windows, select rounds on validation"]
    K --> L["Evaluate test and stability under daily budgets"]
    L --> M["Publish artifacts/&lt;run_id&gt; atomically"]
    M --> N{"--no-serve?"}
    N -->|yes| O["Exit"]
    N -->|no| P["Serve triage panel on 127.0.0.1"]
```

## Data stores

**Snapshot** (`artifacts/.snapshots/<sha256>/events.sqlite`). Its identity is the SHA-256 of the
input digests and every parsing option (formats, null tokens, time zone, flow time semantics,
interval, ordering). Two runs with the same files and options share it; changing any option
creates a new one. Tables:

| Table | Content | Index |
| --- | --- | --- |
| `auth` | time, account, source, destination, auth type, logon type, orientation, result, `source_row` | `(time, source_row)` |
| `process` | time, host, process token, action, `source_row` | `time` |
| `dns` | 5-minute window, querying host, resolved host, availability second | `(start, host)` |
| `flow` | window of availability, host, peer, port, availability second, direction, packets, bytes | `(start, host)` |
| `reference` | unique positive keys `(time, account, source, destination)` | primary key |
| `source_extras` | optional extra columns of your exports, keyed by `(role, source_row)` | primary key |

Every flow is stored twice, once per direction, so the per-host queries do not need a union.
`source_row` is the physical line number in the original file: any alert can be traced back to
the exact row of the export it came from.

**Run folder** (`artifacts/<run_id>/`). Written in a temporary directory inside `artifacts/`
and renamed into place only when complete, so a crash never leaves a half-written run that the
panel could display.

| File | Content |
| --- | --- |
| `report.json` | Input digests and audit, schedule, resolved settings, model versions, process metrics, coverage per detector/phase/budget with random baseline, episode coverage and delays, daily rankings, calibration counts, operating replay, robustness, runtime. |
| `alerts.jsonl` | Daily ranking of candidate windows for every detector with the representative authentication and its evidence. |
| `episodes.jsonl` | Same, grouped into episodes with destinations, timeline and availability second. |
| `review_sample.jsonl` | Reproducible sample of up to 20 unlabelled test episodes for human review. |
| `calibration.json` | Score histograms used to compute percentiles. |
| `isolation_forest*.json`, `process_gru_*.npz`, `graphsage_*.npz`, `fusion*.json` | Model parameters for every chronological cut. |

**Review store** (`artifacts/reviews.sqlite`). Append-only history of analyst decisions,
written in `BEGIN IMMEDIATE` transactions and validated against the review state machine.

## Determinism and reproducibility

* Every random choice is seeded from `pipeline.seed`: reservoirs, tree construction, neural
  initialisation, contrast sampling, perturbation noise (hash-based on stable identifiers).
* Events of the same second are always processed as a block against the same prior state, and
  ties in every ranking are broken by a fixed order, so results do not depend on file order or
  batch boundaries.
* The run report stores the resolved configuration, input digests, evaluation version and
  schedule. Replay comparisons refuse to compare runs that differ in any of them.
* The synthetic demo is fully deterministic: `python main.py --demo` reproduces the published
  numbers exactly.

## Performance notes

The implementation favours clarity and verifiability over speed: the replay is pure Python and
the models are NumPy. On a laptop CPU the 10-day synthetic demo (110 k authentications, 115 k
process events) runs end to end in about 45 seconds. The two-day LANL benchmark (39 M
authentications, 15 M process events, 16 M flows) takes 62 minutes on one core with a peak of
580 MB of RAM: 11 minutes to build a 5.5 GB snapshot, 7 minutes of process replay and 44 minutes
of authentication replay with all models, fusion ablations and stress tests. For the 7.6 GB LANL authentication file, a
time-ordered prefix is skipped by reading only the leading timestamp of each line (no CSV
parsing) when `dataset.ordered: true` and an interval are set, which makes interval benchmarks
practical. Memory stays bounded: model training uses fixed-size reservoirs, graph neighbourhoods
are capped per relation and the 7-day counters expire through a second SQL cursor instead of
keeping a week of events in memory.
