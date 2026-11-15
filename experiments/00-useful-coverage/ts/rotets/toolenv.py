"""Allowlisted environment for every tool this harness runs (node, npm, tsc).

Mirrors rote00/fetch.py: only ambient variables a tool needs pass through.
Tokens, cloud credentials, NODE_OPTIONS, npm_config_* and every other caller
variable are withheld, so recorded files can never hold them. npm never reads
the caller's ~/.npmrc: HOME points into build/, the user config is the
project-local ts/npmrc (public registry, no auth) and the global config is an
empty file under build/.
"""

import os
import shutil
import subprocess

from . import paths

AMBIENT_ENV = {
    "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS",
}
AMBIENT_PREFIXES = ("LC_",)
HOME = paths.BUILD / "home"
GLOBAL_NPMRC = paths.BUILD / "empty-globalconfig"


def env(**extra):
    out = {k: v for k, v in os.environ.items()
           if k in AMBIENT_ENV or k.startswith(AMBIENT_PREFIXES)}
    HOME.mkdir(parents=True, exist_ok=True)
    GLOBAL_NPMRC.parent.mkdir(parents=True, exist_ok=True)
    if not GLOBAL_NPMRC.exists():
        GLOBAL_NPMRC.write_text("")
    out.update({
        "HOME": str(HOME),
        "npm_config_userconfig": str(paths.NPMRC),
        "npm_config_globalconfig": str(GLOBAL_NPMRC),
        "npm_config_cache": str(paths.NPM_CACHE),
        "npm_config_ignore_scripts": "true",
        "npm_config_audit": "false",
        "npm_config_fund": "false",
        "npm_config_update_notifier": "false",
    })
    out.update(extra)
    return out


def which(tool):
    found = shutil.which(tool, path=env()["PATH"])
    if not found:
        raise SystemExit(f"{tool} not found on PATH; run under `mise exec --` in ts/")
    return found


def run(cmd, **kw):
    return subprocess.run(cmd, env=env(), **kw)
