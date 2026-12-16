"""Validated configuration: factory defaults, then eventlens.yml or --config, then command-line flags."""
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

TIMESTAMP_FORMATS = ("relative_seconds", "unix_seconds", "unix_milliseconds", "iso8601")


@dataclass(frozen=True)
class SourceFormat:
    header: bool | str = "auto"
    delimiter: str | None = None
    columns: dict[str, str] = field(default_factory=dict)
    extra: bool | list[str] = False
    features: list[str] = field(default_factory=list)
    timestamp_format: str | None = None


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    output_dir: Path
    mode: str
    offline: bool
    timestamp_format: str
    null_values: tuple[str, ...]
    files: dict[str, str]
    formats: dict[str, SourceFormat]
    seed: int
    trees: int
    sample_size: int
    reservoir_size: int
    budgets: tuple[int, ...]
    fusion_min_positives: int = 20
    boosting_rounds: int = 40
    profile: str = "standard"
    timezone: str | None = None
    flow_time: str = "start"
    cutoffs: dict[str, int] = field(default_factory=dict)
    interval: tuple[int, int] | None = None
    ordered_input: bool = False
    assume_yes: bool = False


def section(value, name, allowed):
    if not isinstance(value, dict):
        raise ValueError(f"{name} must be a mapping")
    unknown = value.keys() - set(allowed)
    if unknown:
        raise ValueError(f"{name} contains unknown keys: {', '.join(sorted(unknown))}")
    return value


def positive_int(value, name, minimum=1):
    if type(value) is not int or value < minimum:
        raise ValueError(f"{name} must be an integer >= {minimum}")
    return value


