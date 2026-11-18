"""Run the pinned VM gate's POM generator for its module-path JavaScript fixture."""
import argparse
import ast
import os
import pathlib
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import urlunparse

from pilot import HERE, REVISION, listener_path
from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    verify(Path(os.environ["JAVA_HOME"]))
    stage = capture / "examples-checkout"
    head = subprocess.check_output(["git", "-C", stage, "rev-parse", "HEAD"], text=True).strip()
    if head != REVISION:
        raise ValueError("Wrong fixture revision")
    source = checkout / "vm/mx.vm/mx_vm_gate.py"
    tree = ast.parse(source.read_bytes())
    gate = next(n for n in tree.body if isinstance(n, ast.FunctionDef) and n.name == "run_truffle_maven_tests")
    # Invoke the generator from the pinned gate without executing its packaging and native-image phases.
    helpers = [n for n in [*tree.body, *gate.body] if isinstance(n, ast.FunctionDef)
               and n.name in ["_path_to_file_url", "_add_dependency", "_generate_pom", "_generate_assembly_descriptor"]]
    sys.path.insert(0, str(Path(shutil.which("mx")).resolve().parent / "src"))
    import mx
    scope = dict(mx=mx, os=os, pathlib=pathlib, urlunparse=urlunparse)
    exec(compile(ast.Module(body=helpers, type_ignores=[]), str(source), "exec"), scope)
    dest = stage / "vm/tests/all/polyglot/maven"
    repo = capture / "example-m2"
    version = subprocess.check_output(["mx", "graalvm-version"], cwd=checkout / "vm", text=True).strip()
    scope["_generate_assembly_descriptor"](dest / "assembly.xml")
    scope["_generate_pom"](dest / "pom.xml", repo, [("org.graalvm.polyglot", "js", version, "pom")],
                           False, [], [], True, "assembly.xml")
    env = dict(os.environ, ROTE_CHECKOUT=str(stage), ROTE_CAPTURE=str(capture),
               ROTE_REACTOR="vm-gate", ROTE_LISTENER=listener_path(capture))
    subprocess.run(["mvn", "--batch-mode", "-U", "-Dmaven.repo.local=" + str(repo),
                    "-Dmaven.compiler.fork=true", "-Dmaven.compiler.executable=" + str(HERE / "capture_javac.py"),
                    "compile"], cwd=dest, env=env, check=True)


if __name__ == "__main__":
    main()
