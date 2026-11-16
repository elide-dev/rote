"""Kotlin additions to the JVM binder (rote11/jvm.py).

00's JVM producer now indexes Kotlin sources (kotlinc K2 + RoteKotlinIndex)
and names Kotlin targets at the Kotlin level, as ClassFacts names Kotlin
declarations: `kotlin:<class>` (kotlin_class, kotlin_typealias),
`kotlin:<class or package>#<name>(<receiver;>params)` (kotlin_function,
kotlin_constructor), `kotlin:<owner>#<receiver;>name` (kotlin_property,
kotlin_enum_entry). ClassFacts also publishes, per release, the JVM binary
names of Kotlin classes (`jvm_names`: what javac names when Java code uses a
Kotlin class), each mapped to the Kotlin declaration it implements.

Interface tables (producer side) gain:
  * Kotlin classifiers in `classes` (supertypes from the Kotlin signature);
  * the JVM names of Kotlin classes and members, as ordinary JVM classes and
    members, so Java -> Kotlin references find an item.

Binding (client side) gains:
  * package-level Kotlin members (`kotlin:<package>#...`) bind to the first
    jar in classpath order that declares that exact member (a package can span
    jars; a class cannot);
  * class literals (`X#class`, javac's pseudo-field) bind with their class;
  * a **Kotlin name witness** for sites in Kotlin files: Kotlin resolution also
    considers extensions from imported packages, implicit receivers and Java
    synthetic properties, none of which the receiver-hierarchy family witness
    covers. So no jar the consumer has and the producer did not (by sha256)
    may declare any class or callable with the target's simple name (or its
    Java getter/setter spelling), unless the producer's version of the same
    artifact declared exactly the same ones.
"""

import re

from . import common

KOTLIN_TYPE_KINDS = {"kotlin_class", "kotlin_typealias"}
_GENERIC = re.compile(r"<.*>")


def member_name(sym):
    if "#" not in sym:
        return None
    return sym.split("#", 1)[1].split("(", 1)[0]


def simple_name(sym):
    """Simple name of a target symbol: `Foo` for a class, `get` for `C#get()`, `size2` for
    an extension property `kotlin:p#kotlin.String;size2`."""
    if "#" in sym:
        return sym.split("#", 1)[1].split("(", 1)[0].rsplit(";", 1)[-1]
    s = sym[len("kotlin:"):] if sym.startswith("kotlin:") else sym
    return s.rsplit(".", 1)[-1].rsplit("$", 1)[-1]


def spellings(name):
    """A Kotlin name and the Java accessor names that make it a synthetic property."""
    if not name or name in ("<init>", "class"):
        return {name}
    cap = name[0].upper() + name[1:]
    out = {name, "get" + cap, "set" + cap, "is" + cap}
    for p in ("get", "set", "is"):
        if name.startswith(p) and len(name) > len(p) and name[len(p)].isupper():
            out.add(name[len(p)].lower() + name[len(p) + 1:])
    return out


def kotlin_parents(sig):
    out = []
    for t in (sig or {}).get("supertypes") or ():
        t = _GENERIC.sub("", t).rstrip("?")
        if t and t != "kotlin.Any":
            out.append("kotlin:" + t)
    return out


def extend_table(classes, members, decls, jvm_names):
    """Add Kotlin classifiers and the JVM names of Kotlin classes to one interface table."""
    for key, fact in decls.items():
        path, _, kind = key.rpartition("|")
        if kind in KOTLIN_TYPE_KINDS and "#" not in path:
            ps = kotlin_parents(fact.get("signature"))
            classes[path] = [ps[0] if ps else None, sorted(ps[1:])]
    for key, v in (jvm_names or {}).items():
        path, _, kind = key.rpartition("|")
        if "#" in path:
            members.setdefault(member_name(path), []).append(
                [path.split("#", 1)[0], key, common.digest({"jvm": key, "kotlin": v.get("kotlin")})])
        else:
            classes.setdefault(path, [v.get("superclass"), sorted(v.get("interfaces") or ())])


