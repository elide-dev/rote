"""Dispatch: python -m rote15 {build,check,run,client,report} [--only rust,jvm,ts]

build   registry side and fixtures (no client work): 11/interface snapshot and its
        producer side, the query set with ground truth, link-input byte counts,
        client kits (fresh clones), the baselines' tools (JDT LS download) and
        their per-configuration inputs; network only for the JDT LS download
        and 11/interface's TS consumer sources (both pinned).
check   unit tests are run by the Makefile; here: data checks (truth, kits, audit
        self-test of the sandboxed client, baseline answer normalisation).
run     offline: the Rote client (sandboxed, audited) cold and warm at tiers 1
        and 3, then each baseline cold and warm; comparison; report.
client  one Rote client run (internal; launched by `run` under the sandbox).
"""

import argparse
import sys
import time

from . import common


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rote15")
    ap.add_argument("stage", choices=["build", "check", "run", "client", "report"])
    ap.add_argument("--only", default=",".join(common.ECOSYSTEMS))
    ap.add_argument("--configs", default="", help="comma-separated run ids (default: config [corpus])")
    ap.add_argument("--skip", default="", help="run: skip parts (rote,baselines,extras)")
    ap.add_argument("--request", help="client: request JSON path")
    ap.add_argument("--results", help="report: re-render an existing results directory")
    args = ap.parse_args(argv)
    ecos = [e for e in args.only.split(",") if e]
    for e in ecos:
        if e not in common.ECOSYSTEMS:
            raise SystemExit(f"unknown ecosystem {e!r}")
    only_runs = [x for x in args.configs.split(",") if x]
    if args.stage == "client":
        from . import client
        return client.main(args.request)
    cfg = common.config()
    t0 = time.perf_counter()
    if args.stage == "build":
        from . import build
        build.build(cfg, ecos)
    elif args.stage == "check":
        from . import check
        rc = check.check(cfg, ecos)
        if rc:
            return rc
    elif args.stage == "run":
        from . import run
        run.run(cfg, ecos, only_runs, set(x for x in args.skip.split(",") if x))
    elif args.stage == "report":
        from . import report
        report.render(args.results)
    print(f"{args.stage}: {time.perf_counter() - t0:.0f} s", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
