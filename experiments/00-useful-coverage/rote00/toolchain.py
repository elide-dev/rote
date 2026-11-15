"""Resolve the pinned Rust toolchain. The harness never installs or selects another one."""

from dataclasses import dataclass
import subprocess

from . import manifest

REQUIRED = ("cargo", "rustc", "rustdoc", "rust-analyzer")


@dataclass(frozen=True)
class Toolchain:
    name: str
    cargo: str
    rustc: str
    rustdoc: str
    rust_analyzer: str
    rustc_vv: str
    rust_analyzer_version: str

    def identity(self):
        return {"toolchain": self.name, "rustc": self.rustc_vv,
                "rust_analyzer": self.rust_analyzer_version}


def _which(name, tool):
    result = subprocess.run(["rustup", "which", "--toolchain", name, tool],
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"pinned toolchain {name} lacks {tool}: {result.stderr.strip()}\n"
                         f"install it explicitly: rustup toolchain install {name} "
                         f"--component rust-analyzer")
    return result.stdout.strip()


def require():
    name = manifest.load_evaluation()["toolchain"]["rustup"]
    found = {tool: _which(name, tool) for tool in REQUIRED}
    rustc_vv = subprocess.run([found["rustc"], "-vV"], capture_output=True, text=True,
                              check=True).stdout.strip()
    ra = subprocess.run([found["rust-analyzer"], "--version"], capture_output=True, text=True,
                        check=True).stdout.strip()
    expected = manifest.load_evaluation()["toolchain"]["rustc_commit_hash"]
    if f"commit-hash: {expected}" not in rustc_vv:
        raise SystemExit(f"toolchain {name} is not the pinned build {expected}:\n{rustc_vv}")
    return Toolchain(name, found["cargo"], found["rustc"], found["rustdoc"],
                     found["rust-analyzer"], rustc_vv, ra)
