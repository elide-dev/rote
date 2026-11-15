"""A local trust world: operator, log, witnesses, client policy, publications.

Shared by the hand fixtures and the simulation. Keys are seeded (fixtures) or
loaded from build/keys (run). The world serves the bytes a resolver would serve:
discovery records, root bundles, status records, checkpoints with
cosignatures, consistency and inclusion proofs.
"""

from . import canon, keys
from .authority import LogService, Operator, Witness
from .envelope import Refused

DEFAULT_LIMITS = {"max_envelope_bytes": 1 << 20, "max_signatures": 16,
                  "max_bundle_bytes": 1 << 22}


class Publication:
    """One purl with one root per context variant; bundle and bindings."""

    def __init__(self, purl, roots, bundle, admission_env, result_envs):
        self.purl = purl
        self.roots = roots          # variant -> root
        self.bundle = bundle
        self.admission_env = admission_env
        self.result_envs = result_envs
        self.status = {}            # root -> latest status envelope
        self.discovery = None       # latest discovery envelope


class World:
    def __init__(self, key_source, n_witnesses=3, witness_threshold=2, now=0,
                 status_validity=6 * 3600, discovery_validity=None,
                 checkpoint_validity=2 * 3600, anchor_validity=365 * 86400,
                 max_checkpoint_age=4 * 3600, max_clock_uncertainty=300, stale_grace=3600,
                 inclusion_on_renewal=False, limits=None, colluding=()):
        k = key_source
        self.now = now
        self.status_validity = status_validity
        self.discovery_validity = discovery_validity or status_validity
        self.limits = dict(limits or DEFAULT_LIMITS)
        self.update_keys = [k("anchor-update-1"), k("anchor-update-2"), k("anchor-update-3")]
        self.pub_keys = [k("publication-1")]
        self.spare_keys = [k(f"publication-{i}") for i in range(2, 6)]
        self.log_key = k("log")
        self.log = LogService("rote-log-local-v0", self.log_key, checkpoint_validity)
        self.op = Operator("public", self.update_keys, 2, self.pub_keys, self.log,
                           anchor_validity)
        self.shipped_anchor = self.op.issue_anchor(now)
        self.witnesses = [Witness(f"witness-{i}", k(f"witness-{i}"), self.log.log_id,
                                  (self.log_key.kid, self.log_key.raw_pub), self.limits,
                                  colluding=f"witness-{i}" in colluding)
                          for i in range(n_witnesses)]
        self.policy = {
            "domain": "public", "limits": self.limits,
            "log": {"log_id": self.log.log_id, "kid": self.log_key.kid,
                    "pub": self.log_key.raw_pub},
            "witnesses": {w.wid: w.key.raw_pub for w in self.witnesses},
            "witness_threshold": witness_threshold,
            "max_checkpoint_age": max_checkpoint_age,
            "max_clock_uncertainty": max_clock_uncertainty,
            "stale_grace": stale_grace,
            "inclusion_on_renewal": inclusion_on_renewal,
        }
        self.pubs = {}
        self.cp = None              # (envelope, cosigs, size)
        self.witness_up = {w.wid: True for w in self.witnesses}

    # ----- publication --------------------------------------------------------
    def publish(self, purl, variants, artifact_sha256=None, statuses=True):
        """Admit a purl with roots {variant: root}; issue bindings, bundle, status
        and discovery. Returns the Publication."""
        artifact_sha256 = artifact_sha256 or canon.hexdigest(purl.encode())
        adm_env, adm_rid = self.op.admission(purl, artifact_sha256)
        res = [self.op.result(r, adm_rid, "action:" + r[:16])[0] for r in variants.values()]
        bundle = self.op.bundle(purl, variants.values(), [adm_env] + res,
                                canon.hexdigest(b"delivery:" + purl.encode()))
        pub = Publication(purl, dict(variants), bundle, adm_env, res)
        self.pubs[purl] = pub
        for r in variants.values():
            pub.status[r] = self.op.status(r, self.now, self.status_validity)[0]
        self.reissue_discovery(purl)
        return pub

    def reissue_bindings(self, purl, artifact_sha256):
        """Re-sign a publication's permanent Admission/Result records and bundle
        under the current key (needed after a compromise of their signer)."""
        pub = self.pubs[purl]
        adm_env, adm_rid = self.op.admission(purl, artifact_sha256)
        res = [self.op.result(r, adm_rid, "action:" + r[:16])[0] for r in pub.roots.values()]
        pub.admission_env, pub.result_envs = adm_env, res
        pub.bundle = self.op.bundle(purl, pub.roots.values(), [adm_env] + res,
                                    canon.hexdigest(b"delivery:" + purl.encode()))
        return 1 + len(res)

    def reissue_discovery(self, purl, **kw):
        pub = self.pubs[purl]
        env, rid = self.op.discovery(purl, pub.roots, [pub.status[r] for r in pub.roots.values()],
                                     pub.bundle, self.now, self.discovery_validity, **kw)
        pub.discovery = env
        return env

    def set_status(self, purl, root, renew_discovery=True, **kw):
        env, rid = self.op.status(root, self.now, self.status_validity, **kw)
        self.pubs[purl].status[root] = env
        if renew_discovery:
            self.reissue_discovery(purl)
        return env, rid

    def renew_all(self):
        """One renewal round: new status for every root, new discovery per purl."""
        for purl, pub in self.pubs.items():
            for r in pub.roots.values():
                st = self._state_of(pub.status[r])
                if st["state"] == "withdrawn":
                    continue        # a withdrawal is not renewed; it stays served
                pub.status[r] = self.op.status(r, self.now, self.status_validity,
                                               state=st["state"], successor=st["successor"])[0]
            self.reissue_discovery(purl)

    @staticmethod
    def _state_of(env):
        body = canon.b64d(canon.dec(env)["payload"])
        return canon.dec(body)["predicate"]

    # ----- log ----------------------------------------------------------------
    def checkpoint(self):
        """Sign a checkpoint at the current size and gather cosignatures from
        reachable witnesses."""
        env = self.log.checkpoint(self.now)
        cos = []
        for w in self.witnesses:
            if not self.witness_up[w.wid]:
                continue
            try:
                cos.append(w.cosign(env, self.log.tree.consistency, self.now))
            except Refused:
                pass
        self.cp = (env, cos, self.log.tree.size)
        return self.cp

    def inclusion_for(self, env, size=None):
        from .envelope import record_id
        body = canon.b64d(canon.dec(env)["payload"])
        rid = record_id(body)
        size = self.cp[2] if size is None else size
        return self.log.inclusion(rid, size)

    def binding_proofs(self, purl, size):
        """Inclusion proofs for a bundle's permanent binding records (LIFE-12)."""
        from .envelope import record_id
        pub = self.pubs[purl]
        out = {}
        for env in [pub.admission_env] + pub.result_envs:
            rid = record_id(canon.b64d(canon.dec(env)["payload"]))
            try:
                out[rid] = self.log.inclusion(rid, size)
            except (KeyError, ValueError):
                pass
        return out

    def consistency(self, old_size, new_size=None):
        return self.log.tree.consistency(old_size, self.log.tree.size if new_size is None
                                         else new_size)


def seeded_keys(seed=0):
    return lambda label: keys.seeded(label, seed)
