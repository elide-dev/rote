"""Real-workload transition sequences and queries over workload-v1 (seeded).

Every transition uses real units, real reference graphs and real configurations
from experiment 00. What is *simulated* is the order and grouping of events:
the admission order, which packages are withdrawn, and when a capability
arrives. Version bumps between consecutive published releases are not in 00's
corpus, so `run` measures dependency refreshes between 00's real
configurations of one project instead (feature and target changes, FLOW-8).
The fixtures in tests/ cover version bumps.

campaign      setup (resolver-unit-v1, refs-v1, every view) -> admission
              batches in random order (late targets resolve) -> resolver
              upgrade to resolve-decl-v2 -> dependency refresh of each
              multi-configuration project's live view, config by config ->
              withdrawals (highest cross-unit fan-in first, then random) ->
              stale completion + late admission of a withdrawn unit -> purge
              -> late replay of purged content -> duplicate delivery
backfill      setup without a references recipe -> admit all base facets ->
              install refs-v1 -> references backfill in batches; one batch is
              not delivered to the incremental consumers (interruption), so
              the next one must reconcile
"""

import random
from collections import Counter, defaultdict

from .derive import Query, build_clean
from .model import (BASE_FACETS, REFS, REFS_RECIPE, RESOLVER_DECL, RESOLVER_UNIT, ChangeSet,
                    Inventory, segment)

ALL_FACETS = BASE_FACETS | {REFS}


def live_views(views):
    by_project = defaultdict(list)
    for v in sorted(views):
        project, _, config = v.partition("/")
        by_project[project].append(v)
    return {p: vs for p, vs in by_project.items() if len(vs) > 1}


def full_oracle(units, views):
    inv = Inventory()
    ops = [("capability", "resolver", RESOLVER_DECL), ("capability", "references", REFS_RECIPE)]
    ops += [("view", v, tuple(ks)) for v, ks in views.items()]
    ops += [("admit", u, ALL_FACETS) for u in units.values()]
    inv.apply(ChangeSet("oracle", 0, ops))
    return build_clean(inv, [])[0]


