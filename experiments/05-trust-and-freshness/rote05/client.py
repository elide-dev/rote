"""Consumer acceptance path: anchors, checkpoints, discovery, status, use, purge.

Gates follow TRUST-30's dependency order and stop the dependent branch on the
first failure, raising `Refused(reason)`. Every decision the client makes about
using a root goes through `use()`, which returns a `Decision`.

Persistent rollback state (TRUST-7, LIFE-10, LIFE-17, LIFE-8 adverse
transitions) lives in one JSON document written through a `Store` on `commit()`.
The client commits after every validated transition and before reporting it
usable (AUTH-4). `Client.restart()` reloads from the store; a lost or corrupt
store reinstalls from the shipped anchor; cached views that outlive their
rollback state (`mark_lost`) are refused as `state-lost` until re-accepted, so
they never get stale use (LIFE-8, TRUST-7).

Time: the clock returns (t, uncertainty). With uncertainty above the policy
bound the client claims no freshness and extends no stale use (LIFE-8). With it
inside the bound, expiry checks use the conservative upper time t + u, and
issuance checks the lower time t - u.
"""

import json
from dataclasses import dataclass

from . import canon, keys, merkle, records
from .envelope import (CHECKPOINT_PAYLOAD, COSIG_PAYLOAD, Refused, open_bounded, record_id,
                       verified_keyids)


@dataclass(frozen=True)
class Decision:
    verdict: str                 # fresh | stale | refused
    reason: str = ""             # refusal reason
    labels: tuple = ()           # superseded
    cutoff: int | None = None    # evidence cutoff for stale answers

    def key(self):
        return (self.verdict, self.reason, tuple(sorted(self.labels)))


class MemStore:
    """Holds the serialized state bytes (a restart round-trips through them)."""

    def __init__(self):
        self.data = None
        self.writes = 0
        self.bytes_written = 0

    def save(self, b: bytes):
        self.data = b
        self.writes += 1
        self.bytes_written += len(b)

    def load(self):
        return self.data

    def lose(self):
        self.data = None


class FileStore(MemStore):
    def __init__(self, path):
        super().__init__()
        self.path = path

    def save(self, b):
        tmp = self.path.with_suffix(".tmp")
        tmp.write_bytes(b)
        tmp.replace(self.path)
        self.writes += 1
        self.bytes_written += len(b)

    def load(self):
        return self.path.read_bytes() if self.path.exists() else None

    def lose(self):
        if self.path.exists():
            self.path.unlink()


def _skey(*parts):
    return "|".join(parts)


