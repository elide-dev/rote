"""Verify the pinned Node/npm toolchain and the pinned compilers. Never installs or selects one."""

import json
import subprocess

from . import manifest, paths, toolenv


def require(check_compilers=True):
    tc = manifest.load_evaluation()["toolchain"]
    node = toolenv.which("node")
    npm = toolenv.which("npm")
    node_v = toolenv.run([node, "--version"], capture_output=True, text=True,
                         check=True).stdout.strip()
    npm_v = toolenv.run([npm, "--version"], capture_output=True, text=True,
                        check=True).stdout.strip()
    if node_v != tc["node"]:
        raise SystemExit(f"node {node_v} is not the pinned {tc['node']} (see ts/mise.toml)")
    if npm_v != tc["npm"]:
        raise SystemExit(f"npm {npm_v} is not the pinned {tc['npm']} (bundled with node)")
    out = {"node": node_v, "npm": npm_v, "node_path_is_pinned": True, "compilers": {}}
    if check_compilers:
        for alias, version in tc["typescript"].items():
            pkg = paths.TOOLS / "node_modules" / f"typescript-{alias}" / "package.json"
            if not pkg.is_file():
                raise SystemExit(f"compiler typescript-{alias} missing; run `make build`")
            got = json.loads(pkg.read_text())["version"]
            if got != version:
                raise SystemExit(f"typescript-{alias} is {got}, pinned {version}")
            out["compilers"][alias] = got
    return out


def install_tools():
    """npm ci of tools/ from its committed lockfile (integrity-checked), no scripts."""
    lock = paths.TOOLS / "package-lock.json"
    if not lock.is_file():
        raise SystemExit("tools/package-lock.json missing")
    stamp = paths.TOOLS / "node_modules" / ".rote-lock-sha"
    import hashlib
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    if stamp.is_file() and stamp.read_text() == digest:
        return
    subprocess.run([toolenv.which("npm"), "ci", "--ignore-scripts", "--no-audit", "--no-fund"],
                   cwd=paths.TOOLS, env=toolenv.env(), check=True)
    stamp.write_text(digest)
