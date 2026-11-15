"""Experiment 07 command line: python -m rote07 {project,run}."""

import sys


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in ("project", "run"):
        raise SystemExit("usage: python -m rote07 {project,run}")
    if sys.argv[1] == "project":
        from . import project
        project.main()
    else:
        from . import run
        run.main()


if __name__ == "__main__":
    main()
