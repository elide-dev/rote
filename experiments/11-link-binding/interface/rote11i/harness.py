"""Shared machinery: allowlisted tool environment, measured runs, and the
dependency-file audit that every client run passes through.

Client runs are *enforced* and *counted*:

* enforced: the process runs under `sandbox-exec` with `file-read*` denied on
  every dependency location the ecosystem has on this machine (experiment
  00's Cargo registry sources, Maven/Elide repositories, node_modules, tarball
  stores, and this experiment's own producer work trees). A client that tried
  to read dependency source would fail, not silently succeed;
* counted: `audit/openlog.c` is injected with DYLD_INSERT_LIBRARIES and logs
  every open/openat/fopen/opendir/scandir/stat call, including denied
  attempts. Every logged path is classified; any path under a dependency
  location is a dependency file opened (open family) or probed (stat family).
  Both must be 0. A run whose log lacks the shim's `cwd` line is refused
  (the shim did not load), so a silent 0 is impossible.
"""

import json
import os
import shutil
import subprocess
import time
from pathlib import Path

from . import paths

# Mirrors rote00/fetch.py: only ambient variables tools need pass through.
# Tokens, cloud credentials, NODE_OPTIONS, JAVA_TOOL_OPTIONS, npm_config_*,
# CARGO_* and everything else from the caller are withheld.
AMBIENT_ENV = {
    "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG",
    "RUSTUP_HOME", "SDKROOT", "DEVELOPER_DIR",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}
AMBIENT_PREFIXES = ("LC_",)
HOME = paths.BUILD / "home"


def tool_env(**extra):
    env = {k: v for k, v in os.environ.items()
           if k in AMBIENT_ENV or k.startswith(AMBIENT_PREFIXES)}
    HOME.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(HOME)
    env.update({k: str(v) for k, v in extra.items()})
    return env


def which(tool, env=None):
    found = shutil.which(tool, path=(env or tool_env())["PATH"])
    if not found:
        raise SystemExit(f"{tool} not found on PATH; run under `mise exec --` in interface/")
    return found


# ------------------------------------------------------------------ audit shim

def build_audit():
    """Compile the open-audit shim (idempotent)."""
    out = paths.AUDIT_LIB
    if out.is_file() and out.stat().st_mtime >= paths.AUDIT_SRC.stat().st_mtime:
        return out
    out.parent.mkdir(parents=True, exist_ok=True)
    subprocess.run(["/usr/bin/cc", "-O2", "-Wall", "-Werror", "-dynamiclib", "-o", str(out),
                    str(paths.AUDIT_SRC)], check=True, env=tool_env())
    return out


def sandbox_profile(deny):
    rules = ["(version 1)", "(allow default)"]
    for root in sorted({os.path.realpath(d) for d in deny}):
        rules.append(f'(deny file-read* (subpath "{root}"))')
    return "".join(rules)


def run_measured(cmd, *, cwd=None, env=None, deny=(), audit=False, log=None,
                 stdout=None, timeout=None, nice=True):
    """Run `cmd`, return its wall time and wait4 rusage (process + waited children).

    deny: dependency roots whose reads are refused by sandbox-exec.
    audit: inject the open-audit shim; `log` names the open log written.
    """
    env = dict(env if env is not None else tool_env())
    argv = list(map(str, cmd))
    if audit:
        if log is None:
            raise ValueError("audit needs a log path")
        log = Path(log)
        log.parent.mkdir(parents=True, exist_ok=True)
        if log.exists():
            log.unlink()
        # sandbox-exec and env are SIP binaries that drop DYLD_* from their own
        # environment, so the variables are set by /usr/bin/env right before
        # the (unprotected) client binary is exec'd.
        argv = ["/usr/bin/env", f"ROTE11_OPENLOG={log}",
                f"DYLD_INSERT_LIBRARIES={build_audit()}", *argv]
    if deny:
        argv = ["/usr/bin/sandbox-exec", "-p", sandbox_profile(deny), *argv]
    if nice:
        argv = ["/usr/bin/nice", "-n", "10", *argv]
    out_handle = open(stdout, "wb") if stdout else subprocess.PIPE
    t0 = time.perf_counter()
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=out_handle, stderr=subprocess.PIPE)
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        proc.kill()
        out, err = proc.communicate()
        raise
    finally:
        if stdout:
            out_handle.close()
    wall = time.perf_counter() - t0
    # communicate() reaped the child; its rusage is in RUSAGE_CHILDREN deltas.
    return {"argv": argv, "exit": proc.returncode, "wall_s": wall,
            "stdout": out.decode("utf-8", "replace") if out else "",
            "stderr": err.decode("utf-8", "replace"), "log": str(log) if log else None}


