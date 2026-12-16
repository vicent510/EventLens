"""Header detection, delimiter probing, column aliases and explicit mappings for user exports."""
import csv
from dataclasses import dataclass
import re

ALIASES = {
    "time": ("timestamp", "event_time", "event_timestamp", "datetime", "date_time"),
    "source_account": ("username", "user", "account", "src_user", "source_user", "user_name"),
    "destination_account": ("dst_user", "target_user", "destination_user", "target_account"),
    "source_host": ("src_host", "source", "origin", "source_computer", "src_ip", "client"),
    "destination_host": ("dst_host", "target", "destination", "destination_computer", "dst_ip", "server"),
    "authentication_type": ("auth_type", "auth_protocol", "auth_method"),
    "logon_type": ("login_type",),
    "orientation": ("auth_orientation",),
    "result": ("outcome", "status"),
    "account": ("username", "user", "user_name"),
    "host": ("hostname", "computer", "device"),
    "process": ("process_name", "executable", "image"),
    "action": ("event_action",),
    "duration": ("duration_seconds", "duration_s"),
    "source_port": ("src_port",),
    "destination_port": ("dst_port",),
    "packets": ("packet_count",),
    "bytes": ("byte_count",),
}
DELIMITERS = (",", ";", "\t", "|")


def normalize(name):
    return re.sub(r"[^a-z0-9]+", "_", name.strip().casefold()).strip("_")


@dataclass(frozen=True)
class InputLayout:
    header: bool
    delimiter: str
    width: int
    indexes: dict
    names: dict
    extra: dict
    features: tuple
    problems: tuple

    def summary(self):
        return {
            "header": self.header, "delimiter": self.delimiter, "columns": self.names,
            "extra": list(self.extra), "features": list(self.features), "problems": list(self.problems),
        }


def find_columns(header, fields, spec):
    tokens = {}
    locations = {}
    for index, name in enumerate(header):
        tokens.setdefault(normalize(name), []).append(index)
        locations.setdefault(name, []).append(index)

    matches = {}
    for name in fields:
        if name in spec.columns:
            matches[name] = locations.get(spec.columns[name], [])
            continue
        direct = tokens.get(name, [])
        matches[name] = direct or [
            index for alias in ALIASES.get(name, ()) for index in tokens.get(alias, ())
        ]
    return matches, locations


def layout(stream, fields, required, spec):
    if spec.header is False:
        return positional(fields, spec.delimiter)

    probes = []
    for delimiter in (spec.delimiter,) if spec.delimiter is not None else DELIMITERS:
        stream.seek(0)
        try:
            header = next(csv.reader(stream, delimiter=delimiter, strict=True), [])
        except csv.Error:
            continue
        matches, locations = find_columns(header, fields, spec)
        strength = (sum(bool(matches[name]) for name in required), sum(map(bool, matches.values())), len(header))
        probes.append((strength, delimiter, header, matches, locations))
    stream.seek(0)
    forced = spec.header is True or bool(spec.columns or spec.extra or spec.features)
    if not probes:
        if forced:
            raise ValueError("The header could not be read")
        return positional(fields, spec.delimiter)
    strength, delimiter, header, matches, locations = max(probes, key=lambda probe: probe[0])
    if not forced and strength[0] < 2:
        return positional(fields, spec.delimiter)

    problems = []
    indexes = {}
    for field in fields:
        candidates = matches[field]
        if len(candidates) == 1:
            indexes[field] = candidates[0]
        elif candidates:
            names = ", ".join(repr(header[index]) for index in candidates)
            problems.append(f"ambiguous columns for {field}: {names}. Set columns.{field}")
        elif field in required or field in spec.columns:
            explicit = spec.columns.get(field)
            target = f" ({explicit!r})" if explicit is not None else ""
            problems.append(f"missing column for {field}{target}. Set columns.{field}")

    if len(set(indexes.values())) != len(indexes):
        problems.append("one source column is mapped to several fields")
    if len(locations) != len(header):
        problems.append("duplicate column names")
    if spec.extra is True:
        mapped = {header[i] for i in indexes.values()}
        extras = [name for name in header if name not in mapped]
    else:
        extras = spec.extra or []
    retained = {}
    for name in dict.fromkeys([*extras, *spec.features]):
        candidates = locations.get(name, [])
        if len(candidates) == 1:
            retained[name] = candidates[0]
        else:
            problems.append(f"additional column missing or ambiguous: {name!r}")

    return InputLayout(True, delimiter, len(header), indexes, {key: header[i] for key, i in indexes.items()},
                       retained, tuple(spec.features), tuple(problems))


def positional(fields, delimiter):
    return InputLayout(False, delimiter or ",", len(fields), dict(zip(fields, range(len(fields)))),
                       {name: index for index, name in enumerate(fields, 1)}, {}, (), ())
