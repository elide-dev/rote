"""Compare the shared reader with independent javac targets at sampled explicit calls."""
import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from pilot import HERE, ROOT
from platform_inputs import verify


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ["checkout", "capture", "repository", "consumer"]:
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    jdk = Path(os.environ["JAVA_HOME"])
    verify(jdk)
    repo = args.repository.resolve()
    revision, = (repo / "revisions").iterdir()
    manifest = revision.read_text().strip()
    def read(key):
        return json.loads((repo / "objects" / key).read_bytes())
    m = read(manifest)
    inventory = read(m["coverage"])
    units = {p: row["unit"] for digest in m["files"].values() for p,row in read(digest).items()}
    suites = defaultdict(list)
    for p in inventory["files"]:
        if p in units:
            suites[p.split("/")[0]].append(p)
    results = []
    with tempfile.TemporaryDirectory() as directory:
        work = Path(directory)
        subprocess.run([jdk / "bin/javac", "-d", work, HERE / "CursorOracle.java"], check=True)
        def sample(path):
            unit = args.capture / units[path]
            argv = json.loads((unit / "javac.json").read_bytes())
            inputs = json.loads((unit / "inputs.json").read_bytes())
            options = ["-proc:none", "-implicit:none"]
            i = 0
            while i < len(argv):
                arg = argv[i]
                if arg in ["-d", "-s", "-h", "-processorpath", "--processor-path", "-processor", "-sourcepath", "--source-path"]:
                    i += 2
                elif arg.startswith(("@", "-proc:", "-J", "-A")) or arg.endswith(".java"):
                    i += 1
                elif arg in inputs and arg != "options":
                    paths = [p for p in argv[i+1].split(os.pathsep) if p]
                    values = [(args.capture / "input-objects" / item["sha256"] / Path(p).name).resolve()
                              if "sha256" in item else p for p,item in zip(paths, inputs[arg], strict=True)]
                    options.extend([arg, os.pathsep.join(map(str, values))])
                    i += 2
                else:
                    options.append(arg)
                    i += 1
            output = argv[argv.index("-d")+1]
            cp = next((k for k in ["-cp","-classpath","--class-path"] if k in options), None)
            if cp:
                j = options.index(cp)+1
                options[j] = output + os.pathsep + options[j]
            else:
                options.extend(["-classpath", output])
            spec = work / hashlib.sha256(path.encode()).hexdigest()
            spec.write_text("\n".join(options))
            sources = [args.checkout / path]
            sources.extend(Path(p) for p in argv if p.endswith("/module-info.java") and Path(p).is_file()
                           and Path(p).resolve() != sources[0].resolve())
            probe = subprocess.run([jdk / "bin/java", "-cp", work, "CursorOracle", spec, *sources],
                                   capture_output=True, text=True)
            if probe.returncode or not probe.stdout.strip():
                results.append(dict(file=path, outcome="oracle failed" if probe.returncode else "no explicit call",
                                    **({"diagnostic": probe.stderr.splitlines()[0].replace(str(args.checkout.resolve()), "$CHECKOUT")} if probe.returncode else {})))
                return
            for row in probe.stdout.splitlines():
                line, col, expected = row.split("\t")
                answer = subprocess.run([ROOT / "bazel-bin/jvm/rote", "workspace", args.consumer, repo.as_uri()+"/",
                    manifest, work / "cache", path, line, col, "index"], capture_output=True, text=True)
                actual = None if answer.returncode else json.loads(answer.stdout)["target"]
                results.append(dict(file=path, line=int(line), column=int(col), expected=expected, actual=actual,
                    outcome="correct" if expected == actual else "wrong" if actual else "unavailable",
                    **({"reason":answer.stderr.strip()} if answer.returncode else {})))
        selected = [path for files in suites.values()
                    for path in sorted(files, key=lambda p: hashlib.sha256(p.encode()).digest())[:4]]
        with ThreadPoolExecutor(max_workers=4) as pool:
            list(pool.map(sample, selected))
    results.sort(key=lambda r: (r["file"], r.get("line", 0), r.get("column", 0)))
    print(json.dumps(dict(manifest=manifest, counts=dict(Counter(r["outcome"] for r in results)), cases=results), indent=2))


if __name__ == "__main__":
    main()
