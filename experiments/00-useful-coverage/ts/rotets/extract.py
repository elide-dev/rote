"""Run the local baseline extractor (tools/extract.cjs) cold for every configuration.

Each configuration runs in its own node process over the project's install
tree, with the allowlisted environment. Wall time, rusage and the raw
extractor output are recorded under build/runs/<project>/<config>/.
"""

import json
import resource
import shutil
import subprocess
import sys
import time

from . import manifest, paths, toolchain, toolenv


def request(project, config, out_dir):
    install = json.loads((paths.PROJECTS / project.id / "install.json").read_text())
    pkgs = [{"path": r["path"], "name": r["name"], "version": r["version"], "kind": r["kind"]}
            for r in install["packages"] if r["kind"] in ("registry", "bundled")]
    return {"root": str(paths.PROJECTS / project.id), "tools": str(paths.TOOLS),
            "typescript": config.typescript, "options": config.options_dict,
            "packages": pkgs, "direct": install["roots"], "out": str(out_dir)}


def run_one(project, config, tc):
    out_dir = paths.RUNS / project.id / config.id
    if out_dir.exists():
        shutil.rmtree(out_dir)
    out_dir.mkdir(parents=True)
    req = request(project, config, out_dir)
    (out_dir / "request.json").write_text(json.dumps(req, indent=1, sort_keys=True))
    node = toolenv.which("node")
    cmd = [node, "--max-old-space-size=8192", str(paths.TOOLS / "extract.cjs"),
           str(out_dir / "request.json")]
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    t0 = time.time()
    with open(out_dir / "extract.log", "w") as log:
        proc = subprocess.run(cmd, cwd=paths.HERE, env=toolenv.env(), stdout=log,
                              stderr=subprocess.STDOUT)
    wall = time.time() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    run = {"project": project.id, "config": config.id, "typescript": config.typescript,
           "options": config.options_dict, "exit": proc.returncode, "wall_s": wall,
           "user_s": after.ru_utime - before.ru_utime, "sys_s": after.ru_stime - before.ru_stime,
           "maxrss_bytes": after.ru_maxrss, "toolchain": tc,
           "command": ["node", "--max-old-space-size=8192", "tools/extract.cjs",
                       "request.json"]}
    (out_dir / "run.json").write_text(json.dumps(run, indent=1, sort_keys=True))
    return run


def main(only=None):
    tc = toolchain.require()
    corpus = manifest.load_corpus()
    failed = 0
    for project, config in corpus.runs():
        key = f"{project.id}/{config.id}"
        if only and project.id not in only and key not in only:
            continue
        run = run_one(project, config, tc)
        tail = (paths.RUNS / project.id / config.id / "extract.log").read_text().strip()
        tail = tail.splitlines()[-1] if tail else ""
        status = "ok" if run["exit"] == 0 else f"FAILED (exit {run['exit']})"
        failed += run["exit"] != 0
        print(f"extract {key}: {status} {run['wall_s']:.1f}s wall; {tail}", flush=True)
    if failed:
        print(f"extract: {failed} configuration(s) failed; recorded as failed runs",
              file=sys.stderr)
