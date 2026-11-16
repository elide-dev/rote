// Experiment 00 (npm): the producer's dependency resolution for one release,
// consumer-independently (resolution policy `publish-time-max-v1`).
//
//   node producer-resolve.cjs <request.json>
//
// Request: {"packuments": <dir of stripped packuments, <encoded name>.json>,
//           "releases": [{"name", "version"}], "platform": {"os", "cpu"},
//           "canonical_types": "@types/node", "out": <file>}
//
// For each release R the producer lays out the install tree a registry-side
// job would build, using only registry data available when R was published:
//   * every dependency range is resolved to the highest version satisfying it
//     (semver.maxSatisfying, prereleases only when the range names one) among
//     the versions whose `time` is at or before R's own publish time;
//   * dependencies, optionalDependencies and non-optional peerDependencies are
//     installed (npm >= 7 installs peers); bundled dependencies come with their
//     parent's tarball and are not resolved; optional dependencies whose
//     os/cpu exclude the platform are skipped;
//   * a range satisfied by a version already visible from the requirer is
//     deduplicated to it, as npm does; otherwise the version is placed at the
//     shallowest node_modules level reachable without a conflict and without
//     shadowing an edge already placed;
//   * canonical global environment: if no top-level @types/node is in the
//     tree after R's closure, the highest @types/node published at or before
//     R's publish time is added at the top level (and its closure).
// Every placed edge is re-resolved with Node's ancestor walk at the end; a
// mismatch is reported as a layout violation (none is expected).
// Packuments that are not yet available locally are reported in `missing`;
// the caller fetches them and runs this again.
"use strict";

const fs = require("fs");
const path = require("path");
const semver = require(path.join(__dirname, "node_modules", "semver"));

const req = JSON.parse(fs.readFileSync(process.argv[2], "utf8"));
const CACHE = new Map();
const missing = new Set();

function encode(name) {
  return name.replace("/", "%2f");
}

function packument(name) {
  if (CACHE.has(name)) return CACHE.get(name);
  const file = path.join(req.packuments, encode(name) + ".json");
  let doc = null;
  if (fs.existsSync(file)) doc = JSON.parse(fs.readFileSync(file, "utf8"));
  else missing.add(name);
  CACHE.set(name, doc);
  return doc;
}

function platformOk(man) {
  for (const [field, value] of [["os", req.platform.os], ["cpu", req.platform.cpu]]) {
    const allowed = man[field];
    if (!allowed || !allowed.length) continue;
    const neg = allowed.filter((a) => a.startsWith("!")).map((a) => a.slice(1));
    const pos = allowed.filter((a) => !a.startsWith("!"));
    if (neg.includes(value) || (pos.length && !pos.includes(value))) return false;
  }
  return true;
}

function parseSpec(spec) {
  // -> {real, range} (real: the registry package name for npm: aliases) or {unsupported}
  spec = (spec || "").trim();
  if (spec.startsWith("npm:")) {
    const rest = spec.slice(4);
    const at = rest.lastIndexOf("@");
    if (at > 0) return { real: rest.slice(0, at), range: rest.slice(at + 1) || "*" };
    return { real: rest, range: "*" };
  }
  if (/^(git\+|git:|github:|gitlab:|bitbucket:|https?:|file:|link:|workspace:)/.test(spec) ||
      (spec.includes("/") && semver.validRange(spec, { loose: true }) === null)) {
    return { unsupported: spec };
  }
  return { real: null, range: spec === "" ? "*" : spec };
}

function pick(name, range, cutoff) {
  const doc = packument(name);
  if (!doc) return { pending: true };
  const versions = Object.keys(doc.versions).filter((v) => doc.time[v] &&
    Date.parse(doc.time[v]) <= cutoff);
  let v = null;
  if (semver.validRange(range, { loose: true }) !== null) {
    v = semver.maxSatisfying(versions, range, { loose: true });
  } else if (doc["dist-tags"] && doc["dist-tags"][range]) {
    const tagged = doc["dist-tags"][range];
    v = versions.includes(tagged) ? tagged : semver.maxSatisfying(versions, "*");
  }
  if (!v) return { unresolved: `${name}@${range}` };
  return { version: v, man: doc.versions[v] };
}

function parentOf(p) {
  const i = p.lastIndexOf("/node_modules/");
  return i < 0 ? "" : p.slice(0, i);
}

function slotOf(level, name) {
  return level ? `${level}/node_modules/${name}` : `node_modules/${name}`;
}

function resolveIn(tree, name, from) {
  // Node's ancestor walk from the package at `from` ("" = root).
  let base = from;
  for (;;) {
    const cand = slotOf(base, name);
    if (tree.has(cand)) return cand;
    if (!base) return null;
    base = parentOf(base);
  }
}

