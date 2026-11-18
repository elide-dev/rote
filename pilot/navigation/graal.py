"""Run the navigation demo against the pinned Graal SDK sources in a local Git clone."""

import argparse
import io
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path, PurePosixPath


REVISION = "370893e99663ea92e427818e6455f31a0230b29d"
REPO = Path(__file__).resolve().parents[2]


def stage_project(checkout, project, destination):
    tree = f"{REVISION}:sdk/src/org.graalvm.{project}/src"
    archive = subprocess.check_output(["git", "-C", checkout, "archive", "--format=tar", tree])
    with tarfile.open(fileobj=io.BytesIO(archive)) as contents:
        for entry in contents:
            path = PurePosixPath(entry.name)
            if not entry.isfile() or path.suffix != ".java":
                continue
            if path.is_absolute() or ".." in path.parts:
                raise ValueError(f"Unsafe source path in {tree}: {path}")
            target = destination / path
            target.parent.mkdir(parents=True, exist_ok=True)
            with contents.extractfile(entry) as source, target.open("wb") as output:
                shutil.copyfileobj(source, output)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checkout", type=Path, help=f"Local Graal Git clone containing {REVISION}")
    parser.add_argument("--output", type=Path, help="Keep queryable snapshots in a new directory")
    args = parser.parse_args()
    checkout = args.checkout.resolve()
    try:
        pin = subprocess.run(["git", "-C", checkout, "cat-file", "-e", f"{REVISION}^{{commit}}"],
                             capture_output=True)
        if pin.returncode:
            parser.exit(1, f"Cannot read Graal commit {REVISION} from {checkout}.\n")
        with tempfile.TemporaryDirectory(prefix="rote-graal-sdk-") as scratch:
            word = Path(scratch).resolve() / "word"
            nativeimage = word.parent / "nativeimage"
            stage_project(checkout, "word", word)
            stage_project(checkout, "nativeimage", nativeimage)
            cmd = ["bazel", "run", "//pilot/navigation:demo", "--", "--graal-sdk", word, nativeimage]
            if args.output:
                cmd.extend(["--output", args.output.resolve()])
            return subprocess.run(cmd, cwd=REPO).returncode
    except (OSError, subprocess.CalledProcessError, tarfile.TarError, ValueError) as error:
        parser.exit(1, f"{error}\n")


if __name__ == "__main__":
    sys.exit(main())
