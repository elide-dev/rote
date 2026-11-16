"""Closure graphs and the subtree-node Merkle DAG.

A lock-only configuration (any ecosystem) becomes a uniform closure graph:
instances (one per compiled/typed dependency unit) with a release identity, a
condition assignment and slot bindings (slot name -> child instance), plus the
root's slot bindings (the consumer's own direct edges).

Subtree node key (`r13-node-v1`), for instance n:

    key(n) = H("node", release(n), condition(n), sorted[(slot, key(child))])

so two consumers with different locks share every node whose release,
condition and bound dependency subtree are identical. Cycles (npm peer
cycles, JVM POM cycles) are condensed first: a strongly connected component
gets H("scc", sorted member identities with their internal slots by member
identity and external slots by key), and a member's key is
H("member", scc key, member identity). The shard root is not in the key: it
is a deterministic function of (release, condition) in the store and is a row
attribute of the node, so the key does not depend on whether a store has the
release yet.
"""

import hashlib
import json
import sys

from . import common


def _h(*parts):
    return hashlib.sha256(common.cbytes(list(parts))).hexdigest()


# ------------------------------------------------------------------ graphs

def rust_graph(cfg):
    nodes = {}
    for u in cfg["units"]:
        bo = u.get("build_outputs")
        nodes[u["id"]] = {"release": u["release"], "label": u["lib_name"],
                          "condition": {"platform": u["platform"], "host": u["for_host"],
                                        "features": u["features"],
                                        "build_outputs": bo if bo in (None, "miss")
                                        else common.digest(bo, 16)},
                          "slots": [list(s) for s in u["slots"]]}
    return {"nodes": nodes, "root": [list(s) for s in cfg["root_externs"]]}


def jvm_graph(cfg):
    nodes, private = {}, []
    for u in cfg["units"]:
        if u["kind"] == "private":
            private.append(u["coords"])
            continue
        nodes[u["coords"]] = {"release": u.get("identity") or u["coords"],
                              "label": u["coords"].split(":")[1],
                              "condition": {"sha": u["sha"], "release": u["release"],
                                            "mr": u["mr_selected"]},
                              "slots": [[d.rsplit(":", 1)[0], d] for d in u.get("direct") or ()
                                        if d not in private]}
    for n in nodes.values():
        n["slots"] = [s for s in n["slots"] if s[1] in nodes]
    # The consumer's own direct edges are in its build file; here the registry
    # units no other unit depends on stand in for them (they are its roots).
    incoming = {s[1] for n in nodes.values() for s in n["slots"]}
    root = sorted([k.rsplit(":", 1)[0], k] for k in nodes if k not in incoming)
    return {"nodes": nodes, "root": root}


def ts_graph(cfg):
    nodes = {}
    for u in cfg["units"]:
        nodes[u["path"]] = {"release": u["release"], "label": u["name"],
                            "condition": {"profile": cfg["profile"], "typescript": cfg["typescript"],
                                          "documented": u["documented"]},
                            "slots": [list(e) for e in u["externs"]]}
    incoming = {s[1] for n in nodes.values() for s in n["slots"]}
    root = sorted([nodes[k]["label"], k] for k in nodes if k not in incoming)
    return {"nodes": nodes, "root": root, "merge_key": cfg["merge_key"], "env": cfg["env"]}


def lock_graph_npm(lock, lockfile, policy):
    """Sample analysis: npm lock graph (no producer tables): release + resolved lock edges."""
    packages = lock.get("packages") or {}
    paths, _, _ = lockfile.closure(lock, policy)
    sel = set(paths)
    nodes = {}
    for p in paths:
        e = packages[p]
        slots = []
        for field in ("dependencies", "optionalDependencies", "peerDependencies"):
            for name in sorted(e.get(field) or {}):
                t = lockfile.resolve(packages, name, p)
                if t is not None and t in sel:
                    slots.append([name, t])
        nodes[p] = {"release": f"{lockfile.package_name(p, e)}@{e.get('version')}",
                    "label": lockfile.package_name(p, e), "condition": {},
                    "slots": sorted(slots)}
    root = sorted([nodes[p]["label"], p] for p in paths if p.count("node_modules/") == 1
                  and nodes[p]["label"] in _root_names(packages.get("", {}), lockfile, policy))
    return {"nodes": nodes, "root": root}


def _root_names(root, lockfile, policy):
    return set(lockfile.root_names(root, policy))


# ------------------------------------------------------------------ node keys

def _scc(nodes):
    """Tarjan's strongly connected components (iterative). Returns comp id per node."""
    index, low, on, stack, comp = {}, {}, set(), [], {}
    counter = [0]
    ncomp = [0]
    for start in sorted(nodes):
        if start in index:
            continue
        work = [(start, iter(sorted({s[1] for s in nodes[start]["slots"]})))]
        index[start] = low[start] = counter[0]
        counter[0] += 1
        stack.append(start)
        on.add(start)
        while work:
            v, it = work[-1]
            advanced = False
            for w in it:
                if w not in nodes:
                    continue
                if w not in index:
                    index[w] = low[w] = counter[0]
                    counter[0] += 1
                    stack.append(w)
                    on.add(w)
                    work.append((w, iter(sorted({s[1] for s in nodes[w]["slots"]}))))
                    advanced = True
                    break
                if w in on:
                    low[v] = min(low[v], index[w])
            if advanced:
                continue
            work.pop()
            if work:
                low[work[-1][0]] = min(low[work[-1][0]], low[v])
            if low[v] == index[v]:
                while True:
                    w = stack.pop()
                    on.discard(w)
                    comp[w] = ncomp[0]
                    if w == v:
                        break
                ncomp[0] += 1
    return comp


def node_keys(graph):
    """Instance id -> subtree node key (hex), and the number of cyclic components."""
    nodes = graph["nodes"]
    comp = _scc(nodes)
    members = {}
    for n, c in comp.items():
        members.setdefault(c, []).append(n)
    ident = {n: common.canonical([nodes[n]["release"], nodes[n]["condition"]]) for n in nodes}
    keys, cyclic = {}, 0
    sys.setrecursionlimit(max(10000, sys.getrecursionlimit()))
    # Tarjan numbers components in reverse topological order: children first.
    for c in sorted(members):
        ms = members[c]
        self_loop = len(ms) == 1 and any(s[1] == ms[0] for s in nodes[ms[0]]["slots"])
        if len(ms) == 1 and not self_loop:
            n = ms[0]
            slots = sorted((s[0], keys[s[1]]) for s in nodes[n]["slots"] if s[1] in nodes)
            keys[n] = _h("node", nodes[n]["release"], nodes[n]["condition"], slots)
            continue
        cyclic += 1
        inside = set(ms)
        desc = []
        for n in ms:
            slots = sorted((s[0], "member:" + ident[s[1]]) if s[1] in inside else (s[0], keys[s[1]])
                           for s in nodes[n]["slots"] if s[1] in nodes)
            desc.append([ident[n], slots])
        scc_key = _h("scc", sorted(desc))
        for n in ms:
            keys[n] = _h("member", scc_key, ident[n])
    return keys, cyclic


def lock_key(eco, lock_bytes, request):
    """Tier-1 key: the lock digest plus the consumer's configuration request."""
    return _h("lock", eco, hashlib.sha256(lock_bytes).hexdigest(), request)


def graph_of(eco, cfg):
    return {"rust": rust_graph, "jvm": jvm_graph, "ts": ts_graph}[eco](cfg)


def dumps(obj):
    return json.dumps(obj, sort_keys=True)
