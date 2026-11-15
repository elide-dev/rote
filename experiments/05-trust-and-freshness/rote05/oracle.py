"""Independent reference for accept/reject decisions.

The oracle never sees bytes. It reads the abstract facts each fixture step
declares (who signed, whether the signature is valid, sequence, expiry, whether
the record is logged at which index, which witnesses validly cosigned, ...) and
restates the spec's rules directly over them. It shares no code with the client.

Outcomes use the same vocabulary as `fixtures.client_outcome`:
  ops:  "ok", "ok:duplicate", "ok:renewed", "refused:<reason>"
  use:  "fresh", "fresh+superseded", "stale@<cutoff>", "stale+superseded@<cutoff>",
        "refused:<reason>"
Rule order is the client's gate order (TRUST-30): when one step carries a single
fault, both name the same reason. Fixtures carry one fault per step.
"""

PURGE = {"confidential-content", "license", "hazardous-data"}


class Oracle:
    def __init__(self, policy, shipped):
        self.pol = policy
        self.t, self.u = 0, 0
        self.anchor = {"version": shipped["version"], "expiry": shipped["expiry"],
                       "threshold": shipped["threshold"]}
        self.keys = dict(shipped["keys"])          # kid -> kinds
        self.granted = {}                          # kid -> log index of grant
        self.removed = {}                          # kid -> (disposition, cutoff index)
        self.cp = None
        self.seq = {}
        self.adverse = {}
        self.views = {}

    # helpers ---------------------------------------------------------------
    def _no_time(self):
        return self.u > self.pol["max_clock_uncertainty"]

    def _hi(self):
        return self.t + self.u

    def _signer(self, rec, kind, index):
        if rec.get("schema_error"):
            return rec["schema_error"]
        kid = rec["signer"]
        if kid in self.removed:
            disp, cutoff = self.removed[kid]
            if disp == "compromised":
                return "compromised-signer"
            if index is None or cutoff is None or index >= cutoff:
                return "retired-signer"
        else:
            if kid not in self.keys:
                return "unknown-signer"
            if kind not in self.keys[kid]:
                return "signer-kind"
            g = self.granted.get(kid)
            if g is not None and index is not None and index <= g:
                return "authority-ordering"
        if not rec.get("sig_ok", True):
            return "bad-signature"
        return None

    def _logged(self, step):
        if self.cp is None:
            return "no-checkpoint"
        if self._hi() >= self.cp["expiry"]:
            return "checkpoint-expired"
        idx = step.get("log_index")
        if idx is None or step.get("lineage", "main") != self.cp["lineage"] or \
                idx >= self.cp["size"]:
            return "not-logged"
        return None

    def _seq_check(self, kind, subject, rec):
        cur = self.seq.get((kind, subject))
        if cur is None or rec["seq"] > cur[0]:
            return "new"
        if rec["seq"] < cur[0]:
            return "refused:rollback"
        return "dup" if rec["id"] == cur[1] else "refused:equivocation"

    # status semantics (LIFE-4/6/10/11) --------------------------------------
    def _pre(self, st, first=False):
        """Returns "new", "dup", "withdrawal" or "refused:<reason>"; no mutation."""
        cur = self.seq.get(("status", st["root"]))
        new = True
        if cur is not None:
            if st["seq"] < cur[0]:
                return "refused:rollback"
            if st["seq"] == cur[0]:
                if st["id"] != cur[1]:
                    return "refused:equivocation"
                new = False
        if st["state"] == "withdrawn":
            return "withdrawal" if new else "dup"
        if not new and not first:
            return "dup"
        if self._hi() >= st["expiry"]:
            return "refused:expired"
        if first and st["state"] != "active":
            return "refused:not-active"
        adv = self.adverse.get(st["root"])
        if adv is not None and new:
            if st.get("reverses") != adv[1]:
                return "refused:withdrawn"
            if adv[2] in PURGE:
                return "refused:reinstatement-forbidden"
        return "new" if new else "dup"

    def _commit(self, st):
        if st["state"] == "withdrawn":
            self.adverse[st["root"]] = (st["seq"], st["id"], st["reason"])
        else:
            self.adverse.pop(st["root"], None)
        self.seq[("status", st["root"])] = (st["seq"], st["id"])
        if st["root"] in self.views:
            self.views[st["root"]]["status"] = st

    # ops -------------------------------------------------------------------
    def step(self, s):
        return getattr(self, "op_" + s["op"])(s)

    def op_clock(self, s):
        self.t, self.u = s["t"], s.get("u", 0)
        return "ok"

    def op_restart(self, s):
        return "ok"            # persisted state survives; nothing changes

    def op_lose(self, s):
        """Rollback state lost; cached views remain but are unusable."""
        views, t, u = self.views, self.t, self.u
        self.__init__(self.pol, self.shipped_copy)
        self.t, self.u = t, u
        for r, v in views.items():
            self.views[r] = dict(v, lost=True)
        return "ok"

    def op_anchor(self, s):
        if s["version"] <= self.anchor["version"]:
            if s["version"] == self.anchor["version"] and s.get("same_as_current"):
                return "ok:duplicate"
            return "refused:anchor-rollback" if s["version"] < self.anchor["version"] \
                else "refused:equivocation"
        if s["version"] != self.anchor["version"] + 1:
            return "refused:anchor-skip"
        if not s.get("pred_ok", True):
            return "refused:anchor-predecessor"
        if s["old_sigs"] < self.anchor["threshold"] or s["new_sigs"] < s["new_threshold"]:
            return "refused:anchor-threshold"
        if not s.get("logged", True):
            return "refused:not-logged"
        why = self._logged(s)
        if why:
            return "refused:" + why
        idx = s["log_index"]
        for kid, kinds in s["adds"].items():
            if kid not in self.keys:
                self.granted[kid] = idx
            self.keys[kid] = kinds
        for kid, disp in s["removes"]:
            if kid not in self.removed:
                self.removed[kid] = (disp, idx)
            self.keys.pop(kid, None)
        self.anchor = {"version": s["version"], "expiry": s["expiry"],
                       "threshold": s["new_threshold"]}
        return "ok"

    def op_checkpoint(self, s):
        if self._no_time():
            return "refused:no-time"
        if not s.get("sig_ok", True):
            return "refused:bad-signature"
        lo, hi = self.t - self.u, self._hi()
        if s["issued"] > hi or hi >= s["expiry"] or lo - s["issued"] > self.pol["max_checkpoint_age"]:
            return "refused:checkpoint-time"
        if len(set(s["witnesses"]) & set(self.pol["witnesses"])) < self.pol["witness_threshold"]:
            return "refused:witness-threshold"
        out = "ok"
        if self.cp is not None:
            if s["size"] < self.cp["size"]:
                return "refused:checkpoint-rollback"
            if s["size"] == self.cp["size"]:
                if s["root"] != self.cp["root"]:
                    return "refused:checkpoint-fork"
                out = "ok:renewed"
            elif not s["extends"]:
                return "refused:consistency"
            if s["issued"] < self.cp["issued"]:
                return "refused:checkpoint-rollback"
        self.cp = {"size": s["size"], "root": s["root"], "issued": s["issued"],
                   "expiry": s["expiry"], "lineage": s.get("lineage", "main")}
        return out

    def op_accept(self, s):
        if self._no_time():
            return "refused:no-time"
        hi = self._hi()
        if hi >= self.anchor["expiry"]:
            return "refused:anchor-expired"
        if s.get("envelope_error"):
            return "refused:" + s["envelope_error"]
        why = self._logged(s)
        if why:
            return "refused:" + why
        d = s["rec"]
        why = self._signer(d, "discovery", s["log_index"])
        if why:
            return "refused:" + why
        if hi >= d["expiry"]:
            return "refused:expired"
        r = self._seq_check("discovery", d["purl"], d)
        if r.startswith("refused"):
            return r
        for st in s["statuses"]:
            why = self._signer(st, "status", None)
            if why:
                return "refused:" + why
        if any(x["root"] not in s["roots"] for x in s["statuses"]):
            return "refused:subject-mismatch"
        if set(x["root"] for x in s["statuses"]) != set(s["roots"]):
            return "refused:missing-status"
        if s["bundle"] != "ok":
            return "refused:" + s["bundle"]
        for b in s.get("bindings", []):
            if b.get("log_index") is not None:
                why = self._logged(b)
                if why:
                    return "refused:" + why
            why = self._signer(b, b["kind"], b.get("log_index"))
            if why:
                return "refused:" + why
        sts = sorted(s["statuses"], key=lambda x: x["root"])
        excluded, withdrawals, accepted = None, [], []
        for st in sts:
            p = self._pre(st, first=True)
            if p == "refused:not-active":
                excluded = excluded or p
                continue
            if p.startswith("refused"):
                return p
            if st["state"] == "withdrawn":
                if p == "withdrawal":
                    withdrawals.append(st)
                excluded = excluded or "refused:withdrawn"
                continue
            accepted.append(st)
        for st in withdrawals:
            self._commit(st)
        if not accepted:
            return excluded
        for st in accepted:
            self._commit(st)
        if r == "new":
            self.seq[("discovery", d["purl"])] = (d["seq"], d["id"])
        binders = [b["signer"] for b in s.get("bindings", [])]
        for st in accepted:
            self.views[st["root"]] = {"disc": d, "status": st, "bind": binders}
        return "ok"

    def op_refresh(self, s):
        if self._no_time():
            return "refused:no-time"
        index = None
        if s.get("log_index") is not None:
            why = self._logged(s)
            if why:
                return "refused:" + why
            index = s["log_index"]
        elif self.pol.get("inclusion_on_renewal"):
            return "refused:not-logged"
        d = s["rec"]
        why = self._signer(d, "discovery", index)
        if why:
            return "refused:" + why
        for st in s["statuses"]:
            why = self._signer(st, "status", None)
            if why:
                return "refused:" + why
        sts = sorted(s["statuses"], key=lambda x: x["root"])
        for st in sts:
            if st["state"] == "withdrawn" and self._pre(st) == "withdrawal":
                self._commit(st)
        r = self._seq_check("discovery", d["purl"], d)
        if r == "dup":
            return "ok:duplicate"
        if r.startswith("refused"):
            return r
        if self._hi() >= d["expiry"]:
            return "refused:expired"
        todo = []
        for st in sts:
            if st["state"] == "withdrawn":
                continue
            p = self._pre(st)
            if p.startswith("refused"):
                return p
            if p == "new":
                todo.append(st)
        for st in todo:
            self._commit(st)
        self.seq[("discovery", d["purl"])] = (d["seq"], d["id"])
        for st in sts:
            if st["root"] in self.views:
                self.views[st["root"]]["disc"] = d
        return "ok"

    def op_status(self, s):
        if self._no_time():
            return "refused:no-time"
        index = None
        if s.get("log_index") is not None:
            why = self._logged(s)
            if why:
                return "refused:" + why
            index = s["log_index"]
        st = s["rec"]
        why = self._signer(st, "status", index)
        if why:
            return "refused:" + why
        if index is None and st["state"] != "withdrawn" and self.pol.get("inclusion_on_renewal"):
            return "refused:not-logged"
        p = self._pre(st)
        if p.startswith("refused"):
            return p
        if p == "dup":
            return "ok:duplicate"
        self._commit(st)
        return "ok"

    def op_use(self, s):
        if self._no_time():
            return "refused:no-time"
        root = s["root"]
        adv = self.adverse.get(root)
        if adv is not None:
            return "refused:" + ("purged" if adv[2] in PURGE else "withdrawn")
        v = self.views.get(root)
        if v is None:
            return "refused:not-accepted"
        if v.get("lost"):
            return "refused:state-lost"
        for kid in [v["status"]["signer"], v["disc"]["signer"]] + v.get("bind", []):
            if self.removed.get(kid, ("",))[0] == "compromised":
                return "refused:compromised-signer"
        sup = "+superseded" if v["status"]["state"] == "superseded" else ""
        first = min(v["status"]["expiry"], v["disc"]["expiry"], self.anchor["expiry"],
                    self.cp["expiry"] if self.cp else 0)
        hi = self._hi()
        if hi < first:
            return "fresh" + sup
        if hi < first + self.pol["stale_grace"]:
            return f"stale{sup}@{first}"
        return "refused:stale-deadline"


def make(policy, shipped):
    o = Oracle(policy, shipped)
    o.shipped_copy = shipped
    return o
