"""Route (a), analysis only: could a client compile its own crate against producer-published rmeta?

rustc loads a dependency's `.rmeta` only if it was written by the same rustc
build, and each rmeta pins the SVH / StableCrateId (derived from `-C
metadata`) of every crate it was compiled against. A client can therefore
reuse a producer rmeta for crate C only when the producer compiled C with the
same inputs as the client would, recursively over C's whole extern closure.
00's `invocation-closure-v1` exact key is exactly that recursive input
identity (toolchain, flags, cfgs, features, env reads, OUT_DIR digest, extern
keys), so we measure, per configuration, how much of the own crate's extern
closure has an equal key among the producer's compiled units:

* rustc units: every dependency the producer compiled to rmeta while building
  some release's plan (key equal => that exact rmeta exists in the producer);
* doc-key proxy: R's own producer run documented R in a context whose doc key
  equals the consumer's doc key for R (00's "exact" rule); the producer would
  have to also emit R's rmeta there.

We also check that matched units have the same `-C metadata` value (Cargo's
hash, which becomes the StableCrateId): the key drops Cargo's hashes, so equal
keys do not guarantee loadable rmeta.
"""

import json
from collections import Counter

from . import harness
from . import rust_plan as rp


def _metadata(args):
    return next((c.split("=", 1)[1] for c in rp._arg(args, "-C") if c.startswith("metadata=")), None)


def _producer_index():
    """key -> (-C metadata, release) of every producer rustc unit; release -> doc keys."""
    rustc = {}
    doc = {}
    facts = rp.PRODUCER / "facts"
    if not facts.is_dir():
        return rustc, doc
    for rel_dir in facts.iterdir():
        for prof_dir in rel_dir.iterdir():
            up = prof_dir / "units.json"
            if not up.is_file():
                continue
            units = json.loads(up.read_text())["units"]
            inv_dir = rp.PRODUCER / "runs" / rel_dir.name / prof_dir.name / "invocations"
            for u in units:
                if u["tool"] == "rustc" and u.get("key"):
                    if u["key"] not in rustc:
                        p = inv_dir / f"{u['unit']}.json"
                        md = _metadata(json.loads(p.read_text())["args"]) if p.is_file() else None
                        rustc[u["key"]] = (md, rel_dir.name)
                elif u["tool"] == "rustdoc" and u.get("key") and u["package"].get("kind") == "registry":
                    doc.setdefault(f"{u['package']['name']}@{u['package']['version']}", set()).add(u["key"])
    return rustc, doc


def analyze(configs):
    prod_rustc, prod_doc = _producer_index()
    rows = []
    for project, config in configs:
        pl = rp.plan(project, config)
        by_key = {u["key"]: u for u in pl["units"] if u.get("key")}
        doc_key = {}
        for u in pl["units"]:
            if u["tool"] == "rustdoc" and u["package"].get("kind") == "registry":
                doc_key[f"{u['package']['name']}@{u['package']['version']}"] = u["key"]
        invs = pl["invocations"]
        direct = set()
        for u in pl["units"]:
            if u["package"].get("kind") == "private" and u["tool"] == "rustdoc":
                direct.update(k for k in u.get("externs", []) if k in by_key)
        closure, stack = set(), list(direct)
        while stack:
            k = stack.pop()
            if k in closure:
                continue
            closure.add(k)
            stack.extend(x for x in by_key[k].get("externs", []) if x in by_key)

        def status(k):
            u = by_key[k]
            rel = f"{u['package'].get('name')}@{u['package'].get('version')}"
            if k in prod_rustc:
                md_c = _metadata(invs.get(u["unit"], {}).get("args", []))
                return "rustc-key", md_c is not None and md_c == prod_rustc[k][0]
            if doc_key.get(rel) and doc_key[rel] in prod_doc.get(rel, ()):
                return "doc-key proxy", None
            return None, None

        st = {k: status(k) for k in closure}
        pm = sum(1 for k in closure if "proc-macro" in (by_key[k].get("crate_types") or []))
        dm = [k for k in direct if st[k][0]]
        cm = [k for k in closure if st[k][0]]
        md_equal = sum(1 for k in closure if st[k][0] == "rustc-key" and st[k][1])
        rows.append({"project": project, "config": config, "direct": len(direct), "direct_matched": len(dm),
                     "closure": len(closure), "closure_matched": len(cm),
                     "closure_rustc_key": sum(1 for k in closure if st[k][0] == "rustc-key"),
                     "closure_metadata_equal": md_equal,
                     "proc_macros_in_closure": pm,
                     "all_direct": len(dm) == len(direct), "all_closure": len(cm) == len(closure),
                     "loadable": len(closure) > 0 and md_equal == len(closure)})
    return {"configs": rows,
            "configs_all_closure_matched": sum(r["all_closure"] for r in rows),
            "configs_loadable": sum(r["loadable"] for r in rows),
            "direct_fraction_median": harness.median([r["direct_matched"] / r["direct"] for r in rows if r["direct"]]),
            "closure_fraction_median": harness.median([r["closure_matched"] / r["closure"] for r in rows if r["closure"]]),
            "producer_rustc_units": len(prod_rustc)}


def _pct(x):
    return "–" if x is None else f"{100 * x:.1f}%"


def markdown(a):
    L = ["### Rust route (a): producer-published rmeta (analysis)", "",
         "Reusing a producer `.rmeta` needs the same rustc commit (holds here: one pinned nightly on "
         "both sides; in general a nightly-exact match), and the exact compile inputs of the crate and "
         "of its whole extern closure (00's `invocation-closure-v1` key), and the same `-C metadata` "
         "(Cargo's hash; it becomes the StableCrateId that dependents' SVH checks name). Proc-macro "
         "crates in the closure are host dylibs: loading a producer-built one means running dependency "
         "code on the client (forbidden), so they must be expanded by the producer or left unsupported.",
         "",
         "| configuration | direct externs matched | closure matched (rustc key / doc-key proxy) | "
         "closure with equal `-C metadata` | proc macros in closure | root compilable from producer rmeta |",
         "| --- | ---: | ---: | ---: | ---: | :---: |"]
    for r in a["configs"]:
        L.append(f"| {r['project']}/{r['config']} | {r['direct_matched']}/{r['direct']} | "
                 f"{r['closure_matched']}/{r['closure']} ({r['closure_rustc_key']} / "
                 f"{r['closure_matched'] - r['closure_rustc_key']}) | {r['closure_metadata_equal']} | "
                 f"{r['proc_macros_in_closure']} | {'yes' if r['loadable'] else 'no'} |")
    L += ["", f"Configurations whose whole closure has producer units with equal keys: "
          f"{a['configs_all_closure_matched']}/{len(a['configs'])}; loadable (equal keys and "
          f"`-C metadata` throughout): {a['configs_loadable']}/{len(a['configs'])}. Median matched "
          f"fraction: direct {_pct(a['direct_fraction_median'])}, closure {_pct(a['closure_fraction_median'])} "
          f"({a['producer_rustc_units']} distinct producer rustc units)."]
    return "\n".join(L)
