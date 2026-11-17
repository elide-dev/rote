"""Time to ready with Kythe, cold and precomputed, for one Java consumer.

    uv run python -m rote15.kythe ready <run> --mode cold|precomputed [--out DIR]

Every step is measured separately and tagged own / dependency, and whether it
scales with the closure (every closure release is processed whatever the
queries touch) or with the consumer's own code.
"""

import json
import os
import shutil
import time
from pathlib import Path

from .. import common
from . import pipeline as P

RELEASE = 21


def own_inputs(run_):
    kit = common.BUILD / "kits" / "jvm" / run_.replace("/", "__")
    root = kit / "clone"
    files = sorted(str(p.relative_to(root)) for p in root.rglob("*.java") if p.name != "module-info.java")
    return root, files


def jar_bytes(paths):
    return sum(os.path.getsize(p) for p in paths if p and os.path.isfile(p))


def index_release(cid, sources, cp_pairs, wdir, steps, tag):
    """Unpack + extract + index one release from its sources jar. Returns entries path or None."""
    root, files, c = P.unpack_sources(cid, sources)
    steps.append({"step": "unpack", "unit": cid, "part": tag, **c})
    if not files:
        steps.append({"step": "extract", "unit": cid, "part": tag, "skipped": "no .java files in sources jar"})
        return None
    wdir.mkdir(parents=True, exist_ok=True)
    vn = P.vnames(wdir / "vnames.json", cp_pairs, P.corpus_of(cid))
    kz, c = P.extract(cid, root, files, [j for _, j in cp_pairs], wdir / "x", vn, RELEASE, P.corpus_of(cid))
    steps.append({"step": "extract", "unit": cid, "part": tag, "files": len(files), **c})
    if kz is None:
        return None
    ent = wdir / "entries"
    c = P.index(kz, ent)
    steps.append({"step": "index", "unit": cid, "part": tag, "kzip_bytes": kz.stat().st_size, **c})
    return ent


def produce(cid, sources, log=print):
    """Producer side (precomputed mode): one release's entries against its own producer classpath,
    cached per release under build/kythe/pre/<release>/."""
    d = P.KY / "pre" / cid.replace(":", "__")
    rec_path = d / "record.json"
    if rec_path.is_file():
        return common.load_json(rec_path)
    if d.exists():
        shutil.rmtree(d)
    d.mkdir(parents=True)
    cp, missing, status = P.producer_classpath(cid, RELEASE)
    rec = {"release": cid, "status": status, "producer_classpath": [c for c, _ in (cp or [])],
           "producer_classpath_missing": missing, "steps": []}
    if cp is not None:
        ent = index_release(cid, sources, cp, d / "w", rec["steps"], "producer")
        if ent:
            shutil.move(ent, d / "entries")
            rec["entries_bytes"] = (d / "entries").stat().st_size
            # What a registry would serve: the entry stream, zstd-compressed.
            zb = P.run(["zstd", "-q", "-19", "-T2", "-f", str(d / "entries"), "-o", str(d / "entries.zst")])
            rec["entries_zst_bytes"] = (d / "entries.zst").stat().st_size
            rec["compress"] = zb
        shutil.rmtree(d / "w" / "x" / "classes", ignore_errors=True)
    common.save_json(rec_path, rec)
    log(f"  produced {cid}: {rec.get('entries_bytes', 0) / 2**20:.1f} MiB entries, "
        f"cpu {sum(s.get('cpu_s', 0) for s in rec['steps']):.1f} s, status {status}")
    return rec


def ready(run_, mode, out, log=print):
    out = Path(out)
    work = P.KY / "work" / run_.replace("/", "__") / mode
    if work.exists():
        shutil.rmtree(work)
    work.mkdir(parents=True)
    closure = P.consumer_closure(run_)
    cp_pairs = [(cid, jar) for cid, jar, _ in closure]
    steps, parts, units = [], [], []
    t0 = time.perf_counter()
    # Own code: always extracted and indexed by the consumer, against its closure jars.
    root, files = own_inputs(run_)
    vn = P.vnames(work / "own-vnames.json", cp_pairs)
    kz, c = P.extract("consumer", root, files, [j for _, j in cp_pairs], work / "own", vn, RELEASE)
    steps.append({"step": "extract", "unit": "consumer", "part": "own", "files": len(files), **c})
    c = P.index(kz, work / "own.entries")
    steps.append({"step": "index", "unit": "consumer", "part": "own", "kzip_bytes": kz.stat().st_size, **c})
    parts.append(work / "own.entries")
    obtained = {"own": {}, "dependency": {}}
    obtained["dependency"]["closure_jars"] = jar_bytes([j for _, j in cp_pairs])
    for cid, jar, src in closure:
        u = {"release": cid, "sources": bool(src)}
        if mode == "cold":
            if not src:
                u["status"] = "no sources jar"
            else:
                others = [(c2, j2) for c2, j2 in cp_pairs if c2 != cid]
                ent = index_release(cid, src, others, work / "deps" / cid.replace(":", "__"), steps, "dependency")
                u["status"] = "indexed" if ent else "extract failed"
                if ent:
                    parts.append(ent)
            obtained["dependency"].setdefault("sources_jars", 0)
            obtained["dependency"]["sources_jars"] += jar_bytes([src])
        else:
            if not src:
                u["status"] = "not produced (no sources jar)"
            else:
                rec = produce(cid, src, log)
                u.update(status=rec["status"] if "entries_bytes" in rec else "not produced: " + rec["status"],
                         producer_classpath=rec.get("producer_classpath"))
                if "entries_bytes" in rec:
                    ent = P.KY / "pre" / cid.replace(":", "__") / "entries"
                    parts.append(ent)
                    obtained["dependency"].setdefault("entries_zst", 0)
                    obtained["dependency"]["entries_zst"] += rec["entries_zst_bytes"]
                    obtained["dependency"].setdefault("entries_raw", 0)
                    obtained["dependency"]["entries_raw"] += rec["entries_bytes"]
                    # Decompression the consumer does after fetching (measured).
                    c = P.run(["zstd", "-q", "-d", "-f", str(ent) + ".zst", "-o", str(work / "dec.tmp")])
                    steps.append({"step": "decompress", "unit": cid, "part": "dependency", **c})
                    os.unlink(work / "dec.tmp")
        units.append(u)
    c = P.concat(parts, work / "all.entries")
    steps.append({"step": "merge", "unit": "all", "part": "closure", **c})
    c = P.write_tables(work / "all.entries", work / "tables")
    steps.append({"step": "write_tables", "unit": "all", "part": "closure", **c})
    wall = time.perf_counter() - t0
    rec = {"run": run_, "mode": mode, "wall_s_driver": wall, "steps": steps, "units": units,
           "obtained_bytes": obtained, "tables": str(work / "tables"),
           "note": "single run on a shared machine; steps run sequentially; UNSCORED"}
    common.save_json(out / f"ready-{run_.replace('/', '__')}-{mode}.json", rec)
    return rec


def summarize(rec):
    agg = {}
    for s in rec["steps"]:
        part = "own" if s["part"] == "own" else ("serving" if s["part"] == "closure" else "dependency")
        a = agg.setdefault(part, {"wall_s": 0.0, "cpu_s": 0.0, "rss_max": 0})
        a["wall_s"] += s.get("wall_s", 0)
        a["cpu_s"] += s.get("cpu_s", 0)
        a["rss_max"] = max(a["rss_max"], s.get("rss_bytes", 0))
    return agg
