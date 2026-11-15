"""Discrete-event simulation of the control plane on 00's real catalog.

Real code paths: the operator signs every record (Ed25519), appends every
BindingRecordId to an RFC 9162 tree, signs checkpoints; witnesses verify and
cosign; every client runs the full `Client` acceptance, refresh, anchor and use
logic on the served bytes. Simulated: the clock, network latency, transfer time,
endpoint outages, client connectivity and partitions. CPU time of client
verification and operator signing is measured with perf_counter on this host.

The sim keeps its own ledger of what evidence each client successfully received
(expiry, signer, delivered withdrawals) and checks every sampled `use()`
against it: no use after a delivered withdrawal, no "fresh" past the ledger's
earliest expiry, no "stale" past expiry + grace, no use of evidence signed by a
key after the client accepted its compromise. Violations are counted, not hidden.
"""

import heapq
import math
import random
import time
from collections import Counter, defaultdict

from . import canon
from .client import Client, MemStore
from .envelope import Refused, open_bounded, record_id
from .records import PURGE_REASONS
from .world import World

H = 3600
MIN = 60


class Net:
    """Latency lognormal(median, sigma) + bytes/bandwidth; scheduled outages."""

    def __init__(self, cfg, rng):
        self.median = cfg["latency_median_ms"] / 1000
        self.sigma = cfg["latency_sigma"]
        self.bw = cfg["bandwidth_mib_s"] * (1 << 20)
        self.timeout = cfg["timeout_s"]
        self.conc = cfg["concurrency"]
        self.rng = rng
        self.outages = defaultdict(list)     # endpoint -> [(start, end)]
        self.partitions = []                 # (start, end, set(client idx))

    def up(self, endpoint, t):
        return not any(a <= t < b for a, b in self.outages[endpoint])

    def partitioned(self, ci, t):
        return any(a <= t < b and ci in who for a, b, who in self.partitions)

    def rtt(self, nbytes):
        return self.median * math.exp(self.sigma * self.rng.gauss(0, 1)) + nbytes / self.bw

    def makespan(self, durations):
        lanes = [0.0] * max(1, self.conc)
        for d in durations:
            i = lanes.index(min(lanes))
            lanes[i] += d
        return max(lanes) if durations else 0.0


def _body(env):
    return canon.b64d(canon.dec(env)["payload"])


def _pred(env):
    return canon.dec(_body(env))["predicate"]


class SimClient:
    def __init__(self, idx, name, roots, purls, profile, client):
        self.idx, self.name, self.profile = idx, name, profile
        self.roots, self.purls = roots, purls
        self.c = client
        self.ledger = {}              # root -> {"status": exp, "disc": exp, "signers": set}
        self.cp_exp = 0
        self.withdrawn_known = {}     # root -> time delivered
        self.compromised_known = set()
        self.cold_done = False
        self.cold = None              # (network s, cpu s, requests, bytes)
        self.compromise_known_at = None
        self.gen = 0
        self.disc_due = 0
        self.force_disc = True
        self.handled = set()
        self.lost_at = None


