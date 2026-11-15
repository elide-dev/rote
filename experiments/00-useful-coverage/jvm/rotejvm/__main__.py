"""JVM harness for experiment 00: python -m rotejvm <stage> [project-or-run ...]."""

import json
import sys

STAGES = ("toolchain", "tools", "lock", "fetch", "extract", "facts", "analyze")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in STAGES:
        raise SystemExit(f"usage: python -m rotejvm {{{','.join(STAGES)}}} [only...]")
    stage, only = sys.argv[1], tuple(sys.argv[2:])
    if stage == "toolchain":
        from . import toolenv
        print(json.dumps(toolenv.require().identity(), indent=1))
    elif stage == "tools":
        from . import toolenv, tools
        tools.build(toolenv.require())
    elif stage in ("lock", "fetch"):
        from . import resolve
        resolve.main(stage, only)
    elif stage == "extract":
        from . import extract
        extract.main(only)
    elif stage == "facts":
        from . import facts
        facts.main(only)
    elif stage == "analyze":
        from . import analyze
        analyze.main()


if __name__ == "__main__":
    main()
