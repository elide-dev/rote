"""What javac thinks a declaration's range is, and whether a language server agrees.

NetBeans is built on javac and the facts Rote publishes come from javac
(RoteDoclet records `SourcePositions.getStartPosition/getEndPosition` of the
declaration tree), so javac is the reference for where a declaration starts and
ends. `tools/JavacPositions.java` (public javac API only, run from source by the
session's JDK) reports that range for every declaration query of a run, before
the session's clock starts; the cache under `build/javac-positions/` makes the
later modes and repetitions free. Each language server's `textDocument/documentSymbol`
answer for the declaration is then compared with it: a symbol whose `range` is
javac's range *agrees* (+1), any other *differs* (-1). The declaration is found
(answered) when a symbol of the member's name has its selection range on a line
of javac's range, which replaces an earlier one-line tolerance around the
truth's first line that an annotated method could fall out of.
"""

import json
import shutil
import subprocess

from . import common

TOOL = common.HERE / "tools" / "JavacPositions.java"
CACHE = common.BUILD / "javac-positions"


def positions(run, qs, sources_jar_of, env, log=print):
    """{query id: {"start": [line, col], "end": [line, col]} or {"error": reason}} for the
    declaration queries of `run` that have a span and a sources jar. Lines 1-based,
    columns 0-based UTF-16 units (LSP's), end exclusive. `sources_jar_of(unit)` -> path."""
    cache = CACHE / (run.replace("/", "__") + ".json")
    store = json.loads(cache.read_text()) if cache.is_file() else {}
    out, todo = {}, []
    for q in qs:
        if q["op"] != "declaration":
            continue
        span = q.get("span") or {}
        jar = sources_jar_of(q["unit"]) if span else None
        if not span or not jar:
            continue
        key = f"{q['id']}|{q['path']}"
        if key in store:
            out[q["id"]] = store[key]
        else:
            todo.append((key, q["id"], jar, span["file"], q["path"], span["begin"][0]))
    if todo:
        java = shutil.which("java", path=env["PATH"])
        if java is None:
            raise SystemExit("java not found on PATH; run under `mise exec --`")
        feed = "".join(f"{jar}\t{entry}\t{path}\t{line}\n" for _, _, jar, entry, path, line in todo)
        r = subprocess.run([java, str(TOOL)], input=feed, capture_output=True, text=True, env=env)
        lines = r.stdout.splitlines()
        if r.returncode != 0 or len(lines) != len(todo):
            raise RuntimeError(f"JavacPositions failed ({r.returncode}): {r.stderr[-500:]}")
        for (key, qid, *_), line in zip(todo, lines):
            store[key] = out[qid] = parse(line)
        cache.parent.mkdir(parents=True, exist_ok=True)
        cache.write_text(json.dumps(store, indent=1, sort_keys=True) + "\n")
        bad = sum(1 for k, _, *_ in todo if "error" in store[k])
        log(f"    javac positions: {len(todo)} declarations, {bad} without a range")
    return out


def parse(line):
    parts = line.split()
    if parts and parts[0] == "OK" and len(parts) == 7:
        return {"start": [int(parts[1]), int(parts[2])], "end": [int(parts[3]), int(parts[4])],
                "linemap": [[int(parts[1]), int(parts[5])], [int(parts[3]), int(parts[6])]]}
    return {"error": line[4:] if line.startswith("ERR ") else line}


def on_a_line_of(jpos, line0):
    """Whether LSP line `line0` (0-based) lies within javac's range (1-based lines)."""
    return jpos["start"][0] <= line0 + 1 <= jpos["end"][0]


def verdict(rng, jpos):
    """Compare a document symbol's LSP `range` with javac's range; None without a javac range."""
    if not jpos or "error" in jpos or not rng:
        return None
    got = [rng["start"]["line"] + 1, rng["start"]["character"], rng["end"]["line"] + 1, rng["end"]["character"]]
    want = [*jpos["start"], *jpos["end"]]
    return {"agree": got == want, "server": got, "javac": want}


def span_verdict(span, jpos):
    """Compare a published declaration span (RoteDoclet's: 1-based lines, javac LineMap
    columns, `end` None when the doclet had no end position) with javac's range."""
    if not jpos or "error" in jpos or not span or not span.get("begin"):
        return None
    got = [*span["begin"], *(span.get("end") or [None, None])]
    want = [*jpos["linemap"][0], *jpos["linemap"][1]]
    return {"agree": got == want, "server": got, "javac": want}


def tally(answers):
    """agree / differ counts over one session's answers, with up to three differences spelled out."""
    agree = differ = 0
    examples = []
    for qid in sorted(answers):
        v = answers[qid].get("javac")
        if not v:
            continue
        if v["agree"]:
            agree += 1
        else:
            differ += 1
            if len(examples) < 3:
                examples.append(f"{qid}: server {fmt(v['server'])}, javac {fmt(v['javac'])}")
    return {"agree": agree, "differ": differ, "score": agree - differ, "examples": examples}


def fmt(r):
    return f"{r[0]}:{r[1]}–{r[2]}:{r[3]}" if r[2] is not None else f"{r[0]}:{r[1]}–(no end)"
