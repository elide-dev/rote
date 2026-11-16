"""Keys (jvm-context-v1) and canonical per-unit facts for each extracted run.

Facts use rote00/facts.py's canonical format and canonical bytes:
  declarations        {"<path>|<kind>": {path, kind, span, docs, deprecation,
                       attrs, signature, links}} plus an additive "origin"
                       ("classfile" or "kotlin-metadata");
  exports             {"<path>|<kind>": {path, kind, target}}, path written
                       `package::Type::Nested::member` so rote00's final-segment
                       prefix matcher (split on "::") applies unchanged;
  unresolved_exports  [] (JVM exports are read from class files, never
                       unresolved; Kotlin metadata the reader rejects is counted
                       per unit instead);
  references          [{file, line, col, len, target}] from javac + RoteIndex
                       (Java files) and kotlinc + RoteKotlinIndex (Kotlin
                       files), or None when the unit has no sources to index
                       (no sources jar, or a Kotlin Multiplatform root jar with
                       no class files).
Reference targets name the defining unit's key exactly like 00:
`<key>|<symbol>`, `<key>|src:<file>#<line>:<col>` (locals), `toolchain|...`
(JDK platform classes for the keyed --release), plus the additive
`unresolved|<name>` for names javac could not resolve.
"""

import hashlib
import json
import sys
from compression import zstd

from rote00 import facts as rote_facts

from . import extract as extractmod, manifest, paths

canonical_bytes = rote_facts.canonical_bytes
digest = rote_facts.digest
FACTS = paths.FACTS
# Extraction option set: changing any javac/javadoc/ClassFacts flag in extract.py
# must change this string so keys split.
EXTRACTION_PROFILE = "jvm-extract-v2: classfacts(mr=release,kotlin-synthesized,enum-entries,jvm-names) " \
                     "doclet(--ignore-source-errors) " \
                     "javac(-proc:none,-implicit:none,should-stop=FLOW) " \
                     "kotlinc(K2,psi,-Xjdk-release,-Xmulti-platform,fragments=dir-layout,stop-before-lowering) " \
                     "cp=self+closure(sorted) encoding=UTF-8|ISO-8859-1-on-unmappable"


def toolchain_identity(run, evaluation):
    return {"java": run["toolchain"]["java"], "tools": run["tools"]["tool_sources_sha256"],
            "libraries": run["tools"]["libraries"], "jvm_flags": evaluation["baseline"]["jvm_flags"],
            "profile": EXTRACTION_PROFILE}


def base_material(u, release_observed, toolchain):
    """Inputs of one unit's own extraction, excluding its classpath."""
    return {"coordinates": u["component"], "artifact": u["artifact"]["name"],
            "artifact_sha256": u["artifact"]["sha256"],
            "sources_sha256": u["sources"]["sha256"] if u["sources"] else None,
            "release": release_observed,
            "mr_selected": u.get("mr_selected"),
            "toolchain": digest(toolchain)}


def compute_keys(run, evaluation):
    """jvm-context-v1 key of every unit in one run, with the material it hashes."""
    toolchain = toolchain_identity(run, evaluation)
    units = {u["id"]: u for u in run["units"]}
    base = {}
    for uid, u in units.items():
        if u["kind"] == "private":
            continue
        indexed = extractmod.indexed(u)
        release = run["jvm"] if indexed else None
        base[uid] = base_material(u, release, toolchain)
    keys, materials = {}, {}
    for uid, u in units.items():
        if u["kind"] == "private":
            keys[uid] = f"private:{run['project']}/{run['config']}/{uid}"
            continue
        m = dict(base[uid])
        if extractmod.indexed(u):
            # javadoc/javac/kotlinc observed a classpath: this jar, then the closure in
            # sorted order. Each entry is that jar's base identity (its bytes and
            # MR selection); its own classpath never reaches this extraction.
            m["classpath"] = [digest(base[d]) if d in base else f"private:{units[d]['component']}"
                              for d in u["closure"]]
        else:
            m["classpath"] = None
        keys[uid] = digest(m)
        materials[uid] = m
    return keys, materials


def _load(path):
    return json.loads(path.read_text()) if path.is_file() else None


def jar_of(uri):
    if not uri.startswith("jar:file:"):
        return None
    path = uri[len("jar:file:"):].split("!/", 1)[0]
    while path.startswith("//"):
        path = path[1:]
    return path


