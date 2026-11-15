"""Experiment 08 command line: python -m rote08 {toolchain,fetch,extract,run}."""

import json
import sys


def main():
    stages = ("toolchain", "fetch", "extract", "run")
    if len(sys.argv) < 2 or sys.argv[1] not in stages:
        raise SystemExit(f"usage: python -m rote08 {{{','.join(stages)}}}")
    stage = sys.argv[1]
    if stage == "toolchain":
        from . import toolchain
        print(json.dumps([tc.identity() for tc in toolchain.require_all()], indent=1))
    elif stage == "fetch":
        from . import fetch
        fetch.main()
    elif stage == "extract":
        from . import extract
        extract.main()
    else:
        from . import run
        run.main()


if __name__ == "__main__":
    main()
