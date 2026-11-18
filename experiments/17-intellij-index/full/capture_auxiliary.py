"""Capture dynamic Espresso benchmarks and standalone Graal build/test compiler actions."""
import argparse
import json
import os
from pathlib import Path
import subprocess

from pilot import listener_path, HERE
from platform_inputs import verify


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    cli.add_argument("--vm-fixtures-only", action="store_true")
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    verify(Path(os.environ["JAVA_HOME"]))
    env = dict(os.environ, ROTE_CAPTURE=str(capture), ROTE_CHECKOUT=str(checkout),
               ROTE_REACTOR="auxiliary", ROTE_LISTENER=listener_path(capture))
    adapter = HERE / "capture_javac.py"
    attempts = capture / "attempts"
    attempts.mkdir(exist_ok=True)
    def run(name, command, cwd=checkout):
        with (attempts / (name + ".log")).open("w") as log:
            result = subprocess.run(command, cwd=cwd, env=env, stdout=log, stderr=subprocess.STDOUT)
        (attempts / (name + ".json")).write_text(json.dumps(dict(project=name, exitCode=result.returncode)))
        print(name, result.returncode, flush=True)
    def vm_fixtures():
        fixtures = sorted((checkout / "vm/tests/all/agentscript").glob("*/pom.xml"))
        fixtures += [checkout / "vm/tests/gh_workflows/CDTInspectorTest/pom.xml"]
        version = subprocess.check_output(["mx", "graalvm-version"], cwd=checkout / "vm", env=env, text=True).strip()
        repository = env.get("GRAALVM_MAVEN_REPO_URL", (capture / "example-m2").as_uri())
        for pom in fixtures:
            run("vm-test." + pom.parent.name, ["mvn", "--batch-mode", "-U", "-Dgraalvm.version=" + version,
                "-Dgraalvm.maven.repository=" + repository, "-Dmaven.compiler.fork=true",
                "-Dmaven.compiler.executable=" + str(adapter), "test-compile"], pom.parent)
    if args.vm_fixtures_only:
        vm_fixtures()
        return
    espresso = checkout / "espresso"
    benches = ["benchmarks.interpreter.espresso." + folder.name.lower() for folder in
               sorted((espresso / "benchmarks/interpreter").iterdir()) if folder.is_dir()]
    run("espresso-interpreter-benchmarks", ["mx", "build", "-f", "--only", ",".join(benches),
                                           "--alt-javac", adapter], espresso)
    svm = checkout / "substratevm"
    src = svm / "src/native-image-tests"
    def standalone(name, files, flags=()):
        out = capture / "aux-classes" / name / "bin"
        out.mkdir(parents=True, exist_ok=True)
        run(name, [adapter, *flags, "-d", out, *files])
    for recipe in ["generic-field-type", "runtime-assertions"]:
        standalone("svm." + recipe, sorted((src / recipe).glob("*.java")))
    for name in ["GCStress", "RuntimeMetaspaceProbe", "RuntimeLoadedPayload"]:
        standalone("svm." + name, [src / "shenandoah" / (name + ".java")])
    for name, deps, processor in [("MetaspaceAllocationProbe", "SVM", None),
                                  ("TruffleCodeRootsProbe", "truffle:TRUFFLE_RUNTIME", "truffle:TRUFFLE_DSL_PROCESSOR")]:
        def classpath(dep):
            return subprocess.check_output(["mx", "classpath", dep], cwd=svm, env=env, text=True).strip()
        flags = ["-cp", classpath(deps)]
        if processor:
            flags += ["-processorpath", classpath(processor)]
        standalone("svm." + name, [src / "shenandoah" / (name + ".java")], flags)
    for module in ["hello.lib", "hello.app", "hello.runtime"]:
        run("module-test." + module, ["mvn", "--batch-mode", "-Dmaven.compiler.fork=true",
            "-Dmaven.compiler.executable=" + str(adapter), "-Dmaven.repo.local=" + str(capture / "m2"),
            "install"], svm / "src/native-image-module-tests" / module)

    version_source = checkout / "sdk/mx.sdk/vm/java/src/JDKVersionInfo.java"
    standalone("sdk.JDKVersionInfo", [version_source])
    java = Path(env["JAVA_HOME"]) / "bin/java"
    direct = subprocess.check_output([java, "-Xlog:disable", version_source], env=env)
    compiled = subprocess.check_output([java, "-Xlog:disable", "-cp", capture / "aux-classes/sdk.JDKVersionInfo/bin",
                                        "JDKVersionInfo"], env=env)
    if compiled != direct:
        raise ValueError("SDK version source-launcher replay gave a different result")
    vm_fixtures()


if __name__ == "__main__":
    main()
