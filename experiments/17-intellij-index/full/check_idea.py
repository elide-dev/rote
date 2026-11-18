"""Replay the pinned mx and JDK cases through the isolated IDEA service and audit its scans."""
import argparse
import json
from pathlib import Path
import sys
import tempfile

from pilot import HERE

sys.path.insert(0, str(HERE.parent))
from experiment import BUILD, ide_home, launch
from only import audit_indexing, browsing_project
from workspace import configuration

CALLER = "compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java"
OWNER = "truffle/src/com.oracle.truffle.compiler/src/com/oracle/truffle/compiler/TruffleCompilerRuntime.java"
SYMBOL = "com.oracle.truffle.compiler.TruffleCompilerRuntime#resolveType(jdk.vm.ci.meta.MetaAccessProvider,java.lang.String"


def cases(checkout):
    result = []
    for line, end, decl, sites in [
        (67, ")", 299, [(CALLER, 67), (CALLER, 89)]),
        (89, ")", 299, [(CALLER, 67), (CALLER, 89)]),
        (73, ",boolean)", 312, [(CALLER, 73), (OWNER, 300)]),
    ]:
        result.append(dict(path=str(checkout / CALLER), line=line, column=42, expected=SYMBOL + end,
                           definitionLine=decl, definitionPath=OWNER, expectedUsages=sites))
    for file, line, column, symbol, decl in [
        (CALLER, 67, 10, "jdk.vm.ci.meta.ResolvedJavaType", 35),
        (OWNER, 299, 74, "java.lang.String", 144),
    ]:
        result.append(dict(path=str(checkout / file), line=line, column=column, expected=symbol,
                           definitionLine=decl, gotoOnly=True,
                           definitionPath="@platform/" + ("java.base/java/lang/String.java" if symbol == "java.lang.String"
                                                           else "jdk.internal.vm.ci/jdk/vm/ci/meta/ResolvedJavaType.java")))
    return result


def extended_cases(checkout):
    compiler = "compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/"
    graphio = "graphio/GraphOutput.java"
    graph_files = [compiler + graphio, "visualizer/IdealGraphVisualizer/Data/src/main/java/jdk/graal/compiler/" + graphio]
    inputs = [(f, 71, 24, "jdk.graal.compiler.graphio.GraphOutput$Builder", f, 151) for f in graph_files]
    espresso = "espresso/src/com.oracle.truffle.espresso.io.jdk25/src/sun/nio/ch/"
    inputs.append((espresso + "DefaultPollerProvider.java", 46, 24, "sun.nio.ch.TrufflePoller", espresso + "TrufflePoller.java", 28))
    inputs.append(("truffle/src/com.oracle.truffle.sl/src/com/oracle/truffle/sl/SLLanguage.java", 43, 46,
                   "com.oracle.truffle.sl.bytecode.SLBytecodeRootNodeGen",
                   "truffle/mxbuild/jdk25/com.oracle.truffle.sl/src_gen/com/oracle/truffle/sl/bytecode/SLBytecodeRootNodeGen.java", 936))
    inputs.append(("sdk/src/org.graalvm.collections.test/src/org/graalvm/collections/test/EconomicMapImplTest.java",
                   57, 18, "org.junit.Test",
                   "@dependencies/8e495b634469d64fb8acfa3495a065cbacc8a0fff55ce1e31007be4c16dc57d3/17/org/junit/Test.java", 83))
    for path, line in [(compiler + "graph/Graph.java", 35),
                       ("compiler/src/jdk.graal.compiler.options/src/jdk/graal/compiler/options/OptionKey.java", 27)]:
        inputs.append((path, line, 32, "org.graalvm.collections.EconomicMap",
                       "sdk/src/org.graalvm.collections/src/org/graalvm/collections/EconomicMap.java", 71))
    result = [dict(path=str(checkout / path), line=line, column=column, expected=symbol,
                 definitionPath=destination, definitionLine=decl, gotoOnly=True)
            for path, line, column, symbol, destination, decl in inputs]
    result.append(dict(cases(checkout)[-1], docsOnly=True))
    for index, line, column in [(0, 299, 30), (2, 312, 22)]:
        result.append(dict(cases(checkout)[index], path=str(checkout / OWNER), line=line, column=column))
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("repository")
    parser.add_argument("--edit-test", action="store_true", help="exercise save and undo in a disposable Git worktree")
    parser.add_argument("--latency", action="store_true", help="repeat the verified definition workload twenty times")
    parser.add_argument("--partial", action="store_true", help="expect a deliberately incomplete pilot repository")
    parser.add_argument("--extended", action="store_true", help="verify duplicate names, a patched module, generated sources and a dependency diamond")
    args = parser.parse_args()
    checkout = args.checkout.resolve(strict=True)
    work = Path(tempfile.mkdtemp(dir=BUILD, prefix="pilot-check-"))
    if args.edit_test:
        import subprocess
        original = checkout
        checkout = work / "checkout"
        subprocess.run(["git", "-C", original, "worktree", "add", "--detach", checkout, "HEAD"], check=True)
    config = configuration(checkout, args.repository, work / "cache")
    if args.edit_test:
        config["editProbe"] = checkout / OWNER
    tests = cases(checkout)
    if args.extended:
        tests += extended_cases(checkout)
    if args.latency:
        goto = [dict(q, gotoOnly=True) for q in tests]
        for q in goto:
            q.pop("expectedUsages", None)
        tests = goto * 21
    (work / "queries.json").write_text(json.dumps(tests))
    launch(ide_home(), work, ["rote17-only", str(browsing_project(work, checkout)),
           str(work / "queries.json"), str(work / "results.json")], project=checkout, only=True, workspace=config)
    if args.edit_test:
        subprocess.run(["git", "-C", original, "worktree", "remove", checkout], check=True)
    rows = json.loads((work / "results.json").read_bytes())["queries"]
    for case, row in zip(tests, rows, strict=True):
        if row.get("target") != case["expected"]:
            raise ValueError(row)
        if "expectedUsages" in case:
            actual = sorted((site["file"], site["line"]) for site in row["sites"])
            if row["complete"] == args.partial or actual != sorted(case["expectedUsages"]):
                raise ValueError(row)
    if args.latency:
        import math
        import statistics
        times = sorted(row["ms"] for row in rows[5:])
        print(f"Warm definition service over {len(times)} queries: p50 {statistics.median(times):.2f} ms, "
              f"p95 {times[math.ceil(.95 * len(times)) - 1]:.2f} ms")
    print(f"{len(rows)} cases passed, native scheduled counts {audit_indexing(work)}. Evidence in {work}")


if __name__ == "__main__":
    main()
