"""Local fixture authority: operator anchor/record issuance, Rote log, witnesses.

Everything is local and in-process. The operator holds anchor-update keys
(threshold) separate from online publication keys (DEC-4 recommendation); the
log has its own key; each witness has its own key and retained checkpoint and
applies the FRESH-5 comparison before cosigning. Nothing here talks to a real
signing, log, or witness service.
"""

from . import canon, merkle, records
from .envelope import (CHECKPOINT_PAYLOAD, COSIG_PAYLOAD, INTOTO_PAYLOAD, Refused,
                       open_bounded, record_id, seal, statement, verified_keyids)


def signer_field(identity, tier="operator"):
    return {"identity": identity, "tier": tier}


class LogService:
    """The Rote log (LIFE-15/16): append BindingRecordIds, sign checkpoints."""

    def __init__(self, log_id, key, checkpoint_validity):
        self.log_id = log_id
        self.key = key
        self.validity = checkpoint_validity
        self.tree = merkle.Log()
        self.index = {}     # record id -> leaf index
        self.leaf_bytes = 0
        self.signatures = 0

    def append(self, rid: str) -> int:
        if rid in self.index:
            return self.index[rid]
        i = self.tree.append(bytes.fromhex(rid))
        self.index[rid] = i
        self.leaf_bytes += 32
        return i

    def checkpoint(self, now, size=None, root=None, issued=None):
        size = self.tree.size if size is None else size
        root = (self.tree.root(size) if root is None else root).hex()
        body = canon.enc({"expiry": now + self.validity, "issued": now if issued is None
                          else issued, "log_id": self.log_id, "root": root, "size": size,
                          "tree_alg": merkle.ALG})
        self.signatures += 1
        return seal(body, [self.key], CHECKPOINT_PAYLOAD)

    def inclusion(self, rid, size):
        i = self.index[rid]
        return i, self.tree.inclusion(i, size)


class Witness:
    """Cosigns a checkpoint only after authenticating it and checking it against
    its own retained checkpoint (FRESH-5). Asserts continuity, not correctness."""

    def __init__(self, wid, key, log_id, log_pub, limits, colluding=False):
        self.wid, self.key = wid, key
        self.log_id, self.log_pub = log_id, log_pub
        self.limits = limits
        self.retained = None        # (size, root_hex)
        self.colluding = colluding  # signs anything (assumption violation)
        self.cosigned = 0
        self.refused = 0
        self.verify_ops = 0

    def cosign(self, cp_env, proof_from, now):
        body, sigs = open_bounded(cp_env, self.limits, CHECKPOINT_PAYLOAD)
        self.verify_ops += 1
        if not self.colluding:
            if self.log_pub[0] not in verified_keyids(body, sigs, dict([self.log_pub]),
                                                      CHECKPOINT_PAYLOAD):
                self.refused += 1
                raise Refused("bad-signature", "checkpoint")
            cp = records.validate(canon.dec(body), records.CHECKPOINT, "checkpoint")
            if cp["log_id"] != self.log_id or cp["tree_alg"] != merkle.ALG:
                self.refused += 1
                raise Refused("checkpoint-policy")
            if self.retained is not None:
                size, root = self.retained
                if cp["size"] < size or (cp["size"] == size and cp["root"] != root):
                    self.refused += 1
                    raise Refused("checkpoint-fork" if cp["size"] == size else
                                  "checkpoint-rollback")
                if cp["size"] > size and not merkle.verify_consistency(
                        size, cp["size"], bytes.fromhex(root), bytes.fromhex(cp["root"]),
                        proof_from(size, cp["size"])):
                    self.refused += 1
                    raise Refused("consistency")
            self.retained = (cp["size"], cp["root"])
        else:
            cp = canon.dec(body)
        self.cosigned += 1
        return seal(canon.enc({"cosigned": now, "log_id": cp["log_id"], "root": cp["root"],
                               "size": cp["size"], "tree_alg": cp["tree_alg"],
                               "witness": self.wid}), [self.key], COSIG_PAYLOAD)


