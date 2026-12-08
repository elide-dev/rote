"""Baseline sessions and the time-to-ready driver shared by every baseline.

A baseline is a stock analyzer started on a fresh clone whose dependencies
are installed (cold: their download is modeled, see baselines.py). It is asked
the same query set as the Rote client. Lazy indexers answer some queries
before indexing finishes, so time to ready is defined on answers, not on
"indexing finished" (plan risk 6):

    every query is attempted; a query is answered when the tool's answer
    contains the ground-truth answer (lenient: extra results are allowed);
    unanswered queries are re-attempted whenever the server becomes quiet
    again; the session ends when every query is answered, or when a full pass
    made while the server was already quiet answers nothing new.

    TTR(set) = time from process start to the last answer in the set.

CPU is the server's and its children's (RUSAGE_CHILDREN), read at exit right
after the last pass, so it includes background work up to that moment.
"""

import json
import os
import queue
import re
import resource
import subprocess
import threading
import time


def children_cpu():
    r = resource.getrusage(resource.RUSAGE_CHILDREN)
    return r.ru_utime + r.ru_stime


def symbol_name(name):
    """The bare name of a document symbol: `renumberBci(IntList, Map)` -> `renumberBci`,
    `EntityGraph<T>` -> `EntityGraph` (both servers name a generic type with its type
    parameters; until 2026-12-07 only the parameter list was stripped, so the one generic
    type declaration in the query set was "not among the symbols" for both)."""
    m = re.match(r"[^(<]*", name or "")
    return m.group(0).strip() if m else ""


class TsServer:
    """tsserver's own protocol over stdio (requests: one JSON line; responses: Content-Length frames)."""

    def __init__(self, argv, cwd, env, log):
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=open(log, "wb"))
        self.seq = 0
        self.pending = {}
        self.events = []
        self.last_activity = time.perf_counter()
        self.closed = False
        self.last_error = None
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self):
        out = self.proc.stdout
        try:
            while True:
                line = out.readline()
                if not line:
                    raise EOFError
                line = line.strip()
                if not line.lower().startswith(b"content-length:"):
                    continue
                n = int(line.split(b":", 1)[1])
                out.readline()
                msg = json.loads(out.read(n))
                self.last_activity = time.perf_counter()
                if msg.get("type") == "response":
                    q = self.pending.pop(msg.get("request_seq"), None)
                    if q:
                        q.put(msg)
                else:
                    self.events.append(msg.get("event"))
        except (EOFError, ValueError, OSError):
            self.closed = True
            for q in list(self.pending.values()):
                q.put({"success": False, "message": "server closed"})

    def request(self, command, arguments, timeout=600):
        self.seq += 1
        q = queue.Queue()
        self.pending[self.seq] = q
        msg = {"seq": self.seq, "type": "request", "command": command, "arguments": arguments}
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()
        try:
            r = q.get(timeout=timeout)
        except queue.Empty:
            return None
        if not r.get("success"):
            self.last_error = r.get("message")
            return None
        return r.get("body")

    def notify(self, command, arguments):
        self.seq += 1
        msg = {"seq": self.seq, "type": "request", "command": command, "arguments": arguments}
        self.proc.stdin.write((json.dumps(msg) + "\n").encode())
        self.proc.stdin.flush()

    def busy(self):
        return False

    def wait_quiet(self, quiet_s, limit_s):
        return True

    def shutdown(self, timeout=30):
        try:
            self.notify("exit", {})
            self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()


def drive(server, attempts, t0, quiet_s, limit_s, is_quiet, wait_quiet=None, log=None, poll_s=0.5):
    """Attempt every query until all are answered, or until a pass made while the
    server was idle (no progress, nothing server-initiated for `quiet_s`) answers
    nothing new. Unanswered queries are re-attempted every `poll_s` seconds, so a
    lazy server is credited with an answer at most one poll interval late."""
    res = {qid: {"t": None, "detail": None, "attempts": 0} for qid in attempts}
    pending = list(attempts)
    passes = 0
    deadline = t0 + limit_s
    while pending and time.perf_counter() < deadline:
        quiet_before = is_quiet()
        passes += 1
        new = 0
        for qid in list(pending):
            if os.environ.get("ROTE15_TRACE"):
                print(f"      attempt {qid} at {time.perf_counter() - t0:.1f} s", flush=True)
            res[qid]["attempts"] += 1
            try:
                got = attempts[qid]()
                ok, detail = got[0], got[1]
                if len(got) > 2 and got[2]:   # extra fields, e.g. the javac range verdict
                    res[qid].update(got[2])
            except Exception as e:  # noqa: BLE001 - a failing request is an unanswered query
                ok, detail = False, f"error: {type(e).__name__}: {str(e)[:200]}"
            res[qid]["detail"] = detail
            if ok:
                res[qid]["t"] = time.perf_counter() - t0
                pending.remove(qid)
                new += 1
        if log and (new or passes == 1):
            log(f"    pass {passes}: {len(attempts) - len(pending)}/{len(attempts)} answered at "
                f"{time.perf_counter() - t0:.1f} s")
        if not pending:
            break
        if quiet_before and is_quiet() and not new:
            break
        time.sleep(poll_s)
    return res, passes
