"""Question C: references from a dependency into its own dependencies, when the consumer's closure
holds other versions than the release's producer classpath.

    uv run python -m rote15.kythe crossver <run>

Needs `ready <run> --mode cold` and `--mode precomputed` first. For every closure release whose
producer classpath differs from the consumer closure, compares the release's reference edges
(anchor -> target, /kythe/edge/ref*) as indexed cold (against the consumer closure) and as
precomputed (against its producer classpath), anchor by anchor (file, byte span, edge kind):

- same target ticket in both;
- different target, same signature, corpus differs only in version (a versionless corpus scheme
  would have joined them; Kythe does not check that the member exists or resolves the same way);
- different target otherwise (signature differs: javac resolved something else);
- anchor present on one side only.

It then asks the merged precomputed tables and the cold tables for the cross-references of each
differing target as the consumer names it (the consumer-version ticket) and counts the sites from
that release each returns.
"""

import json
import subprocess
from collections import Counter, defaultdict
from pathlib import Path

from .. import common
from . import answers as A
from . import pipeline as P


def refs_of(entries):
    """{(path, start, end, edge kind): target vname dict} from one entry stream."""
    p = subprocess.Popen([str(P.bin_("entrystream")), "--write_format=json"], stdin=open(entries, "rb"),
                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    loc = defaultdict(dict)
    edges = []
    for line in p.stdout:
        if b'"/kythe/loc/' not in line and b'/kythe/edge/ref' not in line:
            continue
        e = json.loads(line)
        src = e["source"]
        key = (src.get("corpus"), src.get("path"), src.get("signature"))
        fn = e.get("fact_name", "")
        if fn in ("/kythe/loc/start", "/kythe/loc/end") and not e.get("edge_kind"):
            import base64
            loc[key][fn] = int(base64.b64decode(e.get("fact_value", "")).decode() or 0)
        elif e.get("edge_kind", "").startswith("/kythe/edge/ref"):
            edges.append((key, e["edge_kind"], e["target"]))
    p.wait()
    out = {}
    for key, kind, tgt in edges:
        l = loc.get(key) or {}
        out[(key[1], l.get("/kythe/loc/start"), l.get("/kythe/loc/end"), kind)] = tgt
    return out


def ticket(v):
    from urllib.parse import quote
    t = f"kythe://{quote(v.get('corpus', ''), safe='')}?lang={v.get('language', '')}"
    if v.get("path"):
        t += f"?path={v['path']}"
    return t + f"#{v.get('signature', '')}"


def ga(corpus):
    return ":".join(corpus.split(":")[:2])


def analyse(run_, out):
    base = P.KY / "work" / run_.replace("/", "__")
    closure = {cid: (jar, src) for cid, jar, src in P.consumer_closure(run_)}
    closure_ga = {ga(c): c for c in closure}
    rels = []
    for cid, (jar, src) in sorted(closure.items()):
        rec_p = P.KY / "pre" / cid.replace(":", "__") / "record.json"
        if not rec_p.is_file():
            continue
        rec = common.load_json(rec_p)
        prod = set(rec.get("producer_classpath") or [])
        cons = set(closure) - {cid}
        if prod == cons:
            continue
        diff = {"producer_only": sorted(prod - cons), "consumer_only": sorted(cons - prod)}
        cold = refs_of(base / "cold" / "deps" / cid.replace(":", "__") / "entries")
        pre = refs_of(P.KY / "pre" / cid.replace(":", "__") / "entries")
        verdict = Counter()
        by_corpus = Counter()
        targets = defaultdict(set)   # consumer-version ticket -> anchors that moved away from it
        for k in set(cold) | set(pre):
            c, p = cold.get(k), pre.get(k)
            if c is None or p is None:
                verdict["cold only" if p is None else "precomputed only"] += 1
                continue
            if c == p:
                verdict["same target"] += 1
                continue
            if c.get("signature") == p.get("signature") and ga(c.get("corpus", "")) == ga(p.get("corpus", "")):
                verdict["same signature, other version (versionless corpus would join)"] += 1
            elif c.get("signature") == p.get("signature"):
                verdict["same signature, other corpus"] += 1
            else:
                verdict["different signature"] += 1
            by_corpus[f"{p.get('corpus')} -> {c.get('corpus')}"] += 1
            targets[ticket(c)].add(k)
        # What a consumer asking the cross-references of those targets gets, both ways.
        probe = []
        for t, anchors in sorted(targets.items(), key=lambda kv: -len(kv[1]))[:5]:
            row = {"target": t, "moved_anchors": len(anchors)}
            for mode in ("cold", "precomputed"):
                sites, _, err = A.xref_sites(base / mode / "tables", t)
                row[f"{mode}_sites_in_release"] = sum(1 for s in sites if s[0] == P.corpus_of(cid))
                row[f"{mode}_sites_total"] = len(sites)
            probe.append(row)
        rels.append({"release": cid, "classpath_diff": diff, "anchors_cold": len(cold), "anchors_precomputed": len(pre),
                     "verdicts": dict(verdict), "moved_by_corpus": dict(by_corpus.most_common(20)), "probe": probe})
    logs = {m: (base / m / "tables.log").read_text()[-2000:] if (base / m / "tables.log").is_file() else None
            for m in ("cold", "precomputed")}
    summary = {r["release"]: {"diff": r["classpath_diff"], **r["verdicts"]} for r in rels}
    rec = {"run": run_, "releases": rels, "write_tables_log_tail": logs, "summary": summary}
    common.save_json(Path(out) / f"crossver-{run_.replace('/', '__')}.json", rec)
    return rec
