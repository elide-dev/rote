"""report.md and the compatibility inventory (inventory.json) handed to 09."""

from .model import DEFINITIONS, SPECS

OPS = ("declaration", "prefix", "references", "refs-to-decl")


def _pct(x):
    return "—" if x is None else f"{100 * x:.1f}%"


def _mib(n):
    return "—" if n is None else f"{n / 2**20:.2f} MiB"


def inventory(summary, cfg, policy, matrix, vectors):
    """PROOF-7 / LAUNCH-1 style inventory: what is supported, refused, tested, and missing."""
    schemas = {}
    for name, spec_id in SPECS.items():
        entry = policy.schemas.get(name)
        schemas[name] = {"spec_id": spec_id, "role": DEFINITIONS[name]["role"],
                         "supported": entry is not None,
                         "introduced_release": entry and entry.get("introduced"),
                         "retire_not_before_release": entry and entry.get("retire_not_before"),
                         "replaces": DEFINITIONS[name].get("replaces"),
                         "migration": DEFINITIONS[name].get("migration")}
    cells = {}
    for client, snaps in matrix["expect"].items():
        for snap, cats in snaps.items():
            cells.setdefault(client, {})[snap] = cats
    return {
        "experiment": "08-evolution-and-compatibility",
        "contract": summary["contract"],
        "run": summary["environment"].get("commit"),
        "policy": {"revision": policy.revision, "key_schemes": sorted(policy.key_schemes),
                   "descriptors": sorted(policy.descriptors),
                   "toolchains": sorted(policy.toolchains), "algorithms": policy.algorithms,
                   "withdrawal_overrides": policy.data.get("withdrawal_overrides")},
        "schemas": schemas,
        "operations": {"declaration": "declarations facet (+ rust.deprecation@1 under decl@2)",
                       "prefix": "exports facet; incomplete when a unit has unresolved re-exports",
                       "references": "references facet",
                       "refs-to-decl": "references facet + rust.bindings@2 (resolve-decl-v2)"},
        "clients": {n: {k: v for k, v in c.items() if k != "description"} | {"description": c.get("description")}
                    for n, c in matrix["clients"].items()},
        "expected_outcomes": cells,
        "measured": {s: {c: r["verdicts"] for c, r in res["clients"].items()}
                     for s, res in summary["snapshots"].items()},
        "coverage": {s: res["coverage"] for s, res in summary["snapshots"].items()},
        "candidates": {c["id"]: {"description": c["description"], "consumer": c["consumer"] or None,
                                 "decision_draft": summary["decisions"].get(c["id"])}
                       for c in cfg["candidates"]},
        "unsupported": [
            {"what": "rust.decl@3 (new type form)", "behavior": "publication refused by policy; "
             "a converted decl@2 predecessor declares omitted kinds, so lookups are incomplete"},
            {"what": "rote.variant@2 descriptor", "behavior": "publication refused; a client "
             "without it refuses that variant (descriptor) and uses a predecessor if listed"},
            {"what": "key schemes other than invocation-closure-v1", "behavior": "publication "
             "refused; clients never match keys across schemes (uncovered)"},
            {"what": "toolchains other than the two pinned nightlies", "behavior": "publication "
             "refused; clients on them are uncovered (exact context)"},
            {"what": "decl@2 -> decl@1 conversion without rust.deprecation@1",
             "behavior": "converter refuses to emit (deprecation not representable)"},
            {"what": "ext.* required extensions", "behavior": "operations naming an unknown "
             "required extension are refused; other operations continue"},
        ],
        "adapters": {  # INTEROP-1 capability statements for the roles implemented here
            "opaque relay": {"accepts": True, "preserves_bytes": True, "understands": False,
                             "produces_native": False, "service_protocol": False},
            "C1/C2/C3 clients": {"accepts": True, "preserves_bytes": True, "understands": True,
                                 "produces_native": False, "service_protocol": False},
            "decl converters": {"accepts": True, "preserves_bytes": False, "understands": True,
                                "produces_native": False, "service_protocol": False},
            "native IDE adapters": "none (no consumer)",
        },
        "conformance_vectors": vectors,
        "differential_checks": [
            "every (client, snapshot, category, operation) cell vs oracle values and the table",
            "incremental discovery index vs clean rebuild after every transition",
            "inventory refusals vs the support policy's predicted refusals",
            "toolchain-axis answers vs each toolchain's own extracted facts",
            "this harness's baseline extraction vs 00's recorded keys and facts",
        ],
        "known_gaps": summary["unmeasured"],
    }


