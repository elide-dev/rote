"""A minimal JSON-RPC 2.0 / Language Server Protocol client over stdio (stdlib only).

Used to drive rust-analyzer, Eclipse JDT LS and the NetBeans Java LSP server.
One reader thread parses `Content-Length` frames; requests are synchronous
with a timeout; server requests (`workspace/configuration`,
`window/workDoneProgress/create`, `client/registerCapability`) are answered so
servers do not stall; notifications are kept for inspection (progress, status).

The transport is the server's stdio, or (`port_pattern`) a loopback TCP
socket: the server is started with its stdout piped, the first stdout line
matching the pattern names the port (NetBeans: "... listening at port N"),
and the client connects there; stdout is then drained to the log.
"""

import json
import os
import queue
import re
import socket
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
    def __init__(self, argv, cwd, env, log=None, settings=None, port_pattern=None, port_timeout=300,
                 start_new_session=False):
        errlog = open(log, "wb") if log else subprocess.DEVNULL
        self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=errlog, start_new_session=start_new_session)
        self.sock = None
        if port_pattern:
            port = self._await_port(port_pattern, port_timeout)
            self.sock = socket.create_connection(("127.0.0.1", port), timeout=port_timeout)
            self.sock.settimeout(None)
            self._in = self.sock.makefile("rb")
            self._out = self.sock.makefile("wb")
            threading.Thread(target=self._drain, args=(self.proc.stdout, errlog), daemon=True).start()
        else:
            self._in, self._out = self.proc.stdout, self.proc.stdin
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
        self.messages = []          # window/showMessage params, in order
        self.closed = False
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()

    # -- transport
    def _await_port(self, pattern, timeout):
        """The port the server prints on stdout, read line by line (the server's own
        startup noise is skipped), or LspError when it exits or stays silent."""
        rx = re.compile(pattern)
        deadline = time.perf_counter() + timeout
        box = queue.Queue()

        def reader():
            for line in iter(self.proc.stdout.readline, b""):
                box.put(line)
            box.put(None)
        threading.Thread(target=reader, daemon=True).start()
        while True:
            try:
                line = box.get(timeout=max(0.1, deadline - time.perf_counter()))
            except queue.Empty:
                self.proc.kill()
                raise LspError(f"no port announced on stdout within {timeout}s")
            if line is None:
                raise LspError(f"server exited (status {self.proc.poll()}) before announcing a port")
            m = rx.search(line.decode(errors="replace"))
            if m:
                return int(m.group(1))

    @staticmethod
    def _drain(stream, sink):
        for line in iter(stream.readline, b""):
            if sink is not subprocess.DEVNULL:
                try:
                    sink.write(line)
                    sink.flush()
                except (OSError, ValueError):
                    pass

    # -- framing
    def _send(self, msg):
        data = json.dumps(msg, separators=(",", ":")).encode()
        frame = f"Content-Length: {len(data)}\r\n\r\n".encode() + data
        with self.lock:
            self._out.write(frame)
            self._out.flush()

    def _read(self):
        out = self._in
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
        elif method == "window/showMessage":
            self.messages.append(msg.get("params") or {})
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

    def shutdown(self, timeout=30, kill_descendants=False, exit_grace_s=20.0):
        """shutdown + exit; then wait for the process. `kill_descendants`: for a server that
        may keep running after `exit` (NetBeans 32 with a task pending): give it
        `exit_grace_s` to end by itself (a fixed NetBeans waits for its background tasks,
        then exits), then terminate every descendant of the launcher after a short grace
        period, then the launcher itself."""
        try:
            if not self.closed:
                self.request("shutdown", None, timeout=timeout)
                self.notify("exit", None)
        except (LspError, OSError, BrokenPipeError):
            pass
        if self.sock is not None:
            try:
                self.sock.close()
            except OSError:
                pass
        if kill_descendants:
            try:
                self.proc.wait(timeout=exit_grace_s)
            except subprocess.TimeoutExpired:
                kill_tree(self.proc.pid, grace_s=5.0)
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        return self.proc.returncode


def descendants(pid):
    """Every live descendant pid of `pid` (from ps)."""
    out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True).stdout
    kids = {}
    for line in out.splitlines():
        try:
            p, pp = (int(x) for x in line.split())
        except ValueError:
            continue
        kids.setdefault(pp, []).append(p)
    res, stack = [], [pid]
    while stack:
        for k in kids.get(stack.pop(), []):
            res.append(k)
            stack.append(k)
    return res


def kill_tree(pid, grace_s=5.0):
    """SIGTERM the descendants of `pid` (deepest first), SIGKILL survivors after `grace_s`,
    then the process itself if it is still alive."""
    import signal
    for p in reversed(descendants(pid)):
        try:
            os.kill(p, signal.SIGTERM)
        except OSError:
            pass
    t_end = time.perf_counter() + grace_s
    while time.perf_counter() < t_end and descendants(pid):
        time.sleep(0.2)
    for p in list(reversed(descendants(pid))) + [pid]:
        try:
            os.kill(p, signal.SIGKILL)
        except OSError:
            pass
