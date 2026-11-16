"""`make check`: correctness of both layouts against 00, tamper rejection, determinism.

1. Every captured query is answered by the engine over paged-plain, paged-dict
   and whole; each answer must equal 00's expected answer (computed by 00's
   `answer()` at capture time; the engine never sees it).
2. Tampering (flipped/truncated/extended pages, flipped/dropped/extra proof
   siblings, a valid page from the wrong position or the wrong release, a
   flipped manifest, another release's root) must be rejected for every
   sampled shard, and every untampered page must verify.
3. Determinism: a deterministic sample of objects is rebuilt from scratch into
   a separate directory; every release root must equal the store's.
"""

import json
import shutil
import subprocess
import sys
from compression import zstd

from . import paths, store


def need_store(eco):
    for p in (paths.STORE / eco / "paged-dict" / "index.json", paths.STORE / eco / "whole" / "index.json",
              paths.WORKLOAD / f"{eco}.engine.json", paths.ENGINES["sha256-hw"]):
        if not p.exists():
            raise SystemExit(f"{p.relative_to(paths.HERE)} is missing: run `make build` in "
                             "experiments/12-shard-layout")


def answers(eco):
    need_store(eco)
    out = paths.BUILD / "check" / f"{eco}.answers.jsonl"
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["nice", str(paths.ENGINES["sha256-hw"]), "check", str(paths.STORE), eco,
                    str(paths.WORKLOAD / f"{eco}.engine.json"), str(out)], check=True)
    wl = json.loads(zstd.decompress((paths.WORKLOAD / f"{eco}.json.zst").read_bytes()))
    expected = wl["queries"]
    mism = {"paged-plain": [], "paged-dict": [], "whole": []}
    n = 0
    with open(out) as f:
        for line in f:
            row = json.loads(line)
            q = expected[row["id"]]
            n += 1
            for layout in mism:
                if row[layout] != q["expected"]:
                    mism[layout].append({"id": row["id"], "run": q["run"], "op": q["op"],
                                         "q": q["q"], "got": str(row[layout])[:300],
                                         "expected": str(q["expected"])[:300]})
    if n != len(expected):
        raise SystemExit(f"{eco}: engine answered {n} of {len(expected)} queries")
    return {"queries": n, "mismatches": {k: len(v) for k, v in mism.items()},
            "samples": {k: v[:5] for k, v in mism.items() if v}}


def tamper(eco):
    out = paths.BUILD / "check" / f"{eco}.tamper.json"
    subprocess.run(["nice", str(paths.ENGINES["sha256-hw"]), "tamper", str(paths.STORE), eco, str(out)],
                   check=True)
    t = json.loads(out.read_text())
    accepted = sum(a["attempts"] - a["rejected"] for a in t["attacks"].values())
    t["accepted"] = accepted
    t["control_failed"] = t["shards"] - t["control_verified"]
    return t


def determinism(eco, cfg, sample=24):
    index = json.loads((paths.STORE / eco / "paged-dict" / "index.json").read_text())
    rels = sorted(index["objects"])
    step = max(1, len(rels) // sample)
    chosen = set(rels[::step])
    tmp = paths.BUILD / "check" / f"rebuild-{eco}"
    shutil.rmtree(tmp, ignore_errors=True)
    _, shards = store.build_ecosystem(eco, cfg, cfg["build"]["workers"], only=chosen, out_dir=tmp)
    differ = []
    for digest, rec in shards.items():
        for v in ("plain", "dict"):
            ref = json.loads((paths.STORE / eco / f"paged-{v}" / "index.json").read_text()) \
                if v == "plain" else index
            if ref["shards"][digest]["root"] != rec["variants"][v]["root"]:
                differ.append({"shard": digest, "variant": v})
    shutil.rmtree(tmp, ignore_errors=True)
    # The dictionary itself: retrained from the same held-out sample.
    content, meta = store.train(eco, rels, cfg, cfg["build"]["workers"])
    same_dict = meta["id"] == index["dictionary"]
    return {"objects": len(chosen), "shards": len(shards), "differing_roots": differ,
            "dictionary_retrained_identical": same_dict}


def main(args):
    cfg = store.load_config()
    result, bad = {}, []
    for eco in args or paths.ECOSYSTEMS:
        a = answers(eco)
        print(f"check {eco}: {a['queries']} queries; mismatches {a['mismatches']}", flush=True)
        for k, v in a.get("samples", {}).items():
            for s in v[:2]:
                print(f"  {k}: {s}", flush=True)
        t = tamper(eco)
        print(f"check {eco}: tamper over {t['shards']} shards: accepted {t['accepted']}, "
              f"control failures {t['control_failed']}; "
              + ", ".join(f"{k} {x['rejected']}/{x['attempts']}" for k, x in t["attacks"].items()),
              flush=True)
        d = determinism(eco, cfg)
        print(f"check {eco}: determinism rebuild of {d['objects']} objects: "
              f"{len(d['differing_roots'])} differing roots; dictionary retrained identical: "
              f"{d['dictionary_retrained_identical']}", flush=True)
        result[eco] = {"answers": a, "tamper": t, "determinism": d}
        if any(a["mismatches"].values()):
            bad.append(f"{eco}: answer mismatches {a['mismatches']}")
        if t["accepted"] or t["control_failed"]:
            bad.append(f"{eco}: tampering accepted {t['accepted']}, control failures {t['control_failed']}")
        if d["differing_roots"] or not d["dictionary_retrained_identical"]:
            bad.append(f"{eco}: nondeterministic roots {d['differing_roots'][:3]}")
    (paths.BUILD / "check" / "summary.json").write_text(json.dumps(result, indent=1, sort_keys=True))
    if bad:
        print("CHECK FAILED:\n  " + "\n  ".join(bad), file=sys.stderr)
        raise SystemExit(1)
    print("check: all answers equal 00's, all tampering rejected, roots deterministic")
