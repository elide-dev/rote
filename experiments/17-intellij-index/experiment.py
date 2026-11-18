"""Build and launch the Rote index experiment against a local IntelliJ IDEA SDK."""

import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
import tomllib
from zipfile import ZIP_DEFLATED, ZipFile


HERE = Path(__file__).resolve().parent
BASELINE = HERE.parent / "15-time-to-ready"
PIN = tomllib.loads((BASELINE / "config/baseline-intellij-v1.toml").read_text())
BUILD = HERE / "build"
PLUGIN = "rote-intellij-index"
JAR = BUILD / "plugins" / PLUGIN / "lib" / (PLUGIN + ".jar")
ZIP = BUILD / (PLUGIN + ".zip")
PREFS = BUILD / "prefs.jar"


def ide_home():
    default = BASELINE / "build/intellij/ide/IntelliJ IDEA.app"
    path = Path(os.environ.get("ROTE_IDEA_HOME", default)).expanduser().resolve()
    if (path / "Contents").is_dir():
        path /= "Contents"
    info = path / ("Resources/product-info.json" if (path / "Resources").is_dir() else "product-info.json")
    if not info.is_file():
        raise SystemExit(f"Set ROTE_IDEA_HOME to IntelliJ IDEA {PIN['ide']['build']}; missing {info}")
    product = json.loads(info.read_text())
    if (product["productCode"], product["buildNumber"]) != ("IU", PIN["ide"]["build"]):
        raise SystemExit(f"Expected IU-{PIN['ide']['build']}, found {product['productCode']}-{product['buildNumber']}")
    return path


def runtime(ide):
    jbr = ide / "jbr"
    return jbr / "Contents/Home" if (jbr / "Contents/Home").is_dir() else jbr


def package(jar, directories):
    with ZipFile(jar, "w", ZIP_DEFLATED) as dest:
        for directory in directories:
            for path in sorted(directory.rglob("*")):
                if path.is_file():
                    dest.write(path, path.relative_to(directory))


def build(ide, only=False):
    target = BUILD / "only-plugin/lib/rote-only.jar" if only else JAR
    distribution = BUILD / "rote-only.zip" if only else ZIP
    target.parent.mkdir(parents=True, exist_ok=True)
    repo = HERE.parents[1]
    subprocess.run(["bazel", "build", "//jvm:rote"], cwd=repo, check=True)
    binary = repo / "bazel-bin/jvm"
    libraries = [binary / "libreader.jar", next((binary / "rote.runfiles").glob("*rote_gson/jar/downloaded.jar"))]
    # Use this IDE's javac and full platform/Java SDK; no network dependency resolution.
    javac = runtime(ide) / "bin/javac"
    jars = [str(p) for base in (ide / "lib", ide / "plugins/java/lib") for p in sorted(base.rglob("*.jar"))]
    with tempfile.TemporaryDirectory(dir=BUILD) as name:
        stage = Path(name)
        classes = stage / "classes"
        classes.mkdir()
        sources = sorted(p for p in (HERE / "plugin/src").rglob("*.java") if p.name.startswith("Only") == only)
        subprocess.run([javac, "--release", "21", "-proc:none", "-cp", os.pathsep.join([*map(str, libraries), *jars]),
                        "-d", classes, *sources], check=True)
        jar = stage / target.name
        package(jar, [classes, HERE / ("only" if only else "plugin/resources")])
        with ZipFile(stage / distribution.name, "w", ZIP_DEFLATED) as dist:
            for lib in libraries:
                shutil.copyfile(lib, target.parent / lib.name)
                dist.write(lib, f"{PLUGIN}/lib/{lib.name}")
            dist.write(jar, f"{PLUGIN}/lib/{target.name}")
        prefs = stage / "prefs"
        prefs.mkdir()
        subprocess.run([javac, "--release", "21", "-d", prefs,
                        *sorted((BASELINE / "rote15/intellij/prefs").rglob("*.java"))], check=True)
        package(stage / PREFS.name, [prefs])
        jar.replace(target)
        (stage / PREFS.name).replace(PREFS)
        (stage / distribution.name).replace(distribution)
    return distribution


