"""A minimal JSON-RPC 2.0 / Language Server Protocol client over stdio (stdlib only).

Used to drive rust-analyzer and Eclipse JDT LS. One reader thread parses
`Content-Length` frames; requests are synchronous with a timeout; server
requests (`workspace/configuration`, `window/workDoneProgress/create`,
`client/registerCapability`) are answered so servers do not stall;
notifications are kept for inspection (progress, status).
"""

import json
import os
import queue
import subprocess
import threading
import time
from pathlib import Path
from urllib.parse import quote, unquote, urlparse


def uri(path):
    # Absolute, symlinks kept: servers know files by the path they were given
    # (Cargo's registry/src through CARGO_HOME), not by their real path.
    return "file://" + quote(os.path.abspath(str(path)))


def path_of(u):
    p = urlparse(u)
    return unquote(p.path) if p.scheme == "file" else u


class LspError(RuntimeError):
    pass


class Client:
    def __init__(self, argv, cwd, env, log=None, settings=None):
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=open(log, "wb") if log else
                                     subprocess.DEVNULL)
        self.settings = settings or {}
        self.next_id = 0
        self.pending = {}
        self.lock = threading.Lock()
        self.notes = queue.Queue()
        self.progress = {}          # token -> "begin"/"end"
        self.progress_titles = {}
        self.last_activity = time.perf_counter()
        self.status = {}
        self.status_types = set()
        self.closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    # -- framing
    def _send(self, msg):
        data = json.dumps(msg, separators=(",", ":")).encode()
        frame = f"Content-Length: {len(data)}\r\n\r\n".encode() + data
        with self.lock:
            self.proc.stdin.write(frame)
            self.proc.stdin.flush()

    def _read(self):
        out = self.proc.stdout
        try:
            while True:
                length = None
                while True:
                    line = out.readline()
                    if not line:
                        raise EOFError
                    line = line.strip()
                    if not line:
                        break
                    k, _, v = line.decode().partition(":")
                    if k.lower() == "content-length":
                        length = int(v)
                body = out.read(length)
                self._dispatch(json.loads(body))
        except (EOFError, ValueError, OSError):
            self.closed = True
            for q in list(self.pending.values()):
                q.put({"error": {"message": "server closed"}})

    def _dispatch(self, msg):
        # Activity = what the server starts on its own (notifications, requests),
        # not responses to our queries, so "quiet" means the server is idle.
        if "method" in msg and msg["method"] not in ("window/logMessage", "telemetry/event"):
            self.last_activity = time.perf_counter()
        if "id" in msg and "method" not in msg:
            q = self.pending.pop(msg["id"], None)
            if q is not None:
                q.put(msg)
            return
        method = msg.get("method")
        if "id" in msg:  # a request from the server
            self._send({"jsonrpc": "2.0", "id": msg["id"], "result": self._server_request(method,
                                                                                          msg.get("params"))})
            return
        if method == "$/progress":
            p = msg["params"]
            v = p.get("value") or {}
            kind = v.get("kind")
            if kind == "begin":
                self.progress[str(p["token"])] = "begin"
                self.progress_titles[str(p["token"])] = v.get("title")
            elif kind == "end":
                self.progress[str(p["token"])] = "end"
        elif method in ("experimental/serverStatus", "language/status"):
            self.status = msg.get("params") or {}
            self.status_types.add(self.status.get("type"))
        self.notes.put(msg)

    def _server_request(self, method, params):
        if method == "workspace/configuration":
            out = []
            for item in (params or {}).get("items", []):
                sec = item.get("section")
                v = self.settings
                for part in (sec.split(".") if sec else []):
                    v = v.get(part, {}) if isinstance(v, dict) else {}
                out.append(v if v != {} else None)
            return out
        return None

    # -- API
    def request(self, method, params, timeout=600):
        self.next_id += 1
        rid = self.next_id
        q = queue.Queue()
        self.pending[rid] = q
        self._send({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})
        try:
            msg = q.get(timeout=timeout)
        except queue.Empty:
            self.pending.pop(rid, None)
            raise LspError(f"{method}: timeout after {timeout}s")
        if "error" in msg:
            raise LspError(f"{method}: {msg['error'].get('message')}")
        return msg.get("result")

    def notify(self, method, params):
        self._send({"jsonrpc": "2.0", "method": method, "params": params})

    def busy(self):
        return any(v == "begin" for v in self.progress.values())

    def wait_quiet(self, quiet_s, limit_s, predicate=None):
        """Wait until no progress is open and nothing arrived for `quiet_s` (or predicate())."""
        t_end = time.perf_counter() + limit_s
        while time.perf_counter() < t_end and not self.closed:
            if predicate is not None and predicate():
                return True
            if not self.busy() and time.perf_counter() - self.last_activity >= quiet_s:
                return True
            time.sleep(0.05)
        return False

    def shutdown(self, timeout=30):
        try:
            if not self.closed:
                self.request("shutdown", None, timeout=timeout)
                self.notify("exit", None)
        except (LspError, OSError, BrokenPipeError):
            pass
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        return self.proc.returncode


def kill_tree(pid):
    try:
        os.killpg(pid, 9)
    except OSError:
        pass
