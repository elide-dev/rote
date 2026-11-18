"""Exercise the installed plugin in isolated producer and consumer IDEA processes."""

import argparse
from pathlib import Path
import shutil
import tempfile

import hashlib
import os
import subprocess
from zipfile import ZipFile
from experiment import runtime, build, ide_home, launch


HERE = Path(__file__).resolve().parent
GRAAL_DECL = "truffle/src/com.oracle.truffle.compiler/src/com/oracle/truffle/compiler/TruffleCompilerRuntime.java"
GRAAL_CALLS = "compiler/src/jdk.graal.compiler/src/jdk/graal/compiler/truffle/AbstractKnownTruffleTypes.java"


def fixture(project):
    shutil.copytree(HERE / "fixture", project)
    (project / ".rote17-test-fixture").touch()
    model = project / ".idea"
    model.mkdir()
    (model / "modules.xml").write_text(
        '<project version="4"><component name="ProjectModuleManager"><modules>'
        '<module fileurl="file://$PROJECT_DIR$/fixture.iml" filepath="$PROJECT_DIR$/fixture.iml"/>'
        '</modules></component></project>\n'
    )
    (model / "misc.xml").write_text(
        '<project version="4"><component name="ProjectRootManager" version="2" languageLevel="JDK_25" '
        'project-jdk-name="rote17-probe-jdk" project-jdk-type="JavaSDK"/></project>\n'
    )
    (project / "fixture.iml").write_text(
        '<module type="JAVA_MODULE" version="4"><component name="NewModuleRootManager">'
        '<content url="file://$MODULE_DIR$"><sourceFolder url="file://$MODULE_DIR$/src" '
        'isTestSource="false"/></content><orderEntry type="inheritedJdk"/>'
        '<orderEntry type="sourceFolder" forTests="false"/></component></module>\n'
    )


def run(work, graal, native, vscode):
    ide = ide_home()
    build(ide)
    project = graal.resolve() if graal else work / "fixture"
    if native:
        launch(ide, work / "consumer", ["rote17-probe", "graal-native", str(project)])
        return
    if graal:
        sources = project / "sdk/src/org.graalvm.word/src"
        files = list(sources.rglob("*.java"))
    else:
        fixture(project)
        sources = project / "src"
        files = [sources / "demo" / name for name in ("Calls.java", "Covered.java", "Stale.java")]
    classes = work / "classes"
    classes.mkdir()
    subprocess.run([runtime(ide) / "bin/javac", "--release", "21", "-g", "-d", classes, *files], check=True)
    binary = work / "library.jar"
    src = work / "library-sources.jar"
    index = work / "library-rote-index.jar"
    for dest, root, paths in [(src, sources, files), (binary, classes, classes.rglob("*.class"))]:
        with ZipFile(dest, "w") as archive:
            for path in sorted(paths):
                archive.write(path, path.relative_to(root))
    cli = HERE.parents[1] / "bazel-bin/jvm/rote"
    subprocess.run([cli, "produce", binary, src, index], check=True)
    digest = hashlib.sha256(index.read_bytes()).hexdigest()
    print(f"Shared attachment SHA-256 {digest}", flush=True)
    if vscode:
        result = work / "vscode-result"
        env = {**os.environ, "ROTE_FIXTURE": str(work), "ROTE_CLI": str(cli),
               "ROTE_INDEX_SHA": digest, "ROTE_RESULT": str(result)}
        for key in ("VSCODE_IPC_HOOK_CLI", "ELECTRON_RUN_AS_NODE"):
            env.pop(key, None)
        with tempfile.TemporaryDirectory(prefix="r17-") as profile:
            subprocess.run([vscode, "--disable-workspace-trust", "--skip-welcome", "--disable-updates",
                            "--user-data-dir", profile, "--extensions-dir", work / "extensions",
                            "--extensionDevelopmentPath=" + str(HERE / "compatibility"),
                            "--extensionTestsPath=" + str(HERE / "compatibility/host.cjs"), project],
                           env=env, check=True, timeout=180)
        if result.read_text() != digest:
            raise ValueError("VS Code did not verify the shared attachment")
    opts = dict(project=project, binary=binary, sources=sources, snapshot=index)
    launch(ide, work / "consumer", ["rote17-probe", "graal" if graal else "fixture", str(project)], **opts)
    if hashlib.sha256(index.read_bytes()).hexdigest() != digest:
        raise ValueError("Attachment changed during the consumer run")
    if not graal:
        launch(ide, work / "consumer", ["rote17-probe", "fixture-warm", str(project)], **opts)
        launch(ide, work / "consumer", ["rote17-probe", "fixture-native", str(project)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graal", type=Path, help="run the Graal probe on an imported checkout")
    parser.add_argument("--native", action="store_true", help="probe --graal with Rote disabled")
    parser.add_argument("--work", type=Path, help="keep logs in this new directory")
    parser.add_argument("--vscode", type=Path, help="also open the fixture attachment in this VS Code desktop host")
    args = parser.parse_args()
    if args.vscode and args.graal:
        parser.error("--vscode applies to the overload fixture")
    if args.native and not args.graal:
        parser.error("--native applies only to --graal")
    if args.work:
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        run(work, args.graal, args.native, args.vscode)
    else:
        with tempfile.TemporaryDirectory(prefix="rote17-test-") as tmp:
            run(Path(tmp).resolve(), args.graal, args.native, args.vscode)
