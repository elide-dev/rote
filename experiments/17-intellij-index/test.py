"""Exercise the installed plugin in isolated producer and consumer IDEA processes."""

import argparse
from pathlib import Path
import shutil
import tempfile

from experiment import build, ide_home, launch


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


def run(work, graal, full, native):
    ide = ide_home()
    build(ide)
    if graal:
        project = graal.resolve()
        files = [] if full else [GRAAL_DECL, GRAAL_CALLS]
        if not (project / ".idea/modules.xml").is_file():
            raise SystemExit("--graal requires a Graal checkout with its IntelliJ module model")
        if native:
            launch(ide, work / "consumer", ["rote17-probe", "graal-native", str(project)])
            return
    else:
        project = work / "fixture"
        fixture(project)
        files = ["src/demo/Calls.java", "src/demo/Covered.java", "src/demo/Stale.java"]
    output = work / "snapshot.rote"
    print(f"Exporting {len(files) if files else 'all'} Java files from {project}", flush=True)
    launch(ide, work / "producer", ["rote17-export", str(project), str(output), *files])
    if not graal:
        stale = project / "src/demo/Stale.java"
        stale.write_text(stale.read_text().replace("originalRoteToken", "changedBeforeOpen"))
    mode = "graal" if graal else "fixture"
    launch(ide, work / "consumer", ["rote17-probe", mode, str(project)],
           project=project, snapshot=output)
    if not graal:
        launch(ide, work / "consumer", ["rote17-probe", "fixture-warm", str(project)],
               project=project, snapshot=output)
        launch(ide, work / "consumer", ["rote17-probe", "fixture-native", str(project)])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--graal", type=Path, help="run the Graal probe on an imported checkout")
    variants = parser.add_mutually_exclusive_group()
    variants.add_argument("--full", action="store_true", help="project every Java source in --graal")
    variants.add_argument("--native", action="store_true", help="probe --graal with Rote disabled")
    parser.add_argument("--work", type=Path, help="keep logs in this new directory")
    args = parser.parse_args()
    if (args.full or args.native) and not args.graal:
        parser.error("--full and --native apply only to --graal")
    if args.work:
        work = args.work.resolve()
        work.mkdir(parents=True, exist_ok=False)
        run(work, args.graal, args.full, args.native)
    else:
        with tempfile.TemporaryDirectory(prefix="rote17-test-") as tmp:
            run(Path(tmp).resolve(), args.graal, args.full, args.native)
