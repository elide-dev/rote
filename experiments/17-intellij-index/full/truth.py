"""Replay independent javac analysis on sources that can spell the required overloads."""
import argparse
import json
import os
from pathlib import Path
import hashlib
from zipfile import ZipFile
import re
import subprocess
import tempfile
import unicodedata

from inputs import file_digest
from pilot import UNITS, TOOL_JAR, build_tools
from platform_inputs import verify


def candidate(data):
    if b"resolveType" in data:
        return True
    # Over-accept ineligible escapes. They can add candidates but cannot remove a spelling.
    if data.isascii() and b"\\u" not in data and not re.search(rb"[\x00-\x08\x0e-\x1b\x7f]", data):
        return False
    text = re.sub(r"\\u+([0-9a-fA-F]{4})", lambda match: chr(int(match[1], 16)), data.decode("utf-8"))
    if not text.isascii():
        text = "".join(c for c in text if unicodedata.category(c) != "Cf")
    return "resolveType" in re.sub(r"[\x00-\x08\x0e-\x1b\x7f-\x9f]", "", text)


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("capture", type=Path)
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    capture = args.capture.resolve(strict=True)
    jdk = Path(os.environ["JAVA_HOME"])
    verify(jdk)
    tracked = subprocess.check_output(["git", "-C", checkout, "ls-files", "-z", "*.java"]).decode().split("\0")
    tracked = set(tracked)
    candidates = {f for f in tracked if f and candidate((checkout / f).read_bytes())}
    pending = candidates.copy()
    result = dict(units={}, captured={}, sites=[], failures={})
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        build_tools()
        for file in sorted(capture.glob("*/references.json")):
            unit = file.parent.name
            if unit not in UNITS and not (file.parent / "success.json").is_file():
                continue
            raw = file.read_bytes()
            result["captured"][unit] = hashlib.sha256(raw).hexdigest()
            facts = json.loads(raw)
            del raw
            selected = {}
            for path, digest in facts["sourceDigests"].items():
                if path in tracked and path not in candidates:
                    continue
                src = (checkout / path).resolve()
                if not src.is_file() or hashlib.sha256(src.read_bytes()).hexdigest() != digest:
                    # An external example reactor or generated source can live outside the primary checkout.
                    original = capture / "examples-checkout" / path
                    if original.is_file() and hashlib.sha256(original.read_bytes()).hexdigest() == digest:
                        src = original
                    else:
                        archive = file.parent / "generated.zip"
                        if not archive.exists():
                            result["failures"][unit] = "Missing captured source: " + path
                            continue
                        src = work / digest / Path(path).name
                        src.parent.mkdir(exist_ok=True)
                        with ZipFile(archive) as z:
                            src.write_bytes(z.read(digest))
                if candidate(src.read_bytes()):
                    selected[path] = src
            if not selected:
                continue
            argv = json.loads((file.parent / "javac.json").read_bytes())
            output = argv[argv.index("-d") + 1]
            context = json.loads((file.parent / "inputs.json").read_bytes())
            checked = [(Path(output), json.loads((file.parent / "classes.json").read_bytes()))]
            for option in ("-cp", "-classpath", "--class-path", "-p", "--module-path"):
                if option not in context:
                    continue
                index = argv.index(option) + 1
                paths = [Path(p) for p in argv[index].split(os.pathsep) if p]
                for i, (path, entry) in enumerate(zip(paths, context[option], strict=True)):
                    if "sha256" in entry:
                        archive = capture / "input-objects" / entry["sha256"] / path.name
                        if not archive.is_file() or file_digest(archive) != entry["sha256"]:
                            result["failures"][unit] = "Missing captured compiler archive " + path.name
                        paths[i] = archive
                    elif "classes" in entry:
                        checked.append((path, entry["classes"]))
                argv[index] = os.pathsep.join(map(str, paths))
            for folder, members in checked:
                actual = {p.relative_to(folder).as_posix(): file_digest(p) for p in folder.rglob("*.class")}
                if actual != members:
                    result["failures"][unit] = "Changed compiler class directory " + folder.name
            if unit in result["failures"]:
                continue
            options = ["-proc:none", "-implicit:none"]
            index = 0
            while index < len(argv):
                arg = argv[index]
                if arg in ["-d", "-s", "-processorpath", "--processor-path", "-processor", "-sourcepath", "--source-path"]:
                    index += 2
                elif arg.startswith(("@", "-proc:", "-J", "-A")) or arg.endswith(".java"):
                    index += 1
                else:
                    options.append(arg)
                    index += 1
            cp = next((key for key in ["-cp", "-classpath", "--class-path"] if key in options), None)
            if cp:
                i = options.index(cp) + 1
                options[i] = os.pathsep.join([output, options[i]])
            else:
                options.extend(["-classpath", output])
            (work / "options").write_text("\n".join(options))
            (work / "sources").write_text("\n".join(str(path) for path in selected.values()))
            probe = subprocess.run([jdk / "bin/java", "-cp", TOOL_JAR, "CompilerTruth", checkout,
                                    work / "options", work / "sources"], capture_output=True, text=True)
            if probe.returncode:
                result["failures"][unit] = probe.stderr
                continue
            result["units"][unit] = list(selected)
            pending.difference_update(selected)
            for row in probe.stdout.splitlines():
                path, line, column, arity, role = row.split("\t")
                name = next((name for name, absolute in selected.items() if absolute == (checkout / path).resolve()), path)
                result["sites"].append([name, int(line), int(column), int(arity), role])
    result["missingCandidateFiles"] = sorted(pending)
    (capture / "compiler-truth.json").write_text(json.dumps(result, indent=2))
    print(f"{len(result['sites'])} sites, {len(result['failures'])} failed compiler contexts, {len(pending)} missing candidate files")


if __name__ == "__main__":
    main()