function plan(release) {
  const root = packument(release.name);
  if (!root) return { pending: true };
  const man = root.versions[release.version];
  if (!man) return { error: `version ${release.version} not in packument` };
  const cutoff = Date.parse(root.time[release.version]);
  const tree = new Map(); // slot -> {name, version, integrity, tarball}
  const edges = [];       // [from, name, slot]
  const notes = { unresolved: [], unsupported: [], platform_skipped: [], conflicts: [] };
  let pending = false;
  const queue = [];
  const put = (slot, name, version, m) => {
    tree.set(slot, { name, version, integrity: m.dist.integrity || null,
      shasum: m.dist.shasum || null, tarball: m.dist.tarball,
      unpacked_size: m.dist.unpackedSize || null, file_count: m.dist.fileCount || null });
    queue.push([slot, m]);
  };
  const isUnder = (x, level) => level === "" || x === level || x.startsWith(level + "/");
  // Placing `name` at `level` would change an existing edge whose ancestor walk
  // passes `level` before reaching the instance it resolved to.
  const shadows = (name, level) =>
    edges.some(([from, n, to]) => n === name && isUnder(from, level) &&
      parentOf(to) !== level && isUnder(level, parentOf(to)));
  const place = (from, name, real, range, peer) => {
    const start = peer ? parentOf(from) : from;
    const seen = resolveIn(tree, name, start);
    if (seen && tree.get(seen).name === real &&
        semver.satisfies(tree.get(seen).version, range, { loose: true })) {
      edges.push([from, name, resolveIn(tree, name, from)]);
      return;
    }
    const r = pick(real, range, cutoff);
    if (r.pending) { pending = true; return; }
    if (r.unresolved) { notes.unresolved.push(`${from || "<root>"} -> ${r.unresolved}`); return; }
    if (!platformOk(r.man)) { notes.platform_skipped.push(`${real}@${r.version}`); return; }
    let chosen = null;
    for (let level = start; ; level = parentOf(level)) {
      const slot = slotOf(level, name);
      if (tree.has(slot)) {
        const t = tree.get(slot);
        if (t.version === r.version && t.name === real) chosen = slot;
        break;
      }
      if (shadows(name, level)) break;
      chosen = slot;
      if (!level) break;
    }
    if (chosen === null) {
      chosen = slotOf(from, name);
      const t = tree.get(chosen);
      if (t && (t.version !== r.version || t.name !== real)) {
        notes.conflicts.push(`${from} -> ${name}@${r.version}`);
        return;
      }
    }
    if (!tree.has(chosen)) put(chosen, real, r.version, r.man);
    edges.push([from, name, chosen]);
  };
  put(slotOf("", release.name), release.name, release.version, man);
  const drain = () => {
    while (queue.length) {
      const [slot, m] = queue.shift();
      const bundled = new Set([...(m.bundleDependencies || []), ...(m.bundledDependencies || [])]);
      const deps = Object.assign({}, m.optionalDependencies || {}, m.dependencies || {});
      const optional = new Set(Object.keys(m.optionalDependencies || {}));
      for (const name of Object.keys(deps).sort()) {
        if (bundled.has(name)) continue;
        const s = parseSpec(deps[name]);
        if (s.unsupported) { notes.unsupported.push(`${name}@${s.unsupported}`); continue; }
        const real = s.real || name;
        if (optional.has(name) && !(m.dependencies || {})[name]) {
          const r = pick(real, s.range, cutoff);
          if (r.version && !platformOk(r.man)) {
            notes.platform_skipped.push(`${real}@${r.version}`);
            continue;
          }
        }
        place(slot, name, real, s.range, false);
      }
      const meta = m.peerDependenciesMeta || {};
      for (const name of Object.keys(m.peerDependencies || {}).sort()) {
        if (deps[name] !== undefined || (meta[name] && meta[name].optional)) continue;
        const s = parseSpec(m.peerDependencies[name]);
        if (s.unsupported) { notes.unsupported.push(`${name}@${s.unsupported}`); continue; }
        place(slot, name, s.real || name, s.range, true);
      }
    }
  };
  drain();
  const canonical = req.canonical_types;
  let canonicalAdded = null;
  if (canonical && release.name !== canonical && !tree.has(slotOf("", canonical))) {
    place("", canonical, canonical, "*", false);
    drain();
    if (tree.has(slotOf("", canonical))) canonicalAdded = tree.get(slotOf("", canonical)).version;
  }
  if (pending) return { pending: true };
  const violations = edges.filter(([from, name, to]) => resolveIn(tree, name, from) !== to)
    .map(([from, name, to]) => `${from} -> ${name}: expected ${to}`);
  const packages = {};
  for (const slot of [...tree.keys()].sort()) packages[slot] = tree.get(slot);
  return { publish_time: root.time[release.version], packages, notes, violations,
    canonical_types: canonicalAdded,
    root_has_types: tree.has(slotOf("", canonical)) ?
      tree.get(slotOf("", canonical)).version : null };
}

const plans = {};
for (const r of req.releases) {
  const id = `${r.name}@${r.version}`;
  const p = plan(r);
  if (!p.pending) plans[id] = p;
}
fs.writeFileSync(req.out, JSON.stringify({ plans, missing: [...missing].sort() }));
process.stdout.write(`planned ${Object.keys(plans).length}/${req.releases.length}; ` +
  `missing packuments ${missing.size}\n`);
