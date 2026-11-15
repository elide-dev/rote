"""Resolve the pinned Rust toolchains. The harness never installs or selects another one."""

from dataclasses import dataclass
import subprocess

from . import config

REQUIRED = ("cargo", "rustc", "rustdoc")


@dataclass(frozen=True)
class Toolchain:
    name: str
    role: str
    cargo: str
    rustc: str
    rustdoc: str
    rustc_vv: str

    def identity(self):
        return {"toolchain": self.name, "role": self.role, "rustc": self.rustc_vv}


def _which(name, tool):
    result = subprocess.run(["rustup", "which", "--toolchain", name, tool],
                            capture_output=True, text=True)
    if result.returncode:
        raise SystemExit(f"pinned toolchain {name} lacks {tool}: {result.stderr.strip()}\n"
                         f"install it explicitly: rustup toolchain install {name}")
    return result.stdout.strip()


def resolve(entry):
    found = {tool: _which(entry["rustup"], tool) for tool in REQUIRED}
    vv = subprocess.run([found["rustc"], "-vV"], capture_output=True, text=True,
                        check=True).stdout.strip()
    if f"commit-hash: {entry['rustc_commit_hash']}" not in vv:
        raise SystemExit(f"toolchain {entry['rustup']} is not the pinned build "
                         f"{entry['rustc_commit_hash']}:\n{vv}")
    return Toolchain(entry["rustup"], entry["role"], found["cargo"], found["rustc"],
                     found["rustdoc"], vv)


def require_all():
    cfg = config.evaluation()
    return [resolve(entry) for entry in cfg["toolchains"]]
