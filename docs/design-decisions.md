# Design decisions, limitations and future work

## Decisions and their trade-offs

**Models written from scratch in NumPy instead of scikit-learn, PyTorch or LightGBM.**
The goal of the project is to show command of the fundamentals: every split criterion, every
gate derivative and every optimiser step is visible, tested against finite differences and small
enough to audit. The cost is speed and model size. The architecture is deliberately
library-agnostic: swapping the booster for LightGBM or the GRU for a PyTorch module would only
change `models/`, and the evaluation would remain directly comparable because candidates, splits
and budgets are fixed outside the models.

**Two runtime dependencies** (NumPy and PyYAML) and the standard library for everything else:
SQLite for storage, `http.server` for the panel, vanilla JavaScript for the interface. The tool
installs in seconds, runs offline after the first launch and has a minimal supply-chain surface,
which matters for software that will process security telemetry.

**SQLite snapshots instead of Parquet/DuckDB.** The replay is a single ordered scan with point
lookups per window; SQLite gives that with indexes, transactions and atomic publication and no
extra dependency. A columnar engine would pay off for ad-hoc analytics over the full 58 days.

**Event-time replay instead of batch feature engineering.** Batch features computed with window
functions are easy to get subtly wrong (a window that includes the current second, a flow counted
before it ended). A replay that advances one second at a time and scores before updating makes
causality a property of the code structure rather than of each query.

**Recall at a daily budget instead of AUC or F1.** It is the quantity a SOC can act on, it is
honest about the extreme class imbalance, and it does not require pretending that unlabelled
windows are verified negatives.

**Unlabelled ≠ negative.** The fusion model treats unlabelled windows as contrast with balanced
weights and its output as a priority. The review sample and panel dispositions provide a path to
estimate precision with human judgement instead of assuming it.

**Fixed protocol before results.** Budgets, metrics, selection rules and the test period are
fixed in code. The report states explicitly when the simple rarity rule matches or beats the
learned models; that outcome is a valid result, not a failure to hide.

## Known limitations

* **Synthetic demo.** The demo dataset is clean and its attacks are textbook lateral movement.
  It demonstrates the mechanics; its numbers are not evidence of real-world performance.
* **LANL labels are partial and concentrated.** The red-team file is not a complete list of
  malicious activity and covers few days; recall on a short test period has wide uncertainty.
* **Single evaluation network.** Generalisation to another organisation requires that
  organisation's data and an observation period with analyst review.
* **Small neural models.** One-hop graph aggregation and a 32-unit GRU are sized for CPU replay,
  not for maximum accuracy.
* **Throughput.** On one core, the pure-Python replay processes about 10 000–15 000 events per
  second with every model active. The two-day LANL benchmark (39 M authentications, 15 M process
  events) takes about an hour. That is enough for interval benchmarks and medium environments,
  not for streaming a large enterprise in real time.
* **LANL benchmark scope.** The published benchmark trains fusion and tests it on different hours
  of the same red-team exercise. Detecting a new, unseen campaign is a separate question, which the
  full 58-day protocol (tests on days 26–29) is designed to answer.
* **Process telemetry in LANL lacks parents and command lines**, which limits what any process
  model can learn from it.
* **Single-user panel.** No authentication or multi-user authorisation (see
  [security hardening](triage-panel.md#security-hardening)).

## Future work

* LightGBM and PyTorch reference implementations behind the same interfaces, to quantify the
  cost of the from-scratch versions.
* Two-hop temporal neighbourhoods and learned time encodings in the graph model.
* Per-day bootstrap confidence intervals in the report.
* Streaming mode with a fixed emission threshold and alert de-duplication across days.
* Mapping alerts to MITRE ATT&CK techniques from the evidence pattern (new NTLM destinations,
  remote service creation, credential access tooling).
* Ingestion adapters for Windows Security events (4624/4625/4688), Sysmon and Zeek.
