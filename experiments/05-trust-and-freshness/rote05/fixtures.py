"""Hand-checked acceptance fixtures, positive and adversarial.

Each fixture is a scenario of steps. A step carries (a) a call that feeds real
signed bytes to a `Client`, (b) the abstract facts the `Oracle` reads, and (c)
the hand-written expected outcome. `check` requires client == oracle == expected
for every step. Times are simulated seconds; defaults: status/discovery validity
6 h, checkpoint validity 2 h, max checkpoint age 4 h, grace 1 h, clock bound 300 s,
3 witnesses with threshold 2.
"""

import copy

from . import canon, records
from .authority import LogService, Witness
from .client import Client, MemStore
from .envelope import Refused, record_id, seal, statement
from .oracle import make as make_oracle
from .world import World, seeded_keys

H = 3600


def _body(env):
    return canon.b64d(canon.dec(env)["payload"])


def facts(env, sig_ok=True):
    """Abstract facts of a record envelope (decoded, not verified)."""
    body = _body(env)
    st = canon.dec(body)
    p = st["predicate"]
    f = {"id": record_id(body), "signer": p["signer"]["identity"], "sig_ok": sig_ok,
         "expiry": p.get("expiry"), "seq": p.get("sequence")}
    for k in ("root", "state", "reason", "reverses", "purl"):
        if k in p:
            f[k] = p[k]
    return f


def bitflip_sig(env):
    e = canon.dec(env)
    sig = bytearray(canon.b64d(e["signatures"][0]["sig"]))
    sig[5] ^= 0x40
    e["signatures"][0]["sig"] = canon.b64e(bytes(sig))
    return canon.enc(e)


def client_outcome(fn):
    try:
        r = fn()
    except Refused as e:
        return "refused:" + e.reason
    if hasattr(r, "verdict"):
        if r.verdict == "refused":
            return "refused:" + r.reason
        lab = "".join("+" + x for x in r.labels)
        return f"{r.verdict}{lab}" + (f"@{r.cutoff}" if r.verdict == "stale" else "")
    if r in ("duplicate", "renewed"):
        return "ok:" + r
    return "ok"


