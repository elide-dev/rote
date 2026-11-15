import importlib
import sys

COMMANDS = ("fetch", "check", "run")

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        sys.exit(f"usage: python -m rote01 {{{','.join(COMMANDS)}}}")
    module = importlib.import_module(f"rote01.{ {'check': 'checks'}.get(sys.argv[1], sys.argv[1]) }")
    sys.exit(module.main(sys.argv[2:]))