def launch(ide, sandbox, args, *, project=None, snapshot=None, binary=None, sources=None, only=False, workspace=None, observer=None, timeout=600):
    sandbox = Path(sandbox).resolve()
    sandbox.mkdir(parents=True, exist_ok=True)
    paths = {key: sandbox / key for key in ("config", "system", "log", "home")}
    for path in paths.values():
        path.mkdir(exist_ok=True)
    artifact = BUILD / "only-plugin/lib/rote-only.jar" if only else JAR
    plugin = sandbox / "plugins" / PLUGIN / "lib" / JAR.name
    plugin.parent.mkdir(parents=True, exist_ok=True)
    for lib in ([observer] if observer is not None else artifact.parent.glob("*.jar")):
        shutil.copyfile(lib, plugin.parent / lib.name)
    props = sandbox / "idea.properties"
    props.write_text("".join(f"idea.{key}.path={paths[key]}\n" for key in ("config", "system", "log"))
                     + f"idea.plugins.path={sandbox / 'plugins'}\n")
    headless = args[0] in ("rote17-probe", "rote17-only")
    disabled = PIN["flags"]["disabled_plugins"] if headless or (workspace and "windowProbe" in workspace) else []
    if only:
        disabled = [*disabled, "com.intellij.java", "intellij.indexing.shared.core", "org.jetbrains.kotlin"]
    (paths["config"] / "disabled_plugins.txt").write_text("\n".join(disabled) + "\n")
    mac = platform.system() == "Darwin"
    exe = ide / ("MacOS/idea" if mac else "bin/idea")
    vm = sandbox / "idea.vmoptions"
    base = ide / ("bin/idea.vmoptions" if mac else "bin/idea64.vmoptions")
    flags = [f"-Duser.home={paths['home']}", f"-Xbootclasspath/a:{PREFS}",
             "-Djava.util.prefs.PreferencesFactory=rote15.prefs.MemoryPreferencesFactory"]
    if headless or (workspace and "windowProbe" in workspace):
        flags += PIN["flags"]["common"] + PIN["terms"]["user_agreement_assertion"]
    if project is not None and snapshot is not None:
        flags += [f"-Drote17.project={Path(project).resolve(strict=True)}",
                  f"-Drote17.binary={binary.resolve(strict=True)}", f"-Drote17.sources={sources.resolve(strict=True)}",
                  f"-Drote17.snapshot={Path(snapshot).resolve(strict=True)}"]
    if workspace:
        flags.extend(f"-Drote17.{key}={value}" for key, value in workspace.items())
    if only:
        flags.append("-Didea.skip.indices.initialization=true")
        options = paths["config"] / "options"
        options.mkdir(exist_ok=True)
        (options / "filetypes.xml").write_text('<application><component name="FileTypeManager" version="18">'
            '<extensionMap><mapping ext="java" type="PLAIN_TEXT"/></extensionMap></component></application>')
        flags.append(f"-Drote17.checkout={project.resolve(strict=True)}")
    vm.write_text(base.read_text() + "\n" + "\n".join(flags) + "\n")
    env = dict(os.environ, HOME=str(paths["home"]), IDEA_PROPERTIES=str(props), IDEA_VM_OPTIONS=str(vm))
    command = [exe, *args]
    if workspace and "windowProbe" in workspace and mac:
        command = ["/usr/bin/time", "-lp", "-o", str(sandbox / "resource-usage.txt"), *command]
    return subprocess.run(command, cwd=sandbox, env=env, check=True, timeout=timeout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("build", help="write the installable plugin ZIP")
    gui = commands.add_parser("open", help="open a project and its snapshot in an isolated IDEA")
    gui.add_argument("project", type=Path)
    gui.add_argument("snapshot", type=Path)
    gui.add_argument("binary", type=Path)
    gui.add_argument("sources", type=Path)
    opts = parser.parse_args()
    ide = ide_home()
    print(build(ide), flush=True)
    if opts.command == "build":
        return
    project = opts.project.expanduser().resolve(strict=True)
    if not project.is_dir():
        parser.error(f"project must be a directory: {project}")
    sandbox = Path(tempfile.mkdtemp(dir=BUILD, prefix="desktop-"))
    print(f"IDE logs and caches: {sandbox}", flush=True)
    launch(ide, sandbox, [str(project)], project=project, snapshot=opts.snapshot,
           binary=opts.binary, sources=opts.sources, timeout=None)


if __name__ == "__main__":
    main()
