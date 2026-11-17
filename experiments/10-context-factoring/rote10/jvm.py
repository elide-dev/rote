"""JVM (Java/Kotlin on Maven Central) adapter: experiment 00's jvm/ harness outputs.

Inputs (read-only), under `00-useful-coverage/jvm/build/`:
- consumer configurations: `facts/<project>/<config>/units.json` and `<key>.json.zst`
  (all four parts). Reference targets name units by consumer context key;
  every key of the configuration is rewritten to the keyed jar's release
  (`group:artifact@version`), as backfill's `identity_refs` does with
  `rel:<jar sha256>`.
- producer variants: `producer/facts/producer.json` and, per variant,
  `<safe id>/<key>.iface.json.zst` (declarations, exports, unresolved exports)
  plus `<key>.refs.json.zst` (references); targets name jars `rel:<sha256>`.

A release is one jar (its sha256): consumer rows match producer releases by
`package.checksum == jar_sha256`.
"""

import glob
import json
import os
import re
from compression import zstd

from . import core, paths

NAME = "jvm"
EDGE_PART = "references"
HEX = re.compile(r"\b[0-9a-f]{64}\b")
REL = re.compile(r"rel:([0-9a-f]{64})")
# A release identity `group:artifact@version` as written into facts here.
RELEASE = re.compile(r"([A-Za-z0-9_.-]+:[A-Za-z0-9_.-]+)@([^|\s\"]+)")


def root():
    return paths.EXP00 / "jvm" / "build"


def require():
    missing = [p for p in (root() / "facts", root() / "producer" / "facts" / "producer.json")
               if not p.exists()]
    if missing:
        raise SystemExit("jvm: missing experiment 00 inputs " +
                         ", ".join(str(paths.rel(p)) for p in missing) +
                         "; run `make -C experiments/00-useful-coverage/jvm build run`")


def slotify(text):
    return RELEASE.sub(r"\1@*", text)


def safe_id(s):
    return re.sub(r"[^A-Za-z0-9._-]+", "_", s)


class Ctx:
    def __init__(self, source, label, files, dims, slots):
        self.source, self.label, self.files, self.dims, self.slots = \
            source, label, files, dims, slots
        self.facts_path = files[0]
        self.rename = {}


def _ga_v(coords):
    parts = coords.split(":")
    return f"{parts[0]}:{parts[1]}", parts[2] if len(parts) > 2 else ""


def contexts():
    prod = json.loads((root() / "producer" / "facts" / "producer.json").read_text())
    by_sha = {}
    for rec in prod["releases"]:
        ga, v = _ga_v(rec["release"])
        by_sha[rec["jar_sha256"]] = (ga, v, rec["release"])
    # Producer closure jars that are not themselves inventory releases (e.g. a
    # publish-time httpcore) are named only by sha256 in the producer facts;
    # the producer's lock file maps them to coordinates.
    lock = paths.EXP00 / "jvm" / "corpus" / "producer" / "maven-lock.json"
    if lock.is_file():
        for comps in json.loads(lock.read_text()).get("releases", {}).values():
            for coords, files in comps.items():
                ga, v = _ga_v(coords)
                for fname, sha in files.items():
                    if fname.endswith(".jar") and not fname.endswith("-sources.jar") \
                            and sha not in by_sha:
                        by_sha[sha] = (ga, v, coords)
    consumer_rows = []
    for f in sorted(glob.glob(str(root() / "facts" / "*" / "*" / "units.json"))):
        d = json.loads(open(f).read())
        for r in d["units"]:
            pkg = r.get("package") or {}
            if pkg.get("checksum") and pkg.get("name") and pkg["checksum"] not in by_sha:
                by_sha[pkg["checksum"]] = (pkg["name"], pkg.get("version", ""),
                                           f"{pkg['name']}:{pkg.get('version', '')}")
        consumer_rows.append((f, d))
    ident = {sha: f"{ga}@{v}" for sha, (ga, v, _) in by_sha.items()}
    out = {}
    for f, d in consumer_rows:
        by_key = {r["key"]: r for r in d["units"] if r.get("key")}
        key_ident = {k: ident.get((r.get("package") or {}).get("checksum"), k)
                     for k, r in by_key.items()}
        for r in d["units"]:
            pkg = r.get("package") or {}
            if not r.get("facts") or pkg.get("kind") != "registry":
                continue
            sha = pkg["checksum"]
            rid = by_sha[sha][2]
            m = r.get("material") or {}
            closure = sorted(key_ident.get(k, k) for k in r.get("closure_keys") or ())
            slots = {}
            for c in closure:
                mm = RELEASE.fullmatch(c)
                if mm:
                    slots[mm[1]] = mm[2]
            dims = {"jdk_release": m.get("release") if m.get("release") is not None
                    else d.get("jvm"),
                    "mr_selected": m.get("mr_selected"),
                    "classpath": tuple(closure),
                    "sources": m.get("sources_sha256"),
                    "resolver": f"{d.get('resolver')}/{d.get('usage')}",
                    "side": "consumer"}
            c = Ctx("consumer", f"{d['project']}/{d['config']}",
                    [os.path.join(os.path.dirname(f), r["facts"])], dims, slots)
            c.rename = key_ident
            out.setdefault(rid, []).append(c)
    pdir = root() / "producer" / "facts"
    for rec in prod["releases"]:
        if rec.get("status") != "ok":
            continue
        closure = sorted(f"{_ga_v(c)[0]}@{_ga_v(c)[1]}" for c in rec.get("closure") or ())
        slots = {}
        for c in closure:
            mm = RELEASE.fullmatch(c)
            if mm:
                slots[mm[1]] = mm[2]
        for v in rec.get("variants") or ():
            files = [str(pdir / safe_id(rec["release"]) / v["iface"])]
            if v.get("refs"):
                files.append(str(pdir / safe_id(rec["release"]) / v["refs"]))
            dims = {"jdk_release": v.get("release") if v.get("release") is not None
                    else v.get("profile_release"),
                    "mr_selected": v.get("mr_selected"),
                    "classpath": tuple(closure),
                    "sources": rec.get("sources_sha256"),
                    "resolver": "producer",
                    "side": "producer"}
            c = Ctx("producer", f"producer/release-{v.get('profile_release') or v.get('release')}",
                    files, dims, slots)
            c.rename = {}
            out.setdefault(rec["release"], []).append(c)
    # A consumer context whose sources jar is not the release's own (the
    # producer reads the release's own published sources) describes another
    # artifact's source text (corpus v1 resolved with Gradle, which paired
    # Guava's android jar with the -jre sources jar; Maven and Elide, the only
    # resolvers since Gradle was removed, take each jar's own sources). Set
    # aside, counted, never factored.
    own = {rec["release"]: rec.get("sources_sha256") for rec in prod["releases"]}
    for rid in list(out):
        keep = []
        for c in out[rid]:
            if c.source == "consumer" and own.get(rid) and c.dims["sources"] != own[rid]:
                SET_ASIDE.append({"release": rid, "context": c.label,
                                  "reason": "sources jar is not the release's own "
                                            "(resolution pairs another artifact's sources)"})
                continue
            keep.append(c)
        out[rid] = keep
    for ctxs in out.values():
        for c in ctxs:
            c.ident = ident
    return out