def package_members(order, iface):
    """Exact key of every package-level Kotlin member -> the first jar (classpath order) declaring it."""
    out = {}
    for jar in order:
        it = iface(jar)
        if it is None:
            continue
        classes = it["classes"]
        for ms in it["members"].values():
            for owner, key, _ in ms:
                if owner.startswith("kotlin:") and owner not in classes:
                    out.setdefault(key, jar)
    return out


def name_witness(binder, changed, prod_by_ga, prod_iface):
    """name -> (ok, blamed jar sha) for the Kotlin name witness against one producer classpath."""
    index_cache = {}

    def names(it):
        k = id(it)
        if k not in index_cache:
            by = {}
            for ms in it["members"].values():
                for owner, key, dig in ms:
                    by.setdefault(simple_name(key.rpartition("|")[0]), set()).add((key, dig))
            for cls in it["classes"]:
                by.setdefault(simple_name(cls), set()).add((cls, None))
            index_cache[k] = by
        return index_cache[k]

    cache = {}

    def ok(name):
        if name not in cache:
            res = (True, None)
            want = spellings(name)
            for j in changed:
                it = binder.iface(j)
                if it is None:
                    res = (False, j["sha"])
                    break
                mine = set().union(*(names(it).get(s, set()) for s in want))
                if not mine:
                    continue
                pit = prod_iface(prod_by_ga.get(j["name"]))
                theirs = set() if pit is None else set().union(*(names(pit).get(s, set()) for s in want))
                if mine != theirs:
                    res = (False, j["sha"])
                    break
            cache[name] = res
        return cache[name]
    return ok


def is_kotlin_site(site):
    return site.split(":", 1)[0].endswith(".kt")


def ctx_extras(binder, kpkg, changed, prod_by_ga, n):
    """The Kotlin parts of one witness context (against one producer classpath)."""
    def prod_iface(coords):
        psh = None if coords is None else binder._shard_by_coords(coords)
        return None if psh is None else psh["iface"].get(binder._prod_mr(psh, n))
    return {"kotlin_ok": name_witness(binder, changed, prod_by_ga, prod_iface), "kpkg": kpkg}


def site_ctx(site, ctx):
    """The context a site binds under: Kotlin files add the Kotlin name witness."""
    return {**ctx, "kotlin": True} if is_kotlin_site(site) else ctx


def by_language(rows, facts_root):
    """Binding results split by the dependency unit's source language (00's `language`)."""
    import json
    from collections import Counter
    out = {}
    for r in rows:
        p, c = r["config"].split("/")
        doc = json.loads((facts_root / p / c / "units.json").read_text())
        lang = {u["key"]: u.get("language") for u in doc.get("units", ())}
        for u in r["units"]:
            a = out.setdefault(lang.get(u["key"]) or "unknown", {
                "units": 0, "units_with_references": 0, "references_fully_bound_units": 0,
                "references_local": 0, "references_equal": 0, "references_different": 0,
                "declarations_local": 0, "declarations_equal": 0, "declarations_different": 0,
                "unbound": Counter()})
            a["units"] += 1
            d = u["parts"].get("declarations")
            if d:
                a["declarations_local"] += d["local"]
                a["declarations_equal"] += d["equal"]
                a["declarations_different"] += d["different"]
            x = u["parts"].get("references")
            if x:
                a["units_with_references"] += 1
                a["references_fully_bound_units"] += x["equal"] == x["local"] and x["different"] == 0
                a["references_local"] += x["local"]
                a["references_equal"] += x["equal"]
                a["references_different"] += x["different"]
                a["unbound"].update(x["unbound"])
    for a in out.values():
        a["references_fact_coverage"] = a["references_equal"] / a["references_local"] \
            if a["references_local"] else None
        a["unbound"] = dict(a["unbound"].most_common(8))
    return out


# ------------------------------------------------------------------ pairwise tables (registry side)

def kotlin_sources(src):
    import os
    out = []
    for dirpath, dirnames, filenames in os.walk(src):
        if os.path.relpath(dirpath, src).split(os.sep)[0] == "META-INF":
            dirnames[:] = []
            continue
        dirnames.sort()
        out += [os.path.join(dirpath, f) for f in sorted(filenames) if f.endswith(".kt")]
    return sorted(out)


