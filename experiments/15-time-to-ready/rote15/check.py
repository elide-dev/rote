"""`make check` data checks (unit tests run first, from the Makefile).

1. Query sets: every query carries ground truth; declaration queries have a
   span; reference truths name units the baselines can place on disk.
2. Kits name no dependency location (every path string is checked against
   the sandbox's dependency roots).
3. Audit self-test: a client process launched exactly like the Rote client
   that reads one dependency file must be refused by the sandbox and counted
   by the open logger. A run whose log lacks the shim's line is refused.
4. The baselines' tools are present at their pins (rust-analyzer commit,
   tsserver versions, JDT LS sha256, NetBeans build id).
"""

import json
import os
import subprocess

from . import baselines, common, kits, netbeans, rote, select, snap


def walk_strings(x):
    if isinstance(x, str):
        yield x
    elif isinstance(x, dict):
        for k, v in x.items():
            yield from walk_strings(k)
            yield from walk_strings(v)
    elif isinstance(x, (list, tuple)):
        for v in x:
            yield from walk_strings(v)


def check(cfg, ecos, log=print):
    fails = []
    roots = [os.path.realpath(r) for r in rote.deny_roots()]
    for eco in ecos:
        qs = select.load(eco)
        own = kits.load_own(eco)
        for run in cfg["corpus"][eco]:
            q = qs[run]["queries"]
            if any(x.get("truth") in (None, [], "") for x in q):
                fails.append(f"{eco} {run}: a query without ground truth")
            nospan = sum(1 for x in q if x["op"] == "declaration" and not x.get("span"))
            if nospan and eco != "jvm":
                fails.append(f"{eco} {run}: a declaration query without a span")
            um = baselines.unit_map(eco, run)
            for x in q:
                if x["op"] == "references" and any(h[0] not in um for h in x["truth"]):
                    fails.append(f"{eco} {run} {x['id']}: truth unit not in 00's unit map")
            if len(own[run]["own"]) != cfg["queries"]["own"]:
                fails.append(f"{eco} {run}: {len(own[run]['own'])} own queries")
            kit = common.load_json(kits.kit_dir(eco, run) / "kit.json")
            bad = [s for s in walk_strings(kit) if s.startswith("/")
                   and any(os.path.realpath(s) == r or os.path.realpath(s).startswith(r + "/") for r in roots)]
            if bad:
                fails.append(f"{eco} {run}: kit names dependency locations, e.g. {common.rel(bad[0])}")
            log(f"  {eco} {run}: {len(q)} queries + {len(own[run]['own'])} own, kit clean: {not bad}"
                + (f"; {nospan} declarations without a source position (Kotlin metadata)" if nospan else ""))
    # Audit self-test: a dependency file of one of the checked ecosystems.
    targets = {"rust": common.EXP00 / "build" / "projects" / "ripgrep-15.2.0" / "Cargo.lock",
               "jvm": common.EXP00 / "jvm" / "build" / "facts",
               "ts": common.EXP00 / "ts" / "build"}
    target = next((t for e in ecos for t in [targets[e]] if t.exists()), None)
    if target is not None and target.is_dir():
        target = next(f for f in sorted(target.rglob("*")) if f.is_file())
    if target is None:
        raise SystemExit("audit self-test: no 00 dependency file to read for " + ", ".join(ecos))
    work = common.WORK / "selftest"
    work.mkdir(parents=True, exist_ok=True)
    req = work / "request.json"
    req.write_text(json.dumps({"selftest_read": str(target), "out": str(work / "out.json")}))
    log_path = work / "open.log"
    if log_path.exists():
        log_path.unlink()
    rote.launch(req, log_path)
    out = common.load_json(work / "out.json")
    h = snap.iface_modules()["harness"]
    cls = h.classify_openlog(log_path, rote.deny_roots())
    enforced = "error" in out and "read_bytes" not in out
    counted = cls["dependency_opened"] >= 1
    log(f"  audit self-test: read refused by the sandbox: {enforced} ({out.get('error')}); "
        f"counted by the open log: {counted} ({cls['dependency_opened']} dependency opens)")
    if not (enforced and counted):
        fails.append("audit self-test: a dependency read was not refused and counted")
    # Tool pins, per checked ecosystem.
    if "rust" in ecos:
        tc = os.path.join(os.environ.get("RUSTUP_HOME") or os.path.join(os.path.expanduser("~"), ".rustup"),
                          "toolchains", f"{baselines.TOOLCHAIN}-aarch64-apple-darwin", "bin", "rust-analyzer")
        v = subprocess.run([tc, "--version"], capture_output=True, text=True).stdout
        if "a30aa9064" not in v:
            fails.append(f"rust-analyzer is not the pinned toolchain's: {v.strip()}")
    for major, want in cfg["tools"]["typescript"].items() if "ts" in ecos else ():
        pkg = common.EXP00 / "ts" / "tools" / "node_modules" / f"typescript-{major}" / "package.json"
        if json.loads(pkg.read_text())["version"] != want:
            fails.append(f"typescript-{major} is not {want}")
    jd = baselines.JDTLS / cfg["tools"]["jdtls_version"] / ".complete"
    if "jvm" in ecos and (not jd.is_file() or jd.read_text() != cfg["tools"]["jdtls_sha256"]):
        fails.append("JDT LS missing or not at the pinned sha256; run make build")
    if "jvm" in ecos:
        nb_home, nb_build, problem = netbeans.verify(cfg)
        if problem:
            fails.append(problem + "; run make build or set ROTE15_NETBEANS_HOME")
        else:
            log(f"  NetBeans {nb_build} at {common.rel(nb_home)}")
    for f in fails:
        log(f"CHECK FAIL: {f}")
    log(f"check: {len(fails)} failures")
    return 1 if fails else 0
