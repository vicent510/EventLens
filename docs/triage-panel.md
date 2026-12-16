# Triage panel, API and security hardening

The panel turns a published run into an analyst workflow: a ranked queue, the evidence behind
each alert, and a review trail. It is served by the same process at the end of a run, or later
with `python main.py --serve-run <run_id>`.

![Triage panel](assets/triage-panel.png)

## Workflow

* **Queue.** Episodes (default), windows or the review sample; filters by detector, period,
  review state and host/account. The panel opens with the detector selected on validation.
* **Detail.** Detector, score, day and rank; the representative authentication with its source
  row; window evidence (pair history, fan-out, recency); process surprise, DNS and flow context of
  the destination; percentiles of each signal; graph relations that existed *before* the access;
  the episode timeline with every witness authentication; additional columns of your export.
* **Review.** A state machine with a mandatory note and a structured closing disposition:

```mermaid
stateDiagram-v2
    [*] --> New
    New --> Reviewing: open investigation
    Reviewing --> Escalated: record evidence
    Reviewing --> Closed: record disposition
    Escalated --> Closed: record disposition
    Closed --> Reviewing: reopen with a note
```

Dispositions: *expected activity*, *worth investigating*, *insufficient evidence*, *duplicate*.
Decisions are append-only, linked to a run and an alert, and never fed back into training.
For the review sample (20 unlabelled test episodes of the preferred detector, chosen by a stable
hash), the panel reports how many were closed, the share judged worth investigating and the mean
time from opening to closing: a lightweight way to estimate precision where labels do not exist.

* **Export.** CSV of the current filter.
* **Deep links.** `/?run=<run_id>&alert=<alert_id>` opens an alert directly.

## API

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/api/runs` | Published runs (their reports) |
| `GET` | `/api/runs/{run_id}/alerts` | Paginated queue; `view`, `detector`, `phase`, `state`, `host`, `page` |
| `GET` | `/api/runs/{run_id}/alerts.csv` | CSV export with the same filters |
| `GET` | `/api/runs/{run_id}/alerts/{alert_id}` | Alert detail, review history and anti-CSRF token |
| `GET` | `/api/runs/{run_id}/review-summary` | Review sample statistics |
| `POST` | `/api/runs/{run_id}/alerts/{alert_id}/reviews` | Append a review `{state, note, disposition}` |

Alert IDs are a stable hash of detector, period, window, destination and (for episodes) account
and source, so a review stays attached to the same alert across panel restarts.

## Security hardening

A triage tool handles sensitive evidence, and a local web server is an attack surface (any web
page the analyst visits can try to talk to `localhost`). The panel is built with only the standard
library and follows these controls:

| Threat | Control |
| --- | --- |
| Exposure to the network | Binds to `127.0.0.1` only |
| DNS rebinding | Every request must carry `Host: 127.0.0.1:<port>` or `localhost:<port>`; anything else gets `403` |
| Cross-site request forgery | `POST` requires an exact `Origin` match **and** an `X-Review-Token` generated per process with `secrets.token_urlsafe(32)` and compared in constant time |
| Cross-site scripting | The frontend never uses `innerHTML`; all values, including attacker-controlled host and account names from the logs, are inserted with `textContent`. Strict `Content-Security-Policy: default-src 'self'` (no inline scripts), `frame-ancestors 'none'`, `base-uri 'none'` |
| MIME confusion, referrer leaks, caching | `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`, `Cache-Control: no-store` |
| Path traversal | Run IDs must match `[0-9a-f]{32}` and alert IDs `[0-9a-f]{24}`; symlinked run folders are refused |
| SQL injection | Parameterised queries only; extra-field lookups open the snapshot read-only |
| CSV / formula injection | Exported cells starting with `= + - @` are prefixed with `'` |
| Oversized or malformed input | Review bodies limited to 16 KiB, JSON object required, notes 1–2 000 characters, dispositions from a closed list |
| Inconsistent review state | Transitions validated inside a `BEGIN IMMEDIATE` transaction; invalid transitions return `409` |

`tests/test_operational.py` exercises the handler directly: it checks that a review without
origin and token is rejected with `403`, that a valid one is stored, that the state machine and
dispositions are enforced and that the CSV export follows the filters.

The panel is designed for single-analyst local use. A shared deployment would add authentication,
per-user authorisation, TLS and an audit log of evidence access.
