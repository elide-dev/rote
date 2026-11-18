"""Open a prepublished checkout in Rote-only IDEA. Build the isolated plugin once with 'build'."""
import argparse
import hashlib
from pathlib import Path
import subprocess
import tempfile
from urllib.request import urlopen
from urllib.error import URLError

from experiment import BUILD, build, ide_home, launch
from only import browsing_project


def configuration(checkout, url, cache):
    revision = subprocess.check_output(["git", "-C", checkout, "rev-parse", "HEAD"], text=True).strip()
    url = url.rstrip("/") + "/"
    catalog = cache / "catalog" / hashlib.sha256(url.encode()).hexdigest() / revision
    catalog.parent.mkdir(parents=True, exist_ok=True)
    try:
        with urlopen(url + "revisions/" + revision, timeout=5) as response:
            digest = response.read(66).decode().strip()
    except URLError as failure:
        if getattr(failure, "code", None) is not None or not catalog.exists():
            raise
        digest = catalog.read_text()
    if len(digest) != 64 or any(c not in "0123456789abcdef" for c in digest):
        raise ValueError("Invalid revision manifest digest")
    with tempfile.NamedTemporaryFile(dir=catalog.parent, delete=False, mode="w") as staging:
        staging.write(digest)
    Path(staging.name).replace(catalog)
    return dict(repository=url, manifest=digest, cache=cache / "objects")


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    sub = cli.add_subparsers(dest="command", required=True)
    sub.add_parser("build")
    op = sub.add_parser("open")
    op.add_argument("checkout", type=Path)
    op.add_argument("repository")
    op.add_argument("--cache", type=Path, default=BUILD / "workspace-cache")
    args = cli.parse_args()
    ide = ide_home()
    if args.command == "build":
        build(ide, only=True)
        return
    if not (BUILD / "only-plugin/lib/rote-only.jar").is_file():
        cli.error("Build the isolated plugin once with python3 workspace.py build")
    checkout = args.checkout.resolve(strict=True)
    config = configuration(checkout, args.repository, args.cache.resolve())
    work = Path(tempfile.mkdtemp(dir=BUILD, prefix="workspace-"))
    print(work, flush=True)
    launch(ide, work, [str(browsing_project(work, checkout))], project=checkout,
           only=True, workspace=config, timeout=None)


if __name__ == "__main__":
    main()
