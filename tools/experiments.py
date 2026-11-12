"""Dispatch numbered experiments through their Makefiles; never invent results."""

import argparse
from pathlib import Path
import re
import subprocess
import sys


ROOT = Path(__file__).resolve().parents[1] / "experiments"
NAME = re.compile(r"([0-9]{2,})-[a-z0-9]+(?:-[a-z0-9]+)*")
STAGES = {
    "build": ("build",),
    "check": ("build", "check"),
    "run": ("build", "check", "run"),
    "clean": ("clean",),
}


def discover(root):
    experiments = []
    numbers = set()
    for path in sorted(root.iterdir()):
        if not path.is_dir() and not path.is_symlink():
            continue
        match = NAME.fullmatch(path.name)
        if path.is_symlink() or not match:
            raise ValueError(f"Invalid experiment directory: {path.name}")
        number = int(match[1])
        if number in numbers:
            raise ValueError(f"Duplicate experiment number: {number}")
        numbers.add(number)
        briefing = path / "BRIEFING.md"
        if not briefing.is_file() or not briefing.read_text().strip():
            raise ValueError(f"Missing or empty briefing: {path.name}/BRIEFING.md")
        makefile = path / "Makefile"
        if not makefile.is_file() and any(p.name != "BRIEFING.md" for p in path.iterdir()):
            raise ValueError(f"{path.name}: add a Makefile before implementation files")
        experiments.append(path)
    if not experiments:
        raise ValueError("No experiment briefings found")
    return sorted(experiments, key=lambda p: int(NAME.fullmatch(p.name)[1]))


def run_suite(root, action, only=(), require_implemented=False):
    experiments = discover(root)
    requested = set(only)
    unknown = requested - {p.name for p in experiments}
    if unknown:
        raise ValueError(f"Unknown experiment selection: {', '.join(sorted(unknown))}")
    selected = [p for p in experiments if not requested or p.name in requested]
    planned = [p for p in selected if not (p / "Makefile").is_file()]
    if require_implemented and planned:
        raise ValueError("Unimplemented experiments: " + ", ".join(p.name for p in planned))
    if action in ("list", "validate"):
        for path in selected:
            state = "BRIEFING ONLY" if path in planned else "MAKEFILE PRESENT"
            print(f"{state}: {path.name}", flush=True)
        print(f"{len(selected)} briefings validated; no experiments executed.", flush=True)
        return 0
    completed = 0
    for path in selected:
        if path in planned:
            print(f"SKIP {path.name}: briefing only, not implemented", flush=True)
            continue
        for stage in STAGES[action]:
            print(f"{stage.upper()} {path.name}", flush=True)
            # Resolve root and experiment-local toolchains at the child cwd.
            result = subprocess.run(
                ["mise", "exec", "--", "make", "--no-print-directory", stage],
                cwd=path,
                check=False,
            )
            if result.returncode:
                print(f"FAIL {path.name}: {stage} exited {result.returncode}", file=sys.stderr)
                return result.returncode if result.returncode > 0 else 1
        completed += 1
    print(f"{action}: {completed} completed, {len(planned)} unimplemented/skipped.", flush=True)
    if not completed:
        print("No experiment was executed; this is not acceptance evidence.", flush=True)
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("list", "validate", *STAGES))
    parser.add_argument("--only", nargs="+", default=[])
    parser.add_argument("--require-implemented", action="store_true")
    args = parser.parse_args()
    try:
        return run_suite(ROOT, args.action, args.only, args.require_implemented)
    except (ValueError, OSError) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