class Scenario:
    def __init__(self, name, doc, **kw):
        self.name, self.doc = name, doc
        self.w = World(seeded_keys(), **kw)
        self.t, self.u = 0, 0
        self.steps = []          # (label, call(client), abstract, expected)
        self.cp_size = 0         # size of the client's retained checkpoint (expected)
        a = self.w.op.anchors[0]
        p = canon.dec(_body(a[1]))["predicate"]
        self.shipped = {"version": 1, "expiry": p["expiry"], "threshold": p["threshold"],
                        "keys": {s["kid"]: s["kinds"] for s in p["signers"]}}

    def add(self, label, call, abstract, expect):
        self.steps.append((label, call, abstract, expect))

    # ----- steps --------------------------------------------------------------
    def clock(self, t, u=0):
        self.t, self.u = t, u
        self.w.now = t
        self.add(f"clock {t}±{u}", None, {"op": "clock", "t": t, "u": u}, "ok")

    def checkpoint(self, expect, env=None, cos=None, size=None, root=None, extends=True,
                   proof="auto", issued=None, expiry=None, sig_ok=True, lineage="main",
                   label="checkpoint"):
        if env is None:
            env, cos, size = self.w.checkpoint()
            root = self.w.log.tree.root(size).hex()
        cp = canon.dec(_body(env))
        if proof == "auto":
            proof = (self.w.consistency(self.cp_size, size)
                     if self.cp_size <= size <= self.w.log.tree.size else None)
        ab = {"op": "checkpoint", "sig_ok": sig_ok, "size": cp["size"], "root": cp["root"],
              "issued": cp["issued"] if issued is None else issued,
              "expiry": cp["expiry"] if expiry is None else expiry,
              "witnesses": self._cosigners(cp, cos), "extends": extends, "lineage": lineage}
        if expect.startswith("ok"):
            self.cp_size = cp["size"]
        self.add(label, lambda c, e=env, k=list(cos), p=proof: c.offer_checkpoint(e, k, p),
                 ab, expect)
        return env, cos

    def _cosigners(self, cp, cos):
        out = []
        for c in cos:
            b = canon.dec(_body(c))
            if (b["size"], b["root"]) == (cp["size"], cp["root"]) and \
                    b["witness"] in self.w.policy["witnesses"]:
                out.append(b["witness"])
        return out

    def accept(self, purl, expect, env=None, bundle=None, sig_ok=True, incl="auto",
               log_index="auto", bundle_fault="ok", label=None, extra=None,
               binding_proofs=False):
        pub = self.w.pubs.get(purl)
        env = env or pub.discovery
        bundle = pub.bundle if bundle is None else bundle
        d = canon.dec(_body(env))["predicate"]
        if incl == "auto":
            incl = self.w.inclusion_for(env, self.cp_size)
        if log_index == "auto":
            log_index = incl[0] if incl else None
        sts = [facts(canon.b64d(s)) for s in d["statuses"]]
        bp = self.w.binding_proofs(purl, self.cp_size) if binding_proofs else {}
        bindings = []
        if bundle_fault == "ok":
            for e in canon.dec(bundle)["bindings"]:
                benv = canon.b64d(e)
                f = facts(benv)
                f["kind"] = canon.dec(_body(benv))["predicateType"].split("/")[-2]
                f["log_index"] = bp[f["id"]][0] if f["id"] in bp else None
                bindings.append(f)
        ab = {"op": "accept", "rec": facts(env, sig_ok), "log_index": log_index,
              "statuses": sts, "roots": sorted(d["roots"].values()), "bundle": bundle_fault,
              "bindings": bindings}
        ab.update(extra or {})
        self.add(label or f"accept {purl}",
                 lambda c, e=env, i=incl, b=bundle, p=bp: c.accept(e, i, b, p), ab, expect)

    def refresh(self, purl, expect, env=None, incl=None, label=None):
        env = env or self.w.pubs[purl].discovery
        d = canon.dec(_body(env))["predicate"]
        ab = {"op": "refresh", "rec": facts(env), "log_index": incl[0] if incl else None,
              "statuses": [facts(canon.b64d(s)) for s in d["statuses"]]}
        self.add(label or f"refresh {purl}", lambda c, e=env, i=incl: c.refresh(e, i), ab,
                 expect)

    def status(self, env, expect, incl=None, sig_ok=True, label=None):
        ab = {"op": "status", "rec": facts(env, sig_ok), "log_index": incl[0] if incl else None}
        self.add(label or "status", lambda c, e=env, i=incl: c.offer_status(e, i), ab, expect)

    def anchor(self, env, expect, abstract, incl="auto", label="anchor"):
        if incl == "auto":
            incl = self.w.inclusion_for(env, self.cp_size)
        ab = {"op": "anchor", "log_index": incl[0] if incl else None,
              "logged": incl is not None, **abstract}
        self.add(label, lambda c, e=env, i=incl: c.update_anchor(e, i), ab, expect)

    def use(self, root, expect, label=None):
        self.add(label or f"use {root[:6]}", lambda c, r=root: c.use(r),
                 {"op": "use", "root": root}, expect)

    def restart(self):
        self.add("restart", lambda c: c.restart(), {"op": "restart"}, "ok")

    def lose(self):
        self.add("lose rollback state", lambda c: c.mark_lost(), {"op": "lose"}, "ok")

    # ----- run ----------------------------------------------------------------
    def run(self, store=None):
        clock = lambda: (self.t_run, self.u_run)          # noqa: E731
        self.t_run, self.u_run = 0, 0
        client = Client(self.w.policy, self.w.shipped_anchor, clock, store or MemStore())
        orc = make_oracle(self.w.policy, self.shipped)
        rows = []
        for label, call, ab, expect in self.steps:
            if ab["op"] == "clock":
                self.t_run, self.u_run = ab["t"], ab["u"]
                got = "ok"
            else:
                got = client_outcome(lambda: call(client))
            ref = orc.step(ab)
            rows.append({"step": label, "client": got, "oracle": ref, "expected": expect})
        return rows


def R(name):
    return canon.hexdigest(name.encode())


PA, PB = "pkg:cargo/alpha@1.0.0", "pkg:cargo/beta@2.0.0"
RA, RA2, RB = R("alpha-host"), R("alpha-linux"), R("beta-host")


def base(name, doc, **kw):
    s = Scenario(name, doc, **kw)
    s.w.publish(PA, {"host": RA, "linux": RA2})
    s.w.publish(PB, {"host": RB})
    s.clock(0)
    s.checkpoint("ok")
    return s


FIXTURES = []


def fixture(fn):
    FIXTURES.append(fn)
    return fn


