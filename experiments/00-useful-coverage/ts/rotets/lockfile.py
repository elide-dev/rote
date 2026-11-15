"""npm package-lock.json (v2/v3) closure selection and admission. Pure functions.

The lockfile's `packages` map records npm's install layout: each key is an
install path ("node_modules/a/node_modules/b"). Node resolves a bare name from
a package by walking up its ancestors' node_modules directories; `resolve`
replays that walk over the lockfile, so the selected closure is exactly the
tree `npm ci` lays out, restricted to what the roots reach.
"""

import base64
import fnmatch
import hashlib

REGISTRY = "https://registry.npmjs.org/"
STRENGTH = ("sha512", "sha384", "sha256", "sha1")


def resolve(packages, name, from_path):
    base = from_path
    while True:
        cand = f"{base}/node_modules/{name}" if base else f"node_modules/{name}"
        if cand in packages:
            return cand
        if not base:
            return None
        idx = base.rfind("node_modules/")
        base = base[:idx].rstrip("/") if idx > 0 else ""


def root_names(root, policy):
    names = {}
    for entry in policy:
        field, _, pattern = entry.partition(":")
        for name in sorted(root.get(field) or {}):
            if pattern and not fnmatch.fnmatch(name, pattern):
                continue
            names.setdefault(name, field)
    return names


def platform_ok(entry, os_name, cpu):
    for field, value in (("os", os_name), ("cpu", cpu)):
        allowed = entry.get(field)
        if not allowed:
            continue
        neg = {a[1:] for a in allowed if a.startswith("!")}
        pos = [a for a in allowed if not a.startswith("!")]
        if value in neg or (pos and value not in pos):
            return False
    return True


def closure(lock, policy, os_name="darwin", cpu="arm64"):
    """Install paths reachable from the root's selected dependencies.

    Returns (selected paths in order, root name -> path, findings).
    """
    packages = lock["packages"]
    root = packages.get("", {})
    findings = {"unresolved": [], "platform_skipped": [], "missing_optional": []}
    roots = {}
    queue = []
    for name, field in root_names(root, policy).items():
        path = resolve(packages, name, "")
        if path is None:
            (findings["missing_optional"] if field in ("optionalDependencies",
                                                       "peerDependencies")
             else findings["unresolved"]).append({"from": "", "name": name})
            continue
        roots[name] = path
        queue.append(path)
    seen = []
    seen_set = set()
    while queue:
        path = queue.pop(0)
        if path in seen_set:
            continue
        entry = packages[path]
        if not platform_ok(entry, os_name, cpu):
            findings["platform_skipped"].append(path)
            seen_set.add(path)
            continue
        seen_set.add(path)
        seen.append(path)
        meta = entry.get("peerDependenciesMeta") or {}
        for field in ("dependencies", "optionalDependencies", "peerDependencies"):
            for name in sorted(entry.get(field) or {}):
                target = resolve(packages, name, path)
                if target is None:
                    optional = field == "optionalDependencies" or \
                        (field == "peerDependencies" and meta.get(name, {}).get("optional"))
                    (findings["missing_optional"] if optional
                     else findings["unresolved"]).append({"from": path, "name": name,
                                                          "field": field})
                    continue
                queue.append(target)
    return seen, roots, findings


def package_name(path, entry):
    if entry.get("name"):
        return entry["name"]
    tail = path.rsplit("node_modules/", 1)[-1]
    return tail


def classify(path, entry):
    """Admission class of one lockfile entry."""
    if entry.get("link"):
        return "refused", "workspace link"
    if entry.get("inBundle"):
        return "bundled", "bundled in its parent's tarball (no own integrity)"
    resolved = entry.get("resolved") or ""
    if not resolved.startswith(REGISTRY):
        return "refused", f"not a registry tarball: {resolved or 'no resolved URL'}"
    if not entry.get("integrity"):
        return "refused", "no integrity in lockfile"
    return "registry", None


def strongest(integrity):
    """(algorithm, expected digest bytes) of the strongest SRI hash in `integrity`."""
    hashes = {}
    for token in integrity.split():
        algo, _, b64 = token.partition("-")
        if algo in STRENGTH and b64:
            hashes.setdefault(algo, base64.b64decode(b64.split("?")[0]))
    for algo in STRENGTH:
        if algo in hashes:
            return algo, hashes[algo]
    raise ValueError(f"no supported hash in integrity {integrity!r}")


def verify(data, integrity):
    algo, expected = strongest(integrity)
    actual = hashlib.new(algo, data).digest()
    return actual == expected, algo
