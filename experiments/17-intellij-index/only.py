"""Open an isolated IDEA text workspace or benchmark its Rote-only navigation service."""
import argparse
from collections import Counter
import json
import math
from pathlib import Path
import random
import statistics
from xml.sax.saxutils import quoteattr
import subprocess
import tempfile
from time import perf_counter, time
from zipfile import ZipFile

from experiment import BUILD, build, ide_home, launch


def browsing_project(work, checkout):
    host = work / "workspace"
    config = host / ".idea"
    config.mkdir(parents=True)
    (config / "modules.xml").write_text('<project version="4"><component name="ProjectModuleManager"><modules>'
        '<module fileurl="file://$PROJECT_DIR$/checkout.iml" filepath="$PROJECT_DIR$/checkout.iml"/>'
        '</modules></component></project>')
    (host / "checkout.iml").write_text('<module type="EMPTY_MODULE" version="4"><component name="NewModuleRootManager">'
        '<content url=' + quoteattr("file://" + str(checkout)) + '/></component></module>')
    return host


def indexing_evidence(work, since_ns=0):
    scans = []
    for diagnostic in (work / "log/indexing-diagnostic").rglob("diagnostic-*.json"):
        if diagnostic.stat().st_mtime_ns < since_ns:
            continue
        history = json.loads(diagnostic.read_text()).get("projectIndexingActivityHistory", {})
        counts = history.get("fileCount", {})
        if "numberOfFilesScheduledForIndexingAfterScan" in counts:
            if counts["numberOfScannedFiles"] or "idea.skip.indices.initialization" not in history["times"].get("cancellationReason", ""):
                raise SystemExit(f"Native scan was not suppressed: {diagnostic}")
            scans.append(dict(scanned=counts["numberOfScannedFiles"], scheduled=counts["numberOfFilesScheduledForIndexingAfterScan"],
                              cancellation=history["times"]["cancellationReason"]))
    if not scans or any(row["scheduled"] for row in scans):
        raise SystemExit(f"Native indexing audit failed: {scans}")
    return scans


def audit_indexing(work, since_ns=0):
    return [row["scheduled"] for row in indexing_evidence(work, since_ns)]


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("mode", choices=["open", "bench"])
    for arg in ("checkout", "snapshot", "binary", "sources"):
        cli.add_argument(arg, type=Path)
    cli.add_argument("--queries", type=Path, help="additional JSON cursor cases with expected target or null")
    cli.add_argument("--sample", type=int, help="sample this many published cursor positions (default: all)")
    args = cli.parse_args()
    if args.sample is not None and args.sample < 1:
        cli.error("--sample must be positive")
    checkout, snapshot, binary, sources = [getattr(args, x).resolve(strict=True)
                                           for x in ("checkout", "snapshot", "binary", "sources")]
    if not sources.is_relative_to(checkout):
        cli.error("the release source root must be inside the checkout")
    ide = ide_home()
    build(ide, only=True)
    work = Path(tempfile.mkdtemp(dir=BUILD, prefix="only-"))
    host = browsing_project(work, checkout)
    options = dict(project=checkout, snapshot=snapshot, binary=binary, sources=sources, only=True)
    print(f"Session {work}", flush=True)
    if args.mode == "open":
        launch(ide, work, [str(host)], timeout=None, **options)
        return

    with ZipFile(snapshot) as z:
        facts = json.loads(z.read("META-INF/rote/facts.json"))
    inventory = set(subprocess.check_output(["git", "-C", checkout, "ls-files", "-z", "--", "*.java"]).decode().split("\0")) - {""}
    published = {str((sources / p).relative_to(checkout)) for p in facts.get("sourceDigests", {})}
    targets = {}
    for file, line, column, length, symbol, kind, origin in facts.get("references", []):
        targets.setdefault((file, line, column), set()).add(symbol)
    refs = list(targets)
    sample = random.Random(17).sample(refs, min(args.sample or len(refs), len(refs)))
    cases = [dict(path=str(sources / file), line=line, column=col) for file, line, col in sample]
    uncovered = sorted(inventory - published)
    if uncovered:
        cases.append(dict(path=str(checkout / uncovered[0]), line=1, column=1, expected=None))
    if args.queries:
        for case in json.loads(args.queries.read_text()):
            cases.append(dict(case, path=str(checkout / case["path"])))
    queries = work / "queries.json"
    queries.write_text(json.dumps(cases))
    report = work / "results.json"
    start = perf_counter()
    epoch_ms = time() * 1000
    launch(ide, work, ["rote17-only", str(host), str(queries), str(report)], **options)
    wall = perf_counter() - start
    result = json.loads(report.read_text())
    rows = result["queries"]
    for row in rows:
        if "expected" in row and row.get("target") != row["expected"]:
            raise SystemExit(f"Unexpected result: {row}")
    for cursor, row in zip(sample, rows):
        if "target" in row and row["target"] not in targets[cursor]:
            raise SystemExit(f"Wrong target at {cursor}: {row}")
    misses = Counter()
    for row in rows[:len(sample)]:
        if "miss" in row:
            message = row["miss"]
            misses[next((prefix for prefix in ("Missing declaration", "Ambiguous cursor", "Target origin outside supplied releases",
                        "Unsaved source", "Stale source") if message.startswith(prefix)), message)] += 1
    times = sorted(r["ms"] for r in rows[:len(sample)] if "target" in r)
    summary = dict(trackedJava=len(inventory), publishedTrackedJava=len(inventory & published),
                   recordedCursors=len(refs), sampled=len(sample), answered=len(times), misses=dict(misses),
                   successfulMedianMs=statistics.median(times) if times else None,
                   successfulP95Ms=times[math.ceil(.95*len(times))-1] if times else None,
                   attachmentOpenMs=result["attachmentOpenMs"], processWallSeconds=wall)
    if "firstAnswerEpochMs" in result:
        summary["launchToFirstAnswerMs"] = round(result["firstAnswerEpochMs"] - epoch_ms, 1)
    scheduled = audit_indexing(work)
    summary["nativeScanScheduledCounts"] = scheduled
    (work / "summary.json").write_text(json.dumps(summary, indent=2))
    print(json.dumps(summary, indent=2))


if __name__ == "__main__":
    main()
