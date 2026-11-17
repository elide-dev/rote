"""uv run python -m rote15.kythe {ready,answer,crossver} ... (draft; see baselines/KYTHE.md)."""

import argparse
import json
import sys
import time

from .. import common


def main(argv=None):
    ap = argparse.ArgumentParser(prog="rote15.kythe")
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("ready")
    r.add_argument("run")
    r.add_argument("--mode", choices=("cold", "precomputed"), required=True)
    r.add_argument("--out", default=None)
    a = sub.add_parser("answer")
    a.add_argument("run")
    a.add_argument("--mode", choices=("cold", "precomputed"), required=True)
    a.add_argument("--out", default=None)
    c = sub.add_parser("crossver")
    c.add_argument("run")
    c.add_argument("--out", default=None)
    args = ap.parse_args(argv)
    out = args.out or str(common.RESULTS / f"kythe-{time.strftime('%Y%m%dT%H%M%S')}")
    common.Path(out).mkdir(parents=True, exist_ok=True)
    if args.cmd == "ready":
        from . import consumer
        rec = consumer.ready(args.run, args.mode, out)
        print(json.dumps(consumer.summarize(rec), indent=1))
    elif args.cmd == "answer":
        from . import answers
        rec = answers.answer(args.run, args.mode, out)
        print(json.dumps(rec["counts"], indent=1))
    else:
        from . import crossver
        rec = crossver.analyse(args.run, out)
        print(json.dumps(rec["summary"], indent=1))
    print(out)


if __name__ == "__main__":
    sys.exit(main())