class Client:
    def __init__(self, policy, shipped_anchor: bytes, clock, store=None):
        self.p = policy
        self.limits = policy["limits"]
        self.clock = clock
        self.store = store or MemStore()
        self.shipped_anchor = shipped_anchor
        self.counters = {"verify": 0, "proof_hashes": 0, "commits": 0}
        loaded = self.store.load()
        if loaded is None:
            self._install()
        else:
            self._restore(loaded)

    # ----- state -------------------------------------------------------------
    def _install(self, lost=False):
        """Trusted installation (AUTH-1): the shipped operator anchor."""
        body, sigs = open_bounded(self.shipped_anchor, self.limits)
        kind, _, a = records.parse_statement(body)
        if kind != "anchor" or a["trust_domain"] != self.p["domain"]:
            raise Refused("anchor-policy", "shipped anchor")
        self.s = {"anchor": self._anchor_state(a, record_id(body)), "granted": {},
                  "removed": {}, "seqs": {}, "checkpoint": None, "adverse": {},
                  "views": {}, "lost": lost}
        for kid in self.s["anchor"]["signers"]:
            self.s["granted"][kid] = None
        self.commit()

    def _restore(self, b):
        try:
            s = json.loads(b)
            assert isinstance(s, dict) and {"anchor", "seqs", "views"} <= set(s)
            self.s = s
        except (ValueError, AssertionError):
            self.store.lose()
            self._install(lost=True)

    def commit(self):
        self.store.save(canon.enc(self.s))
        self.counters["commits"] += 1

    def restart(self):
        """Process restart: discard memory, reload persisted state."""
        b = self.store.load()
        if b is None:
            self._install(lost=True)
        else:
            self._restore(b)

    @staticmethod
    def _anchor_state(a, rid):
        return {"version": a["version"], "id": rid, "expiry": a["expiry"],
                "signers": {s["kid"]: {"pub": s["pub"], "kinds": s["kinds"]}
                            for s in a["signers"]},
                "update": {u["kid"]: u["pub"] for u in a["update_authorities"]},
                "threshold": a["threshold"]}

    # ----- time --------------------------------------------------------------
    def _time(self):
        t, u = self.clock()
        if u > self.p["max_clock_uncertainty"]:
            raise Refused("no-time")
        return t - u, t + u

    # ----- signatures --------------------------------------------------------
    def _verify_record(self, env, want_kind, incl=None):
        """Bounded parse, signature by a key the anchor lists for this kind,
        schema. Returns (predicate, record_id, signer kid). BOOT-1..3, TRUST-2."""
        body, sigs = open_bounded(env, self.limits)
        kind, subjects, pred = records.parse_statement(body)
        if kind != want_kind:
            raise Refused("wrong-kind", f"{kind} != {want_kind}")
        kid = pred["signer"]["identity"]
        rid = record_id(body)
        removed = self.s["removed"].get(kid)
        if removed and removed["disposition"] == "compromised":
            raise Refused("compromised-signer")                       # LIFE-12
        if removed:                                                   # retired
            pub = removed["pub"]
            if pub is None or incl is None or removed["cutoff"] is None or incl >= removed["cutoff"]:
                raise Refused("retired-signer")
        else:
            info = self.s["anchor"]["signers"].get(kid)
            if info is None:
                raise Refused("unknown-signer")
            if want_kind not in info["kinds"]:
                raise Refused("signer-kind")
            if pred["signer"]["tier"] != "operator":
                raise Refused("signer-kind", "tier")
            pub = info["pub"]
            grant = self.s["granted"].get(kid)
            if grant is not None and incl is not None and incl <= grant:   # LIFE-15
                raise Refused("authority-ordering")
        self.counters["verify"] += 1
        if kid not in verified_keyids(body, sigs, {kid: canon.b64d(pub)}):
            raise Refused("bad-signature")
        return pred, rid, kid

    def _sequence(self, kind, subject, seq, rid):
        """LIFE-10. Returns True if new, False if an exact duplicate."""
        k = _skey(self.p["domain"], kind, subject)
        cur = self.s["seqs"].get(k)
        if cur is not None:
            if seq < cur[0]:
                raise Refused("rollback")
            if seq == cur[0]:
                if rid != cur[1]:
                    raise Refused("equivocation")
                return False
        return True

    def _set_seq(self, kind, subject, seq, rid):
        self.s["seqs"][_skey(self.p["domain"], kind, subject)] = [seq, rid]

    # ----- anchors (TRUST-7, AUTH-2..5) --------------------------------------
    def update_anchor(self, env, incl=None):
        """Accept one successor anchor. `incl` = (index, path) under the accepted
        checkpoint; required because public transitions are logged (AUTH-5) and
        clients relying on granted authority or retirement cutoffs verify order."""
        body, sigs = open_bounded(env, self.limits)
        kind, _, a = records.parse_statement(body)
        if kind != "anchor":
            raise Refused("wrong-kind")
        cur = self.s["anchor"]
        rid = record_id(body)
        if a["trust_domain"] != self.p["domain"]:
            raise Refused("anchor-policy")
        if a["version"] <= cur["version"]:
            if a["version"] == cur["version"] and rid == cur["id"]:
                return "duplicate"
            raise Refused("anchor-rollback" if a["version"] < cur["version"]
                          else "equivocation")
        if a["version"] != cur["version"] + 1:
            raise Refused("anchor-skip")
        if a["predecessor"] != cur["id"]:
            raise Refused("anchor-predecessor")
        old = {k: canon.b64d(v) for k, v in cur["update"].items()}
        new = {u["kid"]: canon.b64d(u["pub"]) for u in a["update_authorities"]}
        self.counters["verify"] += len(sigs)
        ok = verified_keyids(body, sigs, {**old, **new})
        if len(ok & set(old)) < cur["threshold"] or len(ok & set(new)) < a["threshold"] \
                or a["threshold"] < 1:
            raise Refused("anchor-threshold")
        index = self._inclusion(rid, incl)
        nxt = self._anchor_state(a, rid)
        for kid in nxt["signers"]:
            if kid not in cur["signers"]:
                self.s["granted"][kid] = index
        for r in a["removals"]:
            if r["disposition"] not in records.DISPOSITIONS:
                raise Refused("schema", "disposition")
            if r["kid"] in self.s["removed"]:
                continue
            pub = cur["signers"].get(r["kid"], {}).get("pub")
            self.s["removed"][r["kid"]] = {"disposition": r["disposition"], "cutoff": index,
                                           "pub": pub}
            nxt["signers"].pop(r["kid"], None)
        self.s["anchor"] = nxt
        self.commit()                                                # AUTH-4
        return "accepted"

    # ----- checkpoints (LIFE-16/17, FRESH-5/6) -------------------------------
    def offer_checkpoint(self, cp_env, cosig_envs, proof=None):
        lo, hi = self._time()
        body, sigs = open_bounded(cp_env, self.limits, CHECKPOINT_PAYLOAD)
        log = self.p["log"]
        self.counters["verify"] += 1
        if log["kid"] not in verified_keyids(body, sigs, {log["kid"]: log["pub"]},
                                             CHECKPOINT_PAYLOAD):
            raise Refused("bad-signature", "checkpoint")
        cp = records.validate(canon.dec(body), records.CHECKPOINT, "checkpoint")
        if cp["log_id"] != log["log_id"] or cp["tree_alg"] != merkle.ALG:
            raise Refused("checkpoint-policy")
        if cp["issued"] > hi or hi >= cp["expiry"] or lo - cp["issued"] > self.p["max_checkpoint_age"]:
            raise Refused("checkpoint-time")
        # Witnesses: distinct accepted identities, each counted once (LIFE-17).
        counted = set()
        for ce in cosig_envs:
            try:
                cb, cs = open_bounded(ce, self.limits, COSIG_PAYLOAD)
                c = records.validate(canon.dec(cb), records.COSIG, "cosig")
            except Refused:
                continue
            pub = self.p["witnesses"].get(c["witness"])
            if pub is None or c["witness"] in counted:
                continue
            if (c["log_id"], c["tree_alg"], c["size"], c["root"]) != \
                    (cp["log_id"], cp["tree_alg"], cp["size"], cp["root"]):
                continue
            if c["cosigned"] > hi:
                continue
            self.counters["verify"] += 1
            if verified_keyids(cb, cs, {keys.key_id(pub): pub}, COSIG_PAYLOAD):
                counted.add(c["witness"])
        if len(counted) < self.p["witness_threshold"]:
            raise Refused("witness-threshold", f"{len(counted)}")
        cur = self.s["checkpoint"]
        outcome = "accepted"
        if cur is not None:
            if cp["size"] < cur["size"]:
                raise Refused("checkpoint-rollback")
            if cp["size"] == cur["size"]:
                if cp["root"] != cur["root"]:
                    raise Refused("checkpoint-fork")
                outcome = "renewed"
            elif proof is None or not merkle.verify_consistency(
                    cur["size"], cp["size"], bytes.fromhex(cur["root"]),
                    bytes.fromhex(cp["root"]), proof):
                raise Refused("consistency")
            else:
                self.counters["proof_hashes"] += len(proof)
            if cp["issued"] < cur["issued"]:
                # An older signed checkpoint never refreshes validity.
                raise Refused("checkpoint-rollback", "issued")
        self.s["checkpoint"] = {"size": cp["size"], "root": cp["root"], "issued": cp["issued"],
                                "expiry": cp["expiry"]}
        self.commit()
        return outcome

    def _current_checkpoint(self, hi):
        cp = self.s["checkpoint"]
        if cp is None:
            raise Refused("no-checkpoint")
        if hi >= cp["expiry"]:
            raise Refused("checkpoint-expired")
        return cp

    def _inclusion(self, rid, incl):
        if incl is None:
            raise Refused("not-logged", "no proof")
        _, hi = self._time()
        cp = self._current_checkpoint(hi)
        index, path = incl
        self.counters["proof_hashes"] += len(path)
        if not merkle.verify_inclusion(bytes.fromhex(rid), index, cp["size"], path,
                                       bytes.fromhex(cp["root"])):
            raise Refused("not-logged")
        return index

    # ----- status ------------------------------------------------------------
    def _status_checked(self, env, hi, want_root=None, incl=None):
        st, rid, kid = self._verify_record(env, "status", incl)
        if want_root is not None and st["root"] != want_root:
            raise Refused("subject-mismatch")
        return st, rid, kid

    def _status_precheck(self, st, rid, hi, first=False):
        """Pure check of one verified status record (LIFE-4/5/10/11).
        Returns "new", "dup" or "withdrawal"; raises Refused."""
        root = st["root"]
        k = _skey(self.p["domain"], "status", root)
        cur = self.s["seqs"].get(k)
        new = True
        if cur is not None:
            if st["sequence"] < cur[0]:
                raise Refused("rollback")
            if st["sequence"] == cur[0]:
                if rid != cur[1]:
                    raise Refused("equivocation")
                new = False
        if st["state"] == "withdrawn":
            return "withdrawal" if new else "dup"
        if not new and not first:
            return "dup"
        if hi >= st["expiry"]:
            raise Refused("expired", "status")
        if first and st["state"] != "active":
            raise Refused("not-active")
        adv = self.s["adverse"].get(root)
        if adv is not None and new:
            if st["reverses"] != adv["id"]:
                raise Refused("withdrawn")
            if adv["reason"] in records.PURGE_REASONS:
                raise Refused("reinstatement-forbidden")
        return "new" if new else "dup"

    def _status_commit(self, st, rid, kid):
        root = st["root"]
        if st["state"] == "withdrawn":
            # A verified withdrawal is adverse: honored even if expired; it
            # overrides any older positive record (LIFE-4, LIFE-6).
            self.s["adverse"][root] = {"seq": st["sequence"], "id": rid, "reason": st["reason"],
                                       "purge": st["purge"], "purge_scope": st["purge_scope"]}
        else:
            self.s["adverse"].pop(root, None)
        self._set_seq("status", root, st["sequence"], rid)
        v = self.s["views"].get(root)
        if v is not None:
            v["status"] = self._ev(st, rid, kid)

    @staticmethod
    def _ev(p, rid, kid):
        return {"seq": p["sequence"], "id": rid, "expiry": p["expiry"], "signer": kid,
                "state": p.get("state", "active"), "successor": p.get("successor")}

    def offer_status(self, env, incl=None):
        """A standalone status record (renewal or withdrawal)."""
        lo, hi = self._time()
        index = None
        if incl is not None:
            body, _ = open_bounded(env, self.limits)
            index = self._inclusion(record_id(body), incl)
        st, rid, kid = self._status_checked(env, hi, incl=index)
        if index is None and st["state"] != "withdrawn" and self.p.get("inclusion_on_renewal"):
            raise Refused("not-logged", "renewal")
        r = self._status_precheck(st, rid, hi)
        if r == "dup":
            return "duplicate"
        self._status_commit(st, rid, kid)
        self.commit()
        return "applied"

    def _embedded(self, d, hi):
        roots = set(d["roots"].values())
        out = {}
        for b64 in d["statuses"]:
            st, srid, skid = self._status_checked(canon.b64d(b64), hi)
            if st["root"] not in roots or st["root"] in out:
                raise Refused("subject-mismatch", "embedded status")
            out[st["root"]] = (st, srid, skid)
        return out

    # ----- discovery: first acceptance and refresh ----------------------------
    def accept(self, disc_env, incl, bundle: bytes, binding_incls=None):
        """First acceptance of a discovery record and its root bundle (BOOT-3..5,
        LIFE-4, LIFE-10, LIFE-17, TRUST-30 items 1-5). Returns accepted roots.
        `binding_incls` maps a binding record id to its inclusion proof: needed
        when a permanent binding record's signer has since been retired (LIFE-12)."""
        lo, hi = self._time()
        self._anchor_current(hi)
        body, _ = open_bounded(disc_env, self.limits)
        index = self._inclusion(record_id(body), incl)
        d, rid, kid = self._verify_record(disc_env, "discovery", index)
        if hi >= d["expiry"]:
            raise Refused("expired", "discovery")
        new = self._sequence("discovery", d["purl"], d["sequence"], rid)
        roots = set(d["roots"].values())
        statuses = self._embedded(d, hi)
        if set(statuses) != roots:
            raise Refused("missing-status")                          # LIFE-3
        self._check_bundle(d, bundle, roots, binding_incls or {})
        # Per subject (TRUST-30): a withdrawn or non-active variant is excluded
        # (a withdrawal is retained as adverse); an expired, rolled-back or
        # equivocating status refuses the whole record set.
        excluded, withdrawals, accepted = None, [], []
        for r in sorted(statuses):
            st, srid, skid = statuses[r]
            try:
                pre = self._status_precheck(st, srid, hi, first=True)
            except Refused as e:
                if e.reason != "not-active":
                    raise
                excluded = excluded or e
                continue
            if st["state"] == "withdrawn":
                if pre == "withdrawal":
                    withdrawals.append(statuses[r])
                excluded = excluded or Refused("withdrawn")
                continue
            accepted.append(r)
        for x in withdrawals:
            self._status_commit(*x)
        if not accepted:
            self.commit()
            raise excluded
        for r in accepted:
            self._status_commit(*statuses[r])
        if new:
            self._set_seq("discovery", d["purl"], d["sequence"], rid)
        de = self._ev(d, rid, kid)
        for r in accepted:
            st, srid, skid = statuses[r]
            self.s["views"][r] = {"purl": d["purl"], "disc": de,
                                  "status": self._ev(st, srid, skid), "lost": False,
                                  "bind_signers": sorted(self._bind_signers)}
        self.commit()
        return accepted

    def _check_bundle(self, d, bundle, roots, binding_incls):
        want = d["bundle"]
        if want["schema"] != records.BUNDLE_SCHEMA:
            raise Refused("unsupported-schema", "bundle")
        if want["length"] > self.limits["max_bundle_bytes"]:
            raise Refused("bundle-cap")
        if len(bundle) != want["length"]:
            raise Refused("bundle-length")                           # BOOT-4
        if canon.hexdigest(bundle) != want["digest"]:
            raise Refused("bundle-digest")
        try:
            b = records.validate(canon.dec(bundle), records.BUNDLE, "bundle")
        except ValueError:
            raise Refused("bundle-binding", "malformed") from None
        if b["schema"] != records.BUNDLE_SCHEMA or b["purl"] != d["purl"] \
                or set(b["roots"]) != roots:
            raise Refused("bundle-binding")                          # BOOT-5
        admissions, results = {}, {}
        self._bind_signers = set()
        for e in b["bindings"]:
            env = canon.b64d(e)
            body, _ = open_bounded(env, self.limits)
            kind, _, _ = records.parse_statement(body)
            if kind not in ("admission", "result"):
                raise Refused("bundle-binding", kind)
            brid = record_id(body)
            bi = binding_incls.get(brid)
            p, brid, bkid = self._verify_record(env, kind,
                                                self._inclusion(brid, bi) if bi else None)
            self._bind_signers.add(bkid)
            if kind == "admission":
                admissions[brid] = p
            else:
                results[p["output_root"]] = p
        for r in roots:
            res = results.get(r)
            if res is None or res["admission"] not in admissions or \
                    admissions[res["admission"]]["purl"] != d["purl"]:
                raise Refused("bundle-binding", "result/admission")  # TRUST-30 item 5

    def refresh(self, disc_env, incl=None):
        """Renew an accepted view's discovery and embedded statuses. Grace is not
        restarted by replayed evidence: only a newer, unexpired record changes
        expiries. Embedded withdrawals take effect even if the discovery is stale."""
        lo, hi = self._time()
        index = None
        body, _ = open_bounded(disc_env, self.limits)
        if incl is not None:
            index = self._inclusion(record_id(body), incl)
        elif self.p.get("inclusion_on_renewal"):
            raise Refused("not-logged", "renewal")
        d, rid, kid = self._verify_record(disc_env, "discovery", index)
        statuses = self._embedded(d, hi)
        changed = False
        for r in sorted(statuses):
            st, srid, skid = statuses[r]
            if st["state"] == "withdrawn" and \
                    self._status_precheck(st, srid, hi) == "withdrawal":
                self._status_commit(st, srid, skid)
                changed = True
        try:
            new = self._sequence("discovery", d["purl"], d["sequence"], rid)
            if not new:
                return "duplicate"
            if hi >= d["expiry"]:
                raise Refused("expired", "discovery")
            todo = []
            for r in sorted(statuses):
                st, srid, skid = statuses[r]
                if st["state"] != "withdrawn" and \
                        self._status_precheck(st, srid, hi) == "new":
                    todo.append(statuses[r])
            for x in todo:
                self._status_commit(*x)
            self._set_seq("discovery", d["purl"], d["sequence"], rid)
            de = self._ev(d, rid, kid)
            for r in d["roots"].values():
                v = self.s["views"].get(r)
                if v is not None:
                    v["disc"] = de
            changed = True
            return "applied"
        finally:
            if changed:
                self.commit()

    # ----- use (LIFE-4/5/6/8, TRUST-30 item 4) --------------------------------
    def _anchor_current(self, hi):
        if hi >= self.s["anchor"]["expiry"]:
            raise Refused("anchor-expired")

    def use(self, root) -> Decision:
        try:
            lo, hi = self._time()
        except Refused as e:
            return Decision("refused", e.reason)
        v = self.s["views"].get(root)
        adv = self.s["adverse"].get(root)
        if adv is not None:
            reason = "purged" if adv["reason"] in records.PURGE_REASONS else "withdrawn"
            return Decision("refused", reason)
        if v is None:
            return Decision("refused", "not-accepted")
        if v.get("lost"):
            return Decision("refused", "state-lost")
        for kid in [v["status"]["signer"], v["disc"]["signer"]] + v.get("bind_signers", []):
            r = self.s["removed"].get(kid)
            if r is not None and r["disposition"] == "compromised":
                return Decision("refused", "compromised-signer")
        labels = ["superseded"] if v["status"]["state"] == "superseded" else []
        cp = self.s["checkpoint"]
        expiries = [v["status"]["expiry"], v["disc"]["expiry"], self.s["anchor"]["expiry"],
                    cp["expiry"] if cp else 0]
        first = min(expiries)
        if hi < first:
            return Decision("fresh", labels=tuple(labels))
        if hi < first + self.p["stale_grace"]:
            return Decision("stale", labels=tuple(labels), cutoff=first)
        return Decision("refused", "stale-deadline")

    def views(self):
        return list(self.s["views"])

    def mark_lost(self):
        """Persistent rollback state is gone but cached views remain on disk:
        they may not be used until re-accepted."""
        self.store.lose()
        views = self.s["views"]
        self._install(lost=True)
        for r, v in views.items():
            v["lost"] = True
            self.s["views"][r] = v
        self.commit()
