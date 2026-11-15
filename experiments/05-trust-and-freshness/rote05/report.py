"""Apply the (draft) budgets and render report.md.

A draft contract produces an UNSCORED report: budget rows say "would pass" or
"would fail" and the recommendation is labeled as not a decision.
"""

H = 3600

UNMEASURED = [
    ("Real network, CDN and resolver behavior",
     "latency, bandwidth, timeouts and outages are simulated (lognormal RTT, scheduled "
     "outages); only CPU time of verification and signing is measured on this host."),
    ("Production signing (DEC-4)", "local Ed25519 keys in-process; no HSM/KMS, Sigstore, "
     "short-lived certificates, or GPG. Signing latency of a remote signer is not modeled."),
    ("An existing log/witness implementation (DEC-5)",
     "the log, checkpoint format and witness protocol are local placeholders that reuse "
     "the RFC 9162 tree; no tlog-tiles, signed-note, or witness network was integrated."),
    ("Static tile serving and log storage I/O (LIFE-15)",
     "leaf hashes are counted (32 B/leaf); tile layout, compression and CDN cost are not."),
    ("Witness countersignature delivery", "cosignatures are served with the checkpoint by "
     "the log endpoint; the spec does not say how they are delivered (open issue)."),
    ("Bootstrap wire format (DEC-1, BOOT-1/2)", "DSSE + in-toto v1 with placeholder JSON "
     "predicates; HTTP content-encoding rules (BOOT-2) are not exercised (no HTTP)."),
    ("Delivery directory and object fetches (BOOT-6, SAFE-1)",
     "the bundle names a delivery-directory digest but no directory or facts objects are "
     "fetched; object transfer belongs to 01/02/09."),
    ("Publisher-tier path (TRUST-24/25, PUBLISHER-1)", "only operator-produced roots are "
     "modeled; publisher Eligibility and publisher-index Admission are not."),
    ("Realm authorities and realm logs", "public trust domain only."),
    ("Mirrors (LIFE-9)", "clients fetch from the operator and log directly."),
    ("Incompatible schema upgrades and FRESH-2 support windows",
     "one schema version; an unknown control schema is refused (fixture) but no "
     "multi-version support or retirement policy is simulated."),
    ("Push delivery of withdrawals", "withdrawals reach clients only on their next refresh."),
    ("Memory per operation", "only whole-process max RSS is recorded."),
]


def _f(v, d=2):
    if v is None:
        return "—"
    if isinstance(v, float):
        if abs(v) >= 1000:
            return f"{v:,.0f}"
        return f"{v:.{d}f}"
    if isinstance(v, int):
        return f"{v:,}"
    return str(v)


def _metrics(sim, extra):
    lat, av, wd = sim["latency"], sim["availability_live_roots"], sim["withdrawal"]
    conn = sim["availability_by_profile"].get("connected", {})
    wconn = wd["by_profile"].get("connected", {}).get("observe_delay_s", {})
    rec = sim["recovery"]["compromise_recovery_s"]
    return {
        "required_invariant_violations": sim["violations"],
        "max_cold_acceptance_p95_s": lat["cold_total_s"].get("p95"),
        "max_cached_use_p95_us": lat["use_us"].get("p95"),
        "max_refresh_cpu_p95_ms": lat["refresh_cpu_ms"].get("p95"),
        "min_fresh_share_connected": conn.get("fresh"),
        "min_fresh_or_stale_share_all": av["fresh"] + av["stale"],
        "max_withdrawal_observe_p95_h_connected":
            wconn["p95"] / H if wconn.get("n") else None,
        "max_withdrawal_stop_max_h": wd["stop_delay_s"]["max"] / H
        if wd["stop_delay_s"].get("n") else None,
        "max_compromise_recovery_max_h": rec["max"] / H if rec.get("n") else None,
        "max_client_mib_per_day": sim["client_traffic"]["bytes_per_client_day"] / (1 << 20),
        "max_operator_sign_core_hours_per_day_intended": extra.get("sign_core_hours_per_day"),
        "max_log_leaves_per_day_intended": extra.get("log_leaves_per_day"),
    }