def _fragments(src, kt):
    """00's rule (rotejvm/extract.py kotlin_fragments): KMP source sets from the directory layout."""
    import os
    tops = sorted({os.path.relpath(f, src).split(os.sep)[0] for f in kt if os.sep in os.path.relpath(f, src)})
    if not any(t.endswith("Main") or t.startswith("common") for t in tops):
        return None
    leaf = "jvmMain" if "jvmMain" in tops else None
    root = "commonMain" if "commonMain" in tops else None
    refines = []
    for t in tops:
        if t == leaf:
            refines += [(t, o) for o in tops if o != t]
        elif root and t != root:
            refines.append((t, root))
    return tops, refines


def pairwise_kotlin(exp00_jvm, home, env, src, cp, n, java_files, out):
    """R's Kotlin references recomputed by kotlinc + 00's RoteKotlinIndex on a pairwise classpath.

    Exactly 00's producer command (`extract.kotlinc_cmd`), with 00's pinned
    compiler jars and plugin. Returns (index or None, cpu_s, exit)."""
    import json
    import os
    import subprocess
    import tomllib
    kt = kotlin_sources(src)
    if not kt:
        return None, 0.0, None
    ev = tomllib.loads((exp00_jvm / "config" / "evaluation-v1.toml").read_text())["baseline"]
    tools = exp00_jvm / "build" / "tools"
    jars = [str(tools / "kotlinc" / d["path"].rsplit("/", 1)[1]) for d in ev["kotlin_compiler"]]
    target = "1.8" if int(n) == 8 else str(n)
    (out / "kt-files.txt").write_text("\n".join(kt + list(java_files)) + "\n")
    (out / "kt-cp.txt").write_text("\n".join(cp) + "\n")
    flags = ["-Xplugin=" + str(tools / "kindex.jar"), "-Xuse-fir-lt=false", "-no-stdlib", "-no-reflect",
             "-jdk-home", home, "-Xjdk-release=" + target, "-jvm-target", target, "-nowarn",
             "-Xallow-kotlin-package", "-Xskip-prerelease-check", "-Xsuppress-version-warnings",
             "-Xexpect-actual-classes", "-Xmulti-platform", "-cp", ":".join(cp), "-d", str(out / "kclasses")]
    frag = _fragments(str(src), kt)
    if frag:
        tops, refines = frag
        by = {t: [] for t in tops}
        for f in kt:
            top = os.path.relpath(f, src).split(os.sep)[0]
            if top in by:
                by[top].append(f)
        flags.append("-Xfragments=" + ",".join(tops))
        flags.append("-Xfragment-sources=" + ",".join(f"{t}:{f}" for t in tops for f in by[t]))
        if refines:
            flags.append("-Xfragment-refines=" + ",".join(f"{a}:{b}" for a, b in refines))

    def q(a):
        return '"' + a.replace("\\", "\\\\").replace('"', '\\"') + '"' if any(c in a for c in ' "\'\\') else a
    (out / "kt-args.txt").write_text("\n".join(q(a) for a in flags) + "\n")
    cmd = [os.path.join(home, "bin", "java"), *ev["jvm_flags"], *ev["kotlin_jvm_flags"],
           f"-Drote.kindex.out={out / 'kindex.json'}", f"-Drote.kindex.root={src}",
           f"-Drote.kindex.cp={out / 'kt-cp.txt'}", "-cp", ":".join(jars),
           "org.jetbrains.kotlin.cli.jvm.K2JVMCompiler", f"@{out / 'kt-args.txt'}", f"@{out / 'kt-files.txt'}"]
    r0 = os.times()
    p = subprocess.run(cmd, env=env, capture_output=True, text=True)
    r1 = os.times()
    cpu = (r1.children_user - r0.children_user) + (r1.children_system - r0.children_system)
    path = out / "kindex.json"
    return (json.loads(path.read_text()) if path.is_file() else None), cpu, p.returncode
