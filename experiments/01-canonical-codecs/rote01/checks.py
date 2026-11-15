"""`make check`: correctness of both comparators against expectations they do not compute.

Sections (each prints a line; any failure makes the command exit nonzero):

1. fixtures   — every case of truffledata's pinned shared fixtures through the pinned codec,
                judged by this experiment's abstract reference; gen.py reproduces the files.
2. vectors    — hand-written pilot vectors (vectors/pilot-v1.json): hand-derived bytes, host
                refusals, and wire rejections, for both codecs.
3. encoders   — every accepted value's bytes equal the independent encoders' bytes (truffledata
                gen.py primitives for Bebop; `capnp convert text:canonical` for Cap'n Proto).
4. differential — seeded random pilot values: both codecs round-trip to the input's abstract
                value and agree with each other (decode-then-compare across codecs).
5. mutations  — byte mutations of valid encodings: Bebop's decode, validate and reference
                validator agree; Cap'n Proto's ENC-13 validator is the acceptance oracle, and
                its single-pass check is reported where it accepts more.
6. float16    — all 65,536 patterns of float16 and bfloat16 through both strict decoders.
7. facts      — a few experiment-00 facts units round-trip in both codecs (skipped, with a
                notice, when experiment 00 has not produced facts).
"""

import json
import random
import subprocess
import sys
import tempfile
import tomllib

from . import bebop_ref, capnp_text, drivers, paths, reference, workloads
from .reference import HostError

BEBOP_ORDER = reference.bebop_string_key
CAPNP_ORDER = reference.utf8_key


class Report:
    def __init__(self):
        self.failures = []
        self.sections = {}

    def section(self, name):
        self.current = self.sections.setdefault(name, {"checked": 0, "failed": 0, "notes": []})
        return self.current

    def check(self, ok, what):
        self.current["checked"] += 1
        if not ok:
            self.current["failed"] += 1
            self.failures.append(what)
        return ok

    def note(self, text):
        self.current["notes"].append(text)


def abstract(schema, root, value):
    try:
        t = {"ref": root} if isinstance(root, str) and root in schema.defs else root
        return ("ok", reference.normalize(schema, t, value))
    except HostError as e:
        return ("host-error", str(e))


# ----------------------------------------------------------------- 1. fixtures

def fixtures(rep):
    rep.section("fixtures")
    fx_dir = paths.TRUFFLEDATA / "bebop/fixtures"
    docs = {n: json.loads((fx_dir / n).read_text()) for n in ("general.json", "strict.json", "host.json")}
    schemas = {n: reference.Schema(d) for n, d in docs.items()}
    cases = {(n, c["name"]): c for n, d in docs.items() for c in d["cases"]}
    rows = drivers.bebop_fixtures()
    rep.check(len(rows) == len(cases), f"fixtures: {len(rows)} outcomes for {len(cases)} cases")
    ref_disagree = 0
    for r in rows:
        c = cases[(r["file"], r["name"])]
        label = f"fixtures {r['file']}: {r['name']}"
        s = schemas[r["file"]]
        root = c.get("root", "duration")
        kind = c["kind"]
        if kind == "wire-accept":
            rep.check(all(r[k] == "ok" for k in ("decode", "validate", "reference", "open")), f"{label}: not accepted {r}")
            want, got = abstract(s, root, c["value"]), abstract(s, root, r.get("value"))
            same = want == got if want[0] == "ok" else json.dumps(c["value"], sort_keys=True) == json.dumps(r.get("value"), sort_keys=True)
            rep.check(same, f"{label}: decoded value differs: {r.get('value')} vs {c['value']}")
            if c.get("canonical", True):
                rep.check(r["reencode"] == c["bytes"] and r["encode_value"] == c["bytes"], f"{label}: re-encoding differs")
            else:
                rep.check(r["reencode"] != c["bytes"], f"{label}: non-canonical bytes re-encoded identically")
        elif kind == "wire-reject":
            rep.check(all(r[k] == c["error"] for k in ("decode", "validate", "reference", "open")), f"{label}: {r} expected {c['error']}")
        elif kind == "host-normalize":
            rep.check(r["encode"] == c["bytes"], f"{label}: encoding {r['encode']} expected {c['bytes']}")
            rep.check(abstract(s, root, r.get("value")) == abstract(s, root, c["value"]), f"{label}: decoded value differs")
            if abstract(s, root, c["host"]) != abstract(s, root, c["value"]):
                ref_disagree += 1
                rep.check(False, f"{label}: the abstract reference does not normalize the host value to the fixture's value")
        elif kind == "host-reject":
            rep.check(r["encode"] == c["error"], f"{label}: encoder gave {r['encode']}, expected {c['error']}")
            if c["error"] == "value" and abstract(s, root, c["host"])[0] == "ok":
                ref_disagree += 1
                rep.check(False, f"{label}: the abstract reference accepts a host value the fixture refuses")
        elif kind == "resource":
            rep.check(r["outcome"] == ("ok" if c["error"] == "none" else c["error"]), f"{label}: {r['outcome']} expected {c['error']}")
        elif kind == "duration-adapter":
            s_, n_ = (int(x) for x in c["host"]["duration"])
            try:
                mine = ("ok", reference.normalize_duration(s_, n_))
            except HostError:
                mine = ("error",)
            if "error" in c:
                rep.check(r.get("error") == c["error"] and mine == ("error",), f"{label}: adapter {r} / reference {mine}")
            else:
                rep.check(r.get("value") == c["value"] and mine == abstract(s, "duration", c["value"]), f"{label}: adapter {r} / reference {mine}")
    # gen.py reproduces the pinned fixture files exactly.
    with tempfile.TemporaryDirectory() as tmp:
        subprocess.run([sys.executable, "-I", str(fx_dir / "gen.py"), tmp], check=True, capture_output=True)
        for n in docs:
            rep.check(open(f"{tmp}/{n}", "rb").read() == (fx_dir / n).read_bytes(), f"fixtures: gen.py does not reproduce {n}")
    rep.note(f"{len(rows)} truffledata fixture cases (wire {docs['strict.json']['wire']})")