def verdict(cfg, summary):
    b = cfg["budgets"]
    out = {"status": cfg["status"],
           "scored": cfg["status"] == "frozen",
           "global": {"required_decision_mismatches": {
               "value": len(summary["fixtures"]["mismatches"]),
               "threshold": b["required_decision_mismatches"], "op": "<=",
               "pass": len(summary["fixtures"]["mismatches"]) <=
               b["required_decision_mismatches"]}},
           "candidates": {}}
    first_cat = cfg["extrapolation"]["catalogs"][0]["name"]
    for sim in summary["simulations"]:
        extra = next((r for r in summary["extrapolation"]["rows"]
                      if r["candidate"] == sim["candidate"] and r["catalog"] == first_cat), {})
        rows = {}
        for k, v in _metrics(sim, extra).items():
            thr = b[k]
            op = ">=" if k.startswith("min_") else "<="
            if v is None:
                rows[k] = {"value": None, "threshold": thr, "op": op, "pass": None}
                continue
            rows[k] = {"value": v, "threshold": thr, "op": op,
                       "pass": v >= thr if op == ">=" else v <= thr}
        reduced = sim["parameters"].get("witness_threshold", 2) < 2
        out["candidates"][sim["candidate"]] = {
            "budgets": rows,
            "all_pass": all(r["pass"] is True for r in rows.values())
            and out["global"]["required_decision_mismatches"]["pass"],
            "reduced_guarantee": reduced}
    passing = [c for c, v in out["candidates"].items() if v["all_pass"]
               and not v["reduced_guarantee"]]
    out["passing_candidates"] = passing
    if not out["global"]["required_decision_mismatches"]["pass"] or any(
            s["violations"] for s in summary["simulations"]):
        rec = "redesign (correctness failure in the acceptance path)"
    elif passing:
        rec = ("proceed with the shortest-validity passing candidate as the pilot's "
               f"parameters: {passing[-1] if len(passing) > 1 else passing[0]}")
    else:
        rec = "narrow or redesign: no candidate meets every budget"
    out["recommendation"] = rec
    return out