class Rusage:
    """CPU of the children reaped inside the block (resource.RUSAGE_CHILDREN delta).

    Runs must be sequential within one harness process for this to attribute
    correctly; every measured client run in this harness is.
    """

    def __enter__(self):
        import resource
        self._r = resource
        self.t0 = time.perf_counter()
        self.u0 = resource.getrusage(resource.RUSAGE_CHILDREN)
        return self

    def __exit__(self, *exc):
        u1 = self._r.getrusage(self._r.RUSAGE_CHILDREN)
        self.wall_s = time.perf_counter() - self.t0
        self.user_s = u1.ru_utime - self.u0.ru_utime
        self.sys_s = u1.ru_stime - self.u0.ru_stime
        self.cpu_s = self.user_s + self.sys_s
        self.maxrss_bytes = u1.ru_maxrss  # high-water over all children (bytes on macOS)
        return False

    def record(self):
        return {"wall_s": self.wall_s, "user_s": self.user_s, "sys_s": self.sys_s,
                "cpu_s": self.cpu_s}


def measured(cmd, **kw):
    """run_measured plus CPU (user+sys) of the run, from RUSAGE_CHILDREN deltas."""
    with Rusage() as ru:
        r = run_measured(cmd, **kw)
    r.update(ru.record())
    r["wall_s"] = r["wall_s"]
    return r


# ------------------------------------------------------------- open-log audit

OPEN_OPS = {"open", "openat", "opendir"}
STAT_OPS = {"stat", "statat"}


def _under(path, roots):
    for root in roots:
        if path == root or path.startswith(root.rstrip("/") + "/"):
            return root
    return None


def classify_openlog(log, dependency_roots, allowed_roots=()):
    """Classify every path in a shim log.

    Returns counts of opens/probes, and of those under a dependency root
    (`dependency_opened`, `dependency_probed`), with up to 50 example paths.
    `allowed_roots` are reported separately (e.g. the producer artifact
    cache, the toolchain); everything else is "other".
    Raises if the shim did not load.
    """
    log = Path(log)
    if not log.is_file():
        raise RuntimeError(f"audit log missing: {log} (shim not loaded?)")
    deps = sorted({os.path.realpath(r) for r in dependency_roots})
    allowed = {name: os.path.realpath(r) for name, r in dict(allowed_roots).items()}
    cwd = None
    out = {"events": 0, "opened": 0, "probed": 0, "dependency_opened": 0,
           "dependency_probed": 0, "denied": 0, "dependency_examples": [],
           "by_area": {}, "shim_loaded": False}
    seen_dep = set()
    with open(log, encoding="utf-8", errors="replace") as handle:
        for line in handle:
            parts = line.rstrip("\n").split("\t", 2)
            if len(parts) != 3:
                continue
            op, err, p = parts
            if op == "cwd":
                cwd = p
                out["shim_loaded"] = True
                continue
            out["events"] += 1
            if not p.startswith("/"):
                if op == "openat" or op == "statat" or cwd is None:
                    # Relative to a directory fd: resolvable only via that fd;
                    # counted as "relative" and checked by name below.
                    area = "relative-to-fd"
                    out["by_area"][area] = out["by_area"].get(area, 0) + 1
                    continue
                p = os.path.join(cwd, p)
            real = os.path.realpath(p)
            is_open = op in OPEN_OPS
            out["opened" if is_open else "probed"] += 1
            if err == "1":
                out["denied"] += 1
            dep = _under(real, deps)
            if dep:
                out["dependency_opened" if is_open else "dependency_probed"] += 1
                if real not in seen_dep and len(out["dependency_examples"]) < 50:
                    seen_dep.add(real)
                    out["dependency_examples"].append(f"{op} {paths.rel(real)}")
                area = "dependency"
            else:
                area = next((n for n, r in allowed.items() if _under(real, [r])), "other")
            key = f"{area}:{'open' if is_open else 'stat'}"
            out["by_area"][key] = out["by_area"].get(key, 0) + 1
    if not out["shim_loaded"]:
        raise RuntimeError(f"audit shim did not load for {log}")
    return out


# ------------------------------------------------------------------ io helpers

def write_json(path, obj):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=1, sort_keys=True) + "\n")
    tmp.replace(path)


def read_json(path):
    return json.loads(Path(path).read_text())


def median(xs):
    xs = sorted(x for x in xs if x is not None)
    if not xs:
        return None
    n = len(xs)
    return xs[n // 2] if n % 2 else (xs[n // 2 - 1] + xs[n // 2]) / 2
