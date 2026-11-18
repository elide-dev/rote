"""Time two javac hosts on the same Graal candidates and prepared dependency classpaths."""

import argparse
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from time import perf_counter
from urllib.parse import urlsplit
from urllib.request import url2pathname
from zipfile import ZipFile


HERE = Path(__file__).resolve().parent
BIN = HERE.parents[2] / "bazel-bin"
REVISION = "b8f15b0730d7dc74225bb16d6e214c0ab25afc9b"
CALLER = "compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java"
DECL = "truffle/src/com.oracle.truffle.compiler/src/com/oracle/truffle/compiler/TruffleCompilerRuntime.java"
CLASS = "truffle/mxbuild/com.oracle.truffle.compiler/bin/com/oracle/truffle/compiler/TruffleCompilerRuntime.class"
METHOD = "com.oracle.truffle.compiler.TruffleCompilerRuntime#resolveType("
PARAMETERS = "jdk.vm.ci.meta.MetaAccessProvider,java.lang.String"
TWO_ARGS = METHOD + PARAMETERS + ")"
THREE_ARGS = METHOD + PARAMETERS + ",boolean)"
EXPECTED = {
    (CALLER, 67, 41, TWO_ARGS), (CALLER, 89, 41, TWO_ARGS),
    (CALLER, 73, 41, THREE_ARGS), (DECL, 300, 16, THREE_ARGS),
}


def run(command, **kwargs):
    result = subprocess.run(command, text=True, capture_output=True, **kwargs)
    if result.returncode:
        raise RuntimeError(f"{command[0]} exited {result.returncode}\n{result.stderr or result.stdout}")
    return result.stdout


def executable(name):
    path = shutil.which(name)
    if not path:
        raise ValueError(f"Executable missing: {name}")
    return Path(path).resolve()


def compare(command, native, root, directory, tasks, plugin_path):
    hits = set()
    elapsed = 0.0
    for task in tasks:
        classpath = task["classpath"]
        if not any(Path(entry).is_dir() for entry in classpath):
            raise ValueError(f"Prepare mx binary outputs for {task['sources'][0]}")
        facts = directory / "facts.json"
        facts.unlink(missing_ok=True)
        args = [
            *command, "-processorpath", plugin_path, "-Xplugin:RoteGraalCompilerProbe",
            "-proc:none", "-implicit:none", "-XDshould-stop.ifNoError=FLOW",
            "-sourcepath", str(directory / "empty"), "-classpath", os.pathsep.join(classpath),
            "-d", str(directory / "out"), *task["options"], *task["sources"],
        ]
        start = perf_counter()
        try:
            run(args, cwd=directory, env={
                **os.environ, "ROTE_PROBE_ROOT": str(root), "ROTE_PROBE_NATIVE": str(native).lower(),
            })
        except RuntimeError as error:
            raise RuntimeError(f"Compilation failed for {task['sources'][0]}. "
                               f"Check the JDK and prepared mx outputs.\n{error}") from error
        elapsed += perf_counter() - start
        if not facts.is_file():
            raise ValueError("The compiler did not emit Rote facts")
        data = json.loads(facts.read_text())
        for file, line, column, _, symbol, kind, origin_id in data["occurrences"]:
            if symbol == "unresolved:resolveType":
                raise ValueError(f"Unresolved resolveType in {file}:{line}:{column}")
            if kind == "method" and symbol.startswith(METHOD):
                origin = data["origins"][origin_id]
                if file == DECL:
                    valid_origin = origin == "self-source"
                else:
                    uri = urlsplit(origin)
                    valid_origin = uri.scheme == "file" and Path(url2pathname(uri.path)).samefile(root / CLASS)
                if not valid_origin:
                    raise ValueError(f"Unexpected target origin in {file}:{line}: {origin}")
                hits.add((file, line, column, symbol))
    if hits != EXPECTED:
        raise ValueError(f"Unexpected references: missing={EXPECTED - hits}, extra={hits - EXPECTED}")
    return elapsed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graal", type=Path)
    parser.add_argument("--javac", required=True, help="Path to the JVM-based JDK 25 javac")
    parser.add_argument("--elide", default="elide", help="Path to the native Elide executable")
    args = parser.parse_args()
    root = args.graal.resolve()
    if run(["git", "-C", root, "rev-parse", "HEAD"]).strip() != REVISION:
        raise ValueError(f"This workload's source positions require Graal revision {REVISION}")
    if not (root / CLASS).is_file():
        raise ValueError(f"Prepare the mx compiler, Truffle and SubstrateVM outputs. Missing {root / CLASS}")
    javac, elide = executable(args.javac), executable(args.elide)
    server = BIN / "editors/vscode/server/server_deploy.jar"
    extractor = BIN / "jvm/rote_deploy.jar"
    if not server.is_file() or not extractor.is_file():
        raise ValueError("Build //editors/vscode/server:server_deploy.jar and //jvm:rote_deploy.jar first")
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        for child in ("classes", "empty", "out"):
            (directory / child).mkdir()
        classpath = os.pathsep.join(map(str, (server, extractor)))
        run([javac, "-proc:none", "-classpath", classpath, "-d", directory / "classes", HERE / "CompilerProbe.java"])
        plugin = directory / "probe.jar"
        with ZipFile(plugin, "w") as jar:
            jar.writestr("META-INF/services/com.sun.source.util.Plugin", "rote.workspace.CompilerProbe\n")
            for file in (directory / "classes").rglob("*.class"):
                jar.write(file, file.relative_to(directory / "classes"))
        plugin_path = str(plugin) + os.pathsep + classpath
        plan = json.loads(run([javac.with_name("java"), "-cp", plugin_path, "rote.workspace.CompilerProbe", root, DECL]))
        tasks = plan["tasks"]
        count = sum(len(task["sources"]) for task in tasks)
        if (plan["spellings"], count, len(tasks)) != (24, 16, 9):
            raise ValueError(f"Unexpected workspace inventory: {plan['spellings']} matches, "
                             f"{count} eligible files, {len(tasks)} project groups")
        print(f"{count} candidate files in {len(tasks)} project groups, revision {REVISION[:9]}", flush=True)
        for label, command, native in (("Elide", [elide, "javac", "--"], True), ("JVM", [javac], False)):
            elapsed = compare(command, native, root, directory, tasks, plugin_path)
            print(f"{label}: {elapsed:.3f} s, all four source positions and overloads verified", flush=True)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, RuntimeError, OSError) as error:
        sys.exit(str(error))