# ----------------------------------------------------------------- shared helpers

def encode_both(schema, items, name):
    """items: (case name, root, logical value). Returns per codec: inputs and driver outputs."""
    out = {}
    for codec, order, run in (("bebop", BEBOP_ORDER, drivers.bebop), ("capnp", CAPNP_ORDER, drivers.capnp)):
        cases = [{"name": n, "root": root, "value": workloads.materialize(v, order)} for n, root, v in items]
        rows, _ = run("encode", cases, f"{name}-encode")
        out[codec] = (cases, rows)
    return out


def decode_rows(codec, cases, name):
    run = drivers.bebop if codec == "bebop" else drivers.capnp
    rows, _ = run("decode", cases, name)
    return rows


def accepted(codec, row):
    if codec == "bebop":
        return row["decode"] == "ok" and row["validate"] == "ok" and row["reference"] == "ok"
    return row["strict"] == "ok" and row["fast"] == "ok"


def roundtrip(rep, schema, items, name, independent=True):
    """Encode with both codecs, compare with independent bytes, decode, compare abstract values."""
    enc = encode_both(schema, items, name)
    decoded = {}
    for codec in ("bebop", "capnp"):
        cases, rows = enc[codec]
        dec_cases = []
        for c, r in zip(cases, rows):
            label = f"{name} {codec}: {c['name']}"
            if not rep.check("bytes" in r, f"{label}: encoder refused: {r}"):
                continue
            if independent:
                try:
                    want = (bebop_ref.encode(schema, {"ref": c["root"]}, c["value"]) if codec == "bebop"
                            else capnp_text.canonical(schema, c["root"], c["value"])).hex()
                    rep.check(r["bytes"] == want, f"{label}: bytes differ from the independent encoder\n  got  {r['bytes'][:240]}\n  want {want[:240]}")
                except (RuntimeError, HostError) as e:
                    rep.check(False, f"{label}: independent encoder failed: {e}")
            dec_cases.append({"name": c["name"], "root": c["root"], "bytes": r["bytes"], "_in": c["value"]})
        rows = decode_rows(codec, [{k: v for k, v in c.items() if k != "_in"} for c in dec_cases], f"{name}-{codec}-decode")
        for c, r in zip(dec_cases, rows):
            label = f"{name} {codec}: {c['name']}"
            if rep.check(accepted(codec, r), f"{label}: own encoding rejected: {r}"):
                want, got = abstract(schema, c["root"], c["_in"]), abstract(schema, c["root"], r["value"])
                rep.check(want[0] == "ok" and want == got, f"{label}: round trip changed the abstract value: {want} vs {got}")
                decoded[(codec, c["name"])] = (got, r["bytes"] if "bytes" in r else c["bytes"])
    for n, root, _ in items:
        b, k = decoded.get(("bebop", n)), decoded.get(("capnp", n))
        if b and k:
            rep.check(b[0] == k[0], f"{name}: {n}: codecs decode to different abstract values")
    return enc