def target_of(occ, origins, self_key, jar_keys):
    """Canonical target of one RoteIndex occurrence."""
    file, line, col, length, symbol, kind, origin_idx = occ
    origin = origins[origin_idx]
    if origin == "unresolved":
        return f"unresolved|{symbol[len('unresolved:'):]}"
    if symbol.startswith(("local:", "local-type:")):
        loc = symbol.split(":", 1)[1]
        return f"{self_key}|src:{loc}"
    if origin == "self-source":
        return f"{self_key}|{symbol}|{kind}"
    if origin == "builtin":
        return f"toolchain|builtin:{symbol}|{kind}"
    jar = jar_of(origin)
    if jar is not None and "/lib/ct.sym" in jar:
        return f"toolchain|{symbol}|{kind}"
    if jar is not None:
        key = jar_keys.get(jar)
        return f"{key}|{symbol}|{kind}" if key else f"unproduced:{jar.rsplit('/', 1)[-1]}|{symbol}|{kind}"
    if origin.startswith("jrt:"):
        return f"toolchain|{symbol}|{kind}"
    return f"other|{origin}|{symbol}"


def unit_facts(unit_dir, u, key, jar_keys):
    cf = _load(unit_dir / "classfacts.json")
    if cf is None:
        return None, {"error": "ClassFacts produced no output"}
    doclet = _load(unit_dir / "doclet.json")
    docs = dict((doclet or {}).get("elements", {}))
    kindex_docs = (_load(unit_dir / "kindex.json") or {}).get("docs") or {}
    for k, d in kindex_docs.items():   # KDoc and spans of Kotlin declarations (RoteKotlinIndex)
        docs.setdefault(k, d)
    decl = {}
    joined = 0
    for k, d in cf["declarations"].items():
        src = docs.get(k)
        if src is not None:
            joined += 1
        decl[k] = {"path": d["path"], "kind": d["kind"],
                   "span": src["span"] if src else None,
                   "docs": src["docs"] if src else None,
                   "deprecation": bool(d["deprecated"] or (src and src["deprecated"])),
                   "attrs": d["attrs"], "signature": d["signature"], "links": {},
                   "origin": d["origin"]}
    index = _load(unit_dir / "index.json")
    kindex = _load(unit_dir / "kindex.json")
    refs = None
    for ix in (index, kindex):
        if ix is None:
            continue
        refs = refs or []
        refs += [{"file": o[0], "line": o[1], "col": o[2], "len": o[3],
                  "target": target_of(o, ix["origins"], key, jar_keys)} for o in ix["occurrences"]]
    if refs is not None:
        refs.sort(key=lambda r: (r["file"], r["line"], r["col"], r["len"], r["target"]))
    facts = {"declarations": decl, "exports": cf["exports"], "unresolved_exports": [],
             "references": refs, "jvm_names": cf.get("jvm_names") or {}}
    counts = {"declarations": len(decl), "exports": len(cf["exports"]), "unresolved_exports": 0,
              "references": len(refs) if refs is not None else 0,
              "documented": sum(1 for d in decl.values() if d["docs"]),
              "doclet_elements": len(docs), "doclet_joined": joined, "kdoc_elements": len(kindex_docs),
              "doclet_source_only": len(docs) - joined,
              "kotlin_classes": cf["kotlin_classes"], "classes": cf["classes"],
              "kotlin_metadata_errors": len(cf["kotlin_metadata_errors"]),
              "module_exports": None if cf["module"] is None else len(cf["module"]["exports"]),
              "unresolved_references": sum(1 for r in refs or () if r["target"].startswith("unresolved|")),
              "classes_indexed": index["classes_analyzed"] if index else 0,
              "kotlin_files_indexed": kindex["files_analyzed"] if kindex else 0,
              "kotlin_references": len(kindex["occurrences"]) if kindex else 0,
              "kotlin_index_failures": len(kindex["failures"]) if kindex else 0}
    return facts, counts


def language(u):
    """Source language of a unit's sources jar ("kotlin-metadata-root": KMP root jar, no class files)."""
    if u.get("kotlin_files") and not extractmod.kotlin_indexable(u) and not u.get("java_files"):
        return "kotlin-metadata-root"
    if u.get("java_files") and u.get("kotlin_files"):
        return "mixed"
    if u.get("kotlin_files"):
        return "kotlin"
    if u.get("java_files"):
        return "java"
    return "no-sources" if not u.get("sources") else "other"