# ----- positive paths ----------------------------------------------------------
@fixture
def cold_and_cached():
    s = base("cold-and-cached", "cold acceptance, cached use, stale window, renewal")
    s.accept(PA, "ok")
    s.use(RA, "fresh")
    s.use(RA2, "fresh", label="second variant")
    s.clock(3600)
    s.use(RA, "fresh", label="cached use 1 h later")
    s.clock(7300)                                    # checkpoint (2 h) expired
    s.use(RA, "stale@7200")
    s.clock(10800)                                   # 7200 + 1 h grace
    s.use(RA, "refused:stale-deadline")
    s.checkpoint("ok:renewed", label="checkpoint renewal (same size, same root)")
    s.use(RA, "fresh", label="fresh again after renewal")
    s.clock(21600)                                   # status + discovery expire
    s.checkpoint("ok:renewed")
    s.use(RA, "stale@21600")
    s.w.renew_all()
    s.checkpoint("ok", label="checkpoint after renewals")
    s.refresh(PA, "ok")
    s.use(RA, "fresh")
    return s


@fixture
def clock_uncertainty():
    s = base("clock-uncertainty", "LIFE-8: no freshness or stale use without bounded time")
    s.accept(PA, "ok")
    s.clock(7000, 200)                               # hi = 7200 = checkpoint expiry
    s.use(RA, "stale@7200", label="conservative upper time reaches expiry")
    s.clock(100, 600)                                # outside 300 s bound
    s.use(RA, "refused:no-time")
    s.accept(PB, "refused:no-time")
    return s


@fixture
def grace_zero():
    s = base("grace-zero", "grace period zero: expiry means refusal", stale_grace=0)
    s.accept(PA, "ok")
    s.clock(7200)
    s.use(RA, "refused:stale-deadline")
    return s


@fixture
def no_grace_restart():
    s = base("replay-does-not-restart-grace", "LIFE-8: replaying evidence keeps the deadline")
    s.accept(PA, "ok")
    old_cp = s.w.cp
    s.clock(7300)
    s.use(RA, "stale@7200")
    s.refresh(PA, "ok:duplicate", label="refetch same discovery")
    s.checkpoint("refused:checkpoint-time", env=old_cp[0], cos=old_cp[1], size=old_cp[2],
                 label="replay expired checkpoint")
    s.clock(10900)
    s.use(RA, "refused:stale-deadline")
    return s


@fixture
def first_acceptance_needs_current():
    s = base("first-acceptance-not-stale", "TRUST-30 item 3: grace never covers first acceptance")
    s.accept(PA, "ok")
    s.clock(7300)
    s.use(RA, "stale@7200")
    s.accept(PB, "refused:checkpoint-expired")
    return s


# ----- signatures, signers, schemas ------------------------------------------------
@fixture
def bad_signatures():
    s = base("bad-signature-and-signer", "BOOT-3, TRUST-2: signature, signer, kind")
    s.accept(PA, "refused:bad-signature", env=bitflip_sig(s.w.pubs[PA].discovery), sig_ok=False,
             label="discovery signature bit flip")
    stray = s.w.spare_keys[0]
    env, _ = s.w.op.discovery(PB, s.w.pubs[PB].roots, [s.w.pubs[PB].status[RB]],
                              s.w.pubs[PB].bundle, 0, s.w.discovery_validity, key=stray)
    s.checkpoint("ok")
    s.accept(PB, "refused:unknown-signer", env=env, label="discovery by key not in anchor")
    s.accept(PA, "ok")
    s.use(RA, "fresh")
    return s


@fixture
def schemas_and_limits():
    s = base("schemas-and-limits", "BOOT-1, BOOT-7: limits and unknown control schema",
             limits={"max_envelope_bytes": 1 << 20, "max_signatures": 16,
                     "max_bundle_bytes": 600})
    key = s.w.op.active_key
    body = statement("frobnicate", [("x", R("x"))],
                     {"signer": {"identity": key.kid, "tier": "operator"}})
    env = seal(body, [key])
    s.w.log.append(record_id(body))
    s.checkpoint("ok")
    s.add("unknown control schema", lambda c, e=env, i=s.w.inclusion_for(env): c.accept(e, i, b""),
          {"op": "accept", "log_index": s.w.inclusion_for(env)[0],
           "rec": {"schema_error": "unsupported-schema"}, "statuses": [], "roots": [],
           "bundle": "ok"}, "refused:unsupported-schema")
    s.accept(PA, "refused:bundle-cap", bundle_fault="bundle-cap",
             label="bundle above local cap")
    big = b"x" * ((1 << 20) + 1)
    s.add("oversized envelope", lambda c, e=big: c.accept(e, (0, []), b""),
          {"op": "accept", "envelope_error": "limits"}, "refused:limits")
    return s


