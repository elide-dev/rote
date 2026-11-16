"""Per-configuration work, run in worker processes (importable by spawned workers)."""

import os
import time
from collections import Counter

from . import common, jvm, rust, ts

ADAPTERS = {"rust": rust, "jvm": jvm, "ts": ts}

_AUDIT = None


def worker_init():
    try:
        os.nice(5)
    except OSError:
        pass


def run_config(name, client_path):
    """Bind one configuration (client side, audited), then compare with local facts."""
    global _AUDIT
    adapter = ADAPTERS[name]
    if _AUDIT is None:
        _AUDIT = common.Audit([common.BUILD / name])
    opens0, viol0 = _AUDIT.opens, Counter(_AUDIT.violations)
    c0, w0 = time.process_time(), time.perf_counter()
    with _AUDIT:
        client = common.zload(client_path)
        binder = adapter.Binder(client)
        bound = binder.bind_all()
    bind_cpu, bind_wall = time.process_time() - c0, time.perf_counter() - w0
    violations = Counter(_AUDIT.violations)
    violations.subtract(viol0)
    violations = {k: v for k, v in violations.items() if v}
    cid = client["config"]
    local = adapter.local_facts(cid)
    units, set_aside = [], []
    for key, path in sorted(local.items()):
        b = bound.get(key)
        if b is None:
            b = {"release": None, "parts": {}, "unit_cause": "not bound by the client"}
        cmp_ = adapter.compare_unit(b, path)
        if cmp_ is None:
            set_aside.append({"key": key, "release": b.get("release"),
                              "reason": "duplicate install redirected by TypeScript "
                                        "(empty stub facts)"})
            continue
        units.append({"key": key, "release": b.get("release"), "unit_cause": b.get("unit_cause"),
                      "profile": b.get("profile"), "changed": b.get("changed"),
                      "changed_effective": b.get("changed_effective"),
                      "extra": b.get("extra"),
                      "parts": {p: r.to_json() for p, r in cmp_.items()}})
    return {"config": cid, "bind_cpu_s": bind_cpu, "bind_wall_s": bind_wall,
            "client_opens": _AUDIT.opens - opens0, "audit_violations": violations,
            "units": units, "set_aside": set_aside, "binder_stats": getattr(binder, "summary", lambda: {})()}


