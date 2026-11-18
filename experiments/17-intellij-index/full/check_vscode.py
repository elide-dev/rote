"""Check the pinned queries in the VS Code extension host using the portable CLI."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from check_idea import BUILD, cases, configuration
from pilot import HERE, ROOT


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("checkout", type=Path)
    cli.add_argument("repository")
    cli.add_argument("--code", type=Path, default=Path("/Applications/Visual Studio Code.app/Contents/MacOS/Code"))
    cli.add_argument("--partial", action="store_true")
    args = cli.parse_args()
    checkout = args.checkout.resolve(strict=True)
    work = Path(tempfile.mkdtemp(dir=BUILD, prefix="vscode-workspace-"))
    config = configuration(checkout, args.repository, work / "cache")
    config.update(partial=args.partial, cache=str(config["cache"]), cli=str(ROOT / "bazel-bin/jvm/rote"),
                  queries=cases(checkout), result=str(work / "result"))
    spec = work / "spec.json"
    spec.write_text(json.dumps(config))
    env = dict(os.environ, ROTE_PROBE_SPEC=str(spec))
    for key in ("VSCODE_IPC_HOOK_CLI", "ELECTRON_RUN_AS_NODE"):
        env.pop(key, None)
    extension = HERE.parent / "compatibility"
    with tempfile.TemporaryDirectory(prefix="r17-") as profile:
        subprocess.run([args.code, "--disable-workspace-trust", "--skip-welcome", "--disable-updates",
                        "--user-data-dir", profile, "--extensions-dir", work / "extensions",
                        "--extensionDevelopmentPath=" + str(extension),
                        "--extensionTestsPath=" + str(extension / "workspace.cjs"), checkout],
                       check=True, env=env, timeout=180)
    if (work / "result").read_text() != config["manifest"]:
        raise ValueError("Extension host did not confirm the manifest")
    print(f"Verified {config['manifest']} in VS Code. Evidence in {work}")


if __name__ == "__main__":
    main()