@fixture
def bundles():
    s = base("bundle-authentication", "BOOT-4/5: length, digest, bindings")
    b = s.w.pubs[PA].bundle
    s.accept(PA, "refused:bundle-length", bundle=b + b" ", bundle_fault="bundle-length")
    flipped = b[:-2] + bytes([b[-2] ^ 1]) + b[-1:]
    s.accept(PA, "refused:bundle-digest", bundle=flipped, bundle_fault="bundle-digest")
    # A bundle whose result binds another root, served under a discovery that
    # authenticates exactly those bytes.
    pub = s.w.pubs[PB]
    adm, adm_rid = s.w.op.admission(PB, R("beta-artifact"))
    wrong_res, _ = s.w.op.result(R("not-beta"), adm_rid, "action:x")
    bad = s.w.op.bundle(PB, pub.roots.values(), [adm, wrong_res], R("dd"))
    env, _ = s.w.op.discovery(PB, pub.roots, [pub.status[RB]], bad, 0, s.w.discovery_validity)
    s.checkpoint("ok")
    s.accept(PB, "refused:bundle-binding", env=env, bundle=bad, bundle_fault="bundle-binding")
    s.accept(PA, "ok")
    return s


@fixture
def expiry_and_logging():
    s = base("expired-and-unlogged", "LIFE-4, LIFE-17: expired evidence, missing inclusion")
    s.clock(30000)
    s.w.renew_all()
    pa, pb = s.w.pubs[PA], s.w.pubs[PB]
    old, _ = s.w.op.discovery(PA, pa.roots, [pa.status[r] for r in pa.roots.values()], pa.bundle,
                              0, s.w.discovery_validity, issued=0)
    st_old, _ = s.w.op.status(RB, 0, s.w.status_validity, issued=0)
    disc_b, _ = s.w.op.discovery(PB, pb.roots, [st_old], pb.bundle, 30000,
                                 s.w.discovery_validity)
    unlogged, _ = s.w.op.discovery(PA, pa.roots, [pa.status[r] for r in pa.roots.values()],
                                   pa.bundle, 30000, s.w.discovery_validity, log=False)
    s.checkpoint("ok")
    s.accept(PA, "refused:expired", env=old, label="expired discovery")
    s.accept(PB, "refused:expired", env=disc_b, label="expired embedded status")
    s.accept(PA, "refused:not-logged", env=unlogged, incl=(0, []), log_index=None,
             label="discovery not in the log")
    late = s.w.reissue_discovery(PA)                  # logged after the checkpoint
    size = s.w.log.tree.size
    s.accept(PA, "refused:not-logged", env=late, incl=s.w.log.inclusion(
        record_id(_body(late)), size), log_index=size - 1,
        label="logged after the accepted checkpoint")
    s.checkpoint("ok")
    s.accept(PA, "ok")
    return s


# ----- checkpoints and witnesses ----------------------------------------------------
@fixture
def witnesses():
    s = base("witness-threshold", "LIFE-17, FRESH-6: distinct accepted witnesses")
    s.w.reissue_discovery(PA)
    s.w.witness_up.update({"witness-1": False, "witness-2": False})
    env, cos, size = s.w.checkpoint()
    s.checkpoint("refused:witness-threshold", env=env, cos=cos, size=size,
                 label="one witness reachable")
    s.checkpoint("refused:witness-threshold", env=env, cos=cos + cos, size=size,
                 label="same witness counted twice")
    from .keys import seeded
    rogue = Witness("witness-9", seeded("rogue"), s.w.log.log_id,
                    (s.w.log_key.kid, s.w.log_key.raw_pub), s.w.limits)
    s.checkpoint("refused:witness-threshold", env=env, cos=cos + [rogue.cosign(
        env, s.w.log.tree.consistency, s.w.now)], size=size, label="unlisted witness")
    s.w.witness_up.update({"witness-1": True})
    s.checkpoint("ok", label="threshold met again")
    return s