# ----------------------------------------------------------------- 2/3. vectors

def edit(hexstr, v):
    data = hexstr
    if "replace" in v:
        old, new = v["replace"]
        hits = [i for i in range(0, len(data) - len(old) + 1, 2) if data.startswith(old, i)]
        occ = v.get("occurrence")
        if occ is None and len(hits) != 1 or occ is not None and occ >= len(hits):
            raise ValueError(f"edit {old} -> {new} matches {len(hits)} times in {data}")
        i = hits[occ or 0]
        data = data[:i] + new + data[i + len(old):]
    if "append" in v:
        data += v["append"]
    if "truncate" in v:
        data = data[: len(data) - 2 * v["truncate"]]
    return data


def vectors(rep, schema):
    doc = json.loads(paths.VECTORS.read_text())
    rep.section("vectors")
    for v in doc["accept"]:
        mats = {"bebop": workloads.materialize(v["value"], BEBOP_ORDER), "capnp": workloads.materialize(v["value"], CAPNP_ORDER)}
        if "bebop_hex" in v:
            rep.check(bebop_ref.encode(schema, {"ref": v["root"]}, mats["bebop"]).hex() == v["bebop_hex"],
                      f"vectors: {v['name']}: gen.py-based encoder disagrees with the hand-derived Bebop bytes")
        if "capnp_hex" in v:
            rep.check(capnp_text.canonical(schema, v["root"], mats["capnp"]).hex() == v["capnp_hex"],
                      f"vectors: {v['name']}: capnp convert disagrees with the hand-derived Cap'n Proto bytes")
    rep.section("encoders")
    enc = roundtrip(rep, schema, [(v["name"], v["root"], v["value"]) for v in doc["accept"]], "vectors")
    for codec in ("bebop", "capnp"):
        got = {c["name"]: r.get("bytes") for c, r in zip(*enc[codec])}
        for v in doc["accept"]:
            if f"{codec}_hex" in v:
                rep.check(got[v["name"]] == v[f"{codec}_hex"], f"vectors {codec}: {v['name']}: {got[v['name']]} != hand-derived {v[f'{codec}_hex']}")
    rep.section("vectors")
    # Host refusals: both encoders and the reference.
    items = [(v["name"], v["root"], v["value"]) for v in doc["host_reject"]]
    enc = encode_both(schema, items, "host-reject")
    for codec in ("bebop", "capnp"):
        for c, r in zip(*enc[codec]):
            rep.check(r.get("error") == "value", f"host-reject {codec}: {c['name']}: {r}")
    for n, root, val in items:
        rep.check(abstract(schema, root, val)[0] == "host-error", f"host-reject reference: {n} accepted")
    # Wire rejections.
    forged = {}
    for codec in ("bebop", "capnp"):
        want = [v for v in doc["wire_reject"] if v["codec"] == codec and "forge" in v]
        cases = [{"name": v["name"], "root": v["root"], "value": workloads.materialize(v["value"], BEBOP_ORDER if codec == "bebop" else CAPNP_ORDER),
                  "mode": v["forge"]} for v in want]
        if cases:
            rows, _ = (drivers.bebop if codec == "bebop" else drivers.capnp)("encode", cases, f"forge-{codec}")
            forged.update({c["name"]: r.get("bytes") for c, r in zip(cases, rows)})
    for codec in ("bebop", "capnp"):
        cases = []
        for v in (x for x in doc["wire_reject"] if x["codec"] == codec):
            if "forge" in v:
                data = forged.get(v["name"])
                if not rep.check(data is not None, f"wire-reject {v['name']}: forging encoder refused"):
                    continue
            else:
                val = workloads.materialize(v["value"], BEBOP_ORDER if codec == "bebop" else CAPNP_ORDER)
                base = (bebop_ref.encode(schema, {"ref": v["root"]}, val) if codec == "bebop" else capnp_text.canonical(schema, v["root"], val)).hex()
                try:
                    data = edit(base, v)
                except ValueError as e:
                    rep.check(False, f"wire-reject {v['name']}: {e}")
                    continue
            cases.append({"name": v["name"], "root": v["root"], "bytes": data})
        for c, r in zip(cases, decode_rows(codec, cases, f"wire-reject-{codec}")):
            if codec == "bebop":
                rep.check(r["decode"] == r["validate"] == r["reference"] == "malformed", f"wire-reject bebop: {c['name']}: {r}")
            else:
                rep.check(r["strict"] == "malformed", f"wire-reject capnp: {c['name']}: {r}")
                if r["fast"] == "ok":
                    rep.note(f"capnp single-pass check accepts '{c['name']}'; only the ENC-13 re-encoding rejects it")


