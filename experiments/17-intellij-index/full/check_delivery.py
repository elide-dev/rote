"""Audit index, source and documentation requests, offline reuse, build misses and corrupt objects."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile
from threading import Thread
from urllib.error import HTTPError
from urllib.request import urlopen

from check_idea import BUILD, OWNER, configuration
from pilot import JDK, ROOT


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("repository_directory", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    repo = args.repository_directory.resolve(strict=True)
    work = Path(tempfile.mkdtemp(dir=BUILD, prefix="delivery-"))
    requests = []
    corrupt = set()
    unavailable = set()
    class Handler(SimpleHTTPRequestHandler):
        def do_GET(self):
            requests.append(self.path)
            if self.path in unavailable:
                self.send_error(404)
            elif self.path in corrupt:
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b"wrong bytes")
            else:
                super().do_GET()

        def log_message(self, *args):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(repo)))
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    url = f"http://127.0.0.1:{server.server_port}/"
    cache = work / "cache"
    config = configuration(checkout, url, cache)
    trace = {}
    def checkpoint(label):
        trace[label] = requests.copy()
        requests.clear()
    def query(action, dest=cache / "objects", check=True, project=checkout):
        return subprocess.run([ROOT / "bazel-bin/jvm/rote", "workspace", project, url, config["manifest"],
                               dest, OWNER, "299", "74", action], capture_output=True, check=check, text=True)
    try:
        checkpoint("revisionOnly")
        if any("/objects/" in p for p in trace["revisionOnly"]):
            raise ValueError("Plain catalog lookup fetched objects")
        index = json.loads(query("index").stdout)
        name = index["definition"]["source"]["span"]["file"]
        manifest = json.loads((repo / "objects" / config["manifest"]).read_bytes())
        bucket = hashlib.sha256(name.encode()).hexdigest()[:2]
        entry = json.loads((repo / "objects" / manifest["attachments"][bucket]).read_bytes())[name]
        source = "/objects/" + entry["source"]
        docs = "/objects/" + entry["docs"]["java.lang.String"]
        if source in requests or docs in requests:
            raise ValueError("Index query fetched an optional attachment")
        checkpoint("index")
        query("definition")
        if requests[-1:] != [source] or docs in requests:
            raise ValueError(f"Unexpected source requests {requests}")
        checkpoint("source")
        query("docs")
        if requests[-1:] != [docs] or source in requests:
            raise ValueError(f"Unexpected docs requests {requests}")
        checkpoint("docs")
        second = work / "second-checkout"
        subprocess.run(["git", "clone", "--quiet", "--shared", "--no-checkout", checkout, second], check=True)
        subprocess.run(["git", "-C", second, "sparse-checkout", "set", "--no-cone", "/" + OWNER], check=True)
        subprocess.run(["git", "-C", second, "checkout", "--quiet", "--detach", manifest["revision"]], check=True)
        if configuration(second, url, cache)["manifest"] != config["manifest"]:
            raise ValueError("Second project selected a different manifest")
        query("definition", project=second)
        query("docs", project=second)
        if any(p.startswith("/objects/") for p in requests):
            raise ValueError("Second project redownloaded a cached object")
        checkpoint("secondProject")
        catalog = "platforms/labsjdk-ce/" + JDK + "/darwin-aarch64/system-image"
        with urlopen(url + catalog) as response:
            if len(response.read().strip()) != 64:
                raise ValueError("Invalid platform catalog reference")
        try:
            urlopen(url + catalog.replace(JDK, "unpublished"))
        except HTTPError as missing:
            if missing.code != 404:
                raise
        else:
            raise ValueError("Unknown platform was accepted")
        other = work / "different-revision"
        subprocess.run(["git", "init", "--quiet", other], check=True)
        subprocess.run(["git", "-C", other, "-c", "user.name=Rote test", "-c", "user.email=rote@example.invalid",
                        "commit", "--quiet", "--allow-empty", "-m", "Unpublished checkout"], check=True)
        mismatch = query("index", project=other, check=False)
        if not mismatch.returncode or "revision does not match" not in mismatch.stderr:
            raise ValueError("Wrong checkout revision was accepted")
        checkpoint("revisionMismatch")
        unavailable.add(source)
        missing_source = query("definition", work / "missing-source", check=False)
        if not missing_source.returncode or source not in missing_source.stderr:
            raise ValueError("Unavailable source attachment did not produce an explicit miss")
        query("index", work / "missing-source")
        unavailable.remove(source)
        checkpoint("unavailableSource")
        corrupt.add("/objects/" + config["manifest"])
        bad = query("index", work / "bad", check=False)
        if bad.returncode == 0 or "Invalid object" not in bad.stderr:
            raise ValueError(f"Corruption did not fail digest validation: {bad.stderr}")
        checkpoint("negative")
    finally:
        server.shutdown()
        server.server_close()
        thread.join()
    if configuration(checkout, url, cache) != config:
        raise ValueError("Offline catalog changed")
    query("definition")
    query("docs")
    (work / "trace.json").write_text(json.dumps(trace, indent=2))
    print(f"Verified capability requests, cached offline reads and negative cases. Evidence in {work}")


if __name__ == "__main__":
    main()
