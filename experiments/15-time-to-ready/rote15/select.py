"""The headline query set: configurations, queries and their ground truth (`make build`).

Configurations (a representative subset, config `[corpus]`): one per project,
the project's default configuration: Rust `host` (8 crates.io CLI tools), JVM
`gradle-jvm21` (the 4 Java projects that 11/interface indexes), TypeScript
`repo` (the 8 TypeScript projects 11/interface indexes). Each must exist in
00, 11 (client inputs), 12 (workload), 13 (client files, manifests) and 14
(truth).

Queries per configuration, in 00's sampled order (12's capture; seed 20261113),
first N per operation (config `[queries]`):

* `declaration` (+ docs): one dependency unit, one item; truth = the item in
  the consumer's **local** facts (00), in experiment 11's comparison form.
* `prefix`: exported names of the direct dependencies starting with a prefix;
  truth from the local facts. Queries whose local answer is empty are skipped
  (an empty answer cannot tell a tool that failed from one that answered).
* `references` (closure-wide): 00's sampled references queries with 14's
  ground truth (local facts, 00's scope rule); empty truths skipped.
* `own`: references from the consumer's own code to the dependency targets it
  uses most (from 11/interface's ground-truth own index; see kits.py).

Nothing here is client work; the client never reads this file's truth.
"""

import json
from collections import Counter

from . import common


def l11_modules():
    import importlib
    common.import_path(common.L11)
    return {e: importlib.import_module(f"rote11.{e}") for e in ("rust", "jvm", "ts", "common")}


def runs(eco, cfg):
    want = cfg["corpus"][eco]
    have12 = set()
    wl = common.zload(common.EXP12 / "build" / "workload" / f"{eco}.json.zst")
    for q in wl["queries"]:
        have12.add(q["run"])
    t14 = common.zload(common.EXP14 / "build" / "truth" / f"{eco}.json.zst")
    out = []
    for run in want:
        cid = run.replace("/", "__")
        need = [common.EXP13 / "build" / "clients" / eco / cid,
                common.EXP13 / "build" / "manifests" / eco / f"{cid}.r13c",
                common.L11 / "build" / eco / "clients" / f"{cid}.json.zst"]
        common.require(need, common.MAKE["13"] + " and " + common.MAKE["14"])
        if run not in have12 or run not in t14["runs"]:
            raise SystemExit(f"{eco} {run}: not in 12's workload or 14's truth")
        out.append(run)
    return out, wl, t14


class LocalTruth:
    """The consumer's local facts of one configuration in 11's comparison form.

    11's own `compare_unit` turns local facts into the strings bound values are
    compared with (Rust hygiene normalisation, TypeScript release renaming);
    its `compare_keyed` calls are intercepted to keep those `local` maps.
    """

    def __init__(self, eco, run, mods):
        self.eco, self.mods = eco, mods
        self.adapter = mods[eco]
        self.paths = self.adapter.local_facts(run)
        self.run = run
        self.cache = {}

    def unit(self, key):
        if key in self.cache:
            return self.cache[key]
        path = self.paths.get(key)
        if path is None:
            self.cache[key] = None
            return None
        got = {}
        cm = self.mods["common"]
        orig = cm.compare_keyed
        part_order = iter(("declarations", "exports"))

        def capture(bound, unbound, local, complete, absent):
            got[next(part_order)] = dict(local)
            return orig(bound, unbound, local, complete, absent)

        cm.compare_keyed = capture
        try:
            fake = {"release": None, "parts": {}, "unit_cause": "truth extraction", "profile": None}
            res = self.adapter.compare_unit(fake, path)
        finally:
            cm.compare_keyed = orig
        self.cache[key] = None if res is None else got
        return self.cache[key]


def leaf(path):
    return path.rsplit("::", 1)[-1]


def prefix_hits(exports, prefix, label):
    hits = []
    for s in exports.values():
        e = json.loads(s)
        if leaf(e["path"]).startswith(prefix):
            hits.append([label, e["path"], e["kind"]])
    return sorted(hits)


def jvm_object_release():
    prod = common.load_json(common.EXP00 / "jvm" / "build" / "producer" / "facts" / "producer.json")
    out = {}
    for r in prod["releases"]:
        for v in r.get("variants") or ():
            for k in ("iface", "refs"):
                if v.get(k):
                    out[v[k].rsplit("/", 1)[-1]] = r["release"]
    return out


def object_release(eco, relpath, jvm_rel):
    parts = relpath.split("/")
    if eco == "rust":
        return parts[3]
    if eco == "ts":
        return parts[4].replace("%2f", "/")
    return jvm_rel.get(parts[-1])