class Sim:
    def __init__(self, cand, sim_cfg, workload, key_source, seed):
        self.cand, self.cfg = cand, sim_cfg
        self.rng = random.Random(seed)
        self.net = Net(sim_cfg["network"], random.Random(seed + 1))
        V = int(cand["status_validity_h"] * H)
        self.V = V
        self.grace = int(cand["stale_grace_h"] * H)
        self.cp_validity = int(cand["checkpoint_validity_h"] * H)
        self.cp_every = int(cand["checkpoint_interval_min"] * MIN)
        self.w = World(key_source, n_witnesses=cand["witnesses"],
                       witness_threshold=cand["witness_threshold"], now=0,
                       status_validity=V,
                       discovery_validity=int(cand.get("discovery_validity_h",
                                                       cand["status_validity_h"]) * H),
                       checkpoint_validity=int(cand["checkpoint_validity_h"] * H),
                       max_checkpoint_age=int(cand["checkpoint_validity_h"] * H),
                       max_clock_uncertainty=sim_cfg["max_clock_uncertainty_s"],
                       stale_grace=self.grace,
                       inclusion_on_renewal=cand["inclusion_on_renewal"])
        self.wl = workload
        self.horizon = int(cand.get("horizon_days", sim_cfg["horizon_days"]) * 86400)
        self.m = Counter()
        self.samples = defaultdict(list)
        self.events = []
        self._seq = 0
        self.violations = []
        self.withdrawals = []          # dicts
        self.anchor_envs = [self.w.shipped_anchor]
        self.disc_index = {}           # purl -> leaf index of current discovery
        self.compromise_at = None
        self.recovery = {}
        self.exposure = {}

    # ----- events -------------------------------------------------------------
    def at(self, t, kind, *args):
        self._seq += 1
        heapq.heappush(self.events, (t, self._seq, kind, args))

    def publish_all(self):
        t0 = time.perf_counter()
        for purl, roots in self.wl["purls"].items():
            variants = {f"v{i}:{self.wl['roots'][r]['target']}": r for i, r in enumerate(roots)}
            self.w.publish(purl, variants,
                           artifact_sha256=self.wl["roots"][roots[0]]["artifact_sha256"])
        self.m["publish_cpu_s"] += time.perf_counter() - t0

    def setup(self):
        self.publish_all()
        self.checkpoint(0)
        profiles = self.cfg["profiles"]
        names = sorted(profiles)
        self.clients = []
        for i, cons in enumerate(self.wl["consumers"]):
            prof = names[i % len(names)]
            purls = sorted({self.wl["roots"][r]["purl"] for r in cons["roots"]})
            t = [0]
            c = Client(self.w.policy, self.w.shipped_anchor, lambda t=t: (t[0], 0), MemStore())
            sc = SimClient(i, cons["name"], cons["roots"], purls, profiles[prof], c)
            sc.tref = t
            sc.pname = prof
            self.clients.append(sc)
            self.at(self.rng.uniform(0, 600), "client", i)
        renew_every = int(self.V * self.cand["renew_fraction"])
        self.at(renew_every, "renew")
        self.at(self.cp_every, "checkpoint")
        for t in range(0, self.horizon, self.cfg["use_sample_min"] * MIN):
            self.at(t + 1, "sample")
        for ev in self.cfg["scenario"]:
            self.at(int(ev["at_h"] * H), ev["kind"], ev)
        n = self.cfg["withdrawals"]
        catalog = sorted(self.wl["roots"])
        reasons = self.cfg["withdrawal_reasons"]
        for k in range(n):
            t = int(self.rng.uniform(0.1, 0.9) * self.horizon)
            # Withdraw roots consumers actually use, so delay is observable.
            cons = self.wl["consumers"][k % len(self.wl["consumers"])]
            root = self.rng.choice(cons["roots"]) if cons["roots"] else self.rng.choice(catalog)
            self.at(t, "withdraw", root, reasons[k % len(reasons)])

    # ----- operator -----------------------------------------------------------
    def checkpoint(self, t):
        self.w.now = t
        t0 = time.perf_counter()
        v0 = sum(w.verify_ops for w in self.w.witnesses)
        self.w.checkpoint()
        self.m["checkpoint_cpu_s"] += time.perf_counter() - t0
        self.m["checkpoints"] += 1
        self.m["witness_cosigs"] += len(self.w.cp[1])
        self.m["witness_verify_ops"] += sum(w.verify_ops for w in self.w.witnesses) - v0

    def ev_checkpoint(self, t):
        self.checkpoint(t)
        self.at(t + self.cp_every, "checkpoint")

    def ev_renew(self, t, resign_withdrawals=False):
        self.w.now = t
        s0, b0 = self.w.op.signatures, self.w.op.records_bytes
        t0 = time.perf_counter()
        for purl, pub in self.w.pubs.items():
            for r in pub.roots.values():
                st = World._state_of(pub.status[r])
                if st["state"] == "withdrawn":
                    if resign_withdrawals:
                        pub.status[r] = self.w.op.status(
                            r, t, self.V, state="withdrawn", reason=st["reason"],
                            purge=st["purge"], purge_scope=st["purge_scope"])[0]
                        self.m["withdrawal_resignatures"] += 1
                    continue
                pub.status[r] = self.w.op.status(r, t, self.V, state=st["state"],
                                                 successor=st["successor"])[0]
            self.w.reissue_discovery(purl)
        self.m["renew_cpu_s"] += time.perf_counter() - t0
        self.m["renewal_rounds"] += 1
        self.m["renewal_signatures"] += self.w.op.signatures - s0
        self.m["renewal_record_bytes"] += self.w.op.records_bytes - b0
        self.checkpoint(t)            # operator policy: checkpoint right after a batch
        if not resign_withdrawals:
            self.at(t + int(self.V * self.cand["renew_fraction"]), "renew")

    def ev_withdraw(self, t, root, reason):
        self.w.now = t
        purl = self.wl["roots"][root]["purl"]
        purge = [self.wl["roots"][root]["facts_digest"]] if reason in PURGE_REASONS else []
        st = World._state_of(self.w.pubs[purl].status[root])
        if st["state"] == "withdrawn":
            return
        self.w.set_status(purl, root, state="withdrawn", reason=reason, purge=purge)
        self.checkpoint(t)
        self.withdrawals.append({"root": root, "purl": purl, "t": t, "reason": reason,
                                 "observed": {}, "stopped": {}})

    def ev_outage(self, t, ev):
        self.net.outages[ev["endpoint"]].append((t, t + int(ev["hours"] * H)))
        if ev["endpoint"].startswith("witness-"):
            self.at(t, "witness_down", ev["endpoint"], int(ev["hours"] * H))

    def ev_witness_down(self, t, wid, dur):
        self.w.witness_up[wid] = False
        self.at(t + dur, "witness_up", wid)

    def ev_witness_up(self, t, wid):
        self.w.witness_up[wid] = True

    def ev_partition(self, t, ev):
        share = ev["client_share"]
        who = {c.idx for c in self.clients if (c.idx * 7919) % 100 < share * 100}
        self.net.partitions.append((t, t + int(ev["hours"] * H), who))

    def ev_rotate(self, t, ev):
        """Add a new publication key and sign with it from now on; retire the old
        key after `retire_after_h` (an overlap of at least one validity period)."""
        self.w.now = t
        new = self.w.spare_keys[ev.get("key", 0)]
        old = self.w.op.active_key
        env = self.w.op.rotate(t, add=[new])
        self.anchor_envs.append(env)
        self.ev_renew(t, resign_withdrawals=True)
        self.at(t + int(ev["retire_after_h"] * H), "retire", old)
        self.m["rotations"] += 1

    def ev_retire(self, t, old):
        self.w.now = t
        env = self.w.op.rotate(t, add=[], remove=[old], disposition="retired")
        self.anchor_envs.append(env)
        self.checkpoint(t)

    def ev_compromise(self, t, ev):
        """The active publication key is compromised: a successor anchor removes
        it as compromised and adds a new key; the operator re-signs everything."""
        self.w.now = t
        bad = self.w.op.active_key
        new = self.w.spare_keys[ev.get("key", 1)]
        env = self.w.op.rotate(t, add=[new], remove=[bad], disposition="compromised")
        self.anchor_envs.append(env)
        self.compromised_kid = bad.kid
        s0 = self.w.op.signatures
        t0 = time.perf_counter()
        rebound = 0
        for purl, pub in self.w.pubs.items():
            if _pred(pub.admission_env)["signer"]["identity"] == bad.kid:
                root0 = next(iter(pub.roots.values()))
                rebound += self.w.reissue_bindings(purl, self.wl["roots"][root0]["artifact_sha256"])
        self.m["compromise_rebound_records"] = rebound
        self.ev_renew(t, resign_withdrawals=True)
        self.m["compromise_resign_signatures"] = self.w.op.signatures - s0
        self.m["compromise_resign_cpu_s"] = time.perf_counter() - t0
        self.compromise_at = t

    def ev_restart(self, t, ev):
        for c in self.clients:
            if (c.idx * 31) % 100 < ev["client_share"] * 100:
                c.c.restart()
                self.m["restarts"] += 1

    def ev_lose_state(self, t, ev):
        c = self.clients[ev["client"] % len(self.clients)]
        c.c.mark_lost()
        c.ledger = {}
        c.cold_done = False
        c.lost_at = t
        c.force_disc = True
        self.m["state_losses"] += 1
        c.gen += 1
        self.at(t, "client", c.idx, c.gen)  # detected at start-up: re-bootstrap now

    # ----- clients ------------------------------------------------------------
    def online(self, c, t):
        p = c.profile
        if "offline_daily" in p:
            a, b = p["offline_daily"]
            h = ((t + self.cfg.get("start_hour_of_day", 0) * H) % 86400) / H
            if (a <= h < b) if a < b else (h >= a or h < b):
                return False
        for a, b in p.get("offline_windows_h", []):
            if a * H <= t < b * H:
                return False
        return not self.net.partitioned(c.idx, t)

    def _call(self, c, fn, *a):
        t0 = time.perf_counter()
        try:
            r, err = fn(*a), None
        except Refused as e:
            r, err = None, e.reason
        dt = time.perf_counter() - t0
        return r, err, dt

    def ev_client(self, t, i, gen=0):
        c = self.clients[i]
        if gen != c.gen:
            return                          # superseded schedule
        c.tref[0] = t
        self.w.now = t
        retry = int(self.cfg["client_retry_min"] * MIN)
        # Two cadences: checkpoints by checkpoint validity, discovery/status by
        # status validity (a full refresh); each a fraction of its validity.
        cp_period = int(self.cp_validity * self.cand["refresh_fraction"])
        disc_period = int(self.V * self.cand["refresh_fraction"])
        period = min(cp_period, disc_period)
        if not self.online(c, t):
            self.m["client_offline_attempts"] += 1
            self.at(t + retry, "client", i, c.gen)
            return
        reqs, cpu, nbytes, failed = [], 0.0, 0, False
        # 1. checkpoint (+ cosignatures, consistency proof) from the log endpoint.
        if self.net.up("log", t):
            env, cos, size = self.w.cp
            cur = c.c.s["checkpoint"]
            proof = self.w.log.tree.consistency(cur["size"], size) \
                if cur and cur["size"] <= size else None
            b = len(env) + sum(map(len, cos)) + 32 * len(proof or [])
            reqs.append(self.net.rtt(b))
            nbytes += b
            r, err, dt = self._call(c, c.c.offer_checkpoint, env, cos, proof)
            cpu += dt
            if err:
                self.m[f"client_checkpoint_refused:{err}"] += 1
            else:
                c.cp_exp = c.c.s["checkpoint"]["expiry"]
        else:
            reqs.append(self.net.timeout)
            self.m["client_log_unreachable"] += 1
            failed = True
        # 2. anchors the client has not seen (with inclusion proofs).
        cur_v = c.c.s["anchor"]["version"]
        if cur_v < len(self.anchor_envs) and self.net.up("log", t) and c.c.s["checkpoint"]:
            for env in self.anchor_envs[cur_v:]:
                rid = record_id(_body(env))
                try:
                    incl = self.w.log.inclusion(rid, c.c.s["checkpoint"]["size"])
                except (KeyError, ValueError):
                    incl = None
                b = len(env) + 32 * len(incl[1] if incl else [])
                reqs.append(self.net.rtt(b))
                nbytes += b
                r, err, dt = self._call(c, c.c.update_anchor, env, incl)
                cpu += dt
                if err:
                    self.m[f"client_anchor_refused:{err}"] += 1
                    break
                for rem in _pred(env)["removals"]:
                    if rem["disposition"] == "compromised" and \
                            rem["kid"] not in c.compromised_known:
                        c.compromised_known.add(rem["kid"])
                        c.compromise_known_at = t
        # 3. discovery per purl: first acceptance or refresh, when due.
        full = t >= c.disc_due or c.force_disc or bool(c.compromised_known - c.handled)
        op_up = self.net.up("operator", t)
        if not full:
            pass
        elif not op_up:
            reqs.append(self.net.timeout)
            self.m["client_operator_unreachable"] += 1
            failed = True
        else:
            batched = self.cand.get("batch_refresh", False)
            if batched:
                reqs.append(0.0)
            for purl in c.purls:
                pub = self.w.pubs[purl]
                env = pub.discovery
                d = _pred(env)
                removed = c.c.s["removed"]
                need_accept = any(
                    r not in c.c.s["views"] or c.c.s["views"][r].get("lost")
                    or any(removed.get(k, {}).get("disposition") == "compromised"
                           for k in c.c.s["views"][r].get("bind_signers", []))
                    for r in pub.roots.values() if r not in c.c.s["adverse"])
                cp = c.c.s["checkpoint"]
                incl = None
                if need_accept or self.cand["inclusion_on_renewal"]:
                    try:
                        incl = self.w.inclusion_for(env, cp["size"]) if cp else None
                    except (KeyError, ValueError):
                        incl = None
                b = len(env) + (32 * len(incl[1]) if incl else 0)
                if need_accept:
                    bp = self.w.binding_proofs(purl, cp["size"]) if cp else {}
                    b2 = len(pub.bundle) + sum(32 * len(p) + 8 for _, p in bp.values())
                    reqs += [self.net.rtt(b), self.net.rtt(b2)]
                    nbytes += b + b2
                    self.m["client_requests"] += 2
                    r, err, dt = self._call(c, c.c.accept, env, incl, pub.bundle, bp)
                    kind = "accept"
                else:
                    if batched:
                        reqs[-1] += b / self.net.bw
                    else:
                        reqs.append(self.net.rtt(b))
                    self.m["client_requests"] += 0 if batched else 1
                    nbytes += b
                    r, err, dt = self._call(c, c.c.refresh, env, incl)
                    kind = "refresh"
                cpu += dt
                self.m[f"client_{kind}"] += 1
                if err:
                    self.m[f"client_{kind}_refused:{err}"] += 1
                self._ledger(c, t, env, d, err, kind)
            if batched:
                reqs[-1] += self.net.rtt(0)
                self.m["client_requests"] += 1
        self.m["client_requests"] += 1     # checkpoint request
        net_s = self.net.makespan(reqs)
        c.c.commit()
        if full and op_up:
            c.disc_due = t + disc_period
            c.force_disc = False
            c.handled = set(c.compromised_known)
        if not full:
            self.m["client_checkpoint_only_rounds"] += 1
            if not failed:
                self.samples["checkpoint_round_net_s"].append(net_s)
        elif not failed:
            self.samples["refresh_cpu_ms"].append(cpu * 1000)
            self.samples["refresh_net_s"].append(net_s)
            self.samples["refresh_bytes"].append(nbytes)
        else:
            self.m["client_failed_rounds"] += 1
        self.m["client_bytes"] += nbytes
        if not c.cold_done and not failed and full:
            c.cold_done = True
            c.cold = (net_s, cpu, len(reqs), nbytes)
            self.samples["cold_total_s"].append(net_s + cpu)
            self.samples["cold_cpu_ms"].append(cpu * 1000)
            self.samples["cold_bytes"].append(nbytes)
            if c.lost_at is not None:
                self.samples["state_loss_recovery_s"].append(t - c.lost_at + net_s + cpu)
                c.lost_at = None
        self._observe(c, t + net_s + cpu)
        self.at(t + (retry if failed else period), "client", i, c.gen)

    def _ledger(self, c, t, env, d, err, kind):
        """Independent bookkeeping of the evidence this client now holds."""
        statuses = [_pred(canon.b64d(s)) for s in d["statuses"]]
        hard = {"bad-signature", "unknown-signer", "compromised-signer", "retired-signer",
                "signer-kind", "malformed", "limits", "schema", "not-logged",
                "authority-ordering", "no-time", "anchor-expired", "no-checkpoint",
                "checkpoint-expired"}
        if err in hard or (kind == "accept" and err not in (None, "withdrawn")):
            return
        # Verified embedded withdrawals take effect even when a refresh fails a
        # later gate, or when acceptance of the purl is refused.
        for st in statuses:
            if st["state"] == "withdrawn":
                c.withdrawn_known.setdefault(st["root"], t)
        if err:
            return
        for st in statuses:
            if st["state"] == "withdrawn":
                continue
            L = c.ledger.setdefault(st["root"], {})
            L["status"] = st["expiry"]
            L["status_signer"] = st["signer"]["identity"]
            L["disc"] = d["expiry"]
            L["disc_signer"] = d["signer"]["identity"]

    def _observe(self, c, t):
        for w in self.withdrawals:
            if w["root"] in c.roots and c.idx not in w["observed"] and \
                    w["root"] in c.c.s["adverse"]:
                w["observed"][c.idx] = t - w["t"]

    # ----- sampling and invariants ---------------------------------------------
    def ev_sample(self, t):
        anchor_exp = None
        for c in self.clients:
            c.tref[0] = t
            withdrawn_now = {w["root"] for w in self.withdrawals}
            for r in c.roots:
                t0 = time.perf_counter()
                d = c.c.use(r)
                self.samples["use_us"].append((time.perf_counter() - t0) * 1e6)
                key = d.verdict if d.verdict != "refused" else f"refused:{d.reason}"
                cls = "withdrawn-root" if r in withdrawn_now else "live-root"
                self.m[f"use:{cls}:{key}"] += 1
                if cls == "live-root":
                    self.m[f"profile:{c.pname}:{d.verdict}"] += 1
                self._check(c, t, r, d)
                if r in withdrawn_now and d.verdict == "refused":
                    for w in self.withdrawals:
                        if w["root"] == r and c.idx not in w["stopped"]:
                            w["stopped"][c.idx] = t - w["t"]
            if self.compromise_at is not None and c.idx not in self.recovery and \
                    c.compromise_known_at is not None:
                if all(c.c.use(r).verdict == "fresh" for r in c.roots
                       if r not in withdrawn_now):
                    self.recovery[c.idx] = t - self.compromise_at
                    self.exposure[c.idx] = c.compromise_known_at - self.compromise_at
        self.m["samples"] += 1

    def _check(self, c, t, r, d):
        if d.verdict == "refused":
            return
        if r in c.withdrawn_known and c.withdrawn_known[r] <= t:
            self.violations.append(("use-after-known-withdrawal", c.name, r[:12], t))
        L = c.ledger.get(r)
        if L is None:
            self.violations.append(("use-without-delivered-evidence", c.name, r[:12], t))
            return
        if L.get("status_signer") in c.compromised_known or \
                L.get("disc_signer") in c.compromised_known:
            self.violations.append(("use-of-compromised-evidence", c.name, r[:12], t))
        first = min(L["status"], L["disc"], c.cp_exp, c.c.s["anchor"]["expiry"])
        if d.verdict == "fresh" and t >= first:
            self.violations.append(("fresh-past-expiry", c.name, r[:12], t))
        if d.verdict == "stale" and t >= first + self.grace:
            self.violations.append(("stale-past-deadline", c.name, r[:12], t))

    # ----- run ------------------------------------------------------------------
    def run(self):
        self.setup()
        while self.events:
            t, _, kind, args = heapq.heappop(self.events)
            if t > self.horizon:
                break
            getattr(self, "ev_" + kind)(t, *args)
        return self.result()

    def _wd_profiles(self):
        out = {}
        for p in sorted({c.pname for c in self.clients}):
            idx = {c.idx for c in self.clients if c.pname == p}
            obs = [v for w in self.withdrawals for k, v in w["observed"].items() if k in idx]
            stop = [v for w in self.withdrawals for k, v in w["stopped"].items() if k in idx]
            out[p] = {"observe_delay_s": _dist(obs), "stop_delay_s": _dist(stop)}
        return out

    def _profiles(self):
        return _profiles_of(self.m)

    def result(self):
        V = self.V
        days = self.horizon / 86400
        live = {k.split(":", 2)[2]: v for k, v in self.m.items() if k.startswith("use:live-root:")}
        n_live = sum(live.values()) or 1
        wd = {k.split(":", 2)[2]: v for k, v in self.m.items()
              if k.startswith("use:withdrawn-root:")}
        obs = [v for w in self.withdrawals for v in w["observed"].values()]
        stop = [v for w in self.withdrawals for v in w["stopped"].values()]
        affected = sum(1 for w in self.withdrawals for c in self.clients if w["root"] in c.roots)
        never = affected - sum(len(w["observed"]) for w in self.withdrawals)
        log = self.w.log
        return {
            "candidate": self.cand["id"],
            "parameters": {k: v for k, v in self.cand.items() if k != "id"},
            "horizon_days": days,
            "catalog": {"roots": len(self.wl["roots"]), "purls": len(self.wl["purls"]),
                        "clients": len(self.clients)},
            "availability_live_roots": {
                "samples": n_live,
                "fresh": live.get("fresh", 0) / n_live,
                "stale": live.get("stale", 0) / n_live,
                "refused": 1 - (live.get("fresh", 0) + live.get("stale", 0)) / n_live,
                "by_outcome": dict(sorted(live.items()))},
            "availability_by_profile": self._profiles(),
            "withdrawn_root_uses": dict(sorted(wd.items())),
            "withdrawal": {"events": len(self.withdrawals), "affected_client_roots": affected,
                           "observed": len(obs), "never_observed": never,
                           "observe_delay_s": _dist(obs), "stop_delay_s": _dist(stop),
                           "by_profile": self._wd_profiles(),
                           "sample_interval_s": self.cfg["use_sample_min"] * MIN},
            "latency": {"cold_total_s": _dist(self.samples["cold_total_s"]),
                        "cold_cpu_ms": _dist(self.samples["cold_cpu_ms"]),
                        "cold_bytes": _dist(self.samples["cold_bytes"]),
                        "refresh_net_s": _dist(self.samples["refresh_net_s"]),
                        "checkpoint_round_net_s": _dist(self.samples["checkpoint_round_net_s"]),
                        "refresh_cpu_ms": _dist(self.samples["refresh_cpu_ms"]),
                        "use_us": _dist(self.samples["use_us"]),
                        "state_loss_recovery_s": _dist(self.samples["state_loss_recovery_s"])},
            "operator": {
                "signatures": self.w.op.signatures, "log_signatures": log.signatures,
                "signatures_per_day": (self.w.op.signatures + log.signatures) / days,
                "renewal_signatures_per_day": self.m["renewal_signatures"] / days,
                "renewal_cpu_s_per_day": self.m["renew_cpu_s"] / days,
                "sign_cpu_us_per_record": (self.m["renew_cpu_s"] /
                                           max(1, self.m["renewal_signatures"])) * 1e6,
                "record_bytes_per_day": self.m["renewal_record_bytes"] / days,
                "log_leaves": log.tree.size, "log_leaves_per_day": log.tree.size / days,
                "log_hash_bytes": 32 * log.tree.size,
                "checkpoints_per_day": self.m["checkpoints"] / days,
                "withdrawal_resignatures": self.m["withdrawal_resignatures"],
                "compromise_resign_signatures": self.m["compromise_resign_signatures"],
                "compromise_resign_cpu_s": self.m["compromise_resign_cpu_s"],
                "compromise_rebound_records": self.m["compromise_rebound_records"]},
            "witness": {"cosigs_per_day": self.m["witness_cosigs"] / days,
                        "verify_ops_per_day": self.m["witness_verify_ops"] / days,
                        "per_witness_cosigs_per_day":
                            self.m["witness_cosigs"] / days / max(1, self.cand["witnesses"])},
            "client_traffic": {
                "requests_per_client_day": self.m["client_requests"] / days / len(self.clients),
                "bytes_per_client_day": self.m["client_bytes"] / days / len(self.clients),
                "refreshes": self.m["client_refresh"], "accepts": self.m["client_accept"],
                "refusals": {k: v for k, v in sorted(self.m.items())
                             if "refused:" in k and k.startswith("client_")},
                "offline_attempts": self.m["client_offline_attempts"],
                "operator_unreachable": self.m["client_operator_unreachable"],
                "log_unreachable": self.m["client_log_unreachable"],
                "failed_rounds": self.m["client_failed_rounds"],
                "checkpoint_only_rounds": self.m["client_checkpoint_only_rounds"]},
            "recovery": {
                "compromise_at_s": self.compromise_at,
                "compromise_recovery_s": _dist(list(self.recovery.values())),
                "compromise_unaware_s": _dist(list(self.exposure.values())),
                "clients_not_recovered": (len(self.clients) - len(self.recovery))
                if self.compromise_at is not None else None,
                "restarts": self.m["restarts"], "state_losses": self.m["state_losses"]},
            "violations": len(self.violations),
            "violation_examples": self.violations[:10],
            "validity_s": V,
        }


def _profiles_of(m):
    out = defaultdict(Counter)
    for k, v in m.items():
        if k.startswith("profile:"):
            _, p, verdict = k.split(":")
            out[p][verdict] += v
    res = {}
    for p, c in sorted(out.items()):
        n = sum(c.values()) or 1
        res[p] = {"samples": n, "fresh": c["fresh"] / n, "stale": c["stale"] / n,
                  "refused": c["refused"] / n}
    return res


def _dist(xs):
    if not xs:
        return {"n": 0}
    s = sorted(xs)

    def q(p):
        return s[min(len(s) - 1, int(p * (len(s) - 1) + 0.5))]
    return {"n": len(s), "min": s[0], "p50": q(0.5), "p95": q(0.95), "p99": q(0.99),
            "max": s[-1], "mean": sum(s) / len(s)}