def extract_run(project, config, evaluation):
    run_dir = paths.RUNS / project.id / config.id
    run = json.loads((run_dir / "run.json").read_text())
    out_dir = FACTS / project.id / config.id
    out_dir.mkdir(parents=True, exist_ok=True)
    summary = {"project": project.id, "config": config.id, "resolver": config.resolver, "jvm": config.jvm,
               "usage": config.usage, "environment": config.environment, "status": run["status"],
               "context": run["context"], "toolchain": run["toolchain"], "tools": run["tools"]}
    if run["status"] != "ok":
        (out_dir / "units.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
        return summary
    keys, materials = compute_keys(run, evaluation)
    from .extract import safe_id
    norm_root = {"$M2": str(paths.M2), "$GRADLE_HOME": str(paths.GRADLE_HOME)}

    def real(path):
        for ph, real_path in norm_root.items():
            if path.startswith(ph):
                return real_path + path[len(ph):]
        return path
    jar_keys = {real(u["artifact"]["file"]): keys[u["id"]] for u in run["units"]}
    rows = []
    for u in run["units"]:
        inv = u.get("invocations", {})
        cpu = lambda name: (inv[name]["user_s"] + inv[name]["sys_s"]) if name in inv else 0.0  # noqa: E731
        row = {"unit": u["id"], "tool": "jvm-extract", "crate": u["module"],
               "package": {"kind": u["kind"], "name": f"{u['group']}:{u['module']}", "version": u["version"],
                           "checksum": u["artifact"]["sha256"]},
               "key": keys[u["id"]], "self_key": keys[u["id"]], "target": f"jvm{config.jvm}",
               "crate_types": ["jar"], "language": language(u),
               "externs": [keys[d] for d in u["deps"]], "closure_keys": [keys[d] for d in u["closure"]],
               "variant": u["variant"], "material": materials.get(u["id"]),
               "artifact_bytes": u["artifact"].get("bytes"), "sources_bytes": (u["sources"] or {}).get("bytes"),
               "sources_via": (u["sources"] or {}).get("via")}
        if u["kind"] == "private":
            row["facts"] = None
            rows.append(row)
            continue
        row.update({"exit": inv["classfacts"]["exit"],
                    "wall_s": sum(inv[n]["wall_s"] for n in ("classfacts", "doclet") if n in inv),
                    "cpu_s": cpu("classfacts") + cpu("doclet"),
                    "classfacts_cpu_s": cpu("classfacts"), "doclet_cpu_s": cpu("doclet"),
                    "maxrss_bytes": max(inv[n]["maxrss_bytes"] for n in ("classfacts", "doclet") if n in inv),
                    "doclet_exit": inv["doclet"]["exit"] if "doclet" in inv else None,
                    "doclet_errors": inv["doclet"]["errors"] if "doclet" in inv else None,
                    "refs_exit": inv["index"]["exit"] if "index" in inv else None,
                    "refs_errors": inv["index"]["errors"] if "index" in inv else None,
                    "refs_cpu_s": cpu("index") + cpu("kindex"),
                    "java_refs_cpu_s": cpu("index"), "kotlin_refs_cpu_s": cpu("kindex"),
                    "kotlin_refs_exit": inv["kindex"]["exit"] if "kindex" in inv else None,
                    "kotlin_refs_errors": inv["kindex"]["errors"] if "kindex" in inv else None,
                    "refs_wall_s": inv["index"]["wall_s"] if "index" in inv else None,
                    "refs_maxrss_bytes": inv["index"]["maxrss_bytes"] if "index" in inv else None,
                    "java_files": u.get("java_files", 0), "kotlin_files": u.get("kotlin_files", 0),
                    "multi_release": u.get("multi_release"), "mr_selected": u.get("mr_selected"),
                    "encoding": inv["index"].get("encoding") if "index" in inv else None})
        facts, counts = unit_facts(run_dir / "units" / safe_id(u["id"]), u, keys[u["id"]], jar_keys)
        if facts is None:
            row["facts"] = None
            row["facts_error"] = counts["error"]
            rows.append(row)
            continue
        blob = canonical_bytes(facts)
        name = f"{keys[u['id']]}.json.zst"
        (out_dir / name).write_bytes(zstd.compress(blob, level=19))
        row["facts"] = name
        row["facts_digest"] = hashlib.sha256(blob).hexdigest()
        row["facts_part_digests"] = {k: digest(v) for k, v in facts.items()}
        row["facts_bytes"] = len(blob)
        row["facts_zst_bytes"] = (out_dir / name).stat().st_size
        row["counts"] = counts
        rows.append(row)
    summary["root_deps"] = run["root_deps"]
    summary["units"] = rows
    (out_dir / "units.json").write_text(json.dumps(summary, indent=1, sort_keys=True))
    return summary


def main(only=()):
    evaluation = manifest.load_evaluation()
    corpus = manifest.load_corpus()
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        if not (paths.RUNS / project.id / config.id / "run.json").is_file():
            print(f"facts {key}: not extracted", file=sys.stderr)
            continue
        s = extract_run(project, config, evaluation)
        if s["status"] != "ok":
            print(f"facts {key}: failed context", flush=True)
            continue
        deps = [u for u in s["units"] if u["package"]["kind"] != "private"]
        print(f"facts {key}: {sum(1 for u in deps if u.get('facts'))}/{len(deps)} units; "
              f"{sum(u['counts']['references'] for u in deps if u.get('facts'))} references", flush=True)
