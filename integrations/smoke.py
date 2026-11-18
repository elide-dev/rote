"""Deliver one Rote release over loopback HTTP, verify it and query its index."""

from contextlib import contextmanager
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from zipfile import ZIP_DEFLATED, ZipFile

from acceptance import PilotAdmission

ROOT = Path(__file__).resolve().parents[1]
RELEASE = "org/example/greeting/1.0"
PURL = "pkg:maven/org.example/greeting@1.0"
SYMBOL = "org.example.greeting.Greeting"
CLASSIFIERS = ("sources", "javadoc", "rote-index")


def filename(classifier=None):
    suffix = f"-{classifier}" if classifier else ""
    return f"greeting-1.0{suffix}.jar"


def require(condition, message):
    if not condition:
        raise AssertionError(message)


@contextmanager
def repository(root):
    """Serve a plain Maven-layout directory and record the actual HTTP requests."""
    requests = []

    class Handler(SimpleHTTPRequestHandler):
        def log_request(self, code="-", size="-"):
            requests.append((self.command, self.path, int(code)))

        def log_message(self, message, *args):
            # Expected 404s are asserted through the trace.
            pass

    with ThreadingHTTPServer(("127.0.0.1", 0), partial(Handler, directory=str(root))) as server:
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/{RELEASE}", requests
        finally:
            server.shutdown()
            thread.join()


def build(work):
    subprocess.run(["bazel", "build", "//jvm:rote", "//pilot:greeting-1.0"], cwd=ROOT, check=True)
    artifacts = Path(subprocess.check_output(["bazel", "info", "bazel-bin"], cwd=ROOT, text=True).strip())
    pilot = artifacts / "pilot"
    docs = work / "javadoc"
    subprocess.run(["javadoc", "-quiet", "-notimestamp", "-Xdoclint:none", "-d", docs,
                    ROOT / "pilot/java/org/example/greeting/Greeting.java"], check=True)
    docs_jar = work / filename("javadoc")
    with ZipFile(docs_jar, "w", compression=ZIP_DEFLATED) as archive:
        for file in sorted(docs.rglob("*")):
            if file.is_file():
                archive.write(file, file.relative_to(docs))
    companions = {"sources": pilot / "libgreeting-src.jar", "javadoc": docs_jar,
                  "rote-index": pilot / filename("rote-index")}
    return artifacts / "jvm/rote", pilot / "libgreeting.jar", companions


def download(url, dest):
    with urlopen(url, timeout=10) as response, dest.open("wb") as output:
        shutil.copyfileobj(response, output)


def fetch_selected(origin, dest, classifiers):
    """The smoke client checks each requested Maven path and downloads existing ones."""
    for classifier in classifiers:
        name = filename(classifier)
        url = f"{origin}/{name}"
        try:
            with urlopen(Request(url, method="HEAD"), timeout=10):
                pass
        except HTTPError as error:
            error.close()
            if error.code == 404:
                continue
            raise
        download(url, dest / name)


def check_requests(trace, expected):
    actual = [(method, path.removeprefix(f"/{RELEASE}/"), code) for method, path, code in trace]
    require(actual == expected, f"Unexpected HTTP exchanges: {actual!r}, expected {expected!r}")
    trace.clear()


def expect_refusal(admission, binary, index, reason):
    try:
        admission.verify(binary, index)
    except ValueError as error:
        require(str(error) == reason, f"Unexpected admission refusal: {error}")
    else:
        raise AssertionError(f"Accepted index despite {reason}")


def main():
    with TemporaryDirectory(prefix="rote-smoke-") as tmp:
        work = Path(tmp).resolve()
        rote, artifact, companions = build(work)
        root = work / "repository"
        release = root / RELEASE
        release.mkdir(parents=True)
        shutil.copyfile(artifact, release / filename())
        (release / "greeting-1.0.pom").write_text(
            "<project><modelVersion>4.0.0</modelVersion><groupId>org.example</groupId>"
            "<artifactId>greeting</artifactId><version>1.0</version></project>\n"
        )
        cache = work / "download"
        cache.mkdir()
        binary, index = cache / filename(), cache / filename("rote-index")
        admission = PilotAdmission(PURL, artifact, companions["rote-index"], work / "client-state.json")

        with repository(root) as (origin, trace):
            download(f"{origin}/{binary.name}", binary)
            check_requests(trace, [("GET", binary.name, 200)])
            fetch_selected(origin, cache, CLASSIFIERS)
            check_requests(trace, [("HEAD", filename(c), 404) for c in CLASSIFIERS])
            require(set(cache.iterdir()) == {binary}, "Absent classifier created a cache entry")

            # The index can appear after the binary, independently of docs and sources.
            for classifier in ("rote-index", "sources", "javadoc"):
                name = filename(classifier)
                shutil.copyfile(companions[classifier], release / name)
                fetch_selected(origin, cache, [classifier])
                check_requests(trace, [("HEAD", name, 200), ("GET", name, 200)])
                require((cache / name).read_bytes() == companions[classifier].read_bytes(), f"Wrong bytes for {name}")

        admission.verify(binary, index)
        answer = json.loads(subprocess.check_output([rote, "query", binary, index, "declaration", SYMBOL]))
        require(len(answer) == 1 and answer[0]["path"] == SYMBOL, "Expected fixture declaration")
        require("A greeting supplied by the Rote pilot fixture." in answer[0]["source"]["docs"],
                "Expected published documentation")
        source = work / "consumer"
        source.mkdir()
        (source / "App.java").write_text(
            f"import {SYMBOL};\n"
            'public class App { public String run() { return Greeting.hello("Rote"); } }\n'
        )
        admission.verify(binary, index)
        own = subprocess.check_output([rote, "own", source, binary, index], text=True)
        require("App#run()" in own, "Missing consumer declaration compiled against published ABI")

        expect_refusal(admission, index, index, "binary digest mismatch")
        expect_refusal(admission, binary, binary, "index digest mismatch")
        admission.withdraw()
        expect_refusal(admission, binary, index, "withdrawn")

    print("Verified Maven artifact delivery, selective classifier reads, declaration lookup, "
          "consumer compilation, digest checks and persisted withdrawal.")


if __name__ == "__main__":
    main()
