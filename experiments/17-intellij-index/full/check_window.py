"""Exercise the visible editor's registered actions in a disposable IDEA profile."""
import argparse
import json
from pathlib import Path
import tempfile
import time

from check_idea import BUILD, CALLER, OWNER, audit_indexing, browsing_project, cases, configuration, ide_home, launch


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("repository")
    cli.add_argument("--cache", type=Path)
    cli.add_argument("--work", type=Path, help="reuse an isolated profile and cache")
    cli.add_argument("--timed", action="store_true", help="first cross-module jump followed immediately by Find Usages")
    cli.add_argument("--partial", action="store_true", help="expect a deliberately incomplete pilot repository")
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    work = args.work.resolve() if args.work else Path(tempfile.mkdtemp(dir=BUILD, prefix="window-"))
    work.mkdir(parents=True, exist_ok=True)
    print(work, flush=True)
    config = configuration(checkout, args.repository, args.cache.resolve() if args.cache else work / "cache")
    queries = cases(checkout)
    destinations = [OWNER, OWNER, OWNER, "/jdk.internal.vm.ci/jdk/vm/ci/meta/ResolvedJavaType.java", "/java.base/java/lang/String.java"]
    for q, dest in zip(queries, destinations, strict=True):
        q.update(action="GotoDeclaration", destination=dest)
    if args.timed:
        queries = queries[:1]
    queries.append(dict(queries[0], action="FindUsages"))
    report = work / f"window-{time.time_ns()}.json"
    config["windowProbe"] = work / "probe.json"
    config["windowProbe"].write_text(json.dumps(dict(report=str(report), queries=queries)))
    host = work / "workspace" if (work / "workspace").exists() else browsing_project(work, checkout)
    audit_start = time.time_ns()
    start = audit_start // 1000000
    launch(ide_home(), work, [str(host)], project=checkout, only=True, workspace=config, timeout=180)
    result = json.loads(report.read_bytes())
    if "error" in result:
        raise ValueError(result)
    popup = result["usagePopup"]
    if popup["complete"] == args.partial or sorted((h["file"], h["line"]) for h in popup["usages"]) != [(CALLER,67), (CALLER,89)]:
        raise ValueError(popup)
    for row in result["events"]:
        row["fromLaunchMs"] = row["epochMs"] - start
    result["manifest"] = config["manifest"]
    from only import indexing_evidence
    result["nativeScans"] = indexing_evidence(work, audit_start)
    result["nativeScheduled"] = [row["scheduled"] for row in result["nativeScans"]]
    report.write_text(json.dumps(result, indent=2))
    print(report)


if __name__ == "__main__":
    main()
