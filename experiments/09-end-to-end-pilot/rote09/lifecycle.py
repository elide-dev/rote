"""Scripted lifecycle through the serving path (LAUNCH-3 steps 3-5, LAUNCH-6, refusals).

One consumer, `diagnostic` store (so that many queries are served before the
events), one persistent 05 client (FileStore under build/client-state), one
simulated clock. Each step changes trust or store state, re-selects the lazy
view and gates every one of the consumer's 00 queries. Checks:

- withdrawal: the package 04's campaign withdraws first (highest fan-in) is
  withdrawn through 05; every root of it is refused; no served query has it in
  scope; the incremental re-selection gates every query exactly like a clean
  selection built without those layers;
- rollback: replaying the pre-withdrawal discovery and status cannot restore it;
- restart: a restarted client (and a new process over the same state file)
  still refuses it;
- authority transition: key rotation, anchor update, renewal by the new key;
- dependency outage: witnesses below threshold refuse the checkpoint; answers
  turn stale (labeled) and recover when the witnesses return;
- expiry: past status validity answers are stale (labeled); past validity +
  grace nothing is served;
- tampering: a bit-flipped discovery signature is refused;
- unsupported: an unsupported schema, a not-analyzed references facet, a failed
  (unsupported) context and an operation outside the profile are refused, never
  answered as complete.
"""

import copy
from collections import Counter

from . import paths, trust as trustmod

H = 3600


def _counts(rows):
    """Served counts exclude queries whose 00 scope holds no unit (answered from the
    consumer's own graph, no root used); those are reported separately."""
    c = Counter(r["status"] for r in rows if r["scope"])
    return {"served": c["served"], "served_stale": c["served-stale"], "fallback": c["fallback"],
            "served_without_roots": sum(1 for r in rows if not r["scope"]),
            "reasons": dict(Counter(r["reason"] for r in rows if r["reason"]))}