class Operator:
    """Public-tier authority for one trust domain ("public")."""

    def __init__(self, domain, update_keys, threshold, pub_keys, log: LogService,
                 anchor_validity, verification_profile="placeholder-cargo-v0"):
        self.domain = domain
        self.update_keys = list(update_keys)
        self.threshold = threshold
        self.signers = {k.kid: (k, ["admission", "result", "discovery", "status"])
                        for k in pub_keys}
        self.active_key = pub_keys[0]
        self.log = log
        self.anchor_validity = anchor_validity
        self.profile = verification_profile
        self.anchors = []           # (version, envelope bytes, record id)
        self.removals = []
        self.seq = {}               # (kind, subject) -> last sequence issued
        self.signatures = 0
        self.records_bytes = 0

    # Anchors (TRUST-5, AUTH-2..5).
    def anchor_predicate(self, version, predecessor, now, signers=None, update=None,
                         threshold=None, removals=None):
        signers = self.signers if signers is None else signers
        update = self.update_keys if update is None else update
        return {"expiry": now + self.anchor_validity, "predecessor": predecessor,
                "removals": list(self.removals if removals is None else removals),
                "signer": signer_field("anchor-update-authorities"),
                "signers": [{"kid": kid, "kinds": sorted(kinds), "pub": canon.b64e(k.raw_pub)}
                            for kid, (k, kinds) in sorted(signers.items())],
                "threshold": self.threshold if threshold is None else threshold,
                "trust_domain": self.domain,
                "update_authorities": [{"kid": k.kid, "pub": canon.b64e(k.raw_pub)}
                                       for k in update],
                "version": version}

    def issue_anchor(self, now, sign_with=None, log=True, **kw):
        version = len(self.anchors) + 1
        pred = self.anchors[-1][2] if self.anchors else None
        p = self.anchor_predicate(version, pred, now, **kw)
        body = statement("anchor", [(self.domain, canon.hexdigest(canon.enc(p)))], p)
        signing = sign_with if sign_with is not None else self.update_keys
        env = seal(body, signing)
        rid = record_id(body)
        self.signatures += len(signing)
        self.anchors.append((version, env, rid))
        if log:
            self.log.append(rid)
        return env

    def rotate(self, now, add, remove=(), disposition="retired", new_update=None,
               new_threshold=None, sign_with=None):
        """Successor anchor adding/removing publication keys. Signed by the union
        of old and new update authorities by default (AUTH-2: both thresholds)."""
        for k in add:
            self.signers[k.kid] = (k, ["admission", "result", "discovery", "status"])
        for k in remove:
            self.signers.pop(k.kid, None)
            self.removals.append({"disposition": disposition, "kid": k.kid})
        old_update = self.update_keys
        if new_update is not None:
            self.update_keys = list(new_update)
        if new_threshold is not None:
            self.threshold = new_threshold
        if add:
            self.active_key = add[0]
        if sign_with is None:
            seen, sign_with = set(), []
            for k in old_update + self.update_keys:
                if k.kid not in seen:
                    seen.add(k.kid)
                    sign_with.append(k)
        return self.issue_anchor(now, sign_with=sign_with)

    # Binding records.
    def _record(self, kind, subjects, predicate, key=None, log=True):
        key = key or self.active_key
        predicate["signer"] = signer_field(key.kid)
        body = statement(kind, subjects, predicate)
        env = seal(body, [key])
        self.signatures += 1
        self.records_bytes += len(env)
        rid = record_id(body)
        if log:
            self.log.append(rid)
        return env, rid

    def next_seq(self, kind, subject):
        s = self.seq.get((kind, subject), 0) + 1
        self.seq[(kind, subject)] = s
        return s

    def admission(self, purl, artifact_sha256):
        p = {"artifact_id": "placeholder:" + artifact_sha256, "match_rule": "registry-bound",
             "purl": purl, "sha256": artifact_sha256, "subject_kind": "artifact",
             "verification_profile": self.profile}
        return self._record("admission", [(purl, artifact_sha256)], p)

    def result(self, root, admission_rid, action_key):
        p = {"action_key": action_key, "admission": admission_rid, "output_root": root}
        return self._record("result", [(root, root)], p)

    def status(self, root, now, validity, state="active", successor=None, reason=None,
               reverses=None, purge=(), purge_scope="public", seq=None, key=None, log=True,
               issued=None):
        seq = self.next_seq("status", root) if seq is None else seq
        issued = now if issued is None else issued
        p = {"expiry": issued + validity, "issued": issued, "purge": list(purge),
             "purge_scope": purge_scope, "reason": reason, "reverses": reverses, "root": root,
             "sequence": seq, "state": state, "successor": successor}
        return self._record("status", [(root, root)], p, key=key, log=log)

    def discovery(self, purl, roots, status_envs, bundle_bytes, now, validity, seq=None,
                  key=None, log=True, bundle_length=None, issued=None):
        seq = self.next_seq("discovery", purl) if seq is None else seq
        issued = now if issued is None else issued
        p = {"bundle": {"digest": canon.hexdigest(bundle_bytes),
                        "length": len(bundle_bytes) if bundle_length is None else bundle_length,
                        "schema": records.BUNDLE_SCHEMA},
             "expiry": issued + validity, "issued": issued, "layers": sorted(roots.values()),
             "purl": purl, "roots": dict(roots), "sequence": seq,
             "statuses": [canon.b64e(e) for e in status_envs]}
        return self._record("discovery", [(purl, canon.hexdigest(purl.encode()))], p,
                            key=key, log=log)

    def bundle(self, purl, roots, binding_envs, delivery_directory):
        return canon.enc({"bindings": [canon.b64e(e) for e in binding_envs],
                          "delivery_directory": delivery_directory, "purl": purl,
                          "roots": sorted(roots), "schema": records.BUNDLE_SCHEMA})


INTOTO = INTOTO_PAYLOAD
