"""Dispatch: python -m rote11i {build,check,run} [--only jvm,ts,rust]

Each ecosystem module (rote11i/jvm.py, ts.py, rust.py) provides:
  build()            producer-side interface generation, tool builds, inputs
                     (fails naming 00's make target when an input is missing)
  check()            correctness checks of its tools against hand-written fixtures
  run(out_dir)       offline: ground truth/baseline, client, comparison;
                     returns {"summary": {...}, "markdown": str} (see report.py)
"""

import argparse
import importlib
import sys

from . import harness, paths, report


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rote11i")
    ap.add_argument("stage", choices=["build", "check", "run", "report"])
    ap.add_argument("--only", default=",".join(paths.ECOSYSTEMS))
    ap.add_argument("--results", help="report: re-render an existing results directory")
    args = ap.parse_args(argv)
    ecos = [e for e in args.only.split(",") if e]
    for e in ecos:
        if e not in paths.ECOSYSTEMS:
            raise SystemExit(f"unknown ecosystem {e!r}")
    if args.stage == "report":
        report.render(args.results)
        return 0
    if args.stage == "build":
        harness.build_audit()
    if args.stage == "run":
        return report.run(ecos)
    for e in ecos:
        mod = importlib.import_module(f"rote11i.{e}")
        print(f"== {args.stage} {e}", flush=True)
        getattr(mod, args.stage)()
    return 0


if __name__ == "__main__":
    sys.exit(main())