def make_queries(units, views, qcfg, seed):
    """Per view: declaration, prefix, refs-to-unit and refs-to-declaration queries."""
    rng = random.Random(seed)
    lives = live_views(views)
    all_views = dict(views)
    for project, vs in lives.items():
        all_views[f"{project}/live"] = sorted({k for v in vs for k in views[v]})
    d = full_oracle(units, views)
    # cross-unit declaration targets: (D, dkey) -> number of distinct source units
    decl_fanin = Counter()
    for D, m in d.refs_to.items():
        for k, entries in m.items():
            if k == D:
                continue
            for sub, _, _ in entries:
                if sub.startswith("decl:"):
                    decl_fanin[(D, sub[5:])] += 1
    queries = []
    for v in sorted(all_views):
        keys = [k for k in all_views[v] if k in units]
        if not keys:
            continue
        kset = set(keys)
        decls = sorted((units[k].crate, dk) for k in keys for dk in units[k].decls)
        for i, args in enumerate(rng.sample(decls, min(qcfg["decl_per_view"], len(decls)))):
            queries.append(Query(f"{v}:decl:{i}", v, "decl", args))
        segs = sorted({segment(ek) for k in keys for ek in units[k].exports})
        for i in range(min(qcfg["prefix_per_view"], len(segs))):
            s = rng.choice(segs)
            n = rng.randint(qcfg["prefix_min_len"], qcfg["prefix_max_len"])
            queries.append(Query(f"{v}:prefix:{i}", v, "prefix", (s[:n],)))
        referenced = sorted({D for (D, _) in decl_fanin if D in kset})
        targets = rng.sample(referenced, min(len(referenced), qcfg["refs_unit_per_view"] // 2 + 1))
        targets += rng.sample(sorted(kset), min(len(kset), qcfg["refs_unit_per_view"] - len(targets)))
        for i, D in enumerate(targets):
            queries.append(Query(f"{v}:refs-unit:{i}", v, "refs-unit", (D,)))
        cands = sorted(t for t in decl_fanin if t[0] in kset)
        for i, (D, dk) in enumerate(rng.sample(cands, min(qcfg["refs_decl_per_view"], len(cands)))):
            queries.append(Query(f"{v}:refs-decl:{i}", v, "refs-decl", (D, dk)))
    return queries, all_views, lives


def package_fanin(units, d):
    """Distinct other units whose references bind into each package."""
    out = defaultdict(set)
    for D, m in d.refs_to.items():
        for k in m:
            if units[k].pkg != units[D].pkg:
                out[units[D].pkg].add(k)
    return {p: len(s) for p, s in out.items()}


def campaign(units, views, all_views, lives, scfg, seed):
    rng = random.Random(seed)
    trans = []

    def add(label, ops):
        trans.append(ChangeSet(f"campaign/{len(trans)}", len(trans), ops, label=label))

    setup = [("capability", "resolver", RESOLVER_UNIT), ("capability", "references", REFS_RECIPE)]
    for v in sorted(all_views):
        if v.endswith("/live"):
            project = v[:-5]
            setup.append(("view", v, tuple(views[lives[project][0]])))
        else:
            setup.append(("view", v, tuple(views[v])))
    add("setup", setup)
    order = sorted(units)
    rng.shuffle(order)
    n = scfg["admission_batches"]
    for i in range(n):
        batch = order[i * len(order) // n:(i + 1) * len(order) // n]
        add(f"admit batch {i + 1}/{n} ({len(batch)} units)",
            [("admit", units[k], ALL_FACETS if units[k].groups is not None else BASE_FACETS) for k in batch])
    add("resolver upgrade unit-v1 -> decl-v2", [("capability", "resolver", RESOLVER_DECL)])
    for project, vs in sorted(lives.items()):
        for a, b in zip(vs, vs[1:]):
            add(f"refresh {project}: {a.split('/')[1]} -> {b.split('/')[1]}",
                [("view", f"{project}/live", tuple(views[b]))])
    d = full_oracle(units, views)
    fanin = package_fanin(units, d)
    pkgs = sorted({u.pkg for u in units.values()})
    top = sorted(fanin, key=lambda p: (-fanin[p], p))[:scfg["withdraw_top_fanin"]]
    rest = [p for p in pkgs if p not in top]
    withdrawn = top + rng.sample(rest, scfg["withdraw_random"])
    for p in withdrawn:
        add(f"withdraw {p.split('#')[0]} (fan-in {fanin.get(p, 0)})", [("withdraw", p)])
    victim = withdrawn[0]
    vkeys = sorted(k for k, u in units.items() if u.pkg == victim)
    add(f"stale completion + late admission for {victim.split('#')[0]}",
        [("facet", vkeys[0], REFS), ("admit", units[vkeys[0]], ALL_FACETS)])
    add(f"purge {victim.split('#')[0]}", [("purge", victim)])
    add(f"late replay of purged {victim.split('#')[0]}", [("admit", units[k], ALL_FACETS) for k in vkeys])
    dup = trans[1]
    trans.append(ChangeSet(dup.id, dup.predecessor, dup.ops, label="duplicate delivery of admit batch 1"))
    return trans


def backfill(units, views, all_views, lives, scfg, seed):
    rng = random.Random(seed + 1)
    trans = []

    def add(label, ops):
        trans.append(ChangeSet(f"backfill/{len(trans)}", len(trans), ops, label=label))

    setup = [("capability", "resolver", RESOLVER_DECL)]
    for v in sorted(all_views):
        setup.append(("view", v, tuple(views[lives[v[:-5]][-1]] if v.endswith("/live") else views[v])))
    add("setup (no references recipe)", setup)
    add("admit all units, base facets", [("admit", u, BASE_FACETS) for u in units.values()])
    add("install references recipe refs-v1", [("capability", "references", REFS_RECIPE)])
    order = sorted(k for k, u in units.items() if u.groups is not None)
    rng.shuffle(order)
    n = scfg["backfill_batches"]
    for i in range(n):
        batch = order[i * len(order) // n:(i + 1) * len(order) // n]
        add(f"references backfill {i + 1}/{n} ({len(batch)} units)", [("facet", k, REFS) for k in batch])
    interrupted = {trans[3 + scfg["interrupt_batch"]].id}
    return trans, interrupted