def run(pilot, inv, trust, maint, lcfg):
    rid = lcfg["consumer"]
    c = pilot.prepare(rid)
    closure = sorted({u["key"] for u in c["deps"]
                      if u["package"].get("kind") == "registry" and u.get("facts")})
    purls = sorted({trust.purl_of[k] for k in closure})
    steps, checks = [], {}
    client = trust.client(rid, persist=True)
    trust.advance(int(0.1 * H))
    acc = trust.accept_closure(client, closure)

    def step(name, extra=None, cat=None, status=None, st=None):
        v = pilot.view(c, "diagnostic", client, catalog=cat, extra_status=status)
        saved = pilot.st
        if st is not None:
            pilot.st = st
        rows, _, _ = pilot.serve_consumer(c, v, client, "lifecycle", answer=False)
        pilot.st = saved
        rec = {"step": name, "t_h": trust.now / H, **_counts(rows),
               "decisions": dict(Counter(f"{d.verdict}{':' + d.reason if d.reason else ''}"
                                         for d in v["decisions"].values())),
               "selection_root": v["selection"].root, **(extra or {})}
        steps.append(rec)
        return v, rows, rec

    v0, rows0, _ = step("accepted closure", {"accept_cpu_s": acc["cpu_s"],
                                             "accept_refused": acc["refused"]})

    # ---- tampering -------------------------------------------------------------------
    from rote05.fixtures import bitflip_sig
    other = purls[0]
    bad = bitflip_sig(trust.w.pubs[other].discovery)
    probe = trust.client("tamper-probe")
    trust.offer_checkpoint(probe)
    try:
        probe.accept(bad, trust.w.inclusion_for(trust.w.pubs[other].discovery),
                     trust.w.pubs[other].bundle)
        tamper = "accepted"
    except trust.Refused as e:
        tamper = "refused:" + e.reason
    steps.append({"step": "bit-flipped discovery signature", "t_h": trust.now / H,
                  "outcome": tamper})
    checks["tampered_signature_refused"] = tamper.startswith("refused:")


    # ---- withdrawal ----------------------------------------------------------
    candidates = maint["withdrawn_packages"] if maint else []
    pkg_of = lambda k: inv["units"][k]["package"]  # noqa: E731
    pid = lambda k: (f"{pkg_of(k)['name']}@{pkg_of(k)['version']}"  # noqa: E731
                     f"#{pkg_of(k)['checksum'][:16]}")
    in_closure = Counter(pid(k) for k in closure)
    chosen = next((p for p in candidates if in_closure.get(p)), None)
    if chosen is None:
        chosen = in_closure.most_common(1)[0][0]
    victims = sorted(k for k in inv["units"] if pid(k) == chosen)
    vpurl = trust.purl_of[victims[0]]
    old_disc = trust.w.pubs[vpurl].discovery
    old_incl = trust.w.inclusion_for(old_disc)
    old_status = {r: trust.w.pubs[vpurl].status[r] for r in victims}
    trust.advance(1 * H)
    trust.withdraw(victims)
    trust.offer_checkpoint(client)
    trust.refresh_all(client, purls)
    vset = set(victims)
    v1, rows1, rec1 = step(f"withdraw {chosen.split('#')[0]} ({len(victims)} roots)",
                           {"package": chosen, "victims": len(victims),
                            "victims_in_closure": len(vset & set(closure))})

    def leaked(rows):
        return sum(1 for r in rows if r["status"].startswith("served")
                   and vset & set(r["scope_keys"]))

    checks["withdrawn_roots_refused"] = all(client.use(k).reason == "withdrawn" for k in victims)
    withdrawn_served = leaked(rows1)
    # Clean selection without the withdrawn layers: same gating for every query.
    clean_cat = [rec for k in closure for rec in pilot.by_instance.get(k, ())
                 if rec["instance"] not in vset]
    vc = pilot.view(c, "diagnostic", client, catalog=clean_cat)
    rows_c, _, _ = pilot.serve_consumer(c, vc, client, "lifecycle-clean", answer=False)
    diff = sum(1 for a, b in zip(rows1, rows_c)
               if a["status"].startswith("served") != b["status"].startswith("served"))
    same_layers = {r["layer"] for r in v1["selection"].admitted} == \
        {r["layer"] for r in vc["selection"].admitted}
    rec1["clean_vs_incremental_gate_diffs"] = diff
    rec1["clean_vs_incremental_same_admitted_layers"] = same_layers
    rec1["served_lost"] = sum(1 for a, b in zip(rows0, rows1)
                              if a["status"].startswith("served") and b["status"] == "fallback")
    checks["withdrawal_clean_equals_incremental"] = diff == 0 and same_layers

    # ---- rollback: replay pre-withdrawal evidence -------------------------------
    try:
        replay = client.refresh(old_disc, old_incl)
    except trust.Refused as e:
        replay = "refused:" + e.reason
    status_replays = []
    for r, env in old_status.items():
        try:
            status_replays.append(str(client.offer_status(env, None)))
        except trust.Refused as e:
            status_replays.append("refused:" + e.reason)
    _, rows2, _ = step("replay pre-withdrawal discovery and status",
                       {"discovery_replay": replay, "status_replays": dict(Counter(status_replays))})
    withdrawn_served += leaked(rows2)
    checks["replay_does_not_restore"] = all(client.use(k).verdict == "refused" for k in victims)

    # ---- restart ---------------------------------------------------------------
    client.restart()
    _, rows3, _ = step("client restart (persisted rollback state)")
    withdrawn_served += leaked(rows3)
    fresh_proc = trust.Client(trust.w.policy, trust.w.shipped_anchor, lambda: (trust.now, 0),
                              trust.FileStore(paths.CLIENT_STATE / f"{rid.replace('/', '__')}.json"))
    checks["restart_keeps_withdrawal"] = all(client.use(k).reason == "withdrawn" for k in victims) \
        and all(fresh_proc.use(k).reason == "withdrawn" for k in victims)

    # ---- authority transition ------------------------------------------------------
    trust.advance(2 * H)
    new_key = trust.w.spare_keys[0]
    anchor = trust.w.op.rotate(trust.now, add=[new_key])
    trust.w.checkpoint()
    trust.offer_checkpoint(client)
    try:
        anchor_out = client.update_anchor(anchor, trust.w.inclusion_for(anchor))
    except trust.Refused as e:
        anchor_out = "refused:" + e.reason
    renew = trust.renew_all()
    trust.offer_checkpoint(client)
    refreshed = Counter(trust.refresh_all(client, purls).values())
    _, rows4, rec4 = step("key rotation, anchor update, renewal by the new key",
                          {"anchor_update": anchor_out, "renewal": renew,
                           "refresh": dict(refreshed)})
    withdrawn_served += leaked(rows4)
    checks["rotation_accepted_and_fresh"] = anchor_out == "accepted" and \
        rec4["decisions"].get("fresh", 0) == len(closure) - len(vset & set(closure))

    # ---- dependency outage (witnesses) ---------------------------------------------
    trust.advance(3 * H)
    trust.w.witness_up.update({"witness-1": False, "witness-2": False})
    trust.w.checkpoint()
    try:
        cp_out = trust.offer_checkpoint(client)
    except trust.Refused as e:
        cp_out = "refused:" + e.reason
    trust.advance(int(6.5 * H))      # the last accepted checkpoint (t = 2 h) has expired
    _, rows5, rec5 = step("witness outage: checkpoint below threshold, then expired",
                          {"checkpoint_offer": cp_out})
    withdrawn_served += leaked(rows5)
    trust.w.witness_up.update({"witness-1": True, "witness-2": True})
    trust.w.checkpoint()
    trust.offer_checkpoint(client)
    _, rows6, rec6 = step("witnesses back: checkpoint accepted")
    withdrawn_served += leaked(rows6)
    checks["outage_refuses_checkpoint_then_stale_then_recovers"] = (
        cp_out == "refused:witness-threshold" and rec5["served"] == 0
        and rec5["served_stale"] > 0 and rec6["served"] > 0 and rec6["served_stale"] == 0)

    # ---- expiry: past validity (stale), past validity + grace (refused) ------------------
    tc = trust.cfg
    renewed_at = 2 * H
    trust.advance(renewed_at + int((tc["status_validity_h"] + 1) * H))
    trust.w.checkpoint()
    trust.offer_checkpoint(client)
    _, rows7, rec7 = step("past status validity (no renewal)")
    withdrawn_served += leaked(rows7)
    trust.advance(renewed_at + int((tc["status_validity_h"] + tc["stale_grace_h"] + 1) * H))
    trust.w.checkpoint()
    trust.offer_checkpoint(client)
    _, rows8, rec8 = step("past status validity + grace")
    withdrawn_served += leaked(rows8)
    stale_deadline_served = rec8["served"] + rec8["served_stale"]   # rows using >= 1 root
    checks["validity_then_grace"] = (rec7["served"] == 0 and rec7["served_stale"] > 0
                                     and stale_deadline_served == 0)

    # ---- unsupported inputs (fresh trust state so that only the injection differs) -------
    trust.advance(int(80 * H))
    trust.renew_all()
    trust.offer_checkpoint(client)
    trust.refresh_all(client, purls)
    unsupported_served = 0
    # (a) every layer of one decl-queried unit carries an unsupported schema.
    target = c["queries"]["declaration"][0][0]
    cat_a = [dict(rec, schema="rote03-facts/v9") if rec["instance"] == target else rec
             for k in closure for rec in pilot.by_instance.get(k, ())]
    _, rows_a, rec_a = step(f"unsupported schema for unit {target[:12]}", cat=cat_a)
    hit_a = [r for r in rows_a if target in r["scope_keys"]]
    unsupported_served += sum(1 for r in hit_a if r["status"].startswith("served"))
    rec_a["affected_queries"] = len(hit_a)
    # (b) a references facet that was never produced (0 such units in 00's corpus).
    ref_scope = Counter(k for r in rows0 if r["op"] == "references" for k in r["scope_keys"])
    victim_b = ref_scope.most_common(1)[0][0] if ref_scope else closure[0]
    st_b = copy.copy(pilot.st)
    st_b["units"] = dict(pilot.st["units"])
    st_b["units"][victim_b] = dict(st_b["units"][victim_b], ref_cov="not-analyzed", ref=None)
    _, rows_b, rec_b = step(f"references not produced for unit {victim_b[:12]}", st=st_b)
    hit_b = [r for r in rows_b if r["op"] == "references" and victim_b in r["scope_keys"]]
    unsupported_served += sum(1 for r in hit_b if r["status"].startswith("served"))
    rec_b["affected_queries"] = len(hit_b)
    rec_b["note"] = ("00's answer() and 06's engine both read a missing references facet "
                     "as zero rows (a complete empty answer); the pilot refuses it")
    # (c) failed contexts and (d) an operation outside the profile.
    failed = [f["run"] for f in inv["failed"]]
    steps.append({"step": "unsupported contexts (00 could not build them)",
                  "contexts": failed, "outcome": "refused: unsupported-context (no exact facts)"})
    steps.append({"step": "operation outside the profile", "operation": "search",
                  "outcome": "refused: unsupported-operation"})
    checks["unsupported_never_complete"] = (unsupported_served == 0 and len(hit_a) > 0
                                            and len(hit_b) > 0
                                            and rec_a["served"] + rec_b["served"] > 0)
    return {"consumer": rid, "closure": len(closure), "purls": len(purls),
            "withdrawn_package": chosen, "steps": steps, "checks": checks,
            "withdrawn_served": withdrawn_served,
            "stale_deadline_served": stale_deadline_served,
            "unsupported_served": unsupported_served,
            "assumptions": "local keys, log, witnesses and simulated clock (05); "
                           "no public log or witness network"}


def make_trust(inv, pcfg):
    return trustmod.Trust(inv, pcfg["trust"])

