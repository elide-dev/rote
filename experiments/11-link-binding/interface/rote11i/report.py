"""Run every selected ecosystem and write results/<utc>-<commit>/.

Common summary schema each ecosystem's run() returns under "summary"
(sums over configurations unless named *_median):

  route                      one line
  configs                    number of consumer configurations compared
  declarations               {truth, equal, missing, extra}
  references                 {truth_dep, bound, bound_no_item, unbound, wrong,
                              bound_fraction}           # into dependencies
  client                     {cpu_s_median, wall_s_median, artifact_bytes_median,
                              parse_cpu_s_median (interface text parsed, or null)}
  baseline                   {cpu_s_median, wall_s_median, dependency_cpu_s_median}
  producer                   {releases, cpu_s_total, per_release_cpu_s_median,
                              artifact_bytes_total}
  dependency_files_opened    sum over client runs (must be 0)
  dependency_files_probed    stat-family events under dependency roots (must be 0)
"""

import datetime
import importlib
import json
import os
import platform
import subprocess
import traceback

from . import harness, paths

THRESHOLDS = None


def _thresholds():
    import tomllib
    return tomllib.loads(paths.CONFIG.read_text())["thresholds"]


def _git(*args):
    try:
        return subprocess.run(["git", "-C", str(paths.REPO), *args], capture_output=True,
                              text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return None


def environment():
    status = _git("status", "--porcelain")
    return {
        "commit": _git("rev-parse", "HEAD"),
        "dirty": bool(status),
        "platform": platform.platform(),
        "machine": platform.machine(),
        "cpu_count": os.cpu_count(),
        "python": platform.python_version(),
        "config": paths.rel(paths.CONFIG),
        "contract": "interface-v1 (draft, UNSCORED)",
        "started": datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds"),
    }


def run(ecos):
    env = environment()
    stamp = datetime.datetime.now(datetime.UTC).strftime("%Y%m%dT%H%M%SZ")
    out = paths.RESULTS / f"{stamp}-{(env['commit'] or 'nogit')[:8]}"
    out.mkdir(parents=True, exist_ok=False)
    failures = []
    for eco in ecos:
        mod = importlib.import_module(f"rote11i.{eco}")
        print(f"== run {eco}", flush=True)
        try:
            res = mod.run(out)
        except Exception:  # recorded, then the run fails after writing what it has
            failures.append(eco)
            (out / f"{eco}.error.txt").write_text(traceback.format_exc())
            traceback.print_exc()
            continue
        harness.write_json(out / f"{eco}.json", res)
    env["finished"] = datetime.datetime.now(datetime.UTC).isoformat(timespec="seconds")
    harness.write_json(out / "environment.json", env)
    render(out)
    print(f"results: {paths.rel(out)}", flush=True)
    if failures:
        raise SystemExit(f"ecosystem run failed: {', '.join(failures)} (see *.error.txt)")
    return 0


def _fmt(x, digits=3):
    if x is None:
        return "unmeasured"
    if isinstance(x, float):
        if x.is_integer() and abs(x) >= 1000:  # byte counts (medians of even counts)
            return str(int(x))
        return f"{x:.{digits}f}"
    return str(x)


def gate(eco, s, th):
    refs = s.get("references", {})
    decl = s.get("declarations", {})
    bound_min = th["bound_dependency_references_min"][eco]
    decl_eq = (decl.get("equal", 0) / decl["truth"]) if decl.get("truth") else None
    checks = {
        "dependency_files_opened == 0": (s.get("dependency_files_opened") == 0
                                         and s.get("dependency_files_probed") == 0),
        "wrong_references == 0": refs.get("wrong") == 0,
        f"declaration equality >= {th['declaration_equality_min']}":
            decl_eq is not None and decl_eq >= th["declaration_equality_min"],
        f"bound dependency references >= {bound_min}":
            refs.get("bound_fraction") is not None and refs["bound_fraction"] >= bound_min,
    }
    return checks


def render(out_dir=None):
    if out_dir is None:
        runs = sorted(p for p in paths.RESULTS.iterdir() if p.is_dir())
        out_dir = runs[-1]
    from pathlib import Path
    out_dir = Path(out_dir)
    th = _thresholds()
    env = harness.read_json(out_dir / "environment.json") if (out_dir / "environment.json").exists() else {}
    results = {}
    for eco in paths.ECOSYSTEMS:
        p = out_dir / f"{eco}.json"
        if p.exists():
            results[eco] = harness.read_json(p)
    summary = {"environment": env, "thresholds": th, "ecosystems": {}}
    lines = ["# Experiment 11 — analyzer-consumable interface proof (risk 0)", "",
             f"Contract `interface-v1` (**draft; this run is UNSCORED**). "
             f"Commit `{(env.get('commit') or '?')[:12]}`{' (dirty tree)' if env.get('dirty') else ''}, "
             f"{env.get('platform', '?')}, {env.get('cpu_count', '?')} CPUs.", ""]
    head = ("| | " + " | ".join(results) + " |\n| --- |" + " ---: |" * len(results))
    rows = []

    def row(name, fn):
        rows.append(f"| {name} | " + " | ".join(_fmt(fn(r["summary"])) for r in results.values()) + " |")

    row("route", lambda s: s.get("route"))
    row("configurations", lambda s: s.get("configs"))
    row("own declarations: truth / equal",
        lambda s: f"{s['declarations'].get('truth')} / {s['declarations'].get('equal')}")
    row("dependency references (truth)", lambda s: s["references"].get("truth_dep"))
    row("bound", lambda s: s["references"].get("bound"))
    row("bound, target not in producer table", lambda s: s["references"].get("bound_no_item"))
    row("unbound", lambda s: s["references"].get("unbound"))
    row("**wrong** (must be 0)", lambda s: s["references"].get("wrong"))
    row("bound fraction", lambda s: s["references"].get("bound_fraction"))
    row("client CPU s (median)", lambda s: s["client"].get("cpu_s_median"))
    row("client wall s (median)", lambda s: s["client"].get("wall_s_median"))
    row("interface text parsed, CPU s (median)", lambda s: s["client"].get("parse_cpu_s_median"))
    row("baseline CPU s (median)", lambda s: s["baseline"].get("cpu_s_median"))
    row("baseline dependency CPU s (median)", lambda s: s["baseline"].get("dependency_cpu_s_median"))
    row("interface bytes fetched (median)", lambda s: s["client"].get("artifact_bytes_median"))
    row("producer releases", lambda s: s["producer"].get("releases"))
    row("producer CPU s per release (median)", lambda s: s["producer"].get("per_release_cpu_s_median"))
    row("**dependency files opened** (must be 0)", lambda s: s.get("dependency_files_opened"))
    row("dependency paths probed (must be 0)", lambda s: s.get("dependency_files_probed"))
    lines += [head, *rows, ""]
    lines += ["## Proposed gates (draft)", ""]
    for eco, r in results.items():
        checks = gate(eco, r["summary"], th)
        summary["ecosystems"][eco] = {"summary": r["summary"], "gate": checks}
        lines.append(f"- **{eco}**: " + "; ".join(
            f"{name}: {'pass' if ok else 'FAIL'}" for name, ok in checks.items()))
    lines.append("")
    for eco, r in results.items():
        lines += [r.get("markdown", "").rstrip(), ""]
    for eco in paths.ECOSYSTEMS:
        err = out_dir / f"{eco}.error.txt"
        if err.exists():
            lines += [f"## {eco}: run failed", "", "```", err.read_text()[-3000:], "```", ""]
    harness.write_json(out_dir / "summary.json", summary)
    (out_dir / "report.md").write_text("\n".join(lines))
    return out_dir
