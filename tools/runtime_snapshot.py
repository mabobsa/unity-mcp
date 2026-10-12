"""Capture and compare server runtimes without importing server dependencies."""
import argparse
import importlib.metadata
import json
from pathlib import Path
import platform
import re
import sys


def snapshot():
    return {
        "schemaVersion": 1,
        "sourceExecutable": sys.executable,
        "python": {
            "version": platform.python_version(),
            "implementation": platform.python_implementation(),
            "architecture": platform.machine(),
        },
        "distributions": dict(sorted(
            (re.sub(r"[-_.]+", "-", d.metadata["Name"]).lower(), d.version)
            for d in importlib.metadata.distributions()
        )),
    }


def differences(expected, actual):
    changes = []
    if expected["python"] != actual["python"]:
        changes.append(f"Python mismatch: {expected['python']} != {actual['python']}")
    names = expected["distributions"].keys() | actual["distributions"].keys()
    for name in sorted(names):
        before = expected["distributions"].get(name)
        after = actual["distributions"].get(name)
        if before != after:
            changes.append(f"{name}: expected {before}, found {after}")
    return changes


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("capture", "verify"))
    parser.add_argument("--snapshot", required=True, type=Path)
    parser.add_argument("--requirements", type=Path)
    args = parser.parse_args()
    current = snapshot()
    if args.action == "capture":
        if "mcpforunityserver" not in current["distributions"]:
            parser.error("Source interpreter does not contain mcpforunityserver")
        args.snapshot.parent.mkdir(parents=True, exist_ok=True)
        args.snapshot.write_text(json.dumps(current, indent=2) + "\n", encoding="utf-8")
        if args.requirements:
            args.requirements.write_text("".join(
                f"{name}=={version}\n" for name, version in current["distributions"].items()
                if name != "mcpforunityserver"
            ), encoding="utf-8")
    else:
        expected = json.loads(args.snapshot.read_text(encoding="utf-8"))
        changes = differences(expected, current)
        if changes:
            print("\n".join(changes), file=sys.stderr)
            return 1
        print(f"Runtime matches: Python {current['python']['version']}, "
              f"{len(current['distributions'])} distributions")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
