"""Text and identifier normalization of projection profile `lex-v1` (SEARCH-1, SEARCH-5).

Identifiers are split into components at `_`, non-alphanumerics and case
boundaries (`HTTPServer` -> http, server; `u32` stays whole; `find_iter` ->
find, iter). Every multi-component identifier also yields its joined form
(`finditer`), so snake_case and CamelCase spellings of the same words meet.
Everything is lowercased. No stemming. A small fixed English stopword list is
dropped from documentation text only, never from identifiers. Normalization
produces index terms; it never changes subject identity, and the original
identifier spelling is indexed separately (case-preserved) for exact access.
"""

import re

STOPWORDS = frozenset("""
a an and are as at be been but by can for from has have if in into is it its may
must not of on or such that the their then there these this to was were when which
will with
""".split())

WORD = re.compile(r"[A-Za-z0-9_]+")
PART = re.compile(r"[A-Z]+[0-9]*(?![a-z])|[A-Z]?[a-z0-9]+|[0-9]+")
MD_LINK_TARGET = re.compile(r"\]\([^)]*\)")
MD_REF_DEF = re.compile(r"^\s*\[[^\]]+\]:\s*\S+.*$", re.M)
HTML_TAG = re.compile(r"<[^>]{0,200}>")


def components(identifier):
    """Lowercased components of one identifier, in order."""
    out = []
    for piece in re.split(r"[^A-Za-z0-9]+|_", identifier):
        out.extend(p.lower() for p in PART.findall(piece))
    return out


def ident_terms(identifier):
    comps = components(identifier)
    if len(comps) > 1:
        comps.append("".join(comps))
    return comps


def path_terms(path):
    """Terms of a `::`-separated path."""
    out = []
    for seg in path.split("::"):
        out.extend(ident_terms(seg))
    return out


def clean_markdown(text):
    text = MD_REF_DEF.sub(" ", text)
    text = MD_LINK_TARGET.sub("] ", text)
    return HTML_TAG.sub(" ", text)


def text_terms(text, limit=None):
    """Terms of free text (documentation or a natural-language query)."""
    out = []
    for word in WORD.findall(clean_markdown(text)):
        for term in ident_terms(word):
            if term not in STOPWORDS:
                out.append(term)
        if limit is not None and len(out) >= limit:
            return out[:limit]
    return out


def query_terms(query):
    """A query may be an identifier, a path or free text; all use one tokenizer.

    A query of two to four words also yields its words joined as one
    identifier term (`choose app strategy` -> `chooseappstrategy`), which meets
    the joined form indexed for `choose_app_strategy` and `ChooseAppStrategy`.
    (Added after the first run, chosen on dev queries only.)
    """
    flat = query.replace("::", " ")
    terms = text_terms(flat)
    words = WORD.findall(flat)
    if 2 <= len(words) <= 4:
        terms.append("".join(c for w in words for c in components(w)))
    return terms


def counts(terms):
    out = {}
    for t in terms:
        out[t] = out.get(t, 0) + 1
    return out
