"""Cost model of the supported matrix and of each proposed expansion.

All figures come from this run: placeholder bytes of served objects (zstd-3 of
placeholder-json-v0), process CPU of producer stages, client validation CPU,
experiment 00's recorded rustdoc CPU for the same units, and the toolchain
subset's measured extraction CPU. Extrapolations are labeled as such.
"""

OPS = ("declaration", "prefix", "references", "refs-to-decl")


def _zst(storage, prefix):
    return sum(v["zst_bytes"] for k, v in storage["served_by_schema"].items()
               if k.startswith(prefix))


def table_cells(matrix, snapshots):
    """Validation cells actually exercised: (client, snapshot, category present, op)."""
    n = 0
    for client in matrix["clients"]:
        for snap, res in snapshots.items():
            n += len(res["categories"]) * len(OPS)
    tm = matrix.get("toolchain", {})
    for client in tm.get("clients", {}):
        n += len(tm["expect"][client]) * len(tm["clients"][client]["operations"])
    return n


def model(cfg, matrix, snaps, prod_cpu, validation, units_cpu, exp00_total_cpu, churn):
    s1 = snaps["S1"]["storage"]
    s3 = snaps["S3"]["storage"]
    s7 = snaps["S7"]["storage"]
    launch = sum(v["zst_bytes"] for v in s1["served_by_schema"].values())
    decl2 = _zst(s3, "rust.decl@2")
    annot = _zst(s3, "rust.deprecation@1")
    bindings = _zst(s3, "rust.bindings@2")
    rustdoc = units_cpu["declarations"] + units_cpu["references"]
    combos = {s: len(r["storage"]["active_combinations"]) for s, r in snaps.items()}
    per_unit = {s: max((int(k) for k in r["storage"]["active_variants_per_unit"]), default=0)
                for s, r in snaps.items()}
    tc_ratio = None
    if churn:
        cpu = churn["extraction_cpu_s"]
        tc_ratio = cpu["prev"] / cpu["base"] if cpu["base"] else None
    out = {
        "launch_served_zst_bytes": launch,
        "rustdoc_cpu_s_00": rustdoc,
        "rustdoc_cpu_s_00_parts": units_cpu,
        "exp00_total_extraction_cpu_s": exp00_total_cpu,
        "active_combinations_by_snapshot": combos,
        "max_active_variants_per_unit_by_snapshot": per_unit,
        "validation_cpu_s": validation,
        "producer_cpu_s": dict(prod_cpu),
        "validation_cells": table_cells(matrix, snaps),
        "candidates": {},
    }
    c = out["candidates"]
    c["M0"] = {"storage_zst_bytes": launch, "storage_multiplier": 1.0, "cpu_s": prod_cpu.get("v1-encode", 0.0),
               "cpu_share": prod_cpu.get("v1-encode", 0.0) / rustdoc if rustdoc else None,
               "combinations": combos["S1"], "validation_cells": len(OPS) - 1,
               "note": "publication of 00's facts as v1 objects (encode + hash)"}
    e1_cpu = sum(prod_cpu.get(k, 0.0) for k in ("v2-convert", "v2-encode", "annotation-encode"))
    c["E1"] = {"storage_added_zst_bytes": decl2 + annot,
               "storage_multiplier": (launch + decl2 + annot) / launch,
               "cpu_s": e1_cpu, "cpu_share": e1_cpu / rustdoc,
               "combinations_during_window": combos["S3"],
               "client_validation_cpu_s": {k: validation.get(k, {}).get("cpu_s")
                                           for k in ("rust.decl@1", "rust.decl@2",
                                                     "rust.deprecation@1")},
               "note": "exports@1/refs@1 objects are shared by content address; only the "
                       "replaced facet and its annotation are added"}
    e2_cpu = sum(prod_cpu.get(k, 0.0) for k in ("bindings-resolve", "bindings-encode"))
    c["E2"] = {"storage_added_zst_bytes": bindings,
               "storage_multiplier": (launch + bindings) / launch,
               "cpu_s": e2_cpu, "cpu_share": e2_cpu / rustdoc,
               "backfill_cpu_share_of_refs_extraction":
                   e2_cpu / units_cpu["references"] if units_cpu["references"] else None,
               "note": "bindings backfilled over historical units without re-extraction "
                       "(EXTEND-2); resolver CPU only"}
    rehash = prod_cpu.get("rehash", 0.0)
    v2set = decl2 + annot + bindings + sum(
        v["zst_bytes"] for k, v in s3["served_by_schema"].items()
        if k.startswith(("rust.exports@1", "rust.refs@1")))
    c["E3"] = {"cpu_s": rehash, "cpu_share": rehash / rustdoc,
               "duplicate_bytes_if_stored_per_identity": v2set,
               "alias_entries_if_stored_once": s7["served_objects"],
               "storage_multiplier_during_overlap": (launch + v2set) / launch,
               "old_algorithm_links_left": None,
               "note": "same canonical bytes under a second identity; linked layers still "
                       "name their subjects by sha256 (EVOLVE-6)"}
    if churn:
        obj = churn["objects"]
        c["E4"] = {"cpu_share": tc_ratio,
                   "cpu_s_subset": churn["extraction_cpu_s"],
                   "cpu_s_full_corpus_extrapolated":
                       tc_ratio * exp00_total_cpu if tc_ratio and exp00_total_cpu else None,
                   "storage_added_share_subset": obj["prev_new_zst"] / obj["base_zst"]
                   if obj["base_zst"] else None,
                   "combinations_multiplier": 2,
                   "note": "the toolchain is in the exact context: a second supported value is "
                           "a full re-extraction; content addressing dedupes only identical "
                           "fact objects"}
    else:
        c["E4"] = {"unmeasured": "toolchain subset not extracted"}
    return out


