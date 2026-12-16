"""Input discovery, LANL release recognition and a verified, resumable download of missing files."""
from dataclasses import dataclass
from hashlib import file_digest
import json
from pathlib import Path
import shutil
import sqlite3
import sys
from urllib.request import Request, urlopen

MIRROR = (
    "https://huggingface.co/datasets/Taqui/lanl-cyber-datasets"
    "/resolve/main/lanl-2015"
)
SOURCE_NAMES = {"auth": "auth", "labels": "redteam", "proc": "proc", "dns": "dns", "flows": "flows"}
MANIFEST = {
    "auth": (7626505158, "9c6b0cc261b0edd19324f6fd1839743224938a7f644ed202ca70bd70a89bf672"),
    "labels": (4846, "606635837c684ad11e464075ecf97bc5df325ff7d7f64614d2d8c8af18051669"),
    "proc": (2358611874, "af82f47ebf3ffc6dc392a01f890caa6157a5c7581a2cf0b1821801347f293ae4"),
    "dns": (185104940, "3e1cb718baa6be7af7bd376324285be45d99ee2563d22bc4abf023572120cab9"),
    "flows": (1083479090, "60e0cfeae74f820e7dad42a06291941bd329b547439f12705435927278082f98"),
}


@dataclass(frozen=True)
class Sources:
    profile: str
    files: dict[str, Path]
    digests: dict[str, str]


def digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def discover(settings):
    files = {}
    for role, name in SOURCE_NAMES.items():
        if role in settings.files:
            path = settings.data_dir / settings.files[role]
            if not path.is_file():
                raise ValueError(f"Configured file for {role} does not exist: {path}")
            files[role] = path
            continue
        paths = [
            settings.data_dir / f"{name}{suffix}"
            for suffix in (".txt.gz", ".txt", ".csv.gz", ".csv", ".tsv.gz", ".tsv")
        ]
        present = [path for path in paths if path.is_file()]
        if len(present) > 1:
            raise ValueError(f"Several inputs found for {role}; choose one in dataset.files")
        if present:
            files[role] = present[0]
    return files


def confirm_download(missing, settings, ask=None):
    """Ask before fetching the LANL release; never block a non-interactive session."""
    names = ", ".join(f"{SOURCE_NAMES[role]}.txt.gz" for role in missing)
    size = sum(MANIFEST[role][0] for role in missing) / 2**30
    hint = ("Alternatives: `python main.py --demo` runs a synthetic dataset in about a minute, "
            "`--data-dir PATH` analyses your own logs, or place the LANL files in "
            f"{settings.data_dir} yourself.")
    if settings.assume_yes:
        return
    if ask is None and not sys.stdin.isatty():
        raise ValueError(f"The LANL dataset ({names}, {size:.1f} GiB) is not in {settings.data_dir}. "
                         f"Run again with --yes to download it. {hint}")
    settings.data_dir.mkdir(parents=True, exist_ok=True)
    free = shutil.disk_usage(settings.data_dir).free / 2**30
    print(f"No dataset found in {settings.data_dir}.\n"
          f"EventLens can download the public LANL release: {names}\n"
          f"Download size {size:.1f} GiB, free space {free:.1f} GiB. Files are verified with SHA-256 "
          "and the download can be resumed if interrupted.", flush=True)
    try:
        answer = (ask or input)("Download now? [y/N] ").strip().casefold()
    except EOFError:
        answer = ""
    if answer not in ("y", "yes", "s", "si", "sí"):
        raise ValueError(f"Download cancelled. {hint}")


def download(role, root, offline):
    name = f"{SOURCE_NAMES[role]}.txt.gz"
    destination = root / name
    if offline:
        raise ValueError(f"{name} is missing; place the file in {root} or run without --offline")
    size, expected = MANIFEST[role]
    root.mkdir(parents=True, exist_ok=True)
    lock = sqlite3.connect(root / ".downloads.sqlite", timeout=60)
    try:
        lock.execute("BEGIN IMMEDIATE")
        if destination.exists():
            if destination.stat().st_size != size or digest(destination) != expected:
                raise ValueError(f"The existing file {destination} does not match the manifest")
        else:
            transfer(f"{MIRROR}/{name}", destination, size, expected)
    finally:
        lock.close()
    return destination


