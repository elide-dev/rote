#!/usr/bin/env python3
"""mx --alt-javac adapter. Add the Rote listener to the actual compiler invocation."""
import json
import os
from pathlib import Path
import subprocess
import sys
import shlex
from zipfile import ZIP_DEFLATED, ZipFile
from inputs import inputs, file_digest, preserve_archives

args = sys.argv[1:]
javac = Path(os.environ["JAVA_HOME"]) / "bin/javac"
if len(args) == 1 and args[0].startswith("@"):
    args = shlex.split(Path(args[0][1:]).read_text(), comments=True)
if "-d" not in args:
    os.execv(javac, [str(javac), *args])
output = Path(args[args.index("-d") + 1]).resolve()
name = output.parent.name
if output.parent.name == "target":
    name = ".".join(output.relative_to(Path(os.environ["ROTE_CHECKOUT"])).parts)
unit = Path(os.environ["ROTE_CAPTURE"]) / name
unit.mkdir(exist_ok=True)
(unit / "success.json").unlink(missing_ok=True)
(unit / "javac.json").write_text(json.dumps(args, indent=2))
context = inputs(args, Path(os.environ["ROTE_CHECKOUT"]), javac.parents[1])
preserve_archives(args, context, Path(os.environ.get("ROTE_INPUT_OBJECTS", unit.parent / "input-objects")))
(unit / "inputs.json").write_text(json.dumps(context))
plugin = os.environ["ROTE_LISTENER"]
if "-processorpath" in args:
    i = args.index("-processorpath") + 1
    args[i] += os.pathsep + plugin
else:
    # Without an explicit processor path javac discovers processors on the classpath.
    cp = next((args[args.index(key) + 1] for key in ("-classpath", "--class-path", "-cp") if key in args), "")
    args.extend(["-processorpath", os.pathsep.join(value for value in [cp, plugin] if value)])
args.append("-Xplugin:RoteMx")
env = dict(os.environ, ROTE_REFERENCES=str(unit / "references.json"))
subprocess.run([javac, *args], env=env, check=True)
checkout = Path(os.environ["ROTE_CHECKOUT"])
tracked = set(subprocess.check_output(["git", "-C", checkout, "ls-files", "-z", "*.java"]).decode().split("\0"))
with ZipFile(unit / "generated.zip", "w", ZIP_DEFLATED) as archive:
    for name, digest in json.loads((unit / "references.json").read_bytes())["sourceDigests"].items():
        if name in tracked or digest in archive.NameToInfo:
            continue
        file = checkout / name
        if file_digest(file) != digest:
            raise ValueError(f"Generated source changed during capture: {file}")
        archive.write(file, digest)
classes = {p.relative_to(output).as_posix(): file_digest(p) for p in sorted(output.rglob("*.class"))}
(unit / "classes.json").write_text(json.dumps(classes))
if os.environ.get("ROTE_REACTOR"):
    (unit / "success.json").write_text(json.dumps(dict(project=name, exitCode=0, captured=True)))