def budgets(cfg, cost, correctness, size):
    """Draft budget verdicts. Returns {name: {value, threshold, ok}}."""
    b = cfg["budgets"]
    out = {}

    def check(name, value, threshold, ok):
        out[name] = {"value": value, "threshold": threshold, "ok": bool(ok)}
    check("wrong_answers", correctness["wrong-answer"], b["required_wrong_answers"],
          correctness["wrong-answer"] == b["required_wrong_answers"])
    check("false_complete", correctness["false-complete"], b["required_false_complete"],
          correctness["false-complete"] == b["required_false_complete"])
    check("unexpected_refusals", correctness["unexpected-refusal"],
          b["required_unexpected_refusals"],
          correctness["unexpected-refusal"] == b["required_unexpected_refusals"])
    check("wrong_reasons", correctness["wrong-reason"], b["required_wrong_reasons"],
          correctness["wrong-reason"] == b["required_wrong_reasons"])
    check("index_mismatches", correctness["index_mismatches"], b["required_index_mismatches"],
          correctness["index_mismatches"] == b["required_index_mismatches"])
    check("policy_violations", correctness["policy_violations"], b["required_policy_violations"],
          correctness["policy_violations"] == b["required_policy_violations"])
    check("controls_detected", correctness["controls_detected"], b["required_controls_detected"],
          correctness["controls_detected"] == b["required_controls_detected"])
    check("supported_combinations", size["combinations"], b["max_supported_combinations"],
          size["combinations"] <= b["max_supported_combinations"])
    check("active_variants_per_unit", size["variants_per_unit"],
          b["max_active_variants_per_unit"],
          size["variants_per_unit"] <= b["max_active_variants_per_unit"])
    check("validation_cells", cost["validation_cells"], b["max_validation_cells"],
          cost["validation_cells"] <= b["max_validation_cells"])
    c = cost["candidates"]
    dual = (cost["launch_served_zst_bytes"] + c["E1"]["storage_added_zst_bytes"]
            + c["E2"]["storage_added_zst_bytes"]) / cost["launch_served_zst_bytes"]
    check("dual_publication_storage_multiplier", round(dual, 4),
          b["max_dual_publication_storage_multiplier"],
          dual <= b["max_dual_publication_storage_multiplier"])
    mig = c["E1"]["cpu_share"] + c["E3"]["cpu_share"]
    check("migration_cpu_share", round(mig, 4), b["max_migration_cpu_share"],
          mig <= b["max_migration_cpu_share"])
    check("backfill_cpu_share", round(c["E2"]["cpu_share"], 4), b["max_backfill_cpu_share"],
          c["E2"]["cpu_share"] <= b["max_backfill_cpu_share"])
    tc = c["E4"].get("cpu_share")
    check("toolchain_addition_cpu_share", None if tc is None else round(tc, 4),
          b["max_toolchain_addition_cpu_share"],
          tc is not None and tc <= b["max_toolchain_addition_cpu_share"])
    return out


def decide(cfg, cost, verdicts):
    """Per-candidate draft decision under the contract's rule (never adopted: UNSCORED)."""
    correctness_ok = all(verdicts[k]["ok"] for k in (
        "wrong_answers", "false_complete", "unexpected_refusals", "wrong_reasons",
        "index_mismatches", "policy_violations", "controls_detected"))
    size_ok = all(verdicts[k]["ok"] for k in ("supported_combinations",
                                              "active_variants_per_unit", "validation_cells"))
    binding = {"E1": ["dual_publication_storage_multiplier", "migration_cpu_share"],
               "E2": ["dual_publication_storage_multiplier", "backfill_cpu_share"],
               "E3": ["migration_cpu_share"],
               "E4": ["toolchain_addition_cpu_share", "supported_combinations"]}
    out = {"M0": "retain" if correctness_ok else "redesign"}
    for cand in cfg["candidates"]:
        cid = cand["id"]
        if cid == "M0":
            continue
        over = [k for k in binding.get(cid, ()) if not verdicts[k]["ok"]]
        if not correctness_ok:
            out[cid] = "redesign (correctness)"
        elif not cand.get("consumer"):
            out[cid] = "reject: no named consumer (LAUNCH-5)" + \
                (f"; would also exceed {', '.join(over)}" if over else "; within cost budgets")
        elif over or not size_ok:
            out[cid] = f"narrow: exceeds {', '.join(over) or 'size budgets'}"
        else:
            out[cid] = "accept (consumer named; within budgets)"
    return out
