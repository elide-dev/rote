"""Experiment 00 (npm): python -m rotets <stage> [project-or-run ...]."""

import json
import sys


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m rotets {toolchain,tools,fetch,registry,extract,facts,produce,analyze}")
    stage, only = sys.argv[1], sys.argv[2:]
    if stage == "toolchain":
        from . import toolchain
        print(json.dumps(toolchain.require(check_compilers=False), indent=1))
    elif stage == "tools":
        from . import toolchain
        toolchain.install_tools()
        print(json.dumps(toolchain.require(), indent=1))
    elif stage == "fetch":
        from . import fetch
        fetch.main()
    elif stage == "registry":
        from . import registry
        registry.main()
    elif stage == "produce":
        from . import produce
        produce.main(only)
    elif stage == "extract":
        from . import extract
        extract.main(only)
    elif stage == "facts":
        from . import facts
        facts.main(only)
    elif stage == "analyze":
        from . import analyze
        analyze.main()
    else:
        raise SystemExit(f"unknown stage {stage}")


if __name__ == "__main__":
    main()
