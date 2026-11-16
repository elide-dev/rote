"""TS summary (common schema, see report.py) and the report section."""

from .harness import median

ROUTE = ("tsc CompilerHost over a virtual node_modules built from producer declaration "
         "bundles (one per release, sha256-verified); client parses that bundle text")


def _sum(rows, variant, part, key):
    return sum(r["variants"][variant][part][key] for r in rows)


def _agg(rows, v):
    refs = {k: _sum(rows, v, "references", k)
            for k in ("truth_dep", "bound", "bound_no_item", "unbound", "wrong")}
    refs["bound_fraction"] = refs["bound"] / refs["truth_dep"] if refs["truth_dep"] else None
    decl = {k: _sum(rows, v, "declarations", k) for k in ("truth", "equal", "missing", "extra")}
    cl = [r["variants"][v]["client"] for r in rows]
    return {
        "references": refs, "declarations": decl,
        "client": {"cpu_s_median": median([c["cpu_s"] for c in cl]),
                   "wall_s_median": median([c["wall_s"] for c in cl]),
                   "artifact_bytes_median": median([c["artifact_bytes"] for c in cl]),
                   "parse_cpu_s_median": median([c["interface_parse_cpu_s"] for c in cl]),
                   "artifact_load_cpu_s_median": median([c["artifact_load_cpu_s"] for c in cl])},
        "dependency_files_opened": sum(r["variants"][v]["audit"]["dependency_opened"] for r in rows),
        "dependency_files_probed": sum(r["variants"][v]["audit"]["dependency_probed"] for r in rows),
        "other_references_equal": {
            k: [sum(r["variants"][v]["other_references"].get(k, {}).get(x, 0) for r in rows)
                for x in ("truth", "equal")] for k in ("own", "toolchain", "unresolved", "other")},
        "diagnostics_equal_configs": sum(1 for r in rows
                                         if r["variants"][v]["client"]["diagnostics"] == r["baseline"]["diagnostics"]),
        "client_only_occurrences": sum(r["variants"][v]["client_only_occurrences"] for r in rows),
    }


def summarize(rows, manifest, used, nm_bytes):
    rel = manifest["releases"]
    used_m = [rel[k] for k in used]
    prod_cpu = [m["cpu_s"] for m in used_m]
    full = _agg(rows, "full")
    reached = _agg(rows, "reached")
    base = [r["baseline"] for r in rows]
    summary = {
        "route": ROUTE,
        "configs": len(rows),
        "declarations": full["declarations"],
        "references": full["references"],
        "client": full["client"],
        "baseline": {"cpu_s_median": median([b["cpu_s"] for b in base]),
                     "wall_s_median": median([b["wall_s"] for b in base]),
                     "dependency_cpu_s_median": median([b["dependency_cpu_s"] for b in base]),
                     "lib_cpu_s_median": median([b["lib_cpu_s"] for b in base]),
                     "dependency_bytes_read_median": median([b["dependency_bytes_read"] for b in base])},
        "producer": {"releases": len(used), "cpu_s_total": sum(prod_cpu),
                     "per_release_cpu_s_median": median(prod_cpu),
                     "artifact_bytes_total": sum(m["full"]["bytes"] for m in used_m),
                     "reached_artifact_bytes_total": sum(m["reached"]["bytes"] for m in used_m),
                     "tarball_bytes_total": sum(m["tarball_bytes"] for m in used_m),
                     "typed_releases": sum(1 for m in used_m if m["decl_files"]),
                     "item_table_entries_total": sum(m["items"]["count"] for m in used_m)},
        "dependency_files_opened": full["dependency_files_opened"] + reached["dependency_files_opened"],
        "dependency_files_probed": full["dependency_files_probed"] + reached["dependency_files_probed"],
        "variants": {"full": full, "reached": reached},
        "node_modules_bytes": nm_bytes,
    }
    return {"summary": summary, "rows": rows, "markdown": markdown(summary, rows)}


def _kib(b):
    return f"{b / 1024:.0f}"


