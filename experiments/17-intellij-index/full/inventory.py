"""Reconcile tracked Java with mx and Visualizer roots. Ownership alone grants no coverage."""
import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import subprocess
import sys

from pilot import ROOT, REVISION

sys.path.insert(0, str(ROOT / "editors/vscode/server"))
from mx_model import project_inputs, read_suite, visualizer_projects


def inventory(checkout):
    git = ["git", "-C", checkout]
    head = subprocess.check_output([*git, "rev-parse", "HEAD"], text=True).strip()
    if head != REVISION:
        raise ValueError(f"expected {REVISION}, found {head}")
    paths = subprocess.check_output([*git, "ls-tree", "-rz", "--name-only", "HEAD"]).decode().split("\0")
    projects = {}
    owners = defaultdict(set)
    suites = []
    for path in sorted(p for p in paths if p.endswith("/suite.py") and "/mx." in p):
        suitefile = checkout / path
        data = read_suite(suitefile)
        suites.append(data["name"])
        for name, attrs in data.get("projects", {}).items():
            key = data["name"] + ":" + name
            roots, _ = project_inputs(suitefile.parents[1], name, attrs)
            roots = [root.relative_to(checkout) for root in roots if root.is_relative_to(checkout)
                     and "mxbuild" not in root.parts]
            projects[key] = dict(roots=list(map(str, roots)), javaCompliance=attrs.get("javaCompliance"),
                                 overlayTarget=attrs.get("overlayTarget"), patchModule=attrs.get("patchModule"))
            for root in roots:
                owners[root].add(key)
    for reactor in ("IdealGraphVisualizer", "C1Visualizer"):
        for key, (_, roots, _) in visualizer_projects(checkout / "visualizer" / reactor).items():
            for root in roots:
                owners[root.relative_to(checkout)].add(key)
    files = {}
    for path in sorted(p for p in paths if p.endswith(".java")):
        keys = sorted({owner for parent in Path(path).parents for owner in owners.get(parent, ())})
        reason = "requires compilation capture" if keys else "outside known source roots"
        status = "unavailable"
        if keys == ["espresso:com.oracle.truffle.espresso.io.jdk21"]:
            status, reason = "outside configuration", "JDK 21 java.base overlay"
        files[path] = dict(owners=keys, status=status, reason=reason)
    return dict(revision=head, suites=suites, projects=projects, files=files,
                counts=dict(Counter(row["reason"] for row in files.values())))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    args = cli.parse_args()
    print(json.dumps(inventory(args.checkout.resolve()), indent=2))
