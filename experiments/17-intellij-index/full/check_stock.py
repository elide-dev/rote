"""Observe the stock Go to Declaration action with the same visible-editor test driver."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile
import time
from zipfile import ZipFile

from check_idea import BUILD, OWNER, cases, ide_home, launch
from experiment import runtime
from pilot import HERE
from platform_inputs import verify
from graal_model import generate


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    parser.add_argument("--work", type=Path, help="reuse profile and native indexes")
    args = parser.parse_args()
    checkout = args.checkout.resolve(strict=True)
    jdk = Path(os.environ["JAVA_HOME"])
    verify(jdk)
    work = args.work.resolve() if args.work else Path(tempfile.mkdtemp(dir=BUILD, prefix="stock-window-"))
    work.mkdir(parents=True, exist_ok=True)
    print(work, flush=True)
    ide = ide_home()
    observer = work / "observer.jar"
    probe_source = HERE.parent / "plugin/src/rote17/index/OnlyWindowProbe.java"
    sources = [HERE / "StockSetup.java", probe_source, HERE / "stock-plugin.xml"]
    if not observer.exists() or observer.stat().st_mtime < max(p.stat().st_mtime for p in sources):
        stage = work / "observer"
        stage.mkdir(exist_ok=True)
        libs = [str(p) for base in (ide / "lib", ide / "plugins/java/lib") for p in base.rglob("*.jar")]
        subprocess.run([runtime(ide) / "bin/javac", "--release", "21", "-proc:none", "-cp", os.pathsep.join(libs),
                        "-d", stage, HERE / "StockSetup.java",
                        HERE.parent / "plugin/src/rote17/index/OnlyWindowProbe.java"], check=True)
        with ZipFile(observer, "w") as jar:
            for file in stage.rglob("*.class"):
                jar.write(file, file.relative_to(stage))
            jar.write(HERE / "stock-plugin.xml", "META-INF/plugin.xml")
    host = work / "workspace"
    if not host.exists():
        host.mkdir()
        # The existing model generator points content roots at absolute checkout paths.
        generate(checkout, destination=host / ".idea")
    query = cases(checkout)[0]
    query.update(action="GotoDeclaration", destination=OWNER)
    report = work / f"window-{time.time_ns()}.json"
    probe = work / "probe.json"
    probe.write_text(json.dumps(dict(report=str(report), queries=[query, dict(query, action="FindUsages")])))
    start = time.time_ns() // 1000000
    launch(ide, work, [str(host)], project=checkout, observer=observer,
           workspace=dict(windowProbe=probe, stock="true", platformHome=jdk), timeout=600)
    result = json.loads(report.read_bytes())
    actual = sorted((site["file"], site["line"]) for site in result.get("stockUsages", []))
    expected = sorted((str(checkout / file), line) for file, line in query["expectedUsages"])
    if actual != expected:
        raise ValueError(result)
    for row in result["events"]:
        row["fromLaunchMs"] = row["epochMs"] - start
    report.write_text(json.dumps(result, indent=2))
    print(report)


if __name__ == "__main__":
    main()
