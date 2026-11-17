"""JVM harness for experiment 00: python -m rotejvm <stage> [project-or-run ...]."""

import json
import sys

STAGES = ("toolchain", "revision", "tools", "lock", "fetch", "extract", "facts", "analyze",
          "producer-lock", "producer-fetch", "producer", "producer-tables", "linkage-lock", "linkage-fetch")


def main():
    if len(sys.argv) < 2 or sys.argv[1] not in STAGES:
        raise SystemExit(f"usage: python -m rotejvm {{{','.join(STAGES)}}} [only...]")
    stage, only = sys.argv[1], tuple(sys.argv[2:])
    if stage == "toolchain":
        from . import toolenv
        print(json.dumps(toolenv.require().identity(), indent=1))
    elif stage == "revision":
        from . import paths
        if paths.REVISION_RECORD.is_file() and \
                paths.REVISION_RECORD.read_text().strip() != paths.corpus_revision():
            raise SystemExit(f"build/ holds corpus {paths.REVISION_RECORD.read_text().strip()}, not "
                             f"{paths.corpus_revision()}: run `make clean` before switching revision")
        paths.record_revision()
        print(f"corpus revision {paths.corpus_revision()}")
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
    elif stage == "producer-lock":
        from . import producer
        producer.lock_main()
    elif stage == "linkage-lock":
        from . import linkage
        linkage.lock_main()
    elif stage == "linkage-fetch":
        from . import linkage
        linkage.fetch_main()
    elif stage == "producer-fetch":
        from . import producer
        producer.fetch_main()
    elif stage == "producer-tables":
        from . import producer
        producer.tables_main(int(only[0]) if only else None)
    elif stage == "producer":
        from . import producer
        producer.run_main()
    elif stage == "analyze":
        from . import analyze
        analyze.main()


if __name__ == "__main__":
    main()
