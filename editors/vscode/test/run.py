"""Run the Graal navigation acceptance test in an installed VS Code desktop host."""

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[3]
PIN = "370893e99663ea92e427818e6455f31a0230b29d"
DEFAULT_VSIX = ROOT / "bazel-bin/editors/vscode/rote-graal-navigation.vsix"
DEFAULT_CODE = ("/Applications/Visual Studio Code.app/Contents/MacOS/Code" if sys.platform == "darwin"
                else "/usr/share/code/code" if sys.platform.startswith("linux") else "Code.exe")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("graal", type=Path, help=f"Complete Graal checkout at {PIN}")
    parser.add_argument("--vsix", type=Path, default=DEFAULT_VSIX)
    parser.add_argument("--vscode", default=os.environ.get("VSCODE_EXECUTABLE_PATH", DEFAULT_CODE),
                        help="VS Code desktop executable (Code on macOS, code on Linux)")
    parser.add_argument("--java-home", type=Path, help="Set rote.graal.javaHome in the isolated VS Code profile")
    parser.add_argument("--native-worker", type=Path, help="Exercise the native executable in the isolated profile")
    parser.add_argument("--verify-saves", action="store_true",
                        help="Run save and external-edit checks on a temporary clone of the pinned commit")
    args = parser.parse_args()
    graal = args.graal.resolve(strict=True)
    revision = subprocess.check_output(["git", "-C", graal, "rev-parse", "HEAD"], text=True).strip()
    if revision != PIN:
        parser.error(f"The acceptance coordinates use Graal revision {PIN}, found {revision}")
    if not args.vsix.is_file():
        parser.error(f"Missing {args.vsix}. Run bazel build //editors/vscode:vsix")
    if not shutil.which(args.vscode):
        parser.error(f"Cannot find VS Code desktop executable {args.vscode}")

    with tempfile.TemporaryDirectory(prefix="rote-vscode-") as directory:
        temp = Path(directory)
        if args.verify_saves:
            original = graal
            graal = temp / "graal"
            subprocess.run(["git", "init", "-q", graal], check=True)
            subprocess.run(["git", "-C", graal, "fetch", "--quiet", "--depth=1", "--no-tags",
                            original.as_uri(), PIN], check=True)
            subprocess.run(["git", "-C", graal, "checkout", "--quiet", "--detach", "FETCH_HEAD"], check=True)
        vsix_bytes = args.vsix.read_bytes()
        digest = hashlib.sha256(vsix_bytes).hexdigest()
        with zipfile.ZipFile(io.BytesIO(vsix_bytes)) as package:
            package.extractall(temp)
        extension = temp / "extension"
        suite = extension / "host.test.cjs"
        shutil.copyfile(Path(__file__).with_name("host.cjs"), suite)
        profile = temp / "profile"
        (profile / "User").mkdir(parents=True)
        settings = {"files.autoSave": "off", "files.hotExit": "off", "git.enabled": False,
                    "extensions.autoUpdate": False, "extensions.autoCheckUpdates": False,
                    "update.mode": "none", "telemetry.telemetryLevel": "off",
                    "workbench.startupEditor": "none"}
        if args.java_home:
            settings["rote.graal.javaHome"] = str(args.java_home.resolve(strict=True))
        if args.native_worker:
            settings["rote.graal.nativeWorker"] = str(args.native_worker.resolve(strict=True))
        (profile / "User/settings.json").write_text(json.dumps(settings), encoding="utf-8")
        report = temp / "report.json"
        env = {**os.environ, "ROTE_TEST_GRAAL_ROOT": str(graal), "ROTE_TEST_REPORT": str(report),
               "ROTE_TEST_SAVE_ROOT": str(graal) if args.verify_saves else ""}
        for key in ("VSCODE_IPC_HOOK_CLI", "ELECTRON_RUN_AS_NODE"):
            env.pop(key, None)
        command = [args.vscode, "--new-window", "--disable-workspace-trust", "--skip-welcome",
                   "--skip-release-notes", "--disable-updates", "--disable-telemetry",
                   f"--user-data-dir={profile}", f"--extensions-dir={temp / 'extensions'}",
                   f"--extensionDevelopmentPath={extension}", f"--extensionTestsPath={suite}", str(graal)]
        log = temp / "vscode.log"
        with log.open("w") as output:
            try:
                code = subprocess.run(command, env=env, stdout=output, stderr=subprocess.STDOUT,
                                      timeout=600).returncode
            except subprocess.TimeoutExpired:
                print("VS Code exceeded the ten-minute host test timeout", file=sys.stderr)
                code = 1
        result = json.loads(report.read_text()) if report.is_file() else {}
        if result:
            result["vsixSha256"] = digest
            print(json.dumps(result, indent=2))
        if code or not result or result.get("error"):
            print(log.read_text(errors="replace")[-6000:], file=sys.stderr)
            for channel in (profile / "logs").rglob("*.log"):
                if "rote" in channel.name.lower():
                    print(channel.read_text(errors="replace")[-6000:], file=sys.stderr)
            return 1
        return 0


if __name__ == "__main__":
    sys.exit(main())