def transfer(url, destination, size, expected):
    part = destination.with_suffix(".gz.part")
    metadata = destination.with_suffix(".gz.part.json")
    offset = part.stat().st_size if part.is_file() else 0
    if offset == size and digest(part) == expected:
        part.replace(destination)
        metadata.unlink(missing_ok=True)
        return
    previous = {}
    if metadata.is_file():
        try:
            previous = json.loads(metadata.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            pass
    etag = previous.get("etag") if isinstance(previous, dict) and previous.get("url") == url else None
    if not etag or etag.startswith("W/") or not 0 < offset < size:
        offset = 0
    headers = {"Range": f"bytes={offset}-", "If-Range": etag} if offset else {}
    if shutil.disk_usage(destination.parent).free < size - offset:
        raise ValueError(f"Not enough disk space for {destination.name}")
    print(f"Downloading {destination.name} ({offset}/{size} bytes)", flush=True)
    with urlopen(Request(url, headers=headers), timeout=60) as response:
        current_etag = response.headers.get("ETag")
        resumed = response.status == 206
        if resumed and (not offset or current_etag != etag or response.headers.get("Content-Range") !=
                        f"bytes {offset}-{size - 1}/{size}"):
            metadata.unlink(missing_ok=True)
            raise ValueError(f"Inconsistent resume response for {destination.name}")
        if not resumed and shutil.disk_usage(destination.parent).free + (
            part.stat().st_size if part.exists() else 0
        ) < size:
            raise ValueError(f"Not enough disk space to restart {destination.name}")
        with part.open("ab" if resumed else "wb") as stream:
            metadata.write_text(json.dumps({"url": url, "etag": current_etag}), encoding="utf-8")
            remaining = size - (offset if resumed else 0)
            while remaining:
                chunk = response.read(min(remaining, 1024 * 1024))
                if not chunk:
                    raise ValueError(f"Incomplete download of {destination.name}; run again to resume")
                stream.write(chunk)
                remaining -= len(chunk)
            if response.read(1):
                metadata.unlink(missing_ok=True)
                part.unlink(missing_ok=True)
                raise ValueError(f"The remote size of {destination.name} exceeds the manifest")
    if digest(part) != expected:
        metadata.unlink(missing_ok=True)
        part.unlink(missing_ok=True)
        raise ValueError(f"The SHA-256 of {destination.name} does not match the manifest")
    part.replace(destination)
    metadata.unlink(missing_ok=True)


def resolve(settings):
    files = discover(settings)
    expected_sizes = {
        role for role, path in files.items() if path.stat().st_size == MANIFEST[role][0]
    }
    hashes = {}
    if settings.mode != "local":
        hashes = {role: digest(files[role]) for role in sorted(expected_sizes)}
    verified = {role for role, value in hashes.items() if value == MANIFEST[role][1]}
    lanl = settings.mode == "lanl"
    if settings.mode == "auto" and not settings.files and not settings.formats:
        if verified and verified != files.keys():
            raise ValueError("LANL files are mixed with other files; choose a folder with --data-dir")
        if not files and settings.data_dir.exists():
            unexpected = [p for p in settings.data_dir.iterdir()
                          if not p.name.startswith(".") and not p.name.endswith((".part", ".part.json"))]
            if unexpected:
                raise ValueError("The data folder is not recognised; configure dataset.files")
        lanl = not files or verified == files.keys()
    if lanl:
        if verified != files.keys():
            raise ValueError("The folder contains files that do not match the LANL release")
        if (settings.timestamp_format != "relative_seconds" or settings.formats
                or settings.flow_time != "start"):
            raise ValueError("The LANL profile uses its own format; use local mode to customise it")
        missing = [role for role in SOURCE_NAMES if role not in files]
        if missing and not settings.offline:
            confirm_download(missing, settings)
        for role in missing:
            files[role] = download(role, settings.data_dir, settings.offline)
            hashes[role] = MANIFEST[role][1]
    if "auth" not in files:
        raise ValueError(f"The authentication file is missing in {settings.data_dir}")
    for role in files:
        if role not in hashes:
            hashes[role] = digest(files[role])
    return Sources("lanl" if lanl else "local", files, hashes)
