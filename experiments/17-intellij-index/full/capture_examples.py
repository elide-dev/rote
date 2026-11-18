"""Populate Truffle's external example repos in a disposable checkout and compile their Maven reactors."""
import argparse
import os
from pathlib import Path
import subprocess
import sys

from pilot import HERE, REVISION, listener_path
from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    jdk = Path(os.environ["JAVA_HOME"])
    verify(jdk)
    stage = capture / "examples-checkout"
    if not stage.exists():
        subprocess.run(["git", "-C", checkout, "worktree", "add", "--detach", stage, REVISION], check=True)
    env = dict(os.environ, ROTE_CHECKOUT=str(stage), ROTE_CAPTURE=str(capture),
               ROTE_REACTOR="external-repos", ROTE_LISTENER=listener_path(capture))
    version = subprocess.check_output(["mx", "graalvm-version"], cwd=checkout / "truffle", env=env, text=True).strip()
    repo = capture / "example-m2"
    repo.mkdir(exist_ok=True)
    # These are local products referenced by the two Maven reactors and their published POMs.
    distributions = "TRUFFLE_API,TRUFFLE_RUNTIME,TRUFFLE_DSL_PROCESSOR,TRUFFLE_TCK,TRUFFLE_TCK_TESTS,TRUFFLE_TCK_COMMON,TRUFFLE_TCK_INSTRUMENTATION,TRUFFLE_COMPILER,POLYGLOT,POLYGLOT_TCK,COLLECTIONS,WORD,NATIVEIMAGE,JNIUTILS,LAUNCHER_COMMON"
    subprocess.run(["mx", "build", "--dependencies", distributions], cwd=checkout / "truffle", env=env, check=True)
    subprocess.run(["mx", "maven-deploy", "--tags=public", "--all-suites", "--all-distribution-types",
                    "--only", distributions, "--version-string", version, "--suppress-javadoc",
                    "--licenses=EPL-2.0,PSF-License,GPLv2-CPE,ICU,GPLv2,BSD-simplified,BSD-new,UPL,MIT",
                    "local", repo.as_uri()], cwd=checkout / "truffle", env=env, check=True)
    root = stage / "truffle/external_repos"
    subprocess.run([sys.executable, root / "populate.py"], cwd=root, env=env, check=True)
    for name in ["simplelanguage", "simpletool"]:
        with (capture / (name + ".log")).open("w") as log:
            result = subprocess.run(["mvn", "--batch-mode", "--fail-at-end", "-Dmaven.repo.local=" + str(repo),
                                     "-Dmaven.compiler.fork=true", "-Dmaven.compiler.executable=" + str(HERE / "capture_javac.py"),
                                     "test-compile"], cwd=root / name, env=env, stdout=log, stderr=subprocess.STDOUT)
        print(f"{name} exit {result.returncode}. See {log.name}", flush=True)


if __name__ == "__main__":
    main()