@fixture
def checkpoint_rollback_and_fork():
    s = base("checkpoint-rollback-fork", "FRESH-5 comparison table, split view",
             colluding=("witness-1", "witness-2"))
    first = s.w.cp
    s.w.reissue_discovery(PA)
    s.clock(60)
    s.checkpoint("ok", label="advance with consistency proof")
    s.checkpoint("refused:checkpoint-rollback", env=first[0], cos=first[1], size=first[2],
                 label="older smaller checkpoint")
    # A forked log: same prefix up to `first` minus one leaf, then other records.
    fork = LogService(s.w.log.log_id, s.w.log_key, s.w.log.validity)
    for leaf in s.w.log.tree.leaves[:first[2] - 1]:
        fork.tree.append(leaf)
    while fork.tree.size < s.w.log.tree.size:
        fork.tree.append(R(f"fork-{fork.tree.size}").encode()[:32])
    fenv = fork.checkpoint(60)
    fcos = [w.cosign(fenv, fork.tree.consistency, 60) for w in s.w.witnesses if w.colluding]
    s.checkpoint("refused:checkpoint-fork", env=fenv, cos=fcos, size=fork.tree.size,
                 lineage="fork", label="same size, different root (colluding witnesses)")
    fork.tree.append(b"y" * 32)
    fenv2 = fork.checkpoint(60)
    fcos2 = [w.cosign(fenv2, fork.tree.consistency, 60) for w in s.w.witnesses if w.colluding]
    s.checkpoint("refused:consistency", env=fenv2, cos=fcos2, size=fork.tree.size,
                 proof=fork.tree.consistency(s.cp_size, fork.tree.size), extends=False,
                 lineage="fork", label="larger fork, proof does not verify")
    return s


@fixture
def split_view_new_client():
    s = Scenario("split-view-new-client",
                 "Assumption violation: 2 of 3 witnesses collude, new client accepts fork",
                 colluding=("witness-1", "witness-2"))
    s.w.publish(PA, {"host": RA})
    s.clock(0)
    honest = s.w.checkpoint()                         # all three cosign the honest view
    fork = LogService(s.w.log.log_id, s.w.log_key, s.w.log.validity)
    for leaf in s.w.log.tree.leaves[:-1]:
        fork.tree.append(leaf)
    fork.tree.append(b"z" * 32)
    fork.tree.append(b"w" * 32)
    fenv = fork.checkpoint(0)
    fcos = []
    for w in s.w.witnesses:
        try:
            fcos.append(w.cosign(fenv, fork.tree.consistency, 0))
        except Refused:
            pass                 # the honest witness refuses: the fork does not extend
    s.honest_refusals = sum(w.refused for w in s.w.witnesses)
    s.checkpoint("ok", env=fenv, cos=fcos, size=fork.tree.size, lineage="fork",
                 label="fork accepted: no retained state, colluding threshold")
    s.checkpoint("refused:checkpoint-rollback", env=honest[0], cos=honest[1], size=honest[2],
                 label="honest smaller checkpoint now looks like rollback")
    return s


@fixture
def checkpoint_time():
    s = base("checkpoint-time", "LIFE-16: issuance and age bounds")
    s.clock(10)
    env = s.w.log.checkpoint(1000)
    cos = [w.cosign(env, s.w.log.tree.consistency, 10) for w in s.w.witnesses]
    s.checkpoint("refused:checkpoint-time", env=env, cos=cos, size=s.w.log.tree.size,
                 label="issued in the future")
    s.clock(4 * H + 100)
    env = s.w.log.checkpoint(4 * H + 100, issued=50)
    s.checkpoint("refused:checkpoint-time", env=env, cos=[w.cosign(
        env, s.w.log.tree.consistency, 4 * H + 100) for w in s.w.witnesses],
        size=s.w.log.tree.size, label="older than max age")
    return s


# ----- status lifecycle ---------------------------------------------------------
@fixture
def withdrawal_precedence():
    s = base("withdrawal-precedence", "LIFE-4/6/10/11: newer withdrawal beats older positive")
    s.accept(PA, "ok")
    pa = s.w.pubs[PA]
    old_status, old_disc = pa.status[RA], pa.discovery
    s.clock(100)
    wenv, wrid = s.w.set_status(PA, RA, state="withdrawn", reason="erroneous-facts")
    s.refresh(PA, "ok")
    s.use(RA, "refused:withdrawn")
    s.use(RA2, "fresh", label="other variant unaffected")
    s.status(old_status, "refused:rollback", label="older still-signed active status")
    s.refresh(PA, "refused:rollback", env=old_disc, label="older discovery replay")
    s.use(RA, "refused:withdrawn")
    s.clock(200)
    renv, _ = s.w.set_status(PA, RA, state="active", reverses=wrid)
    s.status(renv, "ok", label="reinstatement naming the withdrawal")
    s.use(RA, "fresh")
    return s


