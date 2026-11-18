"""Create an IDEA module model in a fresh Graal checkout using the existing mx source model."""

import argparse
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from xml.etree import ElementTree as X


MODEL = Path(__file__).resolve().parents[2] / "editors/vscode/server/mx_model.py"


def xml(file, element):
    X.ElementTree(element).write(file, encoding="utf-8", xml_declaration=True)


def generate(root, destination=None):
    dest = destination if destination is not None else root / ".idea"
    if dest.exists():
        raise SystemExit(f"IDEA project already exists at {dest}. Use it or run this on a fresh checkout.")
    projects = json.loads(subprocess.check_output([sys.executable, "-I", MODEL, root, "25"]))
    if not projects:
        raise SystemExit(f"No mx Java source roots in {root}")
    owners = {Path(path).resolve(): i for i, project in enumerate(projects) for path in project["roots"]}
    tracked = subprocess.check_output(["git", "-C", root, "ls-files", "-z", "--", "*.java"])
    extras = set()
    for name in tracked.split(b"\0"):
        if not name:
            continue
        path = root / name.decode()
        if any(parent in owners for parent in path.parents) or not path.is_file():
            continue
        # Standalone samples and Java sources outside declared mx projects.
        pkg = re.search(r"^\s*package\s+([\w.]+)\s*;", path.read_text(errors="replace"), re.M)
        folder = path.parent
        if pkg and folder.parts[-len(pkg[1].split(".")):] == tuple(pkg[1].split(".")):
            folder = folder.parents[len(pkg[1].split(".")) - 1]
        extras.add(folder)
    if extras:
        projects.append(dict(roots=sorted(map(str, extras)), sources=[], binaries=[]))
    names = [f"{Path(p['roots'][0]).parent.name}-{i}" for i, p in enumerate(projects)]
    with tempfile.TemporaryDirectory(dir=dest.parent, prefix=".rote17-model-") as tmp:
        stage = Path(tmp) / ".idea"
        (stage / "modules").mkdir(parents=True)
        config = X.Element("project", version="4")
        modules = X.SubElement(X.SubElement(config, "component", name="ProjectModuleManager"), "modules")
        for i, project in enumerate(projects):
            name = names[i]
            rel = f".idea/modules/{name}.iml"
            X.SubElement(modules, "module", fileurl="file://$PROJECT_DIR$/" + rel, filepath="$PROJECT_DIR$/" + rel)
            module = X.Element("module", type="JAVA_MODULE", version="4")
            model = X.SubElement(module, "component", name="NewModuleRootManager")
            for source in project["roots"]:
                url = "file://" + str(Path(source).resolve())
                content = X.SubElement(model, "content", url=url)
                X.SubElement(content, "sourceFolder", url=url, isTestSource="false")
            X.SubElement(model, "orderEntry", type="inheritedJdk")
            X.SubElement(model, "orderEntry", type="sourceFolder", forTests="false")
            dependencies = dict.fromkeys(owners.get(Path(source).resolve()) for source in project["sources"])
            for j in dependencies:
                if j is not None and j != i:
                    X.SubElement(model, "orderEntry", {"type": "module", "module-name": names[j]})
            jars = [jar for jar in project["binaries"] if jar.endswith(".jar")]
            if jars:
                lib = X.SubElement(X.SubElement(model, "orderEntry", type="module-library"), "library")
                classes = X.SubElement(lib, "CLASSES")
                for jar in dict.fromkeys(jars):
                    X.SubElement(classes, "root", url=f"jar://{jar}!/")
            xml(stage / "modules" / f"{name}.iml", module)
        xml(stage / "modules.xml", config)
        config = X.Element("project", version="4")
        X.SubElement(config, "component", {"name": "ProjectRootManager", "version": "2",
                     "languageLevel": "JDK_25", "project-jdk-name": "rote17-probe-jdk",
                     "project-jdk-type": "JavaSDK"})
        xml(stage / "misc.xml", config)
        stage.rename(dest)
    print(f"Wrote {len(projects)} IDEA modules to {dest}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path)
    generate(parser.parse_args().checkout.resolve(strict=True))
