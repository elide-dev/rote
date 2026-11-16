"""Experiment 00 command line: python -m rote00 <stage> [project-or-run ...]."""

import sys


def main():
    if len(sys.argv) < 2:
        raise SystemExit("usage: python -m rote00 {toolchain,fetch,producer-plan,extract,facts,produce,analyze} [only...]")
    stage, only = sys.argv[1], sys.argv[2:]
    if stage == "toolchain":
        from . import toolchain
        import json
        print(json.dumps(toolchain.require().identity(), indent=1))
    elif stage == "fetch":
        from . import fetch
        fetch.main()
    elif stage == "producer-plan":
        from . import producer
        producer.plan_main()
    elif stage == "produce":
        from . import producer
        producer.produce_main(only)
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
