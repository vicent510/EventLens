"""Raw-telemetry perturbations from the start of the test period, as SQL views over the snapshot."""
from hashlib import blake2b

REPLAYS = ("auth-loss-05", "process-loss-10", "dns-gap-30m", "flow-delay-30s")


def install_scenario(connection, scenario, schedule, seed, telemetry):
    if scenario not in REPLAYS:
        raise ValueError(f"Unknown scenario: {scenario}")
    boundary = schedule.test_start
    metadata = {"name": scenario, "from_second": boundary, "seed": seed, "scope": "raw_replay"}

    def retained(row, rate):
        token = f"{seed}/{scenario}/{row}".encode()
        draw = int.from_bytes(blake2b(token, digest_size=8).digest()) / 2**64
        return draw >= rate

    connection.create_function("retained", 2, retained, deterministic=True)
    connection.create_function("scenario_start", 0, lambda: boundary, deterministic=True)
    if scenario == "auth-loss-05":
        connection.execute("""
            CREATE TEMP VIEW auth AS
            SELECT * FROM normalized.auth WHERE time < scenario_start() OR retained(source_row, 0.05)
        """)
    elif scenario == "process-loss-10":
        require(telemetry, "proc")
        connection.execute("""
            CREATE TEMP VIEW process AS
            SELECT * FROM normalized.process WHERE time < scenario_start() OR retained(source_row, 0.10)
        """)
    elif scenario == "dns-gap-30m":
        require(telemetry, "dns")
        connection.execute("""
            CREATE TEMP VIEW dns AS SELECT * FROM normalized.dns
            WHERE available < scenario_start() OR available >= scenario_start() + 1800
        """)
    else:
        require(telemetry, "flows")
        metadata["flow_delay_seconds"] = 30
    return metadata


def require(telemetry, source):
    if not telemetry.get(source, {}).get("accepted", 0):
        raise ValueError(f"The replay scenario requires the {source} source")


def compare_replays(control, scenario):
    if control.get("replay_scenario") or control.get("status") != "scored":
        raise ValueError("The control must be an unperturbed scoring run")
    for field in ("input_snapshot", "settings", "schedule", "evaluation_version"):
        if control.get(field) != scenario.get(field):
            raise ValueError(f"The control and the scenario differ in {field}")
    result = {"control_run": control["run_id"]}
    for metric, output in (("coverage", "deltas"), ("episode_coverage", "episode_deltas"),
                           ("fusion_ablations", "ablation_deltas")):
        baseline = {(row["phase"], row["detector"], row["budget"]): row
                    for row in control.get(metric, [])}
        deltas = []
        for row in scenario.get(metric, []):
            if row["phase"] not in ("test", "stability"):
                continue
            reference = baseline.get((row["phase"], row["detector"], row["budget"]))
            if reference is None:
                continue
            original, perturbed = reference["coverage"], row["coverage"]
            deltas.append({
                **row, "control_recovered": reference["recovered"],
                "control_matched": reference["matched_keys"],
                "coverage_delta": perturbed - original if perturbed is not None and original is not None else None,
            })
        result[output] = deltas
    return result
