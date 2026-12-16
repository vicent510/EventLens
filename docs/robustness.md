# Robustness and degraded telemetry

Real telemetry pipelines lose events, sensors go silent and network logs arrive late. A detector
that only works on a clean historical dump is not deployable. EventLens measures degradation in
two complementary ways.

## 1. Feature-level stress tests on the frozen fusion model

During test and stability every candidate window is re-scored by the frozen booster with a
perturbed copy of its feature vector, and the perturbed rankings are evaluated under the same
budgets (`robustness` in the report, with `coverage_delta` against the clean fusion ranking).

| Scenario | Perturbation | Profile |
| --- | --- | --- |
| `process_outage` | all process features missing | standard |
| `dns_outage` | all DNS features missing | standard |
| `flow_volume_noise_20` | flow byte totals multiplied by a reproducible factor in `[0.8, 1.2]` | standard |
| `flows_outage` | all flow features missing | research |
| `process_and_dns_outage` | both missing | research |
| `graph_outage` | GraphSAGE score and percentile missing | research |
| `flow_volume_noise_05`, `flow_volume_noise_50` | ±5 % and ±50 % byte noise | research |

The noise is derived from a hash of `(seed, window, host, feature)`, so it is identical across
runs and independent of processing order. This answers: *how much does the trained model rely on
each source, and does it fail gracefully when one disappears?* Because the booster learned a
default direction for missing values, an outage degrades the ranking instead of breaking it.

## 2. Raw-data replay scenarios

The second method perturbs the **raw telemetry** from the start of the test period and replays
the whole pipeline, so the effect propagates through counters, graph neighbourhoods, GRU
contexts, calibration and episodes, not just the final vector.

```bash
python main.py --data-dir ./my-data --no-serve                         # clean control run
python main.py --data-dir ./my-data --no-serve \
               --scenario dns-gap-30m --compare-run <control_run_id>     # perturbed replay
```

| Scenario | Effect from the start of the test period |
| --- | --- |
| `auth-loss-05` | drops 5 % of authentications, chosen by a hash of the row |
| `process-loss-10` | drops 10 % of process events |
| `dns-gap-30m` | removes the first 30 minutes of DNS |
| `flow-delay-30s` | flows become available 30 seconds later |

Perturbations are implemented as SQL views over the same read-only snapshot, so the control and
the scenario share identical inputs and models trained before the test period are byte-identical
(a test asserts this). `--compare-run` refuses to compare runs whose snapshot, settings, schedule
or evaluation version differ, then reports per-detector, per-budget deltas for windows, episodes
and fusion ablations.

When an authentication is dropped, its key **stays in the denominator**: losing the evidence of an
attack is exactly the failure being measured.

## Interpreting the results

* A large drop under `process_outage` means the fusion model leans on the GRU; check that the
  process sensor is the most reliable one before deploying.
* Small deltas under byte noise mean flow volume is used as weak context, which is desirable
  because byte counts are noisy and easy for an attacker to shape.
* Replay scenarios with zero delta on episodes but a drop on windows indicate that grouping into
  episodes compensates for scattered losses.
