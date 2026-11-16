"""python -m rote16 {build,check,run,kotlinc} — see README.md."""

import sys


def main(argv):
    if not argv:
        raise SystemExit(__doc__)
    cmd = argv[0]
    if cmd == "build":
        from . import store
        store.build()
    elif cmd == "check":
        from . import check
        check.check()
    elif cmd == "run":
        from . import run
        run.main(argv[1:])
    elif cmd == "measure":          # internal: one measured client process (see run.py)
        from . import run
        run.measure_child(argv[1])
    elif cmd == "kotlinc":
        from . import lazyclasspath
        lazyclasspath.main(argv[1:])
    elif cmd == "report":           # re-render results/<run>, refreshing the kotlinc measurement
        import json
        from pathlib import Path
        from . import common, lazyclasspath, report
        d = Path(argv[1])
        res = json.loads((d / "summary.json").read_text())
        if "--kotlinc" in argv:
            res["kotlinc"] = lazyclasspath.main([])
            (d / "summary.json").write_text(json.dumps(res, indent=1, sort_keys=True))
        meta = json.loads((common.STORE / "store.json").read_text())
        (d / "report.md").write_text(report.render(res, meta))
    else:
        raise SystemExit(__doc__)


main(sys.argv[1:])