@fixture
def withdrawal_expiry():
    s = base("withdrawal-expiry", "LIFE-11: a withdrawal's expiry never reinstates")
    s.accept(PA, "ok")
    s.clock(100)
    wenv, _ = s.w.set_status(PA, RA, state="withdrawn", reason="removed-upstream")
    s.status(wenv, "ok")
    s.clock(30000)
    s.use(RA, "refused:withdrawn")
    s.status(wenv, "ok:duplicate", label="repeated withdrawal")
    s.w.renew_all()
    s.checkpoint("ok")
    s.refresh(PA, "ok", label="renewal round still carries the withdrawal")
    s.use(RA, "refused:withdrawn")
    s.use(RA2, "fresh")
    return s


@fixture
def withdrawal_during_grace():
    s = base("withdrawal-during-grace", "DEC-6: grace never overrides known adverse status")
    s.accept(PA, "ok")
    s.clock(7300)
    s.use(RA, "stale@7200")
    wenv, _ = s.w.set_status(PA, RA, state="withdrawn", reason="hazardous-data",
                             purge=[R("object-1")])
    s.status(wenv, "ok", label="withdrawal while offline from log")
    s.use(RA, "refused:purged")
    return s


@fixture
def purge_reinstatement():
    s = base("purge-no-reinstatement", "LIFE-11: no reinstatement where purge was required")
    s.accept(PA, "ok")
    wenv, wrid = s.w.set_status(PA, RA, state="withdrawn", reason="confidential-content",
                                purge=[R("secret-object")], purge_scope="public")
    s.status(wenv, "ok")
    s.use(RA, "refused:purged")
    renv, _ = s.w.set_status(PA, RA, state="active", reverses=wrid)
    s.status(renv, "refused:reinstatement-forbidden")
    oth, _ = s.w.set_status(PA, RA, state="active", reverses=R("other"))
    s.status(oth, "refused:withdrawn", label="reinstatement naming another record")
    return s


@fixture
def equivocation():
    s = base("equivocation", "LIFE-10: different record at the same sequence")
    s.accept(PA, "ok")
    a, _ = s.w.op.status(RA, 0, s.w.status_validity, seq=5)
    b, _ = s.w.op.status(RA, 1, s.w.status_validity, seq=5)
    s.status(a, "ok")
    s.status(a, "ok:duplicate")
    s.status(b, "refused:equivocation")
    return s


@fixture
def superseded():
    s = base("superseded", "LIFE-5: keep serving marked, never newly select")
    s.accept(PA, "ok")
    s.w.set_status(PA, RA, state="superseded", successor=R("alpha-host-v2"))
    s.refresh(PA, "ok")
    s.use(RA, "fresh+superseded")
    s.clock(7300)
    s.use(RA, "stale+superseded@7200")
    return s


@fixture
def superseded_new_client():
    s = base("superseded-new-selection", "LIFE-5: a superseded root is not newly accepted")
    s.w.set_status(PA, RA, state="superseded", successor=R("alpha-host-v2"))
    s.w.set_status(PB, RB, state="superseded", successor=R("beta-host-v2"))
    s.checkpoint("ok")
    s.accept(PA, "ok", label="superseded variant excluded, sibling accepted")
    s.use(RA, "refused:not-accepted")
    s.use(RA2, "fresh")
    s.accept(PB, "refused:not-active", label="sole root superseded")
    return s


@fixture
def withdrawn_at_first_acceptance():
    s = base("withdrawn-at-first-acceptance", "A discovery embedding a withdrawal")
    s.w.set_status(PA, RA, state="withdrawn", reason="license", purge=[R("o")])
    s.w.set_status(PB, RB, state="withdrawn", reason="erroneous-facts")
    s.checkpoint("ok")
    s.accept(PA, "ok", label="withdrawn variant excluded, sibling accepted")
    s.use(RA, "refused:purged", label="the withdrawal is retained")
    s.use(RA2, "fresh")
    s.accept(PB, "refused:withdrawn", label="sole root withdrawn")
    s.use(RB, "refused:withdrawn", label="retained although acceptance was refused")
    return s