SET_ASIDE = []


def dims_for(ctxs, per_context=None, rid=None):
    slots = sorted({s for c in ctxs for s in c.slots})
    common = {s for s in slots if all(s in c.slots for c in ctxs)}
    for c in ctxs:
        for s in slots:
            c.dims[f"dep_present:{s}"] = s in c.slots
            c.dims[f"dep:{s}"] = c.slots.get(s)
        # Versions of the classpath entries present in every context; presence
        # itself is the dep_present condition.
        c.dims["classpath"] = tuple(sorted((s, c.slots[s]) for s in common))
    cond = [core.Dim("mr_selected", "condition")]
    cond += [core.Dim(f"dep_present:{s}", "condition") for s in slots]
    plat = [core.Dim("jdk_release", "platform")]
    dep = [core.Dim(f"dep:{s}", "dependency") for s in slots] + \
        [core.Dim("classpath", "dependency")]
    # The release's own sources jar first: a different sources artifact is a
    # different input, whatever else also differs.
    other = [core.Dim("sources", "artifact")]
    dims = other + cond + plat + dep
    cn, pn, dn = [d.name for d in cond], [d.name for d in plat], [d.name for d in dep]
    groups = [("dependency versions (classpath)", "dependency", dn),
              ("condition+platform", "condition+platform", cn + pn),
              ("condition+dependency", "condition+dependency", cn + dn),
              ("platform+dependency", "platform+dependency", pn + dn),
              ("condition+platform+dependency", "condition+platform+dependency", cn + pn + dn)]
    pairs = [("mr_selected", "jdk_release"), ("mr_selected", "classpath"),
             ("jdk_release", "classpath"), ("sources", "classpath")]
    return dims, groups, ["resolver", "side"], pairs


def load_facts(ctx):
    facts = {}
    for f in ctx.files:
        with open(f, "rb") as h:
            facts.update(json.loads(zstd.decompress(h.read())))
    if ctx.files and ctx.source == "producer" and len(ctx.files) == 1:
        facts["references"] = None  # no Java sources: references never produced
    text = json.dumps(facts, sort_keys=True, ensure_ascii=False)
    ident = ctx.ident
    text = REL.sub(lambda m: ident.get(m[1], "rel:" + m[1]), text)
    if ctx.rename:
        text = HEX.sub(lambda m: ctx.rename.get(m[0], m[0]), text)
    return json.loads(text)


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
    for part in ("exports",):
        m = {}
        for key, fact in (facts.get(part) or {}).items():
            text = core.canonical(fact)
            m[key] = (core.digest(text.encode()), core.digest(slotify(text).encode()))
        out[part] = m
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
    ga, v = _ga_v(rid)
    return ga, v


def edge_info(ident, raw_values, source, rid):
    raws = [v for v in raw_values if v is not None]
    if not raws:
        return None
    owner, _, rest = raws[0].partition("|")
    m = RELEASE.fullmatch(owner)
    if not m or m[1] == release_id(rid)[0]:
        return None
    item = rest.rsplit("|", 1)[0] if "|" in rest else rest
    kind = "member (owner/name/descriptor)" if "#" in item else "type name"
    versions = sorted({RELEASE.fullmatch(v.partition("|")[0])[2] for v in raws
                       if RELEASE.fullmatch(v.partition("|")[0])})
    return {"slot": m[1], "item": item, "syntax": kind, "versions": versions}
