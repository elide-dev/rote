"""TypeScript/JavaScript (npm) adapter: experiment 00's ts/ harness outputs.

Inputs (read-only), under `00-useful-coverage/ts/build/`:
- consumer configurations: `facts/<project>/<config>/units.json` and `<key>.json.zst`
  (`tsdoc` rows with facts). Targets name units by 64-hex context key; every
  key of the configuration's `tsdoc` rows is rewritten to `name@version`, as
  backfill's `key_ident` does. Keys of no row (environment contributors that
  were not documented) stay as they are and are counted.
- producer profiles: `producer/out/<name, / as %2f>@<version>/<profile>.json.zst`
  plus `<profile>.manifest.json`; targets already name `name@version`.

A release is `name@version`. The same release installed at several paths of
one consumer configuration is one context per install path.
"""

import glob
import json
import os
import re
from compression import zstd

from . import core, paths

NAME = "ts"
EDGE_PART = "references"
HEX = re.compile(r"\b[0-9a-f]{64}\b")
# `name@version` or `@scope/name@version`.
RELEASE = re.compile(r"(?<![A-Za-z0-9_.~@/-])((?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*)"
                     r"@(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?)")


def root():
    return paths.EXP00 / "ts" / "build"


def require():
    missing = [p for p in (root() / "facts", root() / "producer" / "out") if not p.exists()]
    if missing:
        raise SystemExit("ts: missing experiment 00 inputs " +
                         ", ".join(str(paths.rel(p)) for p in missing) +
                         "; run `make -C experiments/00-useful-coverage/ts build run`")


def slotify(text):
    return RELEASE.sub(r"\1@*", text)


class Ctx:
    def __init__(self, source, label, facts_path, dims, slots, rename, program=()):
        self.source, self.label, self.facts_path = source, label, facts_path
        self.dims, self.slots, self.rename = dims, slots, rename
        self.program = frozenset(program)


# Extractor artifacts set aside before factoring (filled by contexts()).
SET_ASIDE = []


def _ident(pkg):
    return f"{pkg['name']}@{pkg['version']}"


def _slots(idents):
    slots = {}
    for i in idents:
        m = RELEASE.fullmatch(i)
        if m:
            slots[m[1]] = m[2]
    return slots


def contexts():
    out = {}
    for f in sorted(glob.glob(str(root() / "facts" / "*" / "*" / "units.json"))):
        d = json.loads(open(f).read())
        docs = [r for r in d["units"] if r.get("tool") == "tsdoc" and r.get("key")]
        key_ident = {r["key"]: _ident(r["package"]) for r in docs if r.get("package")}
        env = tuple(sorted(key_ident[r["key"]] for r in docs if r.get("ambient")))
        types_node = next((r["package"]["version"] for r in docs
                           if r.get("crate") == "@types/node"), None)
        _, resolution, modes = (d.get("target") or "//").split("/", 2)
        program = {r["package"]["name"] for r in docs if r.get("package")}
        seen = {}
        full = {}
        for r in docs:
            pkg = r.get("package") or {}
            if r.get("facts") and pkg.get("kind") == "registry" \
                    and (r.get("counts") or {}).get("declarations"):
                full.setdefault(_ident(pkg), set()).add(r["facts"])
        used = set()
        for r in docs:
            pkg = r.get("package") or {}
            if not r.get("facts") or pkg.get("kind") != "registry":
                continue
            rid = _ident(pkg)
            counts = r.get("counts") or {}
            if not counts.get("declarations") and not counts.get("references") \
                    and full.get(rid, set()) - {r["facts"]}:
                # TypeScript redirects a duplicate install of the same
                # name@version to the first one's source files; the duplicate's
                # facts are an empty stub. Not a context of its own.
                SET_ASIDE.append({"release": rid, "context": f"{d['project']}/{d['config']}",
                                  "path": pkg.get("path"),
                                  "reason": "duplicate install redirected by TypeScript "
                                            "(empty stub facts)"})
                continue
            if (rid, r["facts"]) in used:
                SET_ASIDE.append({"release": rid, "context": f"{d['project']}/{d['config']}",
                                  "path": pkg.get("path"),
                                  "reason": "same facts file as another install path"})
                continue
            used.add((rid, r["facts"]))
            deps = sorted(key_ident.get(k, k) for k in r.get("externs") or ())
            label = f"{d['project']}/{d['config']}"
            seen[rid] = seen.get(rid, 0) + 1
            if seen[rid] > 1:
                label += f"#{pkg.get('path') or seen[rid]}"
            dims = {"ts_version": d.get("typescript"), "resolution": resolution,
                    "modes": modes, "lib": tuple(d.get("lib_files") or ()),
                    "types_node": types_node, "env": env,
                    "dep_versions": tuple(deps), "side": "consumer"}
            out.setdefault(rid, []).append(
                Ctx("consumer", label, os.path.join(os.path.dirname(f), r["facts"]), dims,
                    _slots(deps), key_ident, program))
    for rel in sorted(glob.glob(str(root() / "producer" / "out" / "*" / "release.json"))):
        rec = json.loads(open(rel).read())
        if rec.get("status") != "produced":
            continue
        base = os.path.dirname(rel)
        for pid in rec.get("profiles") or ():
            mpath = os.path.join(base, f"{pid}.manifest.json")
            fpath = os.path.join(base, f"{pid}.json.zst")
            if not (os.path.isfile(mpath) and os.path.isfile(fpath)):
                continue
            m = json.loads(open(mpath).read())
            deps = sorted(e[1] for e in m.get("edges") or ())
            env = tuple(sorted(m.get("env") or ()))
            types_node = next((e.rsplit("@", 1)[1] for e in env
                               if e.startswith("@types/node@")), None)
            dims = {"ts_version": m.get("typescript"),
                    "resolution": m.get("module_resolution"),
                    "modes": "+".join(m.get("modes") or ()),
                    "lib": tuple(m.get("lib_files") or ()),
                    "types_node": types_node, "env": env,
                    "dep_versions": tuple(deps), "side": "producer"}
            tree = (m.get("key_material") or {}).get("tree") or ()
            program = {release_id(t[1])[0] for t in tree if len(t) > 1 and t[1]}
            program |= {release_id(e)[0] for e in deps} | {release_id(rec["release"])[0]}
            out.setdefault(rec["release"], []).append(
                Ctx("producer", pid, fpath, dims, _slots(deps), {}, program))
    return out


