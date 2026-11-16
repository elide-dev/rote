"""The consumer's own references, from 11's interface proof (`11-link-binding/interface`).

There a consumer indexed its own code against producer-published interface
artifacts only (JVM: javac + 00's RoteIndex over ABI stub jars; 0 dependency
files opened) and, separately, against the real dependencies (ground truth).
Both indexes are kept on disk for the JVM (`build/jvm/{truth,client}/<project>
/<config>/.../index.json`); they are read here with 11/interface's own
`targets()` and `load_config()` (imported read-only).

For a query target `<jar unit key>|sym|kind`, the own-code answer is every
position whose client target is `(release of that jar, sym, kind)`, and the
truth is the same over the truth index. TypeScript and Rust own-code indexes
are not retained by 11/interface (its run deletes the per-reference outputs
after comparing), so their own-code part is reported unmeasured.
"""

import os
import sys
from collections import Counter

from . import common

IFACE = common.EXP11 / "interface"


def _jvm_mod():
    sys.dont_write_bytecode = True
    if str(IFACE) not in sys.path:
        sys.path.insert(0, str(IFACE))
    from rote11i import jvm as ij
    return ij


def jvm_runs():
    base = IFACE / "build" / "jvm" / "truth"
    return sorted(f"{p.parent.name}/{p.name}" for p in base.glob("*/*")
                  if (p / "index.json").is_file()) if base.is_dir() else []


def jvm_own(run):
    """{(release, sym, kind): (truth Counter of positions, client Counter of positions)}."""
    ij = _jvm_mod()
    project, config = run.split("/")
    projects, _ = ij.corpus()
    p = next(x for x in projects if x["id"] == project)
    cfg = ij.load_config(p, config)
    tmap = {os.path.realpath(j["file"]): j["release"] for j in cfg["jars"]}
    cache = IFACE / "build" / "jvm" / "client" / project / config / "cache"
    cmap = {os.path.realpath(cache / ij.stub_name(j["release"])): j["release"] for j in cfg["jars"]}
    t_occ, _ = ij.targets(IFACE / "build" / "jvm" / "truth" / project / config / "index.json", tmap)
    c_occ, _ = ij.targets(IFACE / "build" / "jvm" / "client" / project / config / "out" /
                          "index.json", cmap)
    out = {}
    for occ, side in ((t_occ, 0), (c_occ, 1)):
        for pos, ts in occ.items():
            for t in ts:
                out.setdefault(tuple(t), (Counter(), Counter()))[side][pos] += 1
    return out


def answer(index, release, t):
    """(equal, wrong, missed, truth) occurrence counts for one target."""
    sym, _, kind = t.partition("|")[2].rpartition("|")
    tc, cc = index.get((release, sym, kind), (Counter(), Counter()))
    eq = sum((tc & cc).values())
    return {"truth": sum(tc.values()), "equal": eq, "wrong": sum((cc - tc).values()),
            "missed": sum((tc - cc).values())}