# ----- persistence ---------------------------------------------------------------
@fixture
def restart_and_loss():
    s = base("restart-and-lost-state", "TRUST-7, LIFE-8/10: persisted rollback state")
    s.accept(PA, "ok")
    pa = s.w.pubs[PA]
    old_status, old_disc = pa.status[RA], pa.discovery
    s.clock(100)
    wenv, _ = s.w.set_status(PA, RA, state="withdrawn", reason="publisher-request")
    s.status(wenv, "ok")
    s.restart()
    s.use(RA, "refused:withdrawn", label="after restart")
    s.status(old_status, "refused:rollback", label="replay after restart")
    s.use(RA2, "fresh")
    s.lose()
    s.use(RA2, "refused:state-lost", label="cached view without rollback state")
    s.checkpoint("ok", label="checkpoint after reinstall")
    s.accept(PA, "ok", env=old_disc, label="GAP: pre-withdrawal discovery re-accepted")
    s.use(RA, "fresh", label="GAP: withdrawn root fresh again after state loss")
    return s


# ----- anchors, rotation, compromise ----------------------------------------------
def _anchor_ab(s, env, version, adds=None, removes=(), old_sigs=None, new_sigs=None,
               new_threshold=2, pred_ok=True):
    p = canon.dec(_body(env))["predicate"]
    adds = adds if adds is not None else {x["kid"]: x["kinds"] for x in p["signers"]}
    return {"version": version, "pred_ok": pred_ok, "old_sigs": 3 if old_sigs is None
            else old_sigs, "new_sigs": 3 if new_sigs is None else new_sigs,
            "new_threshold": new_threshold, "adds": adds, "removes": list(removes),
            "expiry": p["expiry"]}


@fixture
def rotation_and_retirement():
    s = base("rotation-retirement", "AUTH-2/3, LIFE-12, LIFE-15: rotation with retirement")
    k1, k2 = s.w.pub_keys[0], s.w.spare_keys[0]
    s.accept(PA, "ok")
    v2 = s.w.op.rotate(0, add=[k2])
    s.checkpoint("ok")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2), label="v2 adds K2")
    s.w.renew_all()                                   # now signed by K2
    s.checkpoint("ok")
    s.accept(PB, "ok", label="first acceptance of a K2 record")
    s.refresh(PA, "ok", label="renewal by K2")
    v3 = s.w.op.rotate(0, add=[], remove=[k1], disposition="retired")
    s.checkpoint("ok")
    s.anchor(v3, "ok", _anchor_ab(s, v3, 3, removes=[(k1.kid, "retired")]), label="v3 retires K1")
    s.use(RA, "fresh", label="view renewed under K2")
    return s


@fixture
def retired_history():
    s = base("retired-history", "LIFE-12: retired key needs log-order proof")
    k1, k2 = s.w.pub_keys[0], s.w.spare_keys[0]
    hist_disc = s.w.pubs[PB].discovery                # K1, logged before retirement
    v2 = s.w.op.rotate(0, add=[k2], remove=[k1], disposition="retired")
    s.checkpoint("ok")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2, removes=[(k1.kid, "retired")]))
    s.accept(PB, "refused:retired-signer", env=hist_disc,
             label="historical K1 discovery: embedded K1 status has no log position")
    late, _ = s.w.op.status(RB, 0, s.w.status_validity, key=k1)
    s.checkpoint("ok")
    s.status(late, "refused:retired-signer", incl=s.w.inclusion_for(late),
             label="K1 record logged after retirement")
    return s


@fixture
def retired_bindings():
    s = base("retired-bindings", "LIFE-12: permanent bindings by a retired key need log order")
    k1, k2 = s.w.pub_keys[0], s.w.spare_keys[0]
    v2 = s.w.op.rotate(0, add=[k2])
    s.w.renew_all()                                   # discovery + status now by K2
    v3 = s.w.op.rotate(0, add=[], remove=[k1], disposition="retired")
    s.checkpoint("ok")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2))
    s.anchor(v3, "ok", _anchor_ab(s, v3, 3, removes=[(k1.kid, "retired")]))
    s.accept(PA, "refused:retired-signer", label="K1 admission/result without log position")
    s.accept(PA, "ok", binding_proofs=True, label="with inclusion proofs before retirement")
    s.use(RA, "fresh")
    return s