OWNER = re.compile(r"((?:@[a-z0-9][a-z0-9._~-]*/)?[a-z0-9][a-z0-9._~-]*)@\*\|")


def dims_for(ctxs, per_context=None, rid=None):
    slots = sorted({s for c in ctxs for s in c.slots})
    # Packages named by some reference that are not the unit's dependencies:
    # module augmentation and global declarations merge them in only when they
    # are part of the program.
    named = set()
    for facts in per_context or ():
        for ident in (facts.get("references") or {}):
            named.update(OWNER.findall(ident))
    aug = sorted(named - set(slots) - {release_id(rid or "")[0]})
    common = {s for s in slots if all(s in c.slots for c in ctxs)}
    for c in ctxs:
        for s in slots:
            c.dims[f"dep_present:{s}"] = s in c.slots
            c.dims[f"dep:{s}"] = c.slots.get(s)
        # Versions of dependencies present in every context only; presence
        # itself is the dep_present condition.
        c.dims["dep_versions"] = tuple(sorted((s, c.slots[s]) for s in common))
        for s in aug:
            c.dims[f"in_program:{s}"] = s in c.program
    cond = [core.Dim("resolution", "condition"), core.Dim("modes", "condition")]
    cond += [core.Dim(f"dep_present:{s}", "condition") for s in slots]
    cond += [core.Dim(f"in_program:{s}", "augmentation") for s in aug]
    glob_ = [core.Dim("types_node", "globals"), core.Dim("lib", "globals"),
             core.Dim("env", "globals")]
    comp = [core.Dim("ts_version", "compiler")]
    dep = [core.Dim(f"dep:{s}", "dependency") for s in slots] + \
        [core.Dim("dep_versions", "dependency")]
    dims = cond + glob_ + comp + dep
    cn, gn, tn, dn = ([d.name for d in x] for x in (cond, glob_, comp, dep))
    cn = [n for n in cn if not n.startswith("in_program:")]
    an = [f"in_program:{s}" for s in aug]
    groups = [("globals (lib+@types/node+env)", "globals", gn),
              ("augmenting packages in program", "augmentation", an),
              ("globals+augmentation", "globals+augmentation", gn + an),
              ("dependency versions", "dependency", dn),
              ("condition+compiler", "condition+compiler", cn + tn),
              ("globals+compiler", "globals+compiler", gn + tn),
              ("globals+dependency", "globals+dependency", gn + dn),
              ("condition+globals+compiler+dependency", "condition+globals+compiler+dependency",
               cn + gn + tn + dn),
              ("all recorded inputs", "condition+globals+compiler+dependency+augmentation",
               cn + gn + tn + dn + an)]
    basic = ["resolution", "modes", "types_node", "lib", "env", "ts_version"]
    pairs = [(a, b) for i, a in enumerate(basic) for b in basic[i + 1:]]
    pairs += [(a, "dep_versions") for a in basic]
    return dims, groups, ["side"], pairs