# ----------------------------------------------------------------- 4/5. differential and mutations

def differential(rep, schema, seed, per_root):
    rep.section("differential")
    gen = workloads.Random(schema, seed)
    items = []
    for root in schema.doc["roots"]:
        for i in range(per_root):
            items.append((f"{root}-{i}", root, gen.value({"ref": root})))
    for n, root, v in items:
        a, b = abstract(schema, root, workloads.materialize(v, BEBOP_ORDER)), abstract(schema, root, workloads.materialize(v, CAPNP_ORDER))
        rep.check(a[0] == "ok" and a == b, f"differential: {n}: generated value outside the domain or orders disagree: {a[1] if a[0] != 'ok' else ''}")
    enc = roundtrip(rep, schema, items, "differential")
    rep.note(f"{len(items)} random values, seed {seed}")
    return enc


def mutate(r, data):
    b = bytearray(data)
    op = r.randrange(6)
    if op == 0 and b:
        i = r.randrange(len(b)); b[i] ^= 1 << r.randrange(8)
    elif op == 1 and b:
        i = r.randrange(len(b)); b[i] = r.choice([0, 1, 0x7F, 0x80, 0xFF, r.randrange(256)])
    elif op == 2 and b:
        del b[r.randrange(len(b)):]
    elif op == 3:
        b += bytes(r.choice([1, 4, 8]))
    elif op == 4 and len(b) >= 8:
        i = r.randrange(len(b) - 3); b[i:i + 4] = r.randbytes(4)
    elif b:
        i = r.randrange(len(b)); j = r.randrange(len(b)); b[i], b[j] = b[j], b[i]
    return bytes(b)


def mutations(rep, schema, enc, seed, per_value):
    rep.section("mutations")
    r = random.Random(seed)
    for codec in ("bebop", "capnp"):
        cases = []
        for c, row in zip(*enc[codec]):
            if "bytes" not in row:
                continue
            data = bytes.fromhex(row["bytes"])
            seen = set()
            for k in range(per_value):
                m = mutate(r, data)
                if m != data and m not in seen:
                    seen.add(m)
                    cases.append({"name": f"{c['name']}~{k}", "root": c["root"], "bytes": m.hex()})
        rows = decode_rows(codec, cases, f"mutations-{codec}")
        accepted_n = gap = enc11 = 0
        for c, row in zip(cases, rows):
            label = f"mutations {codec}: {c['name']} {c['bytes'][:80]}"
            if codec == "bebop":
                verdicts = {row["decode"] == "ok", row["validate"] == "ok", row["reference"] == "ok"}
                rep.check(len(verdicts) == 1, f"{label}: decode/validate/reference disagree: {row}")
                rep.check(row["decode"] == row["validate"], f"{label}: decode and validate give different reasons: {row}")
                ok = row["decode"] == "ok"
            else:
                ok = row["strict"] == "ok"
                rep.check(not ok or row["fast"] == "ok", f"{label}: ENC-13 accepts what the single-pass check rejects: {row}")
                if row["fast"] == "ok" and not ok:
                    gap += 1
            if ok:
                accepted_n += 1
                try:
                    reference.normalize(schema, {"ref": c["root"]}, row["value"])
                except reference.DictionaryError:
                    enc11 += 1  # a schema-level leaf rule neither codec validates; reported, not a codec failure
                except HostError as e:
                    rep.check(False, f"{label}: accepted bytes decode outside the abstract domain: {e}")
        rep.note(f"{codec}: {len(cases)} mutants, {accepted_n} accepted (each a valid canonical encoding of another value)"
                 + (f"; single-pass check accepted {gap} that only ENC-13 rejects" if codec == "capnp" else "")
                 + f"; {enc11} accepted leaves break ENC-11 dictionary rules (unchecked by the codec)")