@fixture
def missed_rotations():
    s = base("missed-rotations", "AUTH-3: validate each intermediate anchor in order")
    k2, k3 = s.w.spare_keys[0], s.w.spare_keys[1]
    v2 = s.w.op.rotate(0, add=[k2])
    v3 = s.w.op.rotate(0, add=[k3])
    s.checkpoint("ok")
    s.anchor(v3, "refused:anchor-skip", _anchor_ab(s, v3, 3), label="v3 before v2")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2))
    s.anchor(v3, "ok", _anchor_ab(s, v3, 3))
    s.anchor(v2, "refused:anchor-rollback", _anchor_ab(s, v2, 2), label="v2 replayed")
    return s


@fixture
def anchor_threshold():
    s = base("anchor-threshold", "AUTH-2: both thresholds, update authorities only")
    k2 = s.w.spare_keys[0]
    u = s.w.update_keys
    bad = s.w.op.rotate(0, add=[k2], sign_with=[u[0]])
    s.checkpoint("ok")
    s.anchor(bad, "refused:anchor-threshold", _anchor_ab(s, bad, 2, old_sigs=1, new_sigs=1),
             label="one of three update keys")
    s.w.op.anchors.pop()
    s.w.op.removals.clear()
    pub_signed = s.w.op.issue_anchor(0, sign_with=[s.w.pub_keys[0], k2, u[0]])
    s.checkpoint("ok:renewed", label="checkpoint: same statement, so same leaf")
    s.anchor(pub_signed, "refused:anchor-threshold",
             _anchor_ab(s, pub_signed, 2, old_sigs=1, new_sigs=1),
             label="publication keys do not count")
    s.accept(PA, "ok")
    s.use(RA, "fresh")
    return s


@fixture
def compromise():
    s = base("compromise", "LIFE-4/12: compromise disqualifies retained views until re-signed")
    k1, k2 = s.w.pub_keys[0], s.w.spare_keys[0]
    s.accept(PA, "ok")
    old_disc = s.w.pubs[PA].discovery
    s.clock(60)
    v2 = s.w.op.rotate(60, add=[k2], remove=[k1], disposition="compromised")
    s.checkpoint("ok")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2, removes=[(k1.kid, "compromised")]))
    s.use(RA, "refused:compromised-signer")
    s.refresh(PA, "refused:compromised-signer", env=old_disc, label="K1 record after compromise")
    s.w.renew_all()                                   # re-signed by K2
    s.checkpoint("ok")
    s.refresh(PA, "ok", label="status and discovery re-signed by K2")
    s.use(RA, "refused:compromised-signer", label="admission/result still by K1")
    s.w.reissue_bindings(PA, R("alpha-artifact"))
    s.w.reissue_discovery(PA)
    s.checkpoint("ok")
    s.accept(PA, "ok", label="re-accept with re-issued bindings")
    s.use(RA, "fresh")
    return s


@fixture
def authority_ordering():
    s = base("authority-ordering", "LIFE-15: record by new key logged before its grant")
    k2 = s.w.spare_keys[0]
    s.w.op.signers[k2.kid] = (k2, ["admission", "result", "discovery", "status"])
    s.w.op.active_key = k2
    early = s.w.reissue_discovery(PB)                  # logged before v2
    s.w.op.signers.pop(k2.kid)
    v2 = s.w.op.rotate(0, add=[k2])
    s.checkpoint("ok")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2))
    s.accept(PB, "refused:authority-ordering", env=early)
    return s


@fixture
def signer_kind():
    s = base("signer-kind", "TRUST-2: key listed for status only signs discovery")
    k2 = s.w.spare_keys[0]
    v2 = s.w.op.rotate(0, add=[k2])
    s.w.op.signers[k2.kid] = (k2, ["status"])
    s.w.op.anchors.pop()
    v2 = s.w.op.issue_anchor(0, sign_with=s.w.update_keys)
    s.w.op.active_key = k2
    d = s.w.reissue_discovery(PB)
    s.checkpoint("ok")
    s.anchor(v2, "ok", _anchor_ab(s, v2, 2))
    s.accept(PB, "refused:signer-kind", env=d)
    return s


def run_all():
    out = []
    for f in FIXTURES:
        s = f()
        rows = s.run()
        out.append({"fixture": s.name, "doc": s.doc, "rows": rows,
                    "ok": all(r["client"] == r["oracle"] == r["expected"] for r in rows)})
    return out