def merge_order(obj, counter=None):
    """Sort the members of merged targets (`a|x & b|y`).

    Extractor artifact: 00 joins a merged symbol's declarations in program
    file order, which follows the consumer's import graph, not the facts. The
    members form a set; sorting them is a normalization, counted in `counter`.
    """
    if isinstance(obj, dict):
        return {k: merge_order(v, counter) for k, v in obj.items()}
    if isinstance(obj, list):
        return [merge_order(v, counter) for v in obj]
    if isinstance(obj, str) and " & " in obj and "|" in obj:
        parts = obj.split(" & ")
        ordered = sorted(parts)
        if ordered != parts and counter is not None:
            counter["merged targets reordered"] = counter.get("merged targets reordered", 0) + 1
        return " & ".join(ordered)
    return obj


def load_facts(ctx):
    with open(ctx.facts_path, "rb") as h:
        raw = zstd.decompress(h.read()).decode()
    if ctx.rename:
        raw = HEX.sub(lambda m: ctx.rename.get(m[0], m[0]), raw)
    return merge_order(json.loads(raw), NORMALIZED)


NORMALIZED = {}


def iface_digest(fact):
    return core.digest(slotify(core.canonical({k: fact.get(k) for k in
                                               ("kind", "signature", "attrs", "deprecation")})))


def decompose(facts):
    out, table = {}, {}
    decl = {}
    for key, fact in (facts.get("declarations") or {}).items():
        span = fact.get("span") or {}
        ident = f"{key}|{span.get('file')}:{(span.get('begin') or [None])[0]}"
        text = core.canonical(fact)
        decl[ident] = (core.digest(text.encode()), core.digest(slotify(text).encode()))
        table.setdefault(fact.get("path") or key.rsplit("|", 1)[0], set()).add(iface_digest(fact))
    out["declarations"] = decl
    exp = {}
    for key, fact in (facts.get("exports") or {}).items():
        text = core.canonical(fact)
        exp[key] = (core.digest(text.encode()), core.digest(slotify(text).encode()))
    out["exports"] = exp
    unr = {}
    for fact in facts.get("unresolved_exports") or []:
        text = core.canonical(fact)
        unr[slotify(text)] = (core.digest(text.encode()), core.digest(slotify(text).encode()))
    out["unresolved_exports"] = unr
    refs = facts.get("references")
    if refs is not None:
        rmap = {}
        for r in refs:
            site = f"{r['file']}:{r['line']}:{r['col']}:{r['len']}"
            sym = slotify(r["target"])
            ident = f"{site}>{sym}"
            n = 1
            while ident in rmap:
                n += 1
                ident = f"{site}>{sym}~{n}"
            rmap[ident] = (r["target"], sym)
        out["references"] = rmap
    return out, table


def release_id(rid):
    m = RELEASE.fullmatch(rid)
    return (m[1], m[2]) if m else (rid, "")


def edge_info(ident, raw_values, source, rid):
    """First dependency-owned symbol of a (possibly merged, ` & `) target."""
    raws = [v for v in raw_values if v is not None]
    if not raws:
        return None
    self_slot = release_id(rid)[0]
    for sym in raws[0].split(" & "):
        owner, _, item = sym.partition("|")
        m = RELEASE.fullmatch(owner)
        if m and m[1] != self_slot:
            versions = set()
            for v in raws:
                for s in v.split(" & "):
                    mm = RELEASE.fullmatch(s.partition("|")[0])
                    if mm and mm[1] == m[1]:
                        versions.add(mm[2])
            return {"slot": m[1], "item": item if not item.startswith("src:") else "",
                    "syntax": "type/value name (declaration file)", "versions": sorted(versions)}
    return None
