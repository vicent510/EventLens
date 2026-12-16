"""Incremental, strictly causal authentication state, the Isolation Forest vector and the burst signal."""
from collections import Counter, deque
from itertools import groupby
from math import copysign, cos, log1p, pi, sin

TEN_MINUTES = 600
SEVEN_DAYS = 604800
CATEGORIES = (
    ("authentication_type", ("kerberos", "ntlm", "negotiate")),
    ("logon_type", ("interactive", "network", "service", "batch", "remoteinteractive")),
    ("orientation", ("logon", "logoff", "tgs", "tgt")),
    ("result", ("success", "failure", "fail")),
)


def decrement(counter, key, count=1):
    counter[key] -= count
    if counter[key] == 0:
        del counter[key]


def burst_score(evidence):
    source = evidence["source_novel_destinations_10m"]
    account = evidence["account_novel_destinations_10m"]
    novelty = 1.0 / (1 + evidence["source_destination_count_7d"])
    weight = 1.0 if evidence["complete_7d_history"] else 0.5
    expected = evidence["source_expected_accesses_10m"]
    unusual = max(0.0, log1p(source) - log1p(expected))
    strength = weight * novelty * (log1p(source) + 0.5 * log1p(account) + unusual)
    return strength / (1 + strength)


class AuthenticationHistory:
    def __init__(self, origin, expiration_rows=None):
        self.origin = origin
        self.short = deque()
        self.novel_account_pairs = Counter()
        self.novel_host_pairs = Counter()
        self.novel_account_destinations = Counter()
        self.novel_host_destinations = Counter()
        self.long = deque()
        self.expiration_rows = iter(expiration_rows) if expiration_rows is not None else None
        self.next_expiration = None
        self.accesses = Counter()
        self.destinations = Counter()
        self.recent_pairs = Counter()
        self.source_destinations = Counter()
        self.recent_host_pairs = Counter()
        self.destinations_received = Counter()
        self.recent_destination_pairs = Counter()
        self.known_sources = Counter()
        self.account_pairs = Counter()
        self.host_pairs = Counter()
        self.source_totals = Counter()
        self.last_account_pair = {}

    def evict_long(self, account_pair, host_pair, count):
        decrement(self.account_pairs, account_pair, count)
        decrement(self.host_pairs, host_pair, count)
        decrement(self.source_totals, host_pair[0], count)
        if account_pair not in self.account_pairs:
            self.last_account_pair.pop(account_pair, None)

    def expire(self, time):
        while self.short and self.short[0][0] < time - TEN_MINUTES:
            _, pair, host_pair, count, new_account, new_host = self.short.popleft()
            if new_account:
                self.remove_peer(self.novel_account_pairs, self.novel_account_destinations, pair)
            if new_host:
                self.remove_peer(self.novel_host_pairs, self.novel_host_destinations, host_pair)
            decrement(self.accesses, pair[0], count)
            decrement(self.recent_pairs, pair, count)
            decrement(self.recent_host_pairs, host_pair, count)
            if host_pair not in self.recent_host_pairs:
                decrement(self.source_destinations, host_pair[0])
                decrement(self.destinations_received, host_pair[1])
            destination_and_account = (host_pair[1], pair[0])
            decrement(self.recent_destination_pairs, destination_and_account, count)
            if destination_and_account not in self.recent_destination_pairs:
                decrement(self.known_sources, host_pair[1])
            if pair not in self.recent_pairs:
                decrement(self.destinations, pair[0])
        while self.long and self.long[0][0] < time - SEVEN_DAYS:
            _, account_pair, host_pair, count = self.long.popleft()
            self.evict_long(account_pair, host_pair, count)
        if self.expiration_rows is not None:
            if self.next_expiration is None:
                self.next_expiration = next(self.expiration_rows, None)
            while self.next_expiration is not None and self.next_expiration[0] < time - SEVEN_DAYS:
                _, account, source, destination = self.next_expiration
                self.evict_long((account, destination), (source, destination), 1)
                self.next_expiration = next(self.expiration_rows, None)

    @staticmethod
    def add_peer(pairs, hosts, key):
        if key not in pairs:
            hosts[key[0]] += 1
        pairs[key] += 1

    @staticmethod
    def remove_peer(pairs, hosts, key):
        decrement(pairs, key)
        if key not in pairs:
            decrement(hosts, key[0])

    def add(self, time, account_pair, host_pair, count, new_account, new_host):
        self.short.append((time, account_pair, host_pair, count, new_account, new_host))
        if new_account:
            self.add_peer(self.novel_account_pairs, self.novel_account_destinations, account_pair)
        if new_host:
            self.add_peer(self.novel_host_pairs, self.novel_host_destinations, host_pair)
        if self.expiration_rows is None:
            self.long.append((time, account_pair, host_pair, count))
        account = account_pair[0]
        self.accesses[account] += count
        if account_pair not in self.recent_pairs:
            self.destinations[account] += 1
        self.recent_pairs[account_pair] += count
        if host_pair not in self.recent_host_pairs:
            self.source_destinations[host_pair[0]] += 1
            self.destinations_received[host_pair[1]] += 1
        self.recent_host_pairs[host_pair] += count
        destination_and_account = (host_pair[1], account)
        if destination_and_account not in self.recent_destination_pairs:
            self.known_sources[host_pair[1]] += 1
        self.recent_destination_pairs[destination_and_account] += count
        self.account_pairs[account_pair] += count
        self.host_pairs[host_pair] += count
        self.source_totals[host_pair[0]] += count
        self.last_account_pair[account_pair] = time

    def features(self, event):
        pair = (event.source_account, event.destination_host)
        known = self.account_pairs[pair]
        origin_pair = (event.source_host, event.destination_host)
        recent_destinations = self.destinations[event.source_account]
        source_fanout = self.source_destinations[event.source_host]
        destination_fanin = self.destinations_received[event.destination_host]
        destination_accounts = self.known_sources[event.destination_host]
        last_time = self.last_account_pair.get(pair)
        recency = event.time - last_time if last_time is not None else None
        complete = event.time - self.origin >= SEVEN_DAYS
        exposure = min(SEVEN_DAYS, max(TEN_MINUTES, event.time - self.origin))
        expected = self.source_totals[event.source_host] * TEN_MINUTES / exposure
        hour = 2 * pi * ((event.time - self.origin) % 86400) / 86400
        vector = [
            log1p(known), log1p(self.host_pairs[origin_pair]),
            log1p(self.accesses[event.source_account]), log1p(recent_destinations),
            log1p(source_fanout), log1p(destination_fanin), log1p(destination_accounts),
            log1p(recency or 0), float(recency is None),
            float(complete), float(event.source_host == event.destination_host),
            float(event.source_account.partition("@")[0].endswith("$")), sin(hour), cos(hour),
        ]
        for attribute, categories in CATEGORIES:
            value = getattr(event, attribute)
            token = value.casefold() if value is not None else None
            vector.extend(float(token == category) for category in categories)
            vector.extend((float(token is None), float(token is not None and token not in categories)))
        for value in event.numeric_context:
            vector.extend((0.0, 1.0) if value is None else (copysign(log1p(abs(value)), value), 0.0))
        # Novelty with incomplete history is weaker evidence than a complete seven-day lookback.
        novelty = (2 if complete else 1) if known == 0 else 0
        return tuple(vector), (novelty, recent_destinations), {
            "account_destination_count_7d": known,
            "source_destination_count_7d": self.host_pairs[origin_pair],
            "source_novel_destinations_10m": self.novel_host_destinations[event.source_host],
            "source_expected_accesses_10m": round(expected, 3),
            "account_novel_destinations_10m": self.novel_account_destinations[event.source_account],
            "account_distinct_destinations_10m": recent_destinations,
            "source_distinct_destinations_10m": source_fanout,
            "destination_distinct_sources_10m": destination_fanin,
            "destination_distinct_accounts_10m": destination_accounts,
            "account_destination_recency_s": recency,
            "complete_7d_history": complete,
        }


def feature_stream(events, origin, expiration_rows=None):
    history = AuthenticationHistory(origin, expiration_rows)
    for time, block in groupby(events, key=lambda event: event.time):
        history.expire(time)
        pending = Counter()
        for event in block:
            yield event, *history.features(event)
            pending[(event.source_account, event.source_host, event.destination_host)] += 1
        novel_accounts = {key for account, _, destination in pending
                          if (key := (account, destination)) not in history.account_pairs}
        novel_hosts = {key for _, source, destination in pending
                       if (key := (source, destination)) not in history.host_pairs}
        for (account, source, destination), count in pending.items():
            account_pair = (account, destination)
            host_pair = (source, destination)
            history.add(time, account_pair, host_pair, count,
                        account_pair in novel_accounts, host_pair in novel_hosts)
