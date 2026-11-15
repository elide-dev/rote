"""The evolution sequence: transitions with expected refusals, and snapshot points.

The same sequence runs on fixtures (`make check`) and on 00's real units
(`make run`). Packages are split into sets chosen by the caller:
  H   half of the packages, upgraded first by the new producer
  H1  part of H whose deprecation annotation is backfilled first
  A   a package withdrawn for hazardous data
  B   a package whose v2 variant is withdrawn for a correctness reason

  release 0  publish v1 for every unit (batches)                           -> S1 launch
  release 1  publish v2 (no layers) for H; backfill annotations for H1      -> S2 mixed
  release 2  v2 with annotation + bindings for every unit (new resolver)    -> S3 dual
             withdraw A (hazardous-data); withdraw B's v2 (correctness)     -> S4 withdrawals
             try to retire decl@1 inside its window (must be refused)
             roll back: withdraw every v2 variant (correctness)             -> S5 rollback
  release 3  republish fixed v2 for every unit; A must be refused (late replay);
             replay the previous transition (must be a duplicate)
  release 4  retire decl@1 (window over)                                    -> S6 retired
  release 5  rehash active variants to blake2b-256; retire sha256           -> S7 rehashed

Each snapshot maps packages to the categories used by the expectation table.
"""

from .deploy import Transition


def batches(items, size):
    items = list(items)
    for i in range(0, len(items), size):
        yield items[i:i + size]


def evolution(units, prod, inv, sets, batch=100):
    H, H1, A, B = set(sets["H"]), set(sets["H1"]), sets["A"], sets["B"]
    labels = sorted(units)
    pkg = {lab: units[lab].pkg for lab in labels}
    seq = 0

    def tr(label, ops):
        nonlocal seq
        seq += 1
        return Transition(f"t{seq:03d}", ops, label)

    def cats(mapping, default="normal"):
        return {p: mapping.get(p, default) for p in sorted(set(pkg.values()))}

    # release 0 -------------------------------------------------------------
    for i, chunk in enumerate(batches(labels, batch)):
        ops = [("publish", *prod.v1(units[lab], release=0)) for lab in chunk]
        yield "transition", tr(f"publish v1 batch {i + 1}", ops), []
    yield "snapshot", "S1", cats({})

    # release 1 -------------------------------------------------------------
    v2 = {}
    yield "transition", tr("release 1", [("release", 1)]), []
    upgraded = [lab for lab in labels if pkg[lab] in H]
    for i, chunk in enumerate(batches(upgraded, batch)):
        ops = []
        for lab in chunk:
            v, objs = prod.v2(units[lab], 1, annotation=False, bindings=False)
            v2[lab] = v.vid
            ops.append(("publish", v, objs))
        yield "transition", tr(f"publish v2 (no layers) batch {i + 1}", ops), []
    first = [lab for lab in upgraded if pkg[lab] in H1]
    for i, chunk in enumerate(batches(first, batch)):
        ops = []
        for lab in chunk:
            v, objs = prod.v2(units[lab], 1, annotation=True, bindings=False)
            ops.append(("publish", v, objs, v2[lab]))
            v2[lab] = v.vid
        yield "transition", tr(f"backfill deprecation annotation batch {i + 1}", ops), []
    yield "snapshot", "S2", cats({p: ("v2-annot" if p in H1 else "v2-no-annot") for p in H},
                                 default="old-producer")

    # release 2 -------------------------------------------------------------
    yield "transition", tr("release 2", [("release", 2)]), []
    for i, chunk in enumerate(batches(labels, batch)):
        ops = []
        for lab in chunk:
            v, objs = prod.v2(units[lab], 2, annotation=True, bindings=True)
            ops.append(("publish", v, objs, v2.get(lab)))
            v2[lab] = v.vid
        yield "transition", tr(f"v2 + annotation + bindings batch {i + 1}", ops), []
    yield "snapshot", "S3", cats({})
    yield "transition", tr("withdraw A (hazardous-data)",
                           [("withdraw-package", A, "hazardous-data")]), []
    yield "transition", tr("withdraw B v2 (correctness)",
                           [("withdraw-variant", v2[lab], "correctness")
                            for lab in labels if pkg[lab] == B]), []
    yield "snapshot", "S4", cats({A: "withdrawn-hazard", B: "v2-withdrawn"})
    yield "transition", tr("retire decl@1 inside its window", [("retire", "spec:rust.decl@1")]), \
        [("retire", "support-window")]
    yield "transition", tr("rollback: withdraw every v2 (correctness)",
                           [("withdraw-variant", v2[lab], "correctness") for lab in labels]), []
    yield "snapshot", "S5", cats({A: "withdrawn-hazard"})

    # release 3 -------------------------------------------------------------
    yield "transition", tr("release 3", [("release", 3)]), []
    last = None
    for i, chunk in enumerate(batches(labels, batch)):
        ops, refused = [], []
        for lab in chunk:
            v, objs = prod.v2(units[lab], 3, annotation=True, bindings=True)
            ops.append(("publish", v, objs))
            if pkg[lab] == A:
                refused.append(("publish", "withdrawn"))
            else:
                v2[lab] = v.vid
        last = tr(f"republish fixed v2 batch {i + 1}", ops)
        yield "transition", last, refused
    yield "transition", last, "duplicate"

    # release 4 -------------------------------------------------------------
    yield "transition", tr("release 4", [("release", 4)]), []
    yield "transition", tr("retire decl@1", [("retire", "spec:rust.decl@1")]), []
    yield "snapshot", "S6", cats({A: "withdrawn-hazard"})

    # release 5 -------------------------------------------------------------
    yield "transition", tr("release 5", [("release", 5)]), []
    live = [lab for lab in labels if pkg[lab] != A]
    for i, chunk in enumerate(batches(live, batch)):
        ops = []
        for lab in chunk:
            v, objs = prod.rehash(inv.variants[v2[lab]], "blake2b-256", 5, inv.store)
            ops.append(("publish", v, objs))
        yield "transition", tr(f"rehash to blake2b-256 batch {i + 1}", ops), []
    yield "transition", tr("retire sha256", [("retire", "alg:sha256")]), []
    yield "snapshot", "S7", cats({A: "withdrawn-hazard"})
