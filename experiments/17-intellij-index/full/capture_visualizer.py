"""Run the two Visualizer Maven reactors through test compilation with the same javac listener."""
import argparse
import os
from pathlib import Path
import subprocess

from pilot import listener_path, HERE
from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    verify(Path(os.environ["JAVA_HOME"]))
    for reactor in ("IdealGraphVisualizer", "C1Visualizer"):
        env = dict(os.environ, ROTE_CAPTURE=str(capture), ROTE_CHECKOUT=str(checkout),
                   ROTE_REACTOR=reactor, ROTE_LISTENER=listener_path(capture))
        with (capture / (reactor + ".log")).open("w") as log:
            result = subprocess.run(["mvn", "--batch-mode", "--fail-at-end", "-Dmaven.compiler.fork=true",
                                     "-Dmaven.compiler.executable=" + str(HERE / "capture_javac.py"), "test-compile"],
                                    cwd=checkout / "visualizer" / reactor, env=env, stdout=log, stderr=subprocess.STDOUT)
        print(f"{reactor} exit {result.returncode}. See {log.name}", flush=True)


if __name__ == "__main__":
    main()
