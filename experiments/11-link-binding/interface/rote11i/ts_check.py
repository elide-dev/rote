"""TS fixture check: hand-written consumer + mini packages (ts/fixtures/).

Expected targets below were worked out by hand from the fixture files:
`alpha` re-exports greet/Widget from ./impl.js (resolved to impl.d.ts through
the exports map's `types` condition) and declares Options itself; @types/beta
declares a global var with an anonymous type literal (so `version` has no
name path and is named by source lines).
"""

import hashlib
import json
import shutil
import tempfile
from compression import zstd
from pathlib import Path

from . import harness, paths

FIX = paths.HERE / "ts" / "fixtures"
OPTIONS = {"target": "ES2022", "module": "NodeNext", "moduleResolution": "NodeNext", "strict": True,
           "esModuleInterop": True}
PACKAGES = [("node_modules/alpha", "alpha", "1.0.0", "pkgs/alpha"),
            ("node_modules/@types/beta", "@types/beta", "2.0.0", "pkgs/@types/beta"),
            ("node_modules/@types/gamma", "@types/gamma", "1.0.0", "pkgs/@types/gamma")]
EXPECTED = {
    ("src/main.ts", 4, 19): "alpha@1.0.0|types/index.d.ts::Options",
    ("src/main.ts", 6, 16): "alpha@1.0.0|types/impl.d.ts::Widget",
    ("src/main.ts", 7, 4): "alpha@1.0.0|types/impl.d.ts::Widget.render",
    ("src/main.ts", 7, 11): "alpha@1.0.0|types/impl.d.ts::greet",
    ("src/main.ts", 8, 9): "@types/beta@2.0.0|index.d.ts::betaGlobal",
    ("src/main.ts", 8, 20): "@types/beta@2.0.0|src:index.d.ts#1-1",
    # deep import into an @types package whose file imports "../" (regression:
    # the virtual tree must answer directoryExists("<dir>/") like the disk does)
    ("src/legacy.cts", 2, 21): "@types/gamma@1.0.0|index.d.ts::gamma.sub",
}
EXPECTED_ITEMS = {"alpha@1.0.0": {"types/impl.d.ts::greet", "types/impl.d.ts::Widget",
                                  "types/impl.d.ts::Widget.render", "types/index.d.ts::Options",
                                  "types/index.d.ts::Options.loud",
                                  "types/unused.d.ts::notReached"}}
EXPECTED_REACHED = {"alpha@1.0.0": ["package.json", "types/impl.d.ts", "types/index.d.ts"]}


def _artifact(dest, name, version, src):
    files = {}
    for p in sorted(src.rglob("*")):
        rel = str(p.relative_to(src))
        if p.is_file() and (p.name == "package.json" or rel.endswith(".d.ts")):
            files[rel] = p.read_text()
    doc = {"release": f"{name}@{version}", "name": name, "version": version, "files": files}
    raw = zstd.compress(json.dumps(doc).encode())
    out = dest / f"{name.replace('/', '%2f')}@{version}.json.zst"
    out.write_bytes(raw)
    return out, hashlib.sha256(raw).hexdigest()


def run_fixture(node, typescript):
    paths.BUILD.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=paths.BUILD) as tmp:
        tmp = Path(tmp)
        root = tmp / "consumer"
        shutil.copytree(FIX / "consumer", root)
        pkgs = tmp / "pkgs"
        shutil.copytree(FIX / "pkgs", pkgs)
        arts = tmp / "artifacts"
        arts.mkdir()
        own = [str(root / "src" / "main.ts"), str(root / "src" / "legacy.cts")]
        base = {"typescript": str(typescript), "root": str(root), "own": own, "options": OPTIONS}
        packages = []
        for path, name, version, src in PACKAGES:
            a, sha = _artifact(arts, name, version, tmp / src)
            packages.append({"path": path, "name": name, "version": version,
                             "artifact": str(a), "sha256": sha})
        indexer = paths.HERE / "ts" / "indexer.cjs"

        def go(req, name, **kw):
            rq = tmp / f"{name}.req.json"
            req["out"] = str(tmp / f"{name}.out.json")
            rq.write_text(json.dumps(req))
            r = harness.measured([node, indexer, rq], cwd=tmp, **kw)
            if r["exit"] != 0:
                raise SystemExit(f"fixture {name} failed:\n{r['stderr'][-2000:]}")
            return json.loads(Path(req["out"]).read_text()), r

        truth, _ = go({**base, "mode": "truth", "node_modules": str(pkgs),
                       "packages": [{k: p[k] for k in ("path", "name", "version")} for p in packages]},
                      "truth")
        client, r = go({**base, "mode": "client", "packages": packages}, "client",
                       deny=[pkgs], audit=True, log=tmp / "client.log")
        got = {tuple(x[:3]): x[4] for x in truth["refs"]}
        if truth["diagnostics"]:
            raise SystemExit(f"fixture truth has diagnostics: {truth['diag_codes']}")
        for k, want in EXPECTED.items():
            if got.get(k) != want:
                raise SystemExit(f"fixture truth: {k} -> {got.get(k)!r}, expected {want!r}")
        if sorted(truth["refs"]) != sorted(client["refs"]) or truth["decls"] != client["decls"]:
            raise SystemExit("fixture: client facts differ from truth")
        audit = harness.classify_openlog(r["log"], [pkgs], {"artifacts": arts})
        if audit["dependency_opened"] or audit["dependency_probed"]:
            raise SystemExit(f"fixture: client touched dependency files: {audit['dependency_examples']}")
        if audit["by_area"].get("artifacts:open", 0) != len(packages):
            raise SystemExit(f"fixture: expected {len(packages)} artifact opens, got {audit['by_area']}")
        # Audit self-test: a truth-mode run (reads the install tree) under the
        # same sandbox must be refused and counted, never pass silently.
        r2 = harness.measured([node, indexer, tmp / "truth.req.json"], cwd=tmp, deny=[pkgs],
                              audit=True, log=tmp / "neg.log")
        neg = harness.classify_openlog(r2["log"], [pkgs])
        if neg["dependency_opened"] + neg["dependency_probed"] == 0 or neg["denied"] == 0:
            raise SystemExit(f"fixture: audit missed a dependency read: {neg}")
        # Producer: item table and reached-only selection.
        preq = {"mode": "producer", "typescript": str(typescript), "out": str(tmp / "prod.json"),
                "releases": [{"release": "alpha@1.0.0", "artifact": packages[0]["artifact"]}]}
        (tmp / "prod.req.json").write_text(json.dumps(preq))
        r3 = harness.measured([node, indexer, tmp / "prod.req.json"], cwd=tmp)
        if r3["exit"] != 0:
            raise SystemExit("fixture producer failed:\n" + r3["stderr"][-2000:])
        prod = json.loads((tmp / "prod.json").read_text())["alpha@1.0.0"]
        if set(prod["items"]) != EXPECTED_ITEMS["alpha@1.0.0"]:
            raise SystemExit(f"fixture items: {prod['items']}")
        reached = sorted(set(prod["reached"]) | {"package.json"})
        if reached != EXPECTED_REACHED["alpha@1.0.0"]:
            raise SystemExit(f"fixture reached: {reached}")
    print(f"ts fixture: {len(EXPECTED)} hand-checked targets, client == truth, "
          f"0 dependency files opened; audit self-test caught {neg['dependency_opened']} opens / "
          f"{neg['dependency_probed']} probes ({neg['denied']} denied); producer items/reached ok",
          flush=True)