def render(cfg, s):
    v = s["verdict"]
    env = s["environment"]
    L = []
    scored = "SCORED" if v["scored"] else "UNSCORED (draft contract)"
    L.append(f"# Experiment 05 — trust acceptance and freshness: {scored}\n")
    L.append(f"Contract `{cfg['revision']}` ({cfg['status']}, sha256 "
             f"`{env['config_sha256'][:12]}`). Commit `{env['commit'][:12]}`"
             f"{' (dirty tree)' if env['dirty'] else ''}; Python {env['python']}, "
             f"cryptography {env['cryptography']} ({env['openssl']}); {env['os']}; "
             f"{env['cpu']} ({env['cpu_count']} CPUs, nice {env['nice']}). Seed {env['seed']}. "
             f"Wall {s['wall_s']:.0f} s, max RSS {s['max_rss_bytes'] / (1 << 20):.0f} MiB.\n")
    w = s["workload"]
    L.append(f"Workload `{env['workload']}`: {w['roots']} roots, {w['purls']} purls "
             f"(≤ {w['max_roots_per_purl']} roots each), {w['consumers']} consumers with "
             f"closures of {w['closure_roots'][0]}–{w['closure_roots'][-1]} roots, from "
             f"{env['workload_input_files']} experiment-00 manifests (inputs sha256 "
             f"`{env['workload_inputs_sha256'][:12]}`). Encoding placeholders: "
             f"{env['encoding']['envelope']}, {env['encoding']['predicate']}.\n")
    L.append("**Simulated vs measured.** Network latency, transfer, outages, connectivity and "
             "the clock are simulated. Signing and verification CPU, cached `use()` latency, "
             "record and proof bytes, signature counts and log leaves are measured from the "
             "real implementation on this host.\n")

    L.append(f"## Recommendation (not a decision)\n\n{v['recommendation']}.\n")
    if not v["scored"]:
        L.append("The contract is a draft; nothing here is a scored result.\n")

    fx = s["fixtures"]
    L.append("## Correctness: hand fixtures (client vs oracle vs expected)\n")
    L.append(f"{fx['scenarios']} scenarios, {fx['steps']} steps, "
             f"**{len(fx['mismatches'])} mismatches**.\n")
    L.append("| Fixture | Steps | Agree | What it covers |\n| --- | --- | --- | --- |")
    for r in fx["results"]:
        L.append(f"| `{r['fixture']}` | {r['steps']} | {'yes' if r['ok'] else '**NO**'} "
                 f"| {r['doc']} |")
    for m in fx["mismatches"][:20]:
        L.append(f"\n- MISMATCH `{m['fixture']}` / {m['step']}: client `{m['client']}`, "
                 f"oracle `{m['oracle']}`, expected `{m['expected']}`")
    L.append("")

    L.append("## Budgets per candidate\n")
    names = list(v["candidates"])
    L.append("| Budget | Threshold | " + " | ".join(f"`{n}`" for n in names) + " |")
    L.append("| --- | --- | " + " | ".join("---" for _ in names) + " |")
    keys = list(next(iter(v["candidates"].values()))["budgets"]) if names else []
    word = ("pass", "FAIL") if v["scored"] else ("would pass", "would fail")
    for k in keys:
        b0 = v["candidates"][names[0]]["budgets"][k]
        cells = []
        for n in names:
            r = v["candidates"][n]["budgets"][k]
            if r["pass"] is None:
                cells.append("unmeasured")
            else:
                cells.append(f"{_f(r['value'])} ({word[0] if r['pass'] else word[1]})")
        L.append(f"| `{k}` | {b0['op']} {_f(b0['threshold'])} | " + " | ".join(cells) + " |")
    g = v["global"]["required_decision_mismatches"]
    L.append(f"\nFixture decision mismatches: {g['value']} (≤ {g['threshold']}).\n")

    L.append("## Simulation detail\n")
    L.append("| Candidate | V / grace | ckpt every / valid | witnesses | fresh | stale | refused "
             "| observe p50 / p95 / max (h) | stop max (h) | sig/day | client MiB/day |")
    L.append("| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |")
    for sim in s["simulations"]:
        p, a, wd = sim["parameters"], sim["availability_live_roots"], sim["withdrawal"]
        od = wd["observe_delay_s"]
        L.append(f"| `{sim['candidate']}` | {p['status_validity_h']} h / {p['stale_grace_h']} h "
                 f"| {p['checkpoint_interval_min']} min / {p['checkpoint_validity_h']} h "
                 f"| {p['witness_threshold']}-of-{p['witnesses']}"
                 f"{' +incl' if p['inclusion_on_renewal'] else ''}"
                 f"{' batched' if p.get('batch_refresh') else ''} "
                 f"| {a['fresh']:.4f} | {a['stale']:.4f} | {a['refused']:.4f} "
                 f"| {_f(od.get('p50', 0) / H)} / {_f(od.get('p95', 0) / H)} / "
                 f"{_f(od.get('max', 0) / H)} | {_f(wd['stop_delay_s'].get('max', 0) / H)} "
                 f"| {_f(sim['operator']['signatures_per_day'])} "
                 f"| {_f(sim['client_traffic']['bytes_per_client_day'] / (1 << 20))} |")
    L.append("")
    L.append("Availability by connectivity profile (live roots; fresh / stale / refused):\n")
    for sim in s["simulations"]:
        parts = [f"{p}: {x['fresh']:.3f} / {x['stale']:.3f} / {x['refused']:.3f}"
                 for p, x in sim["availability_by_profile"].items()]
        L.append(f"- `{sim['candidate']}` — " + "; ".join(parts))
    L.append("")
    L.append("Latency and cost (cold = one consumer's whole closure from empty state):\n")
    L.append("| Candidate | cold p50 / p95 (s) | cold CPU p95 (ms) | cold KiB p50 | refresh CPU "
             "p95 (ms) | refresh net p95 (s) | use p95 (µs) | sign µs/record | log leaves/day "
             "| witness cosigs/day | compromise: unaware max / recovered max (h) | state-loss "
             "recovery (s) | invariant violations |")
    L.append("| --- " * 13 + "|")
    for sim in s["simulations"]:
        lat, op, rc = sim["latency"], sim["operator"], sim["recovery"]
        ua, rr = rc.get("compromise_unaware_s", {}), rc["compromise_recovery_s"]
        L.append(f"| `{sim['candidate']}` | {_f(lat['cold_total_s'].get('p50'))} / "
                 f"{_f(lat['cold_total_s'].get('p95'))} | {_f(lat['cold_cpu_ms'].get('p95'))} "
                 f"| {_f(lat['cold_bytes'].get('p50', 0) / 1024, 0)} "
                 f"| {_f(lat['refresh_cpu_ms'].get('p95'))} | {_f(lat['refresh_net_s'].get('p95'))} "
                 f"| {_f(lat['use_us'].get('p95'))} | {_f(op['sign_cpu_us_per_record'])} "
                 f"| {_f(op['log_leaves_per_day'])} | {_f(sim['witness']['cosigs_per_day'])} "
                 f"| {_f(ua.get('max', 0) / H)} / {_f(rr.get('max', 0) / H)} "
                 f"| {_f(lat['state_loss_recovery_s'].get('max'))} | {sim['violations']} |")
    L.append("")
    for sim in s["simulations"]:
        ref = sim["client_traffic"]["refusals"]
        if ref:
            L.append(f"- `{sim['candidate']}` client refusals: " +
                     ", ".join(f"{k.split('_', 1)[1]} {n}" for k, n in ref.items()))
        if sim["violations"]:
            L.append(f"- `{sim['candidate']}` **invariant violations**: "
                     f"{sim['violation_examples']}")
    L.append("")
    L.append("Withdrawal delay is measured from issuance; `stop` is when sampled `use()` first "
             f"refuses (sampled every {s['simulations'][0]['withdrawal']['sample_interval_s'] // 60} "
             "min, so it is rounded up to the sample grid). `observe` is when the client holds "
             "the withdrawal.\n")

    L.append("## Split-view trials (FRESH-6 assumptions)\n")
    L.append("| Policy | Colluding | Fork cosigs | New client | Client with retained honest "
             "checkpoint | Assumption holds | Unsafe |")
    L.append("| --- | --- | --- | --- | --- | --- | --- |")
    for r in s["split_view"]:
        L.append(f"| {r['threshold']}-of-{r['witnesses']} | {r['colluding']} | {r['fork_cosigs']} "
                 f"| {r['new_client']} | {r['retained_client']} | {r['assumption_holds']} "
                 f"| {'**YES**' if r['unsafe'] else 'no'} |")
    L.append("\nA client with a retained honest checkpoint always refuses the fork (consistency). "
             "A new client accepts it exactly when at least `threshold` witnesses collude, i.e. "
             "when the declared assumption fails.\n")

    pg = s["purge"]
    L.append("## Shared-content purge scope (LIFE-7, real 00 digests)\n")
    L.append(f"{pg['targets']} purges ({pg['shared_digests']} fact digests are shared by "
             f"{pg['roots_sharing_a_digest']} roots). Foreign issuer refused: "
             f"{pg['foreign_issuer_refused']}.\n")
    L.append("| Scope reading | Purges with collateral publications | Max collateral | Packs "
             "rebuilt | Cached answers invalidated (mean / max) |")
    L.append("| --- | --- | --- | --- | --- |")
    for mode in ("namespace", "publication"):
        x = pg[mode]
        L.append(f"| {mode} | {x['with_collateral']} | {x['collateral_publications_max']} "
                 f"| {x['packs_rebuilt']} | {_f(x['answers_invalidated_mean'])} / "
                 f"{x['answers_invalidated_max']} |")
    L.append("")

    ex = s["extrapolation"]
    L.append("## Extrapolation to intended catalog sizes (assumptions, not measurements)\n")
    for a in ex["assumptions"]:
        L.append(f"- {a}")
    L.append("\n| Candidate | Catalog | Roots | Renewal sig/day | Sign core-h/day | Log "
             "leaves/day | Log hash MiB/day | Record GiB/day |")
    L.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for r in ex["rows"]:
        L.append(f"| `{r['candidate']}` | {r['catalog']} | {_f(r['roots'])} "
                 f"| {_f(r['renewal_signatures_per_day'])} | {_f(r['sign_core_hours_per_day'], 3)} "
                 f"| {_f(r['log_leaves_per_day'])} | {_f(r['log_hash_mib_per_day'])} "
                 f"| {_f(r['record_gib_per_day'], 3)} |")
    L.append("")

    L.append("## Unmeasured\n")
    for k, why in UNMEASURED:
        L.append(f"- **{k}**: {why}")
    L.append("")
    return "\n".join(L)
