# Data and input contract

## The LANL reference dataset

The benchmark dataset is the Los Alamos National Laboratory *Comprehensive, Multi-Source
Cyber-Security Events* release: 58 consecutive days of de-identified telemetry from LANL's
internal enterprise network at one-second resolution, with a list of authentications
performed by a red team during the collection.
[Official description](https://csr.lanl.gov/data/cyber1/) ·
[DOI 10.17021/1179829](https://doi.org/10.17021/1179829)

| File | Compressed size | Fields, in order | Use in EventLens |
| --- | ---: | --- | --- |
| `auth.txt.gz` | 7.10 GiB | time, source user@domain, destination user@domain, source computer, destination computer, authentication type, logon type, orientation, success/failure | Scored events, historical profiles, graph edges |
| `proc.txt.gz` | 2.20 GiB | time, user@domain, computer, process name, start/end | Next-process prediction (GRU), host activity |
| `dns.txt.gz` | 177 MiB | time, source computer, resolved computer | Resolution breadth per host and window |
| `flows.txt.gz` | 1.01 GiB | time, duration, source computer, source port, destination computer, destination port, protocol, packets, bytes | Volume, direction and peers per host |
| `redteam.txt.gz` | 4.7 KiB | time, user@domain, source computer, destination computer | Ground truth for evaluation and for fitting the fusion model |

Important properties of the data that shaped the design:

* **Identifiers are consistent across sources.** The same computer ID appears in
  authentication, process, DNS and flow records, which is what makes host-level fusion possible.
* **DNS resolves to computers**, not names or IPs, so DNS features describe host-to-host
  resolution patterns.
* **Processes carry only an anonymised name and Start/End.** There is no parent, command line or
  process ID, so process trees cannot be reconstructed; the GRU models *which* process starts next.
* **Flows give a start time and a duration** but not when the totals became observable. EventLens
  adopts the conservative policy `available_at = time + duration` (see
  [temporal pipeline](temporal-pipeline.md)).
* **Failures are only logged for users with at least one success** in the collection.
* **The red-team file has 749 rows and 715 unique keys**, heavily concentrated: days 8 and 12
  alone hold 482 keys. Any per-event average is dominated by a few days, which is why EventLens
  reports results per day and per period.

### Automatic download

The dataset is **not** stored in this repository. LANL distributes the files through a request
form; when they are missing, EventLens offers to fetch them from a public mirror on Hugging Face. Nothing is trusted blindly: every file is
pinned in a manifest by size and SHA-256 and only files matching it are accepted.

| File | Bytes | SHA-256 |
| --- | ---: | --- |
| `auth.txt.gz` | 7 626 505 158 | `9c6b0cc261b0edd19324f6fd1839743224938a7f644ed202ca70bd70a89bf672` |
| `proc.txt.gz` | 2 358 611 874 | `af82f47ebf3ffc6dc392a01f890caa6157a5c7581a2cf0b1821801347f293ae4` |
| `dns.txt.gz` | 185 104 940 | `3e1cb718baa6be7af7bd376324285be45d99ee2563d22bc4abf023572120cab9` |
| `flows.txt.gz` | 1 083 479 090 | `60e0cfeae74f820e7dad42a06291941bd329b547439f12705435927278082f98` |
| `redteam.txt.gz` | 4 846 | `606635837c684ad11e464075ecf97bc5df325ff7d7f64614d2d8c8af18051669` |

The downloader (`sources.transfer`):

1. checks free disk space for the remaining bytes;
2. writes to `<name>.part` and records the URL and strong `ETag` next to it;
3. on restart, resumes with `Range` + `If-Range` only if the server answers `206` with the same
   ETag and an exact `Content-Range`; otherwise it restarts from zero;
4. refuses a response larger than the manifest size;
5. verifies the SHA-256 and renames the file into place atomically.

An SQLite lock serialises concurrent launches. If you already have the files, drop them into
`datasets/`: they are verified and reused, and only missing files are downloaded.

| Situation | Behaviour |
| --- | --- |
| `datasets/` empty, mode `auto` | Shows the files, download size and free disk space and asks for confirmation; `--yes` accepts without asking. Without a terminal (CI, scripts) it stops with instructions instead of waiting |
| `datasets/` contains files matching the manifest | Reuse them; missing files are downloaded after the same confirmation |
| `datasets/` contains other compatible files | Local profile |
| A mix of LANL and other files | Stop with a diagnostic |
| `--data-dir` or `dataset.mode: local` | Local files only, never downloads |
| `--offline` | Never touches the network; fails early if something is missing |

## Using your own data

Only an authentication table is required. Processes, DNS, flows and labels are optional: the
pipeline enables the stages the data supports and reports what was skipped and why.

### Recognised files and formats

* For every source EventLens looks for `auth`, `proc`, `dns`, `flows` and `redteam` with the
  extensions `.txt`, `.csv`, `.tsv` and their `.gz` variants. Other names are declared in
  `dataset.files`.
* Files **without a header** are read positionally in the LANL column order.
* Files **with a header** are detected automatically; `,` `;` tab and `|` delimiters are probed.
  Columns are resolved by explicit mapping first, then by canonical name, then by alias
  (`username`, `src_host`, `target`, `outcome`...). Two candidate columns for the same field are
  an error that asks for an explicit mapping instead of guessing.
* Timestamps can be relative seconds, Unix seconds, Unix milliseconds or ISO 8601, per source.
  Naive ISO 8601 times require `dataset.timezone`; ambiguous local times around a DST change are
  rejected rather than silently shifted.

```bash
python main.py --data-dir ./my-data --inspect-data   # show detected delimiter, mapping and problems
python main.py --data-dir ./my-data --validate-only  # parse every row and publish the audit only
python main.py --data-dir ./my-data                  # full run
```

### Mapping an arbitrary export

```yaml
dataset:
  mode: local
  root: ./my-data
  files:
    auth: logons.tsv.gz
  formats:
    auth:
      timestamp_format: iso8601
      columns:              # EventLens field: header in your file
        time: EventTime
        source_account: TargetUserName
        source_host: WorkstationName
        destination_host: Computer
      extra: [LogonId]      # shown in the panel, never used by the models
      features: [RiskScore] # numeric columns appended to the Isolation Forest vector
  timezone: Europe/Madrid
```

* `extra` keeps the listed columns (or all non-canonical columns with `extra: true`) in a side
  table keyed by source row. The panel shows them in the alert detail.
* `features` adds numeric authentication columns to the Isolation Forest. Each value enters as
  a signed `log1p` plus a missing-value indicator, and invalid values are counted per column in
  the report. Use only values that are known at the moment of the event.

See [`eventlens.example.yml`](../eventlens.example.yml) for every option.

### Minimum fields

| Source | Required | Optional |
| --- | --- | --- |
| Authentication | time, source account, source host, destination host | destination account, authentication type, logon type, orientation, result |
| Processes | time, host, process, action | account |
| DNS | time, source host, resolved host | — |
| Flows | time, duration, source host, destination host | ports, protocol, packets, bytes |
| Labels | time, source account, source host, destination host | — |

## Normalised representation

* Each row keeps its physical `source_row` (1-based line number), so every alert is traceable to
  the original export.
* `?` and empty strings become typed nulls. A null, an unknown category and an invalid value are
  kept distinct: models see separate indicator positions for *missing* and *unknown*.
* Rows with the wrong width, an invalid timestamp, missing identity fields or out-of-range
  numbers are rejected and counted by reason, with up to 20 examples (line and reason) in the
  report. Duplicated telemetry rows are kept, because repetition is information.
* Source and destination are kept even when equal (local logons). Authentication type, logon
  type, orientation and result are encoded separately.
* Raw account and host identifiers are **never** model inputs. They are used only to look up
  history, so a model cannot memorise "this host was attacked in training".

## Labels and the unit of evaluation

A positive key is the tuple `(time, source account, source host, destination host)`. The label
file is deduplicated into the `reference` table and matched to authentication events by exact
equality of the four fields, independently of feature computation.

| Match result | Treatment |
| --- | --- |
| Key repeated in the label file | One positive key |
| One or several matching authentications | One key, attached to the candidate window of its destination |
| No matching authentication | Stays in the denominator of end-to-end recall as a coverage loss |

A candidate window is *known positive* if it contains at least one matched key and *unlabelled*
otherwise. Unlabelled is not the same as benign: most unlabelled windows are benign, but some may
be undocumented malicious or administrative activity. This is why EventLens reports recall of
known keys under a review budget instead of precision.

## Synthetic demonstration data

`python main.py --demo` generates a deterministic 10-day enterprise in LANL format
(`src/eventlens/synthetic.py`) and analyses it. It exists so that anyone can run the complete
system in about a minute without downloading 11 GB.

| Population | Behaviour |
| --- | --- |
| 120 users | Office hours, a home workstation, 2–4 habitual servers per department; 3 % of accesses go to servers never used before; 2 % failures |
| Machine accounts | Kerberos ticket renewals every ~30 minutes, day and night |
| Servers | Periodic service processes (`sqlservr.exe`, `w3wp.exe`, `lsass.exe`...) |
| Backup service | Nightly NTLM sweep from `BKP01` to every server: a large, regular fan-out |
| 3 administrators | Daily NTLM/RDP logons to many random hosts with PowerShell and MMC |
| Software rollout | On the last day a new server `APP05` is reached for the first time by ~60 % of users |
| 10 attack campaigns | Foothold on a user workstation → 4–7 NTLM hops to never-visited hosts → pivot with a harvested admin credential → 3–6 more hosts → collection on file and database servers. Each hop leaves `psexesvc.exe`/`cmd.exe`/`procdump.exe`-style starts, DNS lookups and SMB/RPC flows. |

The benign confounders are deliberate: they produce exactly the kind of novelty and fan-out that
fools single-signal rules. The data is still much simpler than a real network, so the demo shows
*how* the system works, not how well it would perform in production.