def unit_releases(eco, client):
    """unit key -> release, for the binder's documented dependency units."""
    out = {}
    for u in client["units"]:
        if not u.get("documented") or not u.get("key"):
            continue
        if eco == "rust":
            rid = u.get("release_identity")
        elif eco == "jvm":
            rid = f"{u['name']}:{u['version']}" if u.get("kind") == "registry" else None
        else:
            rid = f"{u['name']}@{u['version']}" if u.get("kind") == "registry" else None
        if rid:
            out[u["key"]] = rid
    return out


def build(cfg, log=print):
    mods = l11_modules()
    qcfg = cfg["queries"]
    jvm_rel = jvm_object_release()
    summary = {}
    for eco in common.ECOSYSTEMS:
        rs, wl, t14 = runs(eco, cfg)
        by_run = {}
        for i, q in enumerate(wl["queries"]):
            by_run.setdefault(q["run"], []).append((i, q))
        eco_out = {}
        for run in rs:
            cid = run.replace("/", "__")
            client = common.zload(common.L11 / "build" / eco / "clients" / f"{cid}.json.zst")
            rel_of = unit_releases(eco, client)
            by_rel = {}
            for k, r in sorted(rel_of.items()):
                by_rel.setdefault(r, k)
            lt = LocalTruth(eco, run, mods)
            qs, skipped = [], Counter()
            n = Counter()
            for i, q in by_run.get(run, ()):
                op = q["op"]
                if op == "references":
                    continue
                if n[op] >= qcfg[op]:
                    continue
                if op == "declaration":
                    unit, ident = q["q"][0], q["qi"][1]
                    facts = lt.unit(unit)
                    truth = None if facts is None else facts["declarations"].get(ident)
                    if truth is None:
                        skipped["declaration: no local fact (unit set aside or absent)"] += 1
                        continue
                    span = (q["expected"] or {}).get("span") if isinstance(q["expected"], dict) else None
                    local = json.loads(truth)
                    qs.append({"id": f"d{i}", "op": op, "w12": i, "unit": unit, "identity": ident,
                               "release": rel_of.get(unit), "truth": truth,
                               "path": local.get("path"), "kind": local.get("kind"),
                               "span": local.get("span") or span})
                else:
                    scope, labels, missing = [], [], 0
                    for label, relpath in q["scope"]:
                        rid = object_release(eco, relpath, jvm_rel) if relpath else None
                        k = by_rel.get(rid)
                        if k is None:
                            missing += 1
                            continue
                        scope.append(k)
                        labels.append(label)
                    if missing:
                        skipped["prefix: a scope release has no binder unit"] += 1
                        continue
                    hits, absent = [], False
                    for k, label in zip(scope, labels):
                        facts = lt.unit(k)
                        if facts is None:
                            absent = True
                            break
                        hits += prefix_hits(facts["exports"], q["q"], label)
                    if absent:
                        skipped["prefix: a scope unit has no local facts"] += 1
                        continue
                    if not hits:
                        skipped["prefix: empty local answer"] += 1
                        continue
                    qs.append({"id": f"p{i}", "op": op, "w12": i, "prefix": q["q"], "scope": scope,
                               "labels": labels, "truth": sorted(hits)})
                n[op] += 1
            nr = 0
            for j, q in enumerate(t14["runs"][run]["queries"]):
                if nr >= qcfg["references"]:
                    break
                if q["kind"] != "sampled":
                    continue
                if not q["truth"] or q["refused"]:
                    skipped["references: empty or refused truth"] += 1
                    continue
                qs.append({"id": f"r{j}", "op": "references", "t14": j, "q": q["q"], "t": q["t"],
                           "d": q["d"], "release": q["release"], "d_unit": q["d_unit"],
                           "truth": q["truth"]})
                nr += 1
            ident = t14["runs"][run]["ident"]
            eco_out[run] = {"queries": qs, "skipped": dict(skipped), "unit_release": rel_of,
                            "ident": ident}
            log(f"  queryset {eco} {run}: " + ", ".join(
                f"{op} {sum(1 for x in qs if x['op'] == op)}" for op in
                ("declaration", "prefix", "references")) + (f"; skipped {dict(skipped)}" if skipped else ""))
        common.zsave(common.QUERYSETS / f"{eco}.json.zst", eco_out)
        summary[eco] = {r: len(v["queries"]) for r, v in eco_out.items()}
    return summary


def load(eco):
    return common.zload(common.QUERYSETS / f"{eco}.json.zst")
