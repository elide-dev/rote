"""Compile the two pilot units with mx and compare Rote call sites with emitted bytecode."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
from platform_inputs import verify

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
REVISION = "b8f15b0730d7dc74225bb16d6e214c0ab25afc9b"
JDK = "25.0.4.1.1+1-jvmci-25.4-b23"
UNITS = {"jdk.graal.compiler": "compiler", "com.oracle.truffle.compiler": "truffle"}


TARGET = "//experiments/17-intellij-index/full"
TOOL_JAR = ROOT / "bazel-bin/experiments/17-intellij-index/full/libplatform_tools.jar"


def build_tools():
    subprocess.run(["bazel", "build", TARGET + ":platform_tools", TARGET + ":listener"], cwd=ROOT, check=True)


def listener_path(capture):
    return os.pathsep.join(str(file) for file in [capture / "listener.jar", capture / "extractors.jar"] if file.exists())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("work", type=Path, help="new output directory")
    args = parser.parse_args()
    checkout = args.checkout.resolve(strict=True)
    work = args.work.resolve()
    jdk = Path(os.environ["JAVA_HOME"]).resolve(strict=True)
    if f'JAVA_RUNTIME_VERSION="{JDK}"' not in (jdk / "release").read_text().splitlines():
        parser.error(f"JAVA_HOME must select LabsJDK {JDK}")
    verify(jdk)
    git = ["git", "-C", checkout]
    if subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip() != REVISION:
        parser.error(f"expected checkout at {REVISION}")
    subprocess.run([*git, "diff", "--quiet", "HEAD", "--"], check=True)
    work.mkdir(parents=True)
    build_tools()
    shutil.copyfile(TOOL_JAR.with_name("liblistener.jar"), work / "listener.jar")
    shutil.copyfile(ROOT / "bazel-bin/experiments/00-useful-coverage/jvm/tools/libextractors.jar", work / "extractors.jar")
    env = dict(os.environ, JAVA_HOME=str(jdk), ROTE_CHECKOUT=str(checkout), ROTE_CAPTURE=str(work),
               ROTE_LISTENER=listener_path(work))
    def build(*options):
        subprocess.run(["mx", "build", *options], env=env, cwd=checkout / "compiler", check=True)
    units = ",".join(UNITS)
    build("--dependencies", units)
    build("-f", "--only", units, "--alt-javac", HERE / "capture_javac.py")
    outputs = [checkout / suite / "mxbuild/jdk25" / unit / "bin" for unit, suite in UNITS.items()]
    oracle = subprocess.check_output([jdk / "bin/java", "-cp", TOOL_JAR, "ResolveTypeOracle", *outputs], text=True)
    (work / "bytecode.tsv").write_text(oracle)
    owner = "com.oracle.truffle.compiler.TruffleCompilerRuntime#resolveType"
    signatures = ["(jdk.vm.ci.meta.MetaAccessProvider,java.lang.String" + suffix for suffix in [")", ",boolean)"]]
    descriptor = "(Ljdk/vm/ci/meta/MetaAccessProvider;Ljava/lang/String;"
    descriptors = [descriptor + suffix + ")Ljdk/vm/ci/meta/ResolvedJavaType;" for suffix in ["", "Z"]]
    expected = Counter()
    for row in oracle.splitlines():
        caller, method, line, desc = row.split("\t")
        expected[caller.split("/")[-1] + ".java", int(line), descriptors.index(desc)] += 1
    actual = Counter()
    declarations = {}
    for unit in UNITS:
        facts = json.loads((work / unit / "references.json").read_bytes())
        declarations.update(facts["declarationSites"])
        for path, line, col, length, symbol, kind, origin in facts["occurrences"]:
            if symbol.startswith(owner + "("):
                actual[Path(path).name, line, signatures.index(symbol[len(owner):])] += 1
    for signature, line in zip(signatures, [299, 312]):
        path, actual_line, column = declarations[owner + signature]
        if Path(path).name != "TruffleCompilerRuntime.java" or actual_line != line:
            raise ValueError(f"unexpected declaration for {signature}: {path}:{actual_line}")
    required = Counter({("AbstractKnownTruffleTypes.java", line, overload): 1
                        for line, overload in [(67, 0), (73, 1), (89, 0)]})
    if required - expected or actual != expected:
        raise ValueError(f"required missing {required - expected}, index missing {expected - actual}, extra {actual - expected}")
    print(f"Verified {actual.total()} direct calls across {len(UNITS)} units. Project coverage is partial.")


if __name__ == "__main__":
    main()
