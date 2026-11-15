"""Entry point: python -m rote05 {build,run,fixtures}."""

import sys


def main():
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    if cmd == "build":
        from . import workload
        workload.build_workload()
        workload.build_keys()
    elif cmd == "run":
        from . import run
        run.main()
    elif cmd == "fixtures":
        from . import fixtures
        bad = 0
        for f in fixtures.run_all():
            for r in f["rows"]:
                ok = r["client"] == r["oracle"] == r["expected"]
                bad += not ok
                print(f"{'ok ' if ok else 'BAD'} {f['fixture']:<34} {r['step']:<58} "
                      f"{r['client']}")
        sys.exit(1 if bad else 0)
    else:
        sys.exit("usage: python -m rote05 {build,run,fixtures}")


main()
