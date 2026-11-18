"""Attempt remaining mx Java units. Keep successful captures and exact per-unit failure logs."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from inventory import inventory
from pilot import listener_path, HERE, UNITS
from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path, help="existing successful pilot capture")
    cli.add_argument("--suite", action="append", help="restrict to named suites")
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    verify(Path(os.environ["JAVA_HOME"]))
    projects = inventory(checkout)["projects"]
    for key, attrs in projects.items():
        suite, name = key.split(":", 1)
        if (args.suite and suite not in args.suite) or not attrs["javaCompliance"]:
            continue
        if attrs["javaCompliance"] == "21" or name in UNITS:
            continue
        if (capture / name / "success.json").exists():
            continue
        with tempfile.TemporaryDirectory(dir=capture) as tmp:
            env = dict(os.environ, ROTE_CAPTURE=tmp, ROTE_INPUT_OBJECTS=str(capture / "input-objects"), ROTE_CHECKOUT=str(checkout),
                       ROTE_LISTENER=listener_path(capture))
            report = capture / "attempts"
            report.mkdir(exist_ok=True)
            with (report / (name + ".log")).open("w") as log:
                def build(*flags):
                    return subprocess.run(["mx", "build", *flags], cwd=checkout / suite,
                                          stdout=log, stderr=subprocess.STDOUT, env=env).returncode
                code = build("--dependencies", name)
                prerequisite = code
                if code and key == "sulong:com.oracle.truffle.llvm.tests.tck":
                    # suite.py has a separate native test payload. These two artifacts are the Java compiler inputs.
                    code = build("--dependencies", "mx:JUNIT,sdk:POLYGLOT_TCK")
                if not code:
                    code = build("-f", "--only", name, "--alt-javac", HERE / "capture_javac.py")
            result = dict(project=key, exitCode=code, prerequisiteExitCode=prerequisite, captured=False)
            unit = Path(tmp) / name
            if code == 0 and (unit / "references.json").is_file():
                result["captured"] = True
                (unit / "success.json").write_text(json.dumps(result))
                unit.rename(capture / name)
            (report / (name + ".json")).write_text(json.dumps(result))
            print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
