import sys

from . import paths

USAGE = "usage: python -m rote12 {workload [eco...]|capture <eco>|store|check|run}"


def main(argv):
    if not argv:
        raise SystemExit(USAGE)
    cmd, args = argv[0], argv[1:]
    if cmd == "capture":
        from . import capture
        capture.main(args[0])
    elif cmd == "workload":
        # One subprocess per ecosystem: the three harnesses keep large state.
        import subprocess
        for eco in args or paths.ECOSYSTEMS:
            subprocess.run([sys.executable, "-m", "rote12", "capture", eco], check=True,
                           cwd=paths.HERE)
    elif cmd == "store":
        from . import store
        store.main(args)
    elif cmd == "check":
        from . import check
        check.main(args)
    elif cmd == "run":
        from . import run
        run.main(args)
    else:
        raise SystemExit(USAGE)


main(sys.argv[1:])