def render(s):
    env = s["environment"]
    lines = []
    w = lines.append
    scored = s["contract"]["scored"]
    w("# Experiment 08 — evolution and compatibility")
    w("")
    w(f"**{'SCORED' if scored else 'UNSCORED'}**: contract `{s['contract']['revision']}` is "
      f"`{s['contract']['status']}`. Nothing below is an accepted result.")
    w("")
    w(f"- Commit `{(env['commit'] or 'nogit')[:12]}`{' (dirty tree)' if env['dirty'] else ''}; "
      f"{env['cpu']} ({env['cpu_count']} CPUs), {env['os']}; Python {env['python']}; "
      f"nice {env['nice']}, one thread; elapsed {env['elapsed_s']:.0f} s; peak RSS "
      f"{env['peak_rss_bytes'] / 2**30:.2f} GiB; load {env['loadavg_start'][0]:.1f} → "
      f"{env['loadavg_end'][0]:.1f}.")
    w(f"- Config `{env['config']}` sha256 `{env['config_sha256'][:16]}`; policy "
      f"`{s['inputs']['policy']}` `{env['policy_sha256'][:16]}`; matrix `{s['inputs']['matrix']}` "
      f"`{env['matrix_sha256'][:16]}`.")
    w(f"- Input: 00's facts, {s['inputs']['units']} public units in {s['inputs']['views']} "
      f"views; {env['queries']} queries per client per snapshot.")
    w("- Placeholders: encoding `placeholder-json-v0`; hashes `sha256` and `blake2b-256` "
      "(stand-ins for DEC-2); bytes are zstd-3 placeholder bytes.")
    w(f"- Sets: A (withdrawn, hazardous-data) = `{s['sets']['A']}` ({s['sets']['A_units']} "
      f"units); B (v2 withdrawn, correctness) = `{s['sets']['B']}`; H = {len(s['sets']['H'])} "
      f"packages upgraded first, H1 = {len(s['sets']['H1'])} annotated first.")
    w("")
    if s["integrity_failures"]:
        w("## Integrity and correctness failures")
        w("")
        for m in s["integrity_failures"]:
            w(f"- {m}")
        w("")

    w("## Matrix on real data")
    w("")
    w("Verdicts per client and snapshot (all operations). `ok` = correct + clean refusals; "
      "failures are wrong answers, false completeness, unexpected refusals and wrong reasons.")
    w("")
    clients = list(next(iter(s["snapshots"].values()))["clients"])
    w("| Snapshot | " + " | ".join(f"{c} ok / refused / fail" for c in clients)
      + " | naive control: silent wrong |")
    w("|---|" + "---:|" * (len(clients) + 1))
    for snap, res in s["snapshots"].items():
        cells = []
        for c in clients:
            r = res["clients"][c]
            tot = {}
            for counts in r["verdicts"].values():
                for v, n in counts.items():
                    tot[v] = tot.get(v, 0) + n
            ok = tot.get("correct", 0) + tot.get("clean-refusal", 0)
            cells.append(f"{ok} / {tot.get('clean-refusal', 0)} / {r['failures']}")
        w(f"| {snap} | " + " | ".join(cells) + f" | {res['controls']['naive']['caught']} |")
    w("")
    w("Coverage: share of units each client may answer, per operation (from the table, over "
      "the snapshot's categories).")
    w("")
    w("| Snapshot | " + " | ".join(f"{c} D / P / R / X" for c in clients) + " |")
    w("|---|" + "---|" * len(clients))
    for snap, res in s["snapshots"].items():
        row = []
        for c in clients:
            cov = res["coverage"][c]
            row.append(" / ".join("—" if cov[o] is None else f"{100 * cov[o]:.0f}" for o in OPS))
        w(f"| {snap} | " + " | ".join(row) + " |")
    w("")
    w("D = declaration, P = prefix, R = references, X = refs-to-decl (resolver v2).")
    w("")
    tr = s["transitions"]
    w(f"**Transitions:** {len(tr)}; incremental discovery index mismatches against a clean "
      f"rebuild: {sum(t['index_mismatches'] for t in tr)}. Policy refusals observed: "
      + ", ".join(sorted({r for t in tr for r in t['refused']})) + ".")
    w("")
    w("Storage and variants per snapshot (served objects, placeholder bytes):")
    w("")
    w("| Snapshot | served zst | active variants/unit | active combinations |")
    w("|---|---:|---|---|")
    for snap, res in s["snapshots"].items():
        st = res["storage"]
        z = sum(v["zst_bytes"] for v in st["served_by_schema"].values())
        w(f"| {snap} | {_mib(z)} | {st['active_variants_per_unit']} | "
          f"{'; '.join(f'{k} ×{n}' for k, n in st['active_combinations'].items())} |")
    w("")

    t = s.get("toolchain")
    w("## Toolchain axis (real subset)")
    w("")
    if not t:
        w("Unmeasured: the subset was not extracted.")
    else:
        ch, rp, rr = t["churn"], t["reproduction_of_00"], t["reproduction_of_00_as_extracted"]
        w(f"Configurations: {', '.join(ch['configs'])}; {ch['pairs']} units paired across "
          f"toolchains ({ch['unpaired'] or 'none'} unpaired; {ch['keymap_ambiguous_idents']} "
          f"ambiguous rustc identities in key maps). rustdoc JSON format versions: "
          f"{ch['rustdoc_format_versions']}.")
        w("")
        w(f"- **Reproduction of 00 on the baseline toolchain:** {rr['keys_equal']}/{rr['units']} "
          f"keys equal as extracted; {rp['keys_equal']}/{rp['units']} keys and "
          f"{rp['facts_equal']}/{rp['units']} facts equal after dropping only "
          f"{', '.join('`' + v + '`' for v in t['shim_injected_env'])} from recorded compiler "
          "environments (injected by the shim's /bin/sh and macOS; 00's full-environment run "
          "treated them as ambient).")
        sh, sm = ch["share"], ch["share_modulo_keys"]
        w("")
        w("| Paired units with equal … | as extracted | modulo dependency keys |")
        w("|---|---:|---:|")
        w(f"| exact-context key | {_pct(sh['key_equal'])} | — |")
        for part in ("facts", "declarations", "exports", "unresolved_exports", "references"):
            w(f"| {part} | {_pct(sh[part + '_equal'])} | {_pct(sm[part + '_equal'])} |")
        w("")
        dr = ch["declaration_records"]
        w(f"Declaration records changed modulo keys: {dr['changed']} of {dr['total_base']} "
          f"(fields: {dr['changed_fields']}); none added or removed. Reference counts equal in "
          f"{_pct(sm['references_same_count'])} of units.")
        w("")
        cpu = ch["extraction_cpu_s"]
        w(f"Extraction CPU (rustc + rustdoc + link pass): baseline {cpu['base']:.0f} s, "
          f"previous {cpu['prev']:.0f} s.")
        w("")
        w("| Deployment | client | verdicts | failures |")
        w("|---|---|---|---:|")
        for dep, d in t["matrix"]["deployments"].items():
            for c, r in d["clients"].items():
                w(f"| {dep} | {c} | {r['verdicts']} | {r['failures']} |")
            for c, r in d["controls"].items():
                w(f"| {dep} | {c} (control) | {r['verdicts']} | silent wrong {r['caught']} |")
        w("")
    w("## Cost model")
    w("")
    cm = s["cost"]
    c = cm["candidates"]
    w(f"Reference: 00's rustdoc CPU for these {s['inputs']['units']} units "
      f"{cm['rustdoc_cpu_s_00']:.0f} s (JSON {cm['rustdoc_cpu_s_00_parts']['declarations']:.0f} s, "
      f"link pass {cm['rustdoc_cpu_s_00_parts']['references']:.0f} s); 00's full extraction "
      f"CPU over all configurations {cm['exp00_total_extraction_cpu_s']:.0f} s. Launch served "
      f"bytes {_mib(cm['launch_served_zst_bytes'])}. Validation cells exercised: "
      f"{cm['validation_cells']}.")
    w("")
    w("| Candidate | added storage | storage × | CPU | CPU share of rustdoc | notes |")
    w("|---|---:|---:|---:|---:|---|")
    w(f"| M0 | — | 1.00 | {c['M0']['cpu_s']:.1f} s | {_pct(c['M0']['cpu_share'])} | {c['M0']['note']} |")
    w(f"| E1 decl@2 + annotation | {_mib(c['E1']['storage_added_zst_bytes'])} | "
      f"{c['E1']['storage_multiplier']:.3f} | {c['E1']['cpu_s']:.1f} s | {_pct(c['E1']['cpu_share'])} | "
      f"{c['E1']['note']} |")
    w(f"| E2 bindings (resolver v2) | {_mib(c['E2']['storage_added_zst_bytes'])} | "
      f"{c['E2']['storage_multiplier']:.3f} | {c['E2']['cpu_s']:.1f} s | {_pct(c['E2']['cpu_share'])} | "
      f"{c['E2']['note']} |")
    w(f"| E3 rehash | {_mib(c['E3']['duplicate_bytes_if_stored_per_identity'])} if stored per "
      f"identity | {c['E3']['storage_multiplier_during_overlap']:.3f} | {c['E3']['cpu_s']:.1f} s | "
      f"{_pct(c['E3']['cpu_share'])} | {c['E3']['old_algorithm_links_left']} linked layers still "
      f"name subjects by sha256 |")
    e4 = c["E4"]
    if "unmeasured" in e4:
        w(f"| E4 second toolchain | unmeasured | | | | {e4['unmeasured']} |")
    else:
        w(f"| E4 second toolchain | {_pct(e4['storage_added_share_subset'])} of baseline (subset) | "
          f"— | {e4['cpu_s_subset']['prev']:.0f} s subset; ~{e4['cpu_s_full_corpus_extrapolated']:.0f} s "
          f"full corpus (extrapolated) | {e4['cpu_share']:.2f}× baseline extraction | {e4['note']} |")
    w("")
    val = cm["validation_cpu_s"]
    if val:
        w("Client strict-validation CPU over served objects at S3: " + "; ".join(
            f"`{k}` {v['objects']} objects, {_mib(v['raw_bytes'])} raw, {v['cpu_s']:.1f} s"
            for k, v in sorted(val.items())) + ".")
        w("")
    w("## Draft budgets")
    w("")
    w("| Budget | value | threshold | ok |")
    w("|---|---:|---:|---|")
    for k, v in s["budgets"].items():
        w(f"| {k} | {v['value']} | {v['threshold']} | {'yes' if v['ok'] else '**no**'} |")
    w("")
    w("## Draft decisions (not adopted: UNSCORED)")
    w("")
    for k, v in s["decisions"].items():
        w(f"- **{k}**: {v}")
    w("")
    w("## Unmeasured")
    w("")
    for u in s["unmeasured"]:
        w(f"- **{u['item']}**: {u['reason']}")
    w("")
    return "\n".join(lines) + "\n"
