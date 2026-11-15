"""Producer-published build-script outputs ("build-script-run-v1"; evaluation-v2).

Cargo runs each build script once per (package, platform, features). Its
outputs reach the compiler as `--cfg` flags, `cargo:rustc-env` variables and
generated OUT_DIR content, so they are inputs to every exact key downstream.
Under this candidate a producer publishes those outputs, keyed by the build
script run's own exact context:

    BK = digest(exact key of the compiled build script (which covers its
                build-dependencies recursively), package identity, platform
                triple it runs for, host triple, enabled features, Cargo
                profile, and the BKs of the build-script runs it depends on
                through `links` metadata)

and a client fetches them instead of compiling and running the script.

Not in BK, and therefore a trust shift onto the producer: the ambient
environment the script reads (`rerun-if-env-changed`, CC, SDKROOT, ...), files
outside the package it probes (system libraries, pkg-config), and nondeterminism
in the script. Soundness is measured only across this corpus, on one machine.

The outputs a client receives are observed here from the units that consumed
them: their non-feature cfgs, their non-Cargo environment, and the digest and
size of their OUT_DIR.
"""

import hashlib
import json

SCHEME = "build-script-run-v1"
HOST = "aarch64-apple-darwin"


def _digest(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"))
                          .encode()).hexdigest()


def pkg_of(pkg_id):
    """('registry'|'private', name, version) from a Cargo package id."""
    source, _, nv = pkg_id.partition("#")
    name, _, version = nv.rpartition("@")
    return ("registry" if source.startswith("registry+") else "private", name, version)


def features_of(row):
    return sorted(c[len('feature="'):-1] for c in row["material"]["cfgs"]
                  if c.startswith('feature="'))


def is_probe(row):
    """A rustc invocation made by a running build script (autocfg-style probes).

    Cargo sets CARGO_CFG_* and HOST only in a build script's environment, so a
    compiler call that inherited them was started by the script, not by Cargo.
    """
    env = row["material"]["env"]
    return "HOST" in env or any(k.startswith("CARGO_CFG_") for k in env)


def outputs_of(row):
    """What a build script contributed to one consuming unit's key material."""
    m = row["material"]
    return {"cfgs": sorted(c for c in m["cfgs"] if not c.startswith('feature="')),
            "env": {k: v for k, v in sorted(m["env"].items())
                    if not k.startswith("CARGO_") and k != "OUT_DIR"},
            "out_dir_digest": m.get("out_dir_digest")}


def runs(graph, rows, timing):
    """Build-script runs of one configuration, matched to recorded units.

    `graph` is Cargo's unit graph, `rows` the run's unit records (units.json),
    `timing` Cargo's timing UNIT_DATA (indexes follow the unit graph). Returns
    a list of dicts; `bk` is None when the run could not be keyed.
    """
    units = graph["units"]
    by_pkg = {}
    for r in rows:
        p = r["package"]
        by_pkg.setdefault((p.get("name"), p.get("version")), []).append(r)
    timing_by_index = {t["i"]: t for t in timing or ()}
    out = {}

    def run_record(index):
        if index in out:
            return out[index]
        u = units[index]
        kind, name, version = pkg_of(u["pkg_id"])
        platform = u["platform"] or HOST
        features = sorted(u["features"])
        rec = {"index": index, "package": {"kind": kind, "name": name, "version": version},
               "platform": platform, "features": features, "compile_key": None,
               "compile_crate": None, "bk": None, "outputs": None, "out_dir_bytes": None,
               "consumers": [], "wall_s": None, "problem": None}
        out[index] = rec
        t = timing_by_index.get(index)
        if t is not None and t["mode"] == "run-custom-build" and t["name"] == name \
                and t["version"] == version:
            rec["wall_s"] = t["duration"]
        if kind != "registry":
            return rec  # private scripts are never published; they always run locally
        candidates = [r for r in by_pkg.get((name, version), []) if not is_probe(r)]
        compile_units = [units[d["index"]] for d in u["dependencies"]
                         if units[d["index"]]["mode"] == "build"
                         and "custom-build" in units[d["index"]]["target"]["kind"]]
        links = [d["index"] for d in u["dependencies"]
                 if units[d["index"]]["mode"] == "run-custom-build"]
        if len(compile_units) != 1:
            rec["problem"] = "no single build-script compile unit"
            return rec
        cu = compile_units[0]
        crate = cu["target"]["name"].replace("-", "_")
        compiled = {r["key"] for r in candidates if r["tool"] == "rustc" and r["crate"] == crate
                    and r["target"] == (cu["platform"] or HOST)
                    and features_of(r) == sorted(cu["features"])}
        rec["compile_crate"] = crate
        if len(compiled) != 1:
            rec["problem"] = f"{len(compiled)} recorded compile units match"
            return rec
        rec["compile_key"] = next(iter(compiled))
        consumers = [r for r in candidates if not (r["crate"] or "").startswith("build_script_")
                     and r["target"] == platform and features_of(r) == features]
        rec["consumers"] = sorted({r["key"] for r in consumers})
        observed = {json.dumps(outputs_of(r), sort_keys=True) for r in consumers}
        if len(observed) > 1:
            rec["problem"] = "consumers disagree on build-script outputs"
        elif observed:
            rec["outputs"] = json.loads(observed.pop())
            sizes = [r.get("out_dir_bytes") for r in consumers if r.get("out_dir_bytes") is not None]
            rec["out_dir_bytes"] = max(sizes) if sizes else None
        link_bks = [run_record(i)["bk"] for i in links]
        if any(b is None for b in link_bks):
            rec["problem"] = "a links dependency is not keyable"
            return rec
        rec["bk"] = _digest({"scheme": SCHEME, "compile_key": rec["compile_key"],
                             "package": rec["package"], "platform": platform, "host": HOST,
                             "features": features, "profile": u["profile"],
                             "links": sorted(link_bks)})
        return rec

    for i, u in enumerate(units):
        if u["mode"] == "run-custom-build":
            run_record(i)
    return [out[i] for i in sorted(out)]


def soundness(records_by_run):
    """Equal BKs across the corpus must carry equal outputs. Returns conflicts."""
    seen = {}
    conflicts = []
    for rid, records in records_by_run.items():
        for rec in records:
            if rec["bk"] is None or rec["outputs"] is None:
                continue
            first = seen.setdefault(rec["bk"], (rid, rec))
            if first[1]["outputs"] != rec["outputs"]:
                conflicts.append({"bk": rec["bk"], "package": rec["package"],
                                  "runs": [first[0], rid]})
    return conflicts
