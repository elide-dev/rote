"""Local purge enforcement over a deduplicating content store (LIFE-7, FRESH-3).

Objects are stored once by digest. Each (scope, publication) holds references.
A purge from an issuer:
  * is refused unless the issuer's authority covers the purge scope;
  * removes the scope's references to each listed digest, for every publication
    in that scope (purged content must not return through another reference);
  * deletes bytes only when no other scope still references them;
  * rebuilds each mixed pack in that scope without the purged members, under a
    new representation identity;
  * invalidates cached answers in that scope whose derivation names the withdrawn
    root or a purged object (FRESH-3);
  * blocks re-adding the digest to that scope.

`publication` scope semantics are a parameter: the spec's "within that scope"
can mean the affected publication only or the issuer's whole namespace. Both
readings are implemented and measured; see README "Spec ambiguities".
"""

import hashlib


class PurgeRefused(Exception):
    pass


def pack_id(members):
    return hashlib.sha256("\n".join(sorted(members)).encode()).hexdigest()


class ContentStore:
    def __init__(self, scope_mode="namespace"):
        assert scope_mode in ("namespace", "publication")
        self.mode = scope_mode
        self.bytes = {}           # digest -> size
        self.refs = {}            # digest -> set((namespace, publication))
        self.blocked = set()      # (scope key, digest)
        self.packs = {}           # pack id -> (namespace, members)
        self.answers = {}         # answer id -> (namespace, roots, digests)

    def _scope(self, namespace, publication):
        return (namespace, publication) if self.mode == "publication" else (namespace, None)

    def add(self, namespace, publication, digest, size):
        if (self._scope(namespace, publication), digest) in self.blocked:
            raise PurgeRefused("purged")
        self.bytes.setdefault(digest, size)
        self.refs.setdefault(digest, set()).add((namespace, publication))

    def add_pack(self, namespace, members):
        pid = pack_id(members)
        self.packs[pid] = (namespace, sorted(members))
        return pid

    def add_answer(self, aid, namespace, roots, digests):
        self.answers[aid] = (namespace, set(roots), set(digests))

    def purge(self, issuer_namespaces, namespace, publication, root, digests):
        if namespace not in issuer_namespaces:
            raise PurgeRefused("purge-authority")
        scope = self._scope(namespace, publication)
        out = {"refs_removed": 0, "bytes_deleted": 0, "objects_deleted": 0,
               "objects_kept_other_scope": 0, "collateral_publications": set(),
               "packs_rebuilt": 0, "answers_invalidated": 0}
        digests = set(digests)
        for d in digests:
            self.blocked.add((scope, d))
            refs = self.refs.get(d, set())
            hit = {r for r in refs if self._scope(*r) == scope}
            out["refs_removed"] += len(hit)
            out["collateral_publications"] |= {p for ns, p in hit if p != publication}
            refs -= hit
            if refs:
                out["objects_kept_other_scope"] += 1
            elif d in self.bytes:
                out["bytes_deleted"] += self.bytes.pop(d)
                out["objects_deleted"] += 1
                self.refs.pop(d, None)
        for pid, (ns, members) in list(self.packs.items()):
            if ns == namespace and digests & set(members):
                del self.packs[pid]
                rest = [m for m in members if m not in digests]
                if rest:
                    self.add_pack(ns, rest)
                out["packs_rebuilt"] += 1
        for aid, (ns, roots, ds) in list(self.answers.items()):
            if ns == namespace and (root in roots or ds & digests):
                del self.answers[aid]
                out["answers_invalidated"] += 1
        out["collateral_publications"] = sorted(out["collateral_publications"])
        return out
