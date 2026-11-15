"""Projection profile `lex-v1`: 00's facts -> per-unit search projections (`make build`).

A projection is a pure function of one unit's canonical facts and the profile
(SEARCH-1, SEARCH-18). Per unit (build/projections/units/<key>.json.zst):

  entries   one per public declaration (the search subject): exact unit key,
            rustc key, package identity, path, kind, normalized source span and
            the sha256 of 00's canonical declaration fact (SEARCH-2). Each
            names a payload by digest.
  payloads  digest -> indexed content: name/path/docs/signature term counts,
            field lengths, display path and kind. Equal content in different
            units or versions shares one payload (SEARCH-4); the entry keeps
            the exact binding.
  refs      canonical target -> sorted [file, line, col, len] occurrences in
            this unit's source (00's compiler-resolved links, SEARCH-10).

Canonical targets: rustdoc's cross-crate links use page kinds (`fn.f.html`)
and 00's local links use JSON kinds (`function.f.html`); both become
`<rustc key>|<path>|<json kind>`. A `#member` anchor is kept as a suffix, so
it never collapses into its parent. `src:`, `toolchain|`, `url|`, `crate:`
and `unproduced:` targets are kept verbatim: they are not declarations of
an admitted unit and must stay distinguishable (SEARCH-10).
"""

import hashlib
import json
import re
import sys
import time
import tomllib
from compression import zstd

from . import corpus, paths, textnorm
from .corpus import canonical, digest

PROFILE = "lex-v1"
UNITS = paths.PROJECTIONS / "units"
MANIFEST = paths.PROJECTIONS / "manifest.json"
FIELDS = ("name", "path", "docs", "sig")

PAGE_TO_KIND = {"fn": "function", "type": "type_alias", "derive": "proc_derive",
                "attr": "proc_attribute", "traitalias": "trait_alias"}
HEX64 = re.compile(r"[0-9a-f]{64}$")
PAGE = re.compile(r"([a-z_]+)\.([^/]+)\.html$")


def profile_config(cfg=None):
    if cfg is None:
        cfg = tomllib.loads((paths.CONFIG / "evaluation-v1.toml").read_text())
    return cfg["profile"]


def profile_identity(profile_cfg):
    """Commits to the declared rules and the code that applies them (SEARCH-1).

    sha256 is a placeholder hash, as in 01-06; DEC-2 is open.
    """
    here = paths.HERE / "rote07"
    code = {name: hashlib.sha256((here / name).read_bytes()).hexdigest()
            for name in ("textnorm.py", "project.py")}
    return digest({"profile": PROFILE, "rules": profile_cfg, "code": code})


def canonical_target(target):
    key, sep, rest = target.partition("|")
    if not sep or not HEX64.match(key) or rest.startswith("src:"):
        return target
    url, hsep, anchor = rest.partition("#")
    parts = url.split("/")
    last = parts[-1]
    if last == "index.html":
        path, kind = parts[:-1], "module"
    else:
        m = PAGE.match(last)
        if not m:
            return target
        path, kind = parts[:-1] + [m[2]], PAGE_TO_KIND.get(m[1], m[1])
    if not path or any(not p for p in path):
        return target
    out = f"{key}|{'::'.join(path)}|{kind}"
    return out + "#" + anchor if hsep else out


def sig_words(node, out):
    if isinstance(node, dict):
        for k, v in node.items():
            if k in ("path", "primitive", "generic") and isinstance(v, str):
                out.append(v)
            elif k == "inputs" and isinstance(v, list):
                for pair in v:
                    if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str):
                        out.append(pair[0])
                        sig_words(pair[1], out)
                    else:
                        sig_words(pair, out)
            else:
                sig_words(v, out)
    elif isinstance(node, list):
        for v in node:
            sig_words(v, out)


def sig_terms(signature, limit):
    words = []
    sig_words(signature, words)
    out = []
    for w in words:
        out.extend(textnorm.path_terms(w))
        if len(out) >= limit:
            return out[:limit]
    return out


