"""Feature-level stress tests of the frozen fusion model (source outages and volume noise)."""
from dataclasses import dataclass
from hashlib import blake2b
from math import expm1, log1p


@dataclass(frozen=True)
class Scenario:
    name: str
    affected: str
    rate: float = 1.0


def scenarios(profile):
    standard = (
        Scenario("process_outage", "process"),
        Scenario("dns_outage", "dns"),
        Scenario("flow_volume_noise_20", "flow_volume", 0.20),
    )
    if profile == "standard":
        return standard
    return standard + (
        Scenario("flows_outage", "flow"),
        Scenario("process_and_dns_outage", "process,dns"),
        Scenario("graph_outage", "graph"),
        Scenario("flow_volume_noise_05", "flow_volume", 0.05),
        Scenario("flow_volume_noise_50", "flow_volume", 0.50),
    )


def perturb(vector, columns, scenario, *, seed, start, host):
    affected = set(scenario.affected.split(","))
    result = list(vector)
    for index, name in enumerate(columns):
        family = name.partition("_")[0]
        if family in affected:
            result[index] = float("nan")
        elif scenario.affected == "flow_volume" and name in ("flow_out_bytes", "flow_in_bytes"):
            value = vector[index]
            if value != value:
                continue
            key = f"{seed}/{start}/{host}/{name}".encode()
            noise = int.from_bytes(blake2b(key, digest_size=8).digest()) / (2**64 - 1)
            multiplier = 1 + scenario.rate * (2 * noise - 1)
            result[index] = log1p(round(expm1(value) * multiplier))
    return result


def compare(clean, scenarios_coverage):
    baseline = {(row["phase"], row["budget"]): row for row in clean if row["detector"] == "fusion"}
    result = []
    for row in scenarios_coverage:
        if row["phase"] not in ("test", "stability"):
            continue
        reference = baseline.get((row["phase"], row["budget"]))
        if reference is None:
            continue
        control, observed = reference["coverage"], row["coverage"]
        result.append({
            **row, "scenario": row["detector"], "control_recovered": reference["recovered"],
            "coverage_delta": observed - control if observed is not None and control is not None else None,
        })
    return result
