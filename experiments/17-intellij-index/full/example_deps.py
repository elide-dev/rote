"""Build and deploy the example projects' GraalJS and Insight dependencies to a local Maven directory."""
import argparse
import os
from pathlib import Path
import subprocess

from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    repo = args.capture.resolve(strict=True) / "example-m2"
    repo.mkdir(exist_ok=True)
    verify(Path(os.environ["JAVA_HOME"]))
    mx = ["mx", "--dy", "/graal-js,/tools,graalpython"]
    version = subprocess.check_output([*mx, "graalvm-version"], cwd=checkout / "vm", text=True).strip()
    names = "GRAALJS,GRAALJS_LAUNCHER,JS_POM,JS_POM_POLYGLOT,JLINE3,INSIGHT,INSIGHT_POM,TRUFFLE_JSON,PYTHON_POM_POLYGLOT,PYTHON_POM,GRAALPYTHON,GRAALPYTHON_RESOURCES,TRUFFLE_PROFILER,TREGEX,TRUFFLE_ICU4J,TRUFFLE_XZ"
    subprocess.run([*mx, "build", "--dependencies", names], cwd=checkout / "vm", check=True)
    subprocess.run([*mx, "maven-deploy", "--tags=public", "--all-suites", "--all-distribution-types",
                    "--only", names, "--version-string", version, "--suppress-javadoc",
                    "--licenses=EPL-2.0,PSF-License,GPLv2-CPE,ICU,GPLv2,BSD-simplified,BSD-new,UPL,MIT",
                    "local", repo.as_uri()], cwd=checkout / "vm", check=True)


if __name__ == "__main__":
    main()