# ----------------------------------------------------------------- 6. 16-bit floats

def is_nan16(kind, bits):
    return (bits & 0x7C00) == 0x7C00 and bits & 0x3FF if kind == "float16" else (bits & 0x7F80) == 0x7F80 and bits & 0x7F


def float16(rep, schema):
    rep.section("float16")
    canon = {"float16": 0x7E00, "bfloat16": 0x7FC0}
    blank = workloads._probe
    for field, kind in (("h16", "float16"), ("b16", "bfloat16")):
        # Bebop: one canonical encoding from the independent encoder, the 2 value bytes replaced.
        base = bebop_ref.encode(schema, {"ref": "Probe"}, blank(**{field: {"bits": "3c00"}})).hex()
        assert base.count("003c") == 1
        bcases = [{"name": f"{kind}-{p:04x}", "root": "Probe", "bytes": base.replace("003c", p.to_bytes(2, "little").hex())} for p in range(65536)]
        # Cap'n Proto: the forging encoder writes each pattern unnormalized, then canonicalizes.
        ccases = [{"name": f"{kind}-{p:04x}", "root": "Probe", "value": blank(**{field: {"bits": f"{p:04x}"}}), "mode": "raw"} for p in range(65536)]
        crows, _ = drivers.capnp("encode", ccases, f"f16-{kind}-encode")
        ccases = [{"name": c["name"], "root": "Probe", "bytes": r["bytes"]} for c, r in zip(ccases, crows)]
        for codec, cases in (("bebop", bcases), ("capnp", ccases)):
            rows = decode_rows(codec, cases, f"f16-{kind}-{codec}")
            bad = 0
            for p, row in enumerate(rows):
                want_ok = not is_nan16(kind, p) or p == canon[kind]
                ok = accepted(codec, row)
                if ok != want_ok or ok and row["value"]["record"][["h16", "b16"].index(field) + 10]["bits"] != f"{p:04x}":
                    bad += 1
            rep.check(bad == 0, f"float16: {codec} {kind}: {bad} of 65536 patterns misjudged")
            rep.note(f"{codec} {kind}: 65536 patterns, {sum(1 for p in range(65536) if not is_nan16(kind, p) or p == canon[kind])} accepted")


# ----------------------------------------------------------------- 7. facts

def facts(rep, schema, cfg):
    rep.section("facts")
    root = (paths.ROOT / cfg["facts"]["path"]).resolve()
    if not root.exists():
        rep.note(f"SKIPPED: experiment 00 facts not found at {cfg['facts']['path']} (run experiment 00 first)")
        return
    files, total = workloads.facts_files(str(root), cfg["facts"]["stride"], cfg["check"]["facts_units"])
    items = []
    for f in files:
        rel, value, _q, notes = workloads.fact_unit(f, str(root))
        items.append((rel, "Unit", value))
    roundtrip(rep, schema, items, "facts", independent=True)
    rep.note(f"{len(items)} of {total} facts units round-tripped")


def main(argv):
    cfg = tomllib.loads(paths.CONFIG.read_text())
    cfg["facts"] = tomllib.loads(paths.UPSTREAMS.read_text())["facts"]
    schema = reference.Schema(json.loads(paths.SCHEMA.read_text()))
    rep = Report()
    fixtures(rep)
    vectors(rep, schema)
    enc = differential(rep, schema, cfg["check"]["seed"], cfg["check"]["random_values_per_root"])
    mutations(rep, schema, enc, cfg["check"]["seed"] + 1, cfg["check"]["mutations_per_value"])
    float16(rep, schema)
    facts(rep, schema, cfg)
    out = paths.BUILD / "check"
    out.mkdir(parents=True, exist_ok=True)
    (out / "summary.json").write_text(json.dumps({"sections": rep.sections, "failures": rep.failures}, indent=1) + "\n")
    for name, s in rep.sections.items():
        print(f"{'FAIL' if s['failed'] else 'ok  '} {name:13} {s['checked']:7} checks, {s['failed']} failed")
        for n in s["notes"]:
            print(f"     - {n}")
    for f in rep.failures[:40]:
        print("FAILURE:", f)
    if len(rep.failures) > 40:
        print(f"... {len(rep.failures) - 40} more in build/check/summary.json")
    return 1 if rep.failures else 0
