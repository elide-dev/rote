"""Experiment 15's query set against Kythe serving tables, with 15's lenient checks.

    uv run python -m rote15.kythe answer <run> --mode cold|precomputed

Operations (Kythe CLI `kythe -api <tables> -json ...`, the Go tool built from v0.0.76):
- declaration: `decor` on the declaring file (corpus = the release, path = the
  sources-jar path) restricted to the declaration line (and +-1, as 15's JDT
  check allows), a defines/binding anchor whose text is the member's name;
  then `docs` on its target: answered when the node is found and `docs`
  returns a document (15's rule: a declaration at that file and line plus a
  non-empty hover; doc text is not compared, but whether Kythe has doc text
  where the truth has docs is counted separately).
- references / own: `decor` at the first truth site, the ref anchor at that
  column, then `xrefs --references=all` on its target; every truth (file,
  line) must be among the returned anchors (extra results allowed).
- prefix: no equivalent. Kythe's open-source serving API has no name or prefix
  search (the `identifier` service needs an exact qualified name and tables
  write_tables does not build); counted as unanswered, "no equivalent".
"""

import json
import subprocess
import time
from pathlib import Path

from .. import common
from . import pipeline as P


def kythe(tables, *args):
    t0 = time.perf_counter()
    r = subprocess.run([str(P.bin_("kythe")), "-api", str(tables), "-json", *args],
                       capture_output=True, text=True, timeout=600)
    dt = time.perf_counter() - t0
    if r.returncode != 0:
        return None, dt, r.stderr[-300:]
    try:
        return json.loads(r.stdout or "{}"), dt, None
    except ValueError:
        return None, dt, "bad json"


def file_ticket(corpus, path):
    from urllib.parse import quote
    return f"kythe://{quote(corpus, safe='')}?path={path}"


def parse_ticket(t):
    """kythe://corpus?lang=..?path=p#sig -> (corpus, path)."""
    from urllib.parse import unquote
    body = t[len("kythe://"):] if t.startswith("kythe://") else t[len("kythe:"):]
    corpus = unquote(body.split("?", 1)[0])
    path = None
    for part in body.split("#", 1)[0].split("?")[1:]:
        if part.startswith("path="):
            path = part[5:]
    return corpus, path


def leaf_name(path):
    """15's query path -> the identifier a binding anchor carries."""
    cls = path.split("#")[0]
    simple = cls.rsplit(".", 1)[-1].split("$")[-1]
    if "#" not in path:
        return simple
    member = path.split("#", 1)[1].split("(", 1)[0]
    return simple if member == "<init>" else member


def text_of(src_root, path, line, c0, c1):
    try:
        with open(Path(src_root) / path, encoding="utf-8", errors="replace") as h:
            for i, t in enumerate(h, 1):
                if i == line:
                    return t.encode()[c0:c1].decode(errors="replace")
    except OSError:
        return None
    return None


def srcroot(cid):
    g, a, v = cid.split(":")[:3]
    return P.KY / "srcroots" / g / a / v / "root"


def decor(tables, corpus, path, line):
    d, dt, err = kythe(tables, "decor", "--span", str(line), file_ticket(corpus, path))
    return (d or {}).get("reference") or [], dt, err


def xref_sites(tables, ticket):
    d, dt, err = kythe(tables, "xrefs", "--references=all", "--definitions=none", "--declarations=none",
                       "--page_size=1000000", ticket)
    sites = set()
    for x in ((d or {}).get("cross_references") or {}).values():
        for r in x.get("reference") or []:
            a = r["anchor"]
            corpus, path = parse_ticket(a["parent"])
            sites.add((corpus, path, a["span"]["start"].get("line_number")))
    return sites, dt, err


def ref_target(tables, corpus, path, line, col, ln, root):
    """Target ticket(s) of the ref anchor at (line, col) (col 0- or 1-based, as 15's anchor_col)."""
    refs, dt, err = decor(tables, corpus, path, line)
    cands = []
    for r in refs:
        if not r.get("kind", "").startswith("/kythe/edge/ref"):
            continue
        s, e = r["span"]["start"], r["span"]["end"]
        if s.get("line_number") != line:
            continue
        sc = s.get("column_offset", 0)
        ec = e.get("column_offset", 0) if e.get("line_number") == line else 10 ** 6
        for c in (col - 1, col):
            if sc <= c < ec:
                cands.append((abs(sc - c) + abs((ec - sc) - ln), r["target_ticket"]))
    cands.sort()
    return [t for _, t in cands[:1]], dt, err


