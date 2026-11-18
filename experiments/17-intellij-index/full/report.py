"""Summarize a published workspace and the visible-window benchmark trials."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path


def report(repo, trial_file):
    def read(key):
        return json.loads((repo / "objects" / key).read_bytes())
    revision, = (repo / "revisions").iterdir()
    digest = revision.read_text().strip()
    manifest = read(digest)
    inventory = read(manifest["coverage"])
    tracked = inventory["files"]
    suites = defaultdict(Counter)
    for path, row in tracked.items():
        suites[path.split("/")[0]][row["status"]] += 1
    projects = defaultdict(Counter)
    for key, row in inventory["projects"].items():
        suite, name = key.split(":", 1)
        projects[suite]["declaredProjects"] += 1
        if row["javaCompliance"]:
            projects[suite]["declaredJava"] += 1
            if name in inventory["capturedUnits"]:
                projects[suite]["capturedDeclaredJava"] += 1
    files = {path: row for page in manifest["files"].values() for path, row in read(page).items()}
    paths = set(files)
    additional_by_suite = Counter(p.split("/")[0] for p in paths - tracked.keys())
    index_objects = set(manifest["files"].values()) | {row["sites"] for row in files.values()}
    sources, docs = set(), set()
    for page in manifest["attachments"].values():
        index_objects.add(page)
        for attachment in read(page).values():
            if "source" in attachment:
                sources.add(attachment["source"])
            docs.update(attachment.get("docs", {}).values())
    for category in ["definitions", "usages"]:
        for owner_page in manifest[category].values():
            index_objects.add(owner_page)
            index_objects.update(read(owner_page).values())
    index_objects.add(digest)
    def storage(objects):
        sizes = [(repo / "objects" / key).stat().st_size for key in objects]
        return dict(objects=len(objects), bytes=sum(sizes), largestObjectBytes=max(sizes, default=0))
    additional = Counter()
    for path in paths - tracked.keys():
        parts = Path(path).parts
        if "src_gen" in parts or any(p.startswith("generated-") for p in parts):
            label = "generated source directories"
        elif "mxbuild" in parts:
            label = "other mx build outputs"
        else:
            label = "other compiler inputs"
        additional[label] += 1
    platform = read(manifest["platformManifest"])
    contexts = read(manifest["contexts"])
    result = dict(mxProjectsBySuite=projects, additionalInputsByPathPrefix=additional_by_suite,
                  navigationPageStorage=storage(index_objects), sourceStorage=storage(sources),
                  documentationStorage=storage(docs), platformModules=len(platform["modules"]), platformSourceFiles=len(read(platform["attachments"])),
                  releaseViews=sorted({row["view"] for row in contexts.values()}),
                  bindingGaps=inventory.get("bindingGaps", {}), revision=revision.name, manifest=digest, platform=manifest["platform"], suites=suites,
                  tracked=len(tracked), compiledTracked=len(paths & tracked.keys()), additionalInputs=additional,
                  capturedContexts=len(inventory["capturedUnits"]), dependencyBinaryViews=len(inventory["external"]),
                  dependencyViewsWithSources=sum(v["sourceStatus"].startswith("sha") for v in inventory["external"].values()),
                  outsideConfiguration=[p for p,r in tracked.items() if r["status"] == "outside configuration"],
                  certificates=manifest["verified"])
    if trial_file:
        trials = []
        for row in json.loads(trial_file.read_bytes()):
            w = row["window"]
            trials.append(dict(profile=row["profile"], cache=row["cache"], pair=row["pair"],
                               manifest=w.get("manifest"), events=[(e["event"], e["fromLaunchMs"]) for e in w["events"]],
                               cpuAndMemory=row["resources"].splitlines()[:4], requestCount=len(row["requests"]),
                               payloadBytes=sum(size for _,size in row["requests"]), nativeScans=w.get("nativeScans"),
                               reader=w.get("usagePopup", {}).get("reader")))
        result["trials"] = trials
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("repository", type=Path)
    parser.add_argument("--trials", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.repository, args.trials), indent=2))