def payload_of(fact, profile_cfg):
    path = fact["path"]
    segs = path.split("::")
    terms = {
        "name": textnorm.ident_terms(segs[-1]),
        "path": textnorm.path_terms("::".join(segs[:-1])),
        "docs": textnorm.text_terms(fact.get("docs") or "", profile_cfg["docs_max_terms"]),
        "sig": sig_terms(fact.get("signature"), profile_cfg["sig_max_terms"]),
    }
    return {"kind": fact["kind"], "path": path, "name": segs[-1],
            "fields": {f: textnorm.counts(terms[f]) for f in FIELDS},
            "len": {f: len(terms[f]) for f in FIELDS}}


def project_unit(row, facts, profile_cfg, profile_id):
    entries, payloads = [], {}
    for subject, fact in sorted(facts["declarations"].items()):
        payload = payload_of(fact, profile_cfg)
        pid = digest(payload)
        payloads[pid] = payload
        entries.append({"subject": subject, "path": fact["path"], "kind": fact["kind"],
                        "span": fact.get("span"), "decl_digest": digest(fact), "payload": pid})
    refs = None
    if facts.get("references") is not None:
        refs = {}
        for r in facts["references"]:
            refs.setdefault(canonical_target(r["target"]), []).append(
                [r["file"], r["line"], r["col"], r["len"]])
        refs = {t: sorted(v) for t, v in sorted(refs.items())}
    return {"key": row.key, "self_key": row.self_key, "crate": row.crate,
            "package": row.package, "facts_digest": row.facts_digest,
            "profile": profile_id, "entries": entries, "payloads": payloads, "refs": refs}


def main():
    profile_cfg = profile_config()
    profile_id = profile_identity(profile_cfg)
    rows, inputs, views = corpus.discover()
    UNITS.mkdir(parents=True, exist_ok=True)
    counts = {"units": 0, "entries": 0, "unit_payloads": 0, "occurrences": 0,
              "ref_targets": 0, "units_without_references": 0}
    digests, cpu = {}, 0.0
    for i, key in enumerate(sorted(rows)):
        row = rows[key]
        facts = corpus.verified_facts(row)
        t0 = time.process_time()
        proj = project_unit(row, facts, profile_cfg, profile_id)
        cpu += time.process_time() - t0
        blob = canonical(proj)
        digests[key] = hashlib.sha256(blob).hexdigest()
        (UNITS / f"{key}.json.zst").write_bytes(zstd.compress(blob, level=3))
        counts["units"] += 1
        counts["entries"] += len(proj["entries"])
        counts["unit_payloads"] += len(proj["payloads"])
        if proj["refs"] is None:
            counts["units_without_references"] += 1
        else:
            counts["ref_targets"] += len(proj["refs"])
            counts["occurrences"] += sum(len(v) for v in proj["refs"].values())
        if (i + 1) % 100 == 0:
            print(f"  {i + 1}/{len(rows)} units projected", file=sys.stderr)
    manifest = {"profile": PROFILE, "profile_id": profile_id, "profile_rules": profile_cfg,
                "source": "experiments/00-useful-coverage/build/facts",
                "inputs_sha256": inputs, "views": views, "counts": counts,
                "projection_cpu_s": cpu, "units": digests}
    MANIFEST.write_text(json.dumps(manifest, indent=1, sort_keys=True) + "\n")
    print(f"{PROFILE} ({profile_id[:16]}): {counts}; projection CPU {cpu:.1f} s")


def load():
    """Projections by key and the manifest. Fails clearly if build has not run."""
    if not MANIFEST.is_file():
        corpus.require_00()
        raise SystemExit("build/projections is missing; run `make build` first")
    manifest = json.loads(MANIFEST.read_text())
    current = profile_identity(profile_config())
    if manifest["profile_id"] != current:
        raise SystemExit("build/projections was made with a different lex-v1 profile identity; "
                         "run `make clean build`")
    out = {}
    for key, want in manifest["units"].items():
        blob = zstd.decompress((UNITS / f"{key}.json.zst").read_bytes())
        if hashlib.sha256(blob).hexdigest() != want:
            raise SystemExit(f"projection {key} does not match its manifest digest")
        out[key] = json.loads(blob)
    return out, manifest
