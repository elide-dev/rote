"""Queries and relevance judgments, derived from 00's raw facts only.

Nothing here reads projections or the index; the splitter and sentence
normalizer below are deliberately separate code from rote07/textnorm.py.

A judged result is a **group**: (package@version, path, kind). Contexts of one
package version that produce the same declaration collapse into one group; the
hit still lists the exact entries (SEARCH-4).

Query types (seeded; each query is assigned to `dev` or `test` by a hash of
its type and text, so tuning on dev never sees a test query):

  name   the declared name, verbatim (`find_iter`). Relevant: every group with
         exactly that name. Navigational, exact-identifier intent.
  path   the last two path segments (`app_strategy::choose_app_strategy`), or
         the whole path when it has two. Relevant: every group whose path ends
         with them.
  words  the name's words, lowercased and space-separated (`choose app
         strategy`). Relevant: every group whose name splits into the same words.
  doc    content words of the first documentation sentence, with stopwords and
         every word of the item's own path removed, at most `doc_max_words`.
         Relevant: every group whose first sentence normalizes to the same text.

Bias, stated: `doc` queries reuse the target's own documentation vocabulary, so
they favor any configuration that indexes documentation and are an upper bound
for lexical matching of paraphrased natural-language queries; they say nothing
about synonyms. `words` uses one splitting convention; a configuration that
splits differently is penalized for it. Relevance is binary and judged by
string equality on facts, not by people.
"""

import hashlib
import random
import re

from . import corpus

SPLIT_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])|(?<=[A-Z])(?=[A-Z][a-z])")
JUDGE_STOP = frozenset("""
a an and are as at be by for from in into is it its of on or that the this to
with will was which can if not
""".split())
LINK = re.compile(r"\[([^\]]*)\]\([^)]*\)")
BRACKET = re.compile(r"\[([^\]]*)\]")
SENT_WORD = re.compile(r"[a-z][a-z0-9']*")


def name_words(name):
    out = []
    for part in name.split("_"):
        for w in SPLIT_CAMEL.split(part):
            if w:
                out.append(w.lower())
    return out


def first_sentence(docs):
    """Words of the first sentence of the first paragraph, lowercased."""
    if not docs:
        return []
    para = docs.strip().split("\n\n", 1)[0]
    para = LINK.sub(r"\1", para)
    para = BRACKET.sub(r"\1", para)
    para = para.replace("`", " ").replace("*", " ")
    para = " ".join(para.split())
    m = re.search(r"\.(\s|$)", para)
    sentence = para[:m.start()] if m else para
    return SENT_WORD.findall(sentence.lower())


def split_of(seed, qtype, query):
    h = hashlib.sha256(f"{seed}|{qtype}|{query}".encode()).digest()
    return "dev" if h[0] % 2 == 0 else "test"


class Corpus:
    """Light per-group facts from one pass over 00's facts (pass 1)."""

    def __init__(self):
        self.groups = {}          # group -> (name, path, kind, package name)
        self.by_package = {}      # package@version -> [group]
        self.by_name = {}         # name -> {group}
        self.by_tail = {}         # last two segments -> {group}
        self.by_words = {}        # tuple(words) -> {group}
        self.sentence = {}        # group -> sentence key
        self.by_sentence = {}     # sentence key -> {group}
        self.entries = {}         # entry id -> (rustc key, path, kind)
        self.name_entries = {}    # name -> {entry id}  (exact-name reference)
        self.targets = set()      # every raw reference target string

    def add_unit(self, row, facts):
        pkg = f"{row.package['name']}@{row.package['version']}"
        for subject, fact in facts["declarations"].items():
            path, kind = fact["path"], fact["kind"]
            name = path.rsplit("::", 1)[-1]
            eid = f"{row.key}|{subject}"
            self.entries[eid] = (row.self_key, path, kind)
            self.name_entries.setdefault(name, set()).add(eid)
            g = f"{pkg}|{path}|{kind}"
            if g in self.groups:
                continue
            self.groups[g] = (name, path, kind, row.package["name"])
            self.by_package.setdefault(pkg, []).append(g)
            self.by_name.setdefault(name, set()).add(g)
            self.by_tail.setdefault("::".join(path.split("::")[-2:]), set()).add(g)
            self.by_words.setdefault(tuple(name_words(name)), set()).add(g)
            words = first_sentence(fact.get("docs"))
            if words:
                key = " ".join(words)
                self.sentence[g] = key
                self.by_sentence.setdefault(key, set()).add(g)
        for r in facts.get("references") or ():
            self.targets.add(r["target"])

    def finish(self):
        for v in self.by_package.values():
            v.sort()


def scan(rows):
    c = Corpus()
    for key in sorted(rows):
        c.add_unit(rows[key], corpus.verified_facts(rows[key]))
    c.finish()
    return c


def make_query(c, qtype, g, qcfg):
    """(query text, relevant groups) for target group g, or None if ineligible."""
    name, path, kind, _ = c.groups[g]
    if qtype == "name":
        return name, c.by_name[name]
    if qtype == "path":
        segs = path.split("::")
        if len(segs) < 2:
            return None
        tail = "::".join(segs[-2:])
        return tail, c.by_tail[tail]
    if qtype == "words":
        words = name_words(name)
        if len(words) < 2 or not all(w.isalpha() for w in words):
            return None
        return " ".join(words), c.by_words[tuple(words)]
    if qtype == "doc":
        key = c.sentence.get(g)
        if key is None:
            return None
        own = {w for seg in path.split("::") for w in name_words(seg)}
        words = []
        for w in key.split():
            if w in JUDGE_STOP or w in own or w in words:
                continue
            words.append(w)
        if len(words) < qcfg["doc_min_words"]:
            return None
        return " ".join(words[:qcfg["doc_max_words"]]), c.by_sentence[key]
    raise ValueError(qtype)


def sample(c, qcfg):
    """Seeded queries per type and split: a package uniformly, then a group in it."""
    seed = qcfg["seed"]
    packages = sorted(c.by_package)
    out = []
    for qtype in qcfg["types"]:
        for split in ("dev", "test"):
            rng = random.Random(f"{seed}:{qtype}:{split}")
            seen = set()
            attempts = 0
            want = qcfg["per_type_per_split"]
            got = 0
            while got < want and attempts < want * 400:
                attempts += 1
                pkg = rng.choice(packages)
                g = rng.choice(c.by_package[pkg])
                made = make_query(c, qtype, g, qcfg)
                if made is None:
                    continue
                text, rel = made
                if text in seen or split_of(seed, qtype, text) != split:
                    continue
                seen.add(text)
                got += 1
                out.append({"id": f"{qtype}-{split}-{got:03d}", "type": qtype, "split": split,
                            "query": text, "target": g, "relevant": sorted(rel)})
    return out


def negative_names(c, qcfg):
    """Names that no admitted declaration has: exact-name must return nothing."""
    rng = random.Random(f"{qcfg['seed']}:negative")
    names = sorted(c.by_name)
    out = []
    while len(out) < qcfg["negative_exact_names"]:
        base = rng.choice(names)
        cand = base.lower() if len(out) % 2 == 0 and base.lower() != base else base + "Qz"
        while cand in c.name_entries:
            cand += "Qz"
        if cand not in out:
            out.append(cand)
    return out
