import sys

USAGE = "usage: python -m rote06 {trace|fixtures|run}"


def main(argv):
    if len(argv) != 1:
        raise SystemExit(USAGE)
    cmd = argv[0]
    if cmd == "trace":
        from . import trace
        trace.main()
    elif cmd == "fixtures":
        from . import fixtures
        fixtures.main()
    elif cmd == "run":
        from . import run
        run.main()
    else:
        raise SystemExit(USAGE)


main(sys.argv[1:])