def markdown(s, rows):
    f, r = s["variants"]["full"], s["variants"]["reached"]
    p, b = s["producer"], s["baseline"]
    L = ["## TypeScript", "",
         f"**Route.** {s['route']}. The client's project directory holds its own files, "
         "package.json, package-lock.json and tsconfig.json; `node_modules` exists only as a "
         "virtual tree materialized in memory from the artifacts its lockfile names. Every "
         "client run is sandboxed (reads of 00's node_modules, tarballs, unpacked and npm "
         "stores denied) and audited.", "",
         "**This is parsing.** The artifact is producer-published declaration text (the release's "
         "own .d.ts files plus package.json, pre-selected and verified), and the stock checker "
         "must parse and bind it. It is not the registry tarball and no dependency file is "
         "opened, but the parse work is the same work tsserver does on node_modules. Its cost is "
         "reported separately below (`interface parse`).", "",
         f"Configurations: {s['configs']} (8 TS-first consumers × 00's 3 configurations). "
         "winston and node-red (JavaScript consumers) are unmeasured.", "",
         "| | full bundle | reached-only bundle |", "| --- | ---: | ---: |"]
    for name, fn in [
        ("dependency references (truth)", lambda a: a["references"]["truth_dep"]),
        ("bound", lambda a: a["references"]["bound"]),
        ("bound, target not in producer item table", lambda a: a["references"]["bound_no_item"]),
        ("unbound", lambda a: a["references"]["unbound"]),
        ("**wrong**", lambda a: a["references"]["wrong"]),
        ("own declarations equal / truth (name, kind, line, checker type)",
         lambda a: f"{a['declarations']['equal']} / {a['declarations']['truth']}"),
        ("own→own and own→lib references equal / truth",
         lambda a: " · ".join(f"{k} {v[1]}/{v[0]}" for k, v in a["other_references_equal"].items() if v[0])),
        ("configs with identical diagnostics count", lambda a: f"{a['diagnostics_equal_configs']} / {s['configs']}"),
        ("client CPU s (median)", lambda a: f"{a['client']['cpu_s_median']:.2f}"),
        ("client wall s (median)", lambda a: f"{a['client']['wall_s_median']:.2f}"),
        ("interface parse+bind+decode CPU s (median)", lambda a: f"{a['client']['parse_cpu_s_median']:.2f}"),
        ("artifact bytes fetched, KiB (median)", lambda a: _kib(a["client"]["artifact_bytes_median"])),
        ("dependency files opened / probed", lambda a: f"{a['dependency_files_opened']} / {a['dependency_files_probed']}"),
    ]:
        L.append(f"| {name} | {fn(f)} | {fn(r)} |")
    L += ["",
          f"**Baseline** (one program over the own files with the real install tree; median): "
          f"{b['cpu_s_median']:.2f} CPU s, {b['wall_s_median']:.2f} s wall; dependency .d.ts "
          f"parse+bind {b['dependency_cpu_s_median']:.2f} CPU s, lib parse+bind "
          f"{b['lib_cpu_s_median']:.2f} CPU s; node_modules type inputs read "
          f"{_kib(b['dependency_bytes_read_median'])} KiB.", "",
          f"**Producer.** {p['releases']} releases ({p['typed_releases']} typed); "
          f"{p['per_release_cpu_s_median'] * 1000:.1f} ms CPU per release (median), "
          f"{p['cpu_s_total']:.1f} CPU s total (tarball verify + filter, item table, reachability). "
          f"Artifacts: {_kib(p['artifact_bytes_total'])} KiB full, "
          f"{_kib(p['reached_artifact_bytes_total'])} KiB reached-only, against "
          f"{_kib(p['tarball_bytes_total'])} KiB of tarballs; "
          f"{p['item_table_entries_total']} item-table entries.", "",
          "| consumer/config | TS | dep refs | bound | unbound | wrong | decl eq | baseline CPU | of which deps | client CPU | of which interface | KiB fetched (full/reached) | node_modules types read KiB | deps opened |",
          "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |"]
    for row in rows:
        v = row["variants"]["full"]
        rr = row["variants"]["reached"]
        L.append(
            f"| {row['project']}/{row['config']} | {row['typescript']} | {v['references']['truth_dep']} | "
            f"{v['references']['bound']} | {v['references']['unbound']} | {v['references']['wrong']} | "
            f"{v['declarations']['equal']}/{v['declarations']['truth']} | "
            f"{row['baseline']['cpu_s']:.2f} | {row['baseline']['dependency_cpu_s']:.2f} | "
            f"{v['client']['cpu_s']:.2f} | {v['client']['interface_parse_cpu_s']:.2f} | "
            f"{_kib(v['client']['artifact_bytes'])}/{_kib(rr['client']['artifact_bytes'])} | "
            f"{_kib(row['baseline']['dependency_bytes_read'])} | "
            f"{v['audit']['dependency_opened'] + rr['audit']['dependency_opened']} |")
    for v in ("full", "reached"):
        wrong = [[row["project"], *e] for row in rows for e in row["variants"][v]["wrong_examples"]][:5]
        unb = [[row["project"], *e] for row in rows for e in row["variants"][v]["unbound_examples"]][:5]
        if wrong:
            L += ["", f"Wrong examples, {v} bundle (consumer, file, line, col, len, truth, client):", ""]
            L += [f"- `{e}`" for e in wrong]
        if unb:
            L += ["", f"Unbound examples, {v} bundle (consumer, file, line, col, len, truth, client):", ""]
            L += [f"- `{e}`" for e in unb]
    unb_r = {f"{row['project']}/{row['config']}": row["variants"]["reached"]["references"]["unbound"]
             for row in rows if row["variants"]["reached"]["references"]["unbound"]}
    if unb_r:
        L += ["", "**Reached-only pruning is unsafe.** Pruning a release to the files reachable from "
              "its entry points saves little (bytes above) and breaks consumers that deep-import "
              "a non-entry file, which node10 resolution allows for packages without an exports "
              f"map: {sum(unb_r.values())} references unbound in {', '.join(sorted(unb_r))} "
              "(e.g. `validator/lib/isLatLong`, typed by `@types/validator/lib/*.d.ts`). The full "
              "bundle is the candidate; pruning is only sound for packages whose exports map "
              "closes the subpath set."]
    ts6 = [row for row in rows if row["typescript"].startswith("6.")]
    if ts6:
        L += ["", "**TypeScript 6.0 configurations** include no `@types` package automatically "
              "(its default `types` is empty), so their dependency-reference counts are lower "
              "(e.g. ioredis 6.0: "
              + ", ".join(f"{r['config']} {r['variants']['full']['references']['truth_dep']}"
                          for r in rows if r["project"] == "ioredis")
              + "). Truth and client agree on this; it is the compiler's behaviour, not the interface's."]
    L += ["",
          f"**What this shows.** With the full bundle, {f['references']['bound']} of "
          f"{f['references']['truth_dep']} dependency references bind exactly as with the real "
          f"install tree ({f['references']['wrong']} wrong, {f['references']['unbound']} unbound), "
          f"with {s['dependency_files_opened']} dependency files opened. The bundles do not make "
          f"the client cheaper by themselves: client CPU median {f['client']['cpu_s_median']:.2f} s vs "
          f"baseline {b['cpu_s_median']:.2f} s, because the checker still parses and binds the "
          f"declaration text it reaches ({f['client']['parse_cpu_s_median']:.2f} s median, incl. "
          f"zstd/JSON decoding) where the baseline parses node_modules "
          f"({b['dependency_cpu_s_median']:.2f} s). The gain is bytes (median "
          f"{_kib(f['client']['artifact_bytes_median'])} KiB fetched vs "
          f"{_kib(b['dependency_bytes_read_median'])} KiB of node_modules type inputs read, and "
          "no tarball or install) and never touching registry artifacts.",
          "",
          "**Non-parsing form (proposed, unmeasured).** tsc cannot load a pre-bound symbol "
          "table, so a non-parsing client needs a modified checker. The proposal: per release, "
          "the producer publishes the *bound* interface (exported symbol table with resolved "
          "declaration types as serialized type nodes, keyed by `file::chain`), and per "
          "(TS version, lib set, ambient packages) a global merge table (declaration-merged "
          "globals of lib + @types/node). A client checker would materialize symbols lazily from "
          "those tables instead of parsing. The lower bound on such a client is its own-file "
          "cost: client CPU minus the interface column (and minus lib parse+bind, "
          f"{b['lib_cpu_s_median']:.2f} s median, if lib is also served as a merge table).",
          "",
          "**Caveats.** lib.*.d.ts is the compiler's toolchain and is parsed by both sides "
          "(allowed, reported separately). The client materializes every release of 00's "
          "lockfile-derived install plan (its roots policy), as the baseline install does. "
          "Consumer sources come from GitHub tarballs pinned by sha256 on first fetch. "
          "Timings are single runs on a shared machine."]
    return "\n".join(L)
