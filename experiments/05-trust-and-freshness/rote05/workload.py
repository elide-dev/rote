"""`make build`: derive the trust workload from experiment 00's real units and
generate local test keys.

Catalog: every registry rustdoc unit 00 extracted. A root is a unit's exact
context key; a purl (pkg:cargo/name@version) is published by one discovery
record listing its roots per context variant. Consumers are 00's project
configurations with their closures. Private (consumer) units are excluded.
Nothing is fetched; 00's build/facts is read-only. Keys are random Ed25519 test
keys written under build/keys (never committed, never real secrets).
"""

import hashlib
import json
import sys

from . import keys, paths

KEY_LABELS = (["anchor-update-1", "anchor-update-2", "anchor-update-3", "log"]
              + [f"publication-{i}" for i in range(1, 6)]
              + [f"witness-{i}" for i in range(5)])


def build_workload():
    if not paths.EXP00_FACTS.is_dir():
        sys.exit(f"missing {paths.EXP00_FACTS.relative_to(paths.HERE.parent)}: "
                 "run experiment 00 first (make -C experiments run ONLY=00-useful-coverage)")
    manifests = sorted(paths.EXP00_FACTS.glob("*/*/units.json"))
    if not manifests:
        sys.exit("experiment 00 facts contain no units.json; rerun 00")
    roots, purls, consumers, inputs = {}, {}, [], {}
    for m in manifests:
        raw = m.read_bytes()
        inputs[str(m.relative_to(paths.EXP00_FACTS))] = hashlib.sha256(raw).hexdigest()
        d = json.loads(raw)
        closure = set()
        for u in d["units"]:
            pkg = u.get("package", {})
            if pkg.get("kind") != "registry" or u.get("tool") != "rustdoc" \
                    or "facts_digest" not in u:
                continue
            purl = f"pkg:cargo/{pkg['name']}@{pkg['version']}"
            key = u["key"]
            roots[key] = {"purl": purl, "facts_digest": u["facts_digest"],
                          "facts_zst_bytes": u["facts_zst_bytes"], "target": u["target"],
                          "artifact_sha256": pkg["checksum"]}
            purls.setdefault(purl, set()).add(key)
            closure.add(key)
        consumers.append({"name": f"{d['project']}/{d['config']}", "roots": sorted(closure)})
    out = {"definition": "trust-workload-v1", "source": "experiments/00-useful-coverage/build/facts",
           "inputs": inputs, "roots": roots,
           "purls": {p: sorted(v) for p, v in sorted(purls.items())},
           "consumers": consumers}
    paths.BUILD.mkdir(parents=True, exist_ok=True)
    paths.WORKLOAD.write_text(json.dumps(out, sort_keys=True))
    print(f"workload: {len(roots)} roots, {len(purls)} purls, {len(consumers)} consumers "
          f"from {len(manifests)} 00 manifests -> {paths.WORKLOAD.relative_to(paths.HERE)}")


def build_keys():
    paths.KEYS.mkdir(parents=True, exist_ok=True)
    made = 0
    for label in KEY_LABELS:
        f = paths.KEYS / f"{label}.pem"
        if not f.exists():
            f.write_bytes(keys.random_signer(label).pem())
            f.chmod(0o600)
            made += 1
    print(f"keys: {len(KEY_LABELS)} Ed25519 test keys in build/keys ({made} new)")


def load_keys():
    missing = [l for l in KEY_LABELS if not (paths.KEYS / f"{l}.pem").exists()]
    if missing:
        sys.exit(f"missing test keys {missing[:3]}...: run `make build`")
    cache = {l: keys.load_pem((paths.KEYS / f"{l}.pem").read_bytes(), l) for l in KEY_LABELS}
    return lambda label: cache[label]


def load_workload():
    if not paths.WORKLOAD.exists():
        sys.exit("missing build/workload.json: run `make build` (needs experiment 00 facts)")
    return json.loads(paths.WORKLOAD.read_text())
