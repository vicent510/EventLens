# Temporal pipeline and features

The hardest part of evaluating a detector on historical logs is not the model, it is time. A
feature computed with one event from the future, a scaler fitted on the whole dataset or a
flow counted before its totals existed silently turns a weak detector into an impressive one.
EventLens is built around a strict rule:

> **A score for an event at second `t` may only use information that was observable strictly
> before `t`, plus the fields of the event itself.**

## Common clock

* Times are kept as integer seconds. For LANL the origin is second 1; for other data it is the
  first authentication second (or the start of the configured interval). Labels never influence
  the origin.
* Day index: `day = floor((t − origin) / 86400)`.
* Scoring windows are fixed 5-minute buckets: a window starts at
  `a = origin + 300·floor((t − origin)/300)`, covers `[a, a+300)` and is scored when it closes.
  A window belongs to the day of its start.
* For an event at `t`, a history of length `W` covers `[t − W, t)`. **All events of the same
  second are scored against the same history and only then added to it.** The original row
  number only breaks ties for stable references.

```mermaid
sequenceDiagram
    participant R as Replay loop
    participant H as Historical state
    participant M as Per-event models
    participant W as Candidate windows
    R->>H: Expire entries older than 10 min / 24 h / 7 d
    R->>W: Close windows that ended before t and summarise them
    R->>H: Read state strictly before t
    R->>M: Score every authentication of second t
    M->>W: Add scores and evidence to the window of each destination
    R->>H: Add all events of second t as one block
```

## Flow availability

LANL gives a flow's start time and duration, but not when the byte and packet totals were
published. Using the start time would let a 30-minute flow "see" bytes that only exist at its
end. EventLens therefore uses `available_at = time + duration` and places the flow in the
window where it becomes available. A missing duration excludes the flow from time-dependent
features (and is counted). For exporters that log flows at their end, `dataset.flow_time: end`
uses the timestamp directly. Both directions are stored, so a host's incoming and outgoing
traffic are separate features.

A worked example: an authentication at `t = 620` uses the 10-minute history `[20, 620)`. If the
account accessed A at 20, B at 599 and A again at 619, the counter returns three
authentications and two destinations. A second authentication in the same second 620 sees the
same three observations. Both then contribute to the fusion window `[601, 901)` of their
destinations. A flow logged at 899 with a duration of 4 s becomes available at 903 and is
therefore **not** part of that window's decision.

## Incremental authentication state

`features.AuthenticationHistory` maintains every counter incrementally, so the replay costs O(1)
amortised per event regardless of how much history exists.

* **10-minute state** is a deque of per-second blocks with exact expiry: accesses per account,
  distinct destinations per account, distinct destinations per source host, distinct sources and
  accounts per destination, and pairs that were *new* when they were added.
* **7-day state** holds pair counts `(account, destination)` and `(source, destination)`, the
  last time each account-destination pair was seen and total accesses per source host. Instead
  of keeping a week of events in memory, expiry reads a second ordered SQL cursor over the same
  table that trails the replay by exactly seven days. A unit test checks that this cursor gives
  identical results to the in-memory window.

## Authentication feature vector (model A)

37 values per authentication, plus two per configured numeric column:

| Group | Values |
| --- | --- |
| Pair history | `log1p` count of (account, destination) and (source, destination) in 7 days |
| Account activity | `log1p` accesses and distinct destinations in 10 minutes |
| Host activity | `log1p` distinct destinations of the source, distinct sources and accounts of the destination, in 10 minutes |
| Recency | `log1p` seconds since the account last reached this destination, with a *never seen* flag |
| Context quality | complete 7-day history available, source equals destination, machine account (`$`) |
| Time of day | `sin` and `cos` of the relative hour |
| Categories | one-hot authentication type (Kerberos, NTLM, Negotiate), logon type (5), orientation (LogOn, LogOff, TGS, TGT) and result, each with separate *missing* and *unknown* positions |
| Custom numeric | signed `log1p(value)` and a missing indicator |

Raw identifiers, the absolute date and anything derived from labels are excluded.

## Baseline signals

**Historical rarity (rule).** The reference every model must beat. A pair never seen in the
last 7 days scores 2 if the 7-day history is complete and 1 if it is not (an unseen pair is
weaker evidence when the system has just started); ties are broken by the number of distinct
destinations the account reached in 10 minutes.

**New-destination bursts (`behavior`).** Lateral movement typically touches several hosts a
source has never contacted, in a short time. For the source host the signal combines

```
strength = w · novelty · ( log1p(n_src) + ½·log1p(n_acct) + max(0, log1p(n_src) − log1p(E)) )
behavior = strength / (1 + strength)
```

where `n_src` and `n_acct` are the destinations that were new for the source host and the
account in the last 10 minutes, `E` is the number of accesses the source usually makes in 10
minutes (its 7-day volume scaled to 10 minutes), `novelty = 1 / (1 + count(source, destination,
7 d))` damps the signal when the current pair is habitual and `w` is 1 with a complete 7-day
history and 0.5 otherwise. A busy server reaching many hosts is therefore not surprising; a
quiet workstation doing it is.

## Window context from other sources

When a 5-minute window closes, the destination host of each candidate receives a summary of the
other sources for that same window:

| Source | Features |
| --- | --- |
| Processes (from the GRU replay) | starts scored, maximum and mean surprise, out-of-vocabulary rate |
| DNS | queries made by the host, distinct resolved hosts |
| Flows | outgoing and incoming flow counts, outgoing and incoming bytes, distinct peers |

If a source is absent from the dataset the features are null (not zero): *zero* means "the
source was available and recorded nothing for this host", *null* means "we cannot know". A flow
with packets but no byte count yields a null byte total rather than a misleading sum.

## Candidates

A candidate is `(destination host, 5-minute window)` with at least one authentication to that
host. Every detector scores the same universe of candidates, so the comparison is fair:

* per-event detectors (rarity, bursts, Isolation Forest, GraphSAGE) contribute the **maximum**
  of their event scores in the window and keep the authentication that produced it as evidence;
* GraphSAGE scores up to three distinct witness authentications per window: those that are best
  according to rarity, bursts and Isolation Forest (scoring every authentication with the graph
  model would multiply the cost for little gain);
* the fusion model scores the window as a whole.
