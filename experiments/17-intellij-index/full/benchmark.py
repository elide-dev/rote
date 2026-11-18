"""Two cold/warm pairs per profile using the November 18 visible-window workload."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import subprocess
import sys
from threading import Thread
import time

from pilot import HERE


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("repository_directory", type=Path)
    cli.add_argument("output", type=Path)
    cli.add_argument("--profiles", nargs="+", choices=["stock", "loopback", "broadband"],
                     default=["stock", "loopback", "broadband"])
    args = cli.parse_args()
    args.output.mkdir(parents=True, exist_ok=True)
    results = args.output / "trials.json"
    trials = json.loads(results.read_bytes()) if results.exists() else []
    for profile in args.profiles:
        if any(args.output.glob(profile + "-*")):
            cli.error(f"Cold profiles already exist for {profile} in {args.output}")
        requests = []
        class Server(SimpleHTTPRequestHandler):
            def do_GET(self):
                if profile == "broadband":
                    time.sleep(.020)
                super().do_GET()
            def copyfile(self, source, destination):
                size = 0
                while data := source.read(64 * 1024):
                    if profile == "broadband":
                        time.sleep(len(data) * 8 / 100_000_000)
                    destination.write(data)
                    size += len(data)
                requests.append([self.path, size])
            def log_message(self, *args):
                pass
        server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Server, directory=str(args.repository_directory)))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            for pair in range(2):
                work = args.output / (profile + "-" + str(pair))
                for cache in ["cold", "warm"]:
                    requests.clear()
                    command = [sys.executable, HERE / ("check_stock.py" if profile == "stock" else "check_window.py"),
                               args.checkout, "--work", work]
                    if profile != "stock":
                        command += [f"http://127.0.0.1:{server.server_port}/", "--timed"]
                    subprocess.run(command, check=True)
                    report = max(work.glob("window-*.json"), key=lambda p: p.stat().st_mtime_ns)
                    row = dict(profile=profile, pair=pair, cache=cache, window=json.loads(report.read_bytes()),
                               requests=list(requests), resources=(work / "resource-usage.txt").read_text())
                    trials.append(row)
                    (args.output / "trials.json").write_text(json.dumps(trials, indent=2))
        finally:
            server.shutdown()
            server.server_close()
            thread.join()


if __name__ == "__main__":
    main()