def load_settings(root, args):
    path = args.config or root / "eventlens.yml"
    data = {}
    if args.config or (path.is_file() and not getattr(args, "demo", False)):
        try:
            import yaml
        except ModuleNotFoundError as error:
            raise ValueError("Install the dependencies in requirements.txt to read YAML") from error
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as error:
            raise ValueError(f"Invalid YAML in {path}: {error}") from error
        if data is None:
            data = {}
    data = section(data, "configuration", {"dataset", "pipeline", "alerts", "artifacts"})
    dataset = section(data.get("dataset", {}), "dataset", {
        "mode", "root", "timestamp_format", "files", "formats", "null_values", "timezone", "flow_time",
        "ordered",
    })
    pipeline = section(data.get("pipeline", {}), "pipeline", {
        "profile", "seed", "trees", "sample_size", "reservoir_size", "fusion_min_positives", "boosting_rounds",
        "cutoffs", "interval",
    })
    alerts = section(data.get("alerts", {}), "alerts", {"daily_review_budgets"})
    artifacts = section(data.get("artifacts", {}), "artifacts", {"root"})
    mode = "local" if args.data_dir else dataset.get("mode", "auto")
    ordered = dataset.get("ordered", False)
    if type(ordered) is not bool:
        raise ValueError("dataset.ordered must be a boolean")
    if mode not in ("auto", "local", "lanl"):
        raise ValueError("dataset.mode must be auto, local or lanl")
    timestamp_format = dataset.get("timestamp_format", "relative_seconds")
    if timestamp_format not in TIMESTAMP_FORMATS:
        raise ValueError("dataset.timestamp_format is not valid")
    timezone = dataset.get("timezone")
    if timezone is not None:
        if not isinstance(timezone, str):
            raise ValueError("dataset.timezone must be an IANA time zone identifier")
        try:
            ZoneInfo(timezone)
        except ZoneInfoNotFoundError as error:
            raise ValueError(f"Unknown time zone: {timezone}") from error
    flow_time = dataset.get("flow_time", "start")
    if flow_time not in ("start", "end"):
        raise ValueError("dataset.flow_time must be start or end")
    cutoffs = section(pipeline.get("cutoffs", {}), "pipeline.cutoffs",
                      {"fit_start", "fusion_start", "fusion_second",
                       "validation_start", "test_start", "test_end"})
    if any(type(value) is not int for value in cutoffs.values()):
        raise ValueError("pipeline.cutoffs values must be integer seconds")
    interval = pipeline.get("interval")
    if interval is not None and (
        not isinstance(interval, list) or len(interval) != 2
        or any(type(value) is not int for value in interval) or interval[0] >= interval[1]
    ):
        raise ValueError("pipeline.interval must be [start, end) in seconds with start before end")
    profile = pipeline.get("profile", "standard")
    if profile not in ("standard", "research"):
        raise ValueError("pipeline.profile must be standard or research")
    defaults = {"auth", "labels", "proc", "dns", "flows"}
    files = section(dataset.get("files", {}), "dataset.files", defaults)
    for name in files.values():
        if not isinstance(name, str) or not name.strip():
            raise ValueError("Each configured file must be a path")
    formats = {}
    for key, raw in section(dataset.get("formats", {}), "dataset.formats", defaults).items():
        raw = section(raw, f"dataset.formats.{key}", {
            "header", "delimiter", "columns", "extra", "features", "timestamp_format",
        })
        spec = SourceFormat(**raw)
        if (type(spec.header) is not bool and spec.header != "auto") or (
            spec.delimiter is not None and
            (not isinstance(spec.delimiter, str) or len(spec.delimiter) != 1 or spec.delimiter in "\r\n\0")
        ):
            raise ValueError(f"Invalid header or delimiter for {key}")
        if not isinstance(spec.columns, dict) or any(
            not isinstance(k, str) or not isinstance(v, str) for k, v in spec.columns.items()
        ) or (spec.columns and spec.header is False):
            raise ValueError(f"The column mapping of {key} requires a header")
        for option, values in (("extra", spec.extra), ("features", spec.features)):
            if option == "extra" and type(values) is bool:
                continue
            if not isinstance(values, list) or not all(isinstance(value, str) and value for value in values):
                raise ValueError(f"{key}.{option} must be a list of names")
            if len(set(values)) != len(values):
                raise ValueError(f"{key}.{option} contains duplicate names")
        if (spec.extra or spec.features) and spec.header is False:
            raise ValueError(f"{key}: additional columns require a header")
        if spec.features and key != "auth":
            raise ValueError("features is only available for authentication")
        if spec.timestamp_format is not None and spec.timestamp_format not in TIMESTAMP_FORMATS:
            raise ValueError(f"{key}.timestamp_format is not valid")
        formats[key] = spec
    null_values = dataset.get("null_values", ["?", ""])
    if not isinstance(null_values, list) or not all(isinstance(v, str) for v in null_values):
        raise ValueError("dataset.null_values must be a list of strings")
    budgets = alerts.get("daily_review_budgets", [10, 50, 100])
    if not isinstance(budgets, list) or not budgets:
        raise ValueError("alerts.daily_review_budgets must be a list of positive integers")
    sample_size = positive_int(pipeline.get("sample_size", 256), "sample_size", 2)
    return Settings(
        data_dir=(args.data_dir or path.parent / dataset.get("root", "datasets")).resolve(),
        output_dir=(args.output_dir or path.parent / artifacts.get("root", "artifacts")).resolve(),
        mode=mode,
        offline=args.offline,
        timestamp_format=timestamp_format,
        null_values=tuple(null_values),
        files=files,
        formats=formats,
        seed=positive_int(pipeline.get("seed", 2026), "seed", 0),
        trees=positive_int(pipeline.get("trees", 128), "trees"),
        sample_size=sample_size,
        reservoir_size=positive_int(pipeline.get("reservoir_size", 4096), "reservoir_size", sample_size),
        budgets=tuple(sorted({positive_int(v, "daily_review_budgets") for v in budgets})),
        fusion_min_positives=positive_int(pipeline.get("fusion_min_positives", 20), "fusion_min_positives"),
        boosting_rounds=positive_int(pipeline.get("boosting_rounds", 40), "boosting_rounds"),
        profile=profile,
        timezone=timezone,
        flow_time=flow_time,
        cutoffs=cutoffs,
        interval=tuple(interval) if interval is not None else None,
        ordered_input=ordered,
        assume_yes=bool(getattr(args, "yes", False)),
    )
