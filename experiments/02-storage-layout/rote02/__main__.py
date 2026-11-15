"""Experiment 02 command line: python -m rote02 {workload,run}."""

import sys


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in ("workload", "run"):
        raise SystemExit("usage: python -m rote02 {workload,run}")
    if sys.argv[1] == "workload":
        from . import workload
        workload.main()
    else:
        from . import run
        run.main()


if __name__ == "__main__":
    main()