def answer(run_, mode, out):
    tables = P.KY / "work" / run_.replace("/", "__") / mode / "tables"
    qs = json.loads(common.zstd.decompress((common.BUILD / "querysets" / "jvm.json.zst").read_bytes()))[run_]
    own = json.loads(common.zstd.decompress((common.BUILD / "owntruth" / "jvm.json.zst").read_bytes()))[run_]
    unit_rel = qs["unit_release"]
    corpus_of_unit = {u: P.corpus_of(r) for u, r in unit_rel.items()}
    own_root, _ = __import__("rote15.kythe.consumer", fromlist=["own_inputs"]).own_inputs(run_)
    res = {}
    for q in qs["queries"] + own["own"]:
        t0 = time.perf_counter()
        r = {"id": q["id"], "op": q["op"]}
        try:
            if q["op"] == "prefix":
                r.update(answered=False, verdict="no equivalent", detail="Kythe has no name/prefix search")
            elif q["op"] == "declaration":
                span = q.get("span") or {}
                if not span or not span.get("file", "").endswith(".java"):
                    r.update(answered=False, verdict="missing", detail="not a Java source declaration (Kotlin): no Kythe indexer")
                else:
                    corpus = corpus_of_unit[q["unit"]]
                    cid = unit_rel[q["unit"]]
                    name = leaf_name(q["path"])
                    want = span["begin"][0]
                    hit = None
                    for line in (want, want - 1, want + 1):
                        refs, _, err = decor(tables, corpus, span["file"], line)
                        for x in refs:
                            if x.get("kind") != "/kythe/edge/defines/binding":
                                continue
                            s, e = x["span"]["start"], x["span"]["end"]
                            t = text_of(srcroot(cid), span["file"], s.get("line_number"), s.get("column_offset", 0),
                                        e.get("column_offset", 0))
                            if t == name:
                                hit = x["target_ticket"]
                                break
                        if hit:
                            break
                    if not hit:
                        r.update(answered=False, verdict="missing", detail=f"no binding of {name} at line {want}+-1")
                    else:
                        # `kythe docs` returns nothing from write_tables' (non-Beam) tables; the doc
                        # node is reached through the graph API: incoming documents edge, then its text.
                        d, _, err = kythe(tables, "edges", "--kinds", "%/kythe/edge/documents", hit)
                        docs = []
                        for es in ((d or {}).get("edge_sets") or {}).values():
                            for g in (es.get("groups") or {}).values():
                                docs += [e["target_ticket"] for e in g.get("edge") or []]
                        text = ""
                        if docs:
                            n, _, _ = kythe(tables, "nodes", "--filters", "/kythe/text", docs[0])
                            import base64
                            for nd in (n or {}).values():
                                v = (nd.get("facts") or {}).get("/kythe/text")
                                text += base64.b64decode(v).decode(errors="replace") if v else ""
                        truth_docs = bool(json.loads(q["truth"]).get("docs")) if isinstance(q.get("truth"), str) else None
                        # 15's rule is a declaration at file+line plus a non-empty hover. Kythe has no hover;
                        # the node found by its binding anchor stands for the declaration, and doc lookup
                        # is credited when the truth has no docs or Kythe returns doc text.
                        ok = bool(text.strip()) or not truth_docs
                        r.update(answered=ok, verdict="correct" if ok else "missing",
                                 detail="found" if ok else "node found, no documents edge/text",
                                 doc_text=bool(text.strip()), truth_docs=truth_docs, ticket=hit)
            else:
                if q["op"] == "references":
                    sites = {(corpus_of_unit[h[0]], h[1], h[2]) for h in q["truth"]}
                    h = q["truth"][0]
                    a = (corpus_of_unit[h[0]], h[1], h[2], h[3], h[4], srcroot(unit_rel[h[0]]))
                else:
                    sites = set()
                    first = None
                    for k in q["truth"]:
                        f, line, col, ln = k.rsplit(":", 3)
                        sites.add(("consumer", f, int(line)))
                        first = first or ("consumer", f, int(line), int(col), int(ln), own_root)
                    a = first
                tg, _, err = ref_target(tables, *a)
                if not tg:
                    r.update(answered=False, verdict="missing", detail=f"no ref anchor at the first truth site ({err or ''})")
                else:
                    got, _, err = xref_sites(tables, tg[0])
                    miss = sites - got
                    r.update(answered=not miss, verdict="correct" if not miss else "missing",
                             detail=f"{len(miss)} of {len(sites)} truth sites missing; {len(got)} returned",
                             target=tg[0], truth_sites=len(sites), returned=len(got),
                             missing_by_corpus=_count(c for c, _, _ in miss))
        except Exception as e:  # noqa: BLE001
            r.update(answered=False, verdict="error", detail=f"{type(e).__name__}: {e}"[:300])
        r["latency_s"] = time.perf_counter() - t0
        res[q["id"]] = r
    counts = {}
    for r in res.values():
        c = counts.setdefault(r["op"], {"n": 0, "correct": 0, "wrong": 0, "missing": 0, "no_equivalent": 0, "error": 0})
        c["n"] += 1
        c[{"correct": "correct", "missing": "missing", "no equivalent": "no_equivalent", "error": "error"}[r["verdict"]]] += 1
    rec = {"run": run_, "mode": mode, "tables": str(tables), "counts": counts, "answers": res,
           "note": "answered = correct (lenient: truth contained in Kythe's answer); a wrong answer would need "
                   "a claim of completeness, which Kythe does not make, so 'wrong' is not assignable: any "
                   "answer lacking a truth site is counted missing"}
    common.save_json(Path(out) / f"answers-{run_.replace('/', '__')}-{mode}.json", rec)
    return rec


def _count(it):
    out = {}
    for x in it:
        out[x] = out.get(x, 0) + 1
    return out
