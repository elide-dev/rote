"""Compile the Upgrade tests outside Maven's default test root with the reactor's pinned test libraries."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from pilot import HERE, listener_path
from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    verify(Path(os.environ["JAVA_HOME"]))
    reactor = checkout / "visualizer/IdealGraphVisualizer"
    prefix = "visualizer.IdealGraphVisualizer."
    main_args = json.loads((capture / (prefix + "Upgrade.target.classes") / "javac.json").read_bytes())
    test_args = json.loads((capture / (prefix + "Data.target.test-classes") / "javac.json").read_bytes())
    def classpath(argv):
        key = next(key for key in ["-cp", "-classpath", "--class-path"] if key in argv)
        return [p for p in argv[argv.index(key) + 1].split(os.pathsep) if p]
    # Use Upgrade's own classpath first. Add only the test dependencies Data resolves in this reactor.
    libs = list(dict.fromkeys([main_args[main_args.index("-d") + 1], *classpath(main_args),
                               *(p for p in classpath(test_args) if p.endswith(".jar"))]))
    output = capture / "aux-classes/visualizer.Upgrade.auxiliary-tests/bin"
    output.mkdir(parents=True, exist_ok=True)
    view = test_args[test_args.index("--release") + 1]
    env = dict(os.environ, ROTE_CAPTURE=str(capture), ROTE_CHECKOUT=str(checkout),
               ROTE_REACTOR="Upgrade standalone tests", ROTE_LISTENER=listener_path(capture))
    files = sorted((reactor / "Upgrade/src/main/test/java").rglob("*.java"))
    subprocess.run([HERE / "capture_javac.py", "--release", view, "-cp", os.pathsep.join(libs), "-d", output,
                    *files], env=env, check=True)


if __name__ == "__main__":
    main()
