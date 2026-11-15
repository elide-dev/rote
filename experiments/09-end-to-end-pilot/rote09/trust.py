"""Admission and acceptance through experiment 05's path (local, reduced assumptions).

The operator publishes the whole exact inventory with 05's `World`: one purl per
package version, one root per exact-context unit key, Admission and Result
binding records in a root bundle, an embedded signed status per root, a logged
discovery record per purl, and witnessed checkpoints. Each consumer is a 05
`Client` that bootstraps from the shipped anchor, accepts the purls of its
closure (TRUST-30 gate order), persists rollback state, and is asked `use(root)`
before any fact of that root is served. Policy parameters are the launch
profile's (05's v24h candidate).

Keys are random Ed25519 test keys under build/keys; time, network, log and
witnesses are local simulations. No public-profile conformance is claimed
(LAUNCH-6): this is the narrower experimental trust model 05 builds.
"""

import time

from . import ext, paths

H = 3600


def modules():
    ext.install()
    from rote05 import canon, keys
    from rote05.client import Client, FileStore, MemStore
    from rote05.envelope import Refused
    from rote05.workload import KEY_LABELS
    from rote05.world import World
    return canon, keys, Client, FileStore, MemStore, Refused, KEY_LABELS, World


def build_keys():
    """Random Ed25519 test keys for every 05 role, under build/keys (0600)."""
    canon, keys, *_, KEY_LABELS, _ = modules()
    paths.KEYS.mkdir(parents=True, exist_ok=True)
    made = 0
    for label in KEY_LABELS:
        f = paths.KEYS / f"{label}.pem"
        if not f.exists():
            f.write_bytes(keys.random_signer(label).pem())
            f.chmod(0o600)
            made += 1
    print(f"keys: {len(KEY_LABELS)} Ed25519 test keys in build/keys ({made} new)", flush=True)


def key_source():
    canon, keys, *_, KEY_LABELS, _ = modules()
    missing = [l for l in KEY_LABELS if not (paths.KEYS / f"{l}.pem").exists()]
    if missing:
        raise SystemExit(f"missing test keys {missing[:3]}...: run `make build`")
    cache = {l: keys.load_pem((paths.KEYS / f"{l}.pem").read_bytes(), l) for l in KEY_LABELS}
    return lambda label: cache[label]


class Trust:
    """One operator world for the inventory and per-consumer clients."""

    def __init__(self, inv, tcfg):
        canon, keys, Client, FileStore, MemStore, Refused, _, World = modules()
        self.canon, self.Client, self.FileStore, self.MemStore = canon, Client, FileStore, MemStore
        self.Refused = Refused
        self.cfg = tcfg
        self.now = 0
        self.w = World(key_source(), n_witnesses=tcfg["witnesses"],
                       witness_threshold=tcfg["witness_threshold"], now=0,
                       status_validity=int(tcfg["status_validity_h"] * H),
                       checkpoint_validity=int(tcfg["checkpoint_validity_h"] * H),
                       max_checkpoint_age=int(tcfg["max_checkpoint_age_h"] * H),
                       max_clock_uncertainty=tcfg["max_clock_uncertainty_s"],
                       stale_grace=int(tcfg["stale_grace_h"] * H),
                       inclusion_on_renewal=tcfg["inclusion_on_renewal"])
        self.purl_of = {k: u["purl"] for k, u in inv["units"].items()}
        by_purl = {}
        for k, u in inv["units"].items():
            by_purl.setdefault(u["purl"], {})[k] = (k, u["package"]["checksum"])
        t0 = time.process_time()
        s0 = self.w.op.signatures
        for p, roots in sorted(by_purl.items()):
            checksum = next(iter(roots.values()))[1]
            self.w.publish(p, {k[:16]: k for k in sorted(roots)}, artifact_sha256=checksum)
        self.w.checkpoint()
        self.publish_cpu_s = time.process_time() - t0
        self.publish_signatures = self.w.op.signatures - s0
        self.publish_record_bytes = getattr(self.w.op, "records_bytes", None)

    # ----- time -------------------------------------------------------------
    def advance(self, t):
        self.now = t
        self.w.now = t

    # ----- clients ----------------------------------------------------------
    def client(self, name=None, persist=False):
        clock = lambda: (self.now, 0)  # noqa: E731
        store = self.MemStore()
        if persist:
            paths.CLIENT_STATE.mkdir(parents=True, exist_ok=True)
            f = paths.CLIENT_STATE / f"{name.replace('/', '__')}.json"
            if f.exists():
                f.unlink()
            store = self.FileStore(f)
        c = self.Client(self.w.policy, self.w.shipped_anchor, clock, store)
        c.cp_size = 0
        return c

    def offer_checkpoint(self, c):
        env, cos, size = self.w.cp
        proof = self.w.consistency(c.cp_size, size) if 0 < c.cp_size < size else None
        out = c.offer_checkpoint(env, cos, proof)
        c.cp_size = size
        return out

    def envelope_bytes(self, purl):
        pub = self.w.pubs[purl]
        return len(pub.discovery) + len(pub.bundle)

    def accept_closure(self, c, roots):
        """Bootstrap (checkpoint) and accept every purl of `roots`. Returns metrics."""
        purls = sorted({self.purl_of[r] for r in roots if r in self.purl_of})
        t0 = time.process_time()
        nbytes = 0
        refused = {}
        self.offer_checkpoint(c)
        env, cos, _ = self.w.cp
        nbytes += len(env) + sum(len(x) for x in cos)
        for p in purls:
            pub = self.w.pubs[p]
            try:
                c.accept(pub.discovery, self.w.inclusion_for(pub.discovery), pub.bundle)
            except self.Refused as e:
                refused[p] = e.reason
            nbytes += self.envelope_bytes(p)
        return {"purls": len(purls), "refused": refused, "cpu_s": time.process_time() - t0,
                "bytes": nbytes, "verify_ops": c.counters["verify"]}

    def refresh_all(self, c, purls):
        out = {}
        for p in sorted(purls):
            pub = self.w.pubs[p]
            try:
                out[p] = c.refresh(pub.discovery, self.w.inclusion_for(pub.discovery))
            except self.Refused as e:
                out[p] = "refused:" + e.reason
        return out

    # ----- operator lifecycle -----------------------------------------------
    def withdraw(self, roots, reason="erroneous-facts"):
        for r in roots:
            self.w.set_status(self.purl_of[r], r, state="withdrawn", reason=reason)
        self.w.checkpoint()

    def renew_all(self):
        t0 = time.process_time()
        s0 = self.w.op.signatures
        self.w.renew_all()
        self.w.checkpoint()
        return {"cpu_s": time.process_time() - t0, "signatures": self.w.op.signatures - s0}
