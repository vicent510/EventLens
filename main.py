"""Launcher: checks the Python version, prepares an isolated environment if needed and starts the CLI."""
from importlib.util import find_spec
from pathlib import Path
import sqlite3
import subprocess
import sys
import venv

ROOT = Path(__file__).resolve().parent
DEPENDENCIES = ("numpy", "yaml")


def isolated_python():
    environment = ROOT / ".venv"
    return environment / ("Scripts/python.exe" if sys.platform == "win32" else "bin/python")


def prepare_environment():
    python = isolated_python()
    check = "import numpy, yaml"
    lock = sqlite3.connect(ROOT / ".environment.sqlite", timeout=120)
    try:
        lock.execute("BEGIN IMMEDIATE")
        if not python.is_file():
            venv.EnvBuilder(with_pip=True).create(python.parent.parent)
        result = subprocess.run([str(python), "-c", check], capture_output=True)
        if result.returncode:
            subprocess.run(
                [str(python), "-m", "pip", "install", "--no-input", "-r", str(ROOT / "requirements.txt")],
                check=True,
            )
    finally:
        lock.close()
    return python


def launch():
    if sys.version_info < (3, 11):
        print("EventLens requires Python 3.11 or later", file=sys.stderr)
        return 1
    arguments = sys.argv[1:]
    packages = DEPENDENCIES
    if "--inspect-data" in arguments:
        has_config = (ROOT / "eventlens.yml").is_file() or any(
            arg == "--config" or arg.startswith("--config=") for arg in arguments
        )
        packages = ("yaml",) if has_config else ()
    if "--help" not in arguments and "-h" not in arguments and any(
        find_spec(package) is None for package in packages
    ):
        if "--offline" in arguments:
            python = isolated_python()
            if python.is_file() and Path(sys.executable).absolute() != python.absolute():
                checked = subprocess.run([str(python), "-c", "import " + ", ".join(packages)],
                                         capture_output=True)
                if checked.returncode == 0:
                    return subprocess.call([str(python), str(ROOT / "main.py"), *arguments])
            print("Dependencies are missing from the local environment. "
                  "Run EventLens once online before using --offline.",
                  file=sys.stderr)
            return 1
        try:
            python = prepare_environment()
            return subprocess.call([str(python), str(ROOT / "main.py"), *arguments])
        except (OSError, sqlite3.Error, subprocess.CalledProcessError) as error:
            print(f"Could not prepare the EventLens environment: {error}", file=sys.stderr)
            return 1
    sys.path.insert(0, str(ROOT / "src"))
    from eventlens.cli import main

    return main(ROOT)


if __name__ == "__main__":
    raise SystemExit(launch())
