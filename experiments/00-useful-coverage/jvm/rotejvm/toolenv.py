"""Pinned JVM toolchain, allowlisted environment, and measured subprocesses.

Every Elide, Maven, java, javac and javadoc process gets an environment built
from an allowlist (the approach of rote00/fetch.py), never the caller's shell.
Invocation records under build/ therefore hold no tokens or credentials, and
JVM-injecting variables (JAVA_TOOL_OPTIONS, _JAVA_OPTIONS, JDK_JAVA_OPTIONS,
MAVEN_OPTS, MAVEN_ARGS) cannot change what a tool does. HOME points into build/,
so ~/.m2/settings.xml and ~/.mavenrc are never read. Elide finds the user's home
from the account, not HOME, so its processes run under sandbox-exec with the
real ~/.m2 and ~/.elide denied (elide_cmd).
"""

from dataclasses import dataclass
import os
import pwd
import re
import shutil
import subprocess
import tempfile
import time

from . import manifest, paths

AMBIENT_ENV = {
    "PATH", "USER", "LOGNAME", "SHELL", "TMPDIR", "TERM", "LANG",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
}
AMBIENT_PREFIXES = ("LC_",)
# Variables that would inject JVM or build-tool options. Refused even if allowlisted later.
NEVER = {"JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "JAVA_OPTS",
         "MAVEN_OPTS", "MAVEN_ARGS", "CLASSPATH", "M2_HOME", "ELIDE_HOME"}


def tool_env(toolchain=None):
    env = {k: v for k, v in os.environ.items()
           if (k in AMBIENT_ENV or k.startswith(AMBIENT_PREFIXES)) and k not in NEVER}
    paths.HOME.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(paths.HOME)
    env["ELIDE_LOG"] = "warn"
    if toolchain is not None:
        env["JAVA_HOME"] = toolchain.java_home
        env["PATH"] = os.pathsep.join([os.path.join(toolchain.java_home, "bin"),
                                       os.path.dirname(toolchain.elide),
                                       os.path.dirname(toolchain.mvn), env.get("PATH", "")])
    return env


def user_caches():
    """The account's own Maven and Elide caches, which Elide reads regardless of HOME."""
    home = pwd.getpwuid(os.getuid()).pw_dir
    return [os.path.join(home, ".m2"), os.path.join(home, ".elide")]


def elide_cmd(tc, args):
    """An Elide command under sandbox-exec with the account's ~/.m2 and ~/.elide unreadable
    and unwritable, so it resolves only into build/elide-m2."""
    rules = ["(version 1)", "(allow default)"]
    for d in user_caches():
        real = os.path.realpath(d)
        rules.append(f'(deny file-read* (subpath "{real}"))')
        rules.append(f'(deny file-write* (subpath "{real}"))')
    return ["/usr/bin/sandbox-exec", "-p", "".join(rules), tc.elide, *args]


@dataclass(frozen=True)
class Measured:
    exit: int
    wall_s: float
    user_s: float
    sys_s: float
    maxrss_bytes: int
    stdout: str
    stderr: str

    def record(self):
        return {"exit": self.exit, "wall_s": self.wall_s, "user_s": self.user_s,
                "sys_s": self.sys_s, "maxrss_bytes": self.maxrss_bytes}

    @property
    def cpu_s(self):
        return self.user_s + self.sys_s


def measure(cmd, env, cwd=None):
    """Run one process; rusage covers it and every descendant it waited for.

    The child is reaped with os.wait4 (not Popen.communicate) so its own rusage,
    including descendants it waited for (javac, Maven's JVM),
    is attributed to this invocation even when several run concurrently.
    """
    t0 = time.perf_counter()
    out_path = paths.BUILD / "tmp"
    out_path.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryFile(dir=out_path) as so, tempfile.TemporaryFile(dir=out_path) as se:
        proc = subprocess.Popen(cmd, env=env, cwd=cwd, stdin=subprocess.DEVNULL, stdout=so, stderr=se)
        _, status, ru = os.wait4(proc.pid, 0)
        proc.returncode = os.waitstatus_to_exitcode(status)
        wall = time.perf_counter() - t0
        so.seek(0)
        se.seek(0)
        stdout = so.read().decode("utf-8", "replace")
        stderr = se.read().decode("utf-8", "replace")
    return Measured(proc.returncode, wall, ru.ru_utime, ru.ru_stime, ru.ru_maxrss, stdout, stderr)


@dataclass(frozen=True)
class Toolchain:
    java_home: str
    java: str
    javac: str
    javadoc: str
    elide: str
    mvn: str
    java_version: str
    elide_version: str
    maven_version: str

    def identity(self):
        return {"java": self.java_version, "elide": self.elide_version, "maven": self.maven_version}


def _first_line_matching(text, pattern):
    for line in text.splitlines():
        if re.search(pattern, line):
            return line.strip()
    return None


def require():
    pins = manifest.load_evaluation()["toolchain"]
    java = shutil.which("java")
    if not java:
        raise SystemExit("java not on PATH; run under `mise exec` in experiments/00-useful-coverage/jvm")
    props = subprocess.run([java, "-XshowSettings:properties", "-version"], capture_output=True,
                           text=True, env=tool_env()).stderr
    home = _first_line_matching(props, r"^\s*java\.home = ")
    if not home:
        raise SystemExit("cannot determine java.home of the java on PATH")
    java_home = home.split("=", 1)[1].strip()
    version = subprocess.run([os.path.join(java_home, "bin", "java"), "-version"], capture_output=True,
                             text=True, env=tool_env()).stderr.strip()
    if pins["java_runtime"] not in version:
        raise SystemExit(f"JDK is not the pinned {pins['java_runtime']}:\n{version}\n"
                         "install it: (cd experiments/00-useful-coverage/jvm && mise trust && mise install)")
    elide = shutil.which("elide")
    mvn = shutil.which("mvn")
    if not elide or not mvn:
        raise SystemExit("elide and mvn must be on PATH (pinned in jvm/mise.toml)")
    elide = os.path.realpath(elide)
    partial = Toolchain(java_home, os.path.join(java_home, "bin", "java"),
                        os.path.join(java_home, "bin", "javac"), os.path.join(java_home, "bin", "javadoc"),
                        elide, mvn, version, "", "")
    env = tool_env(partial)
    gline = subprocess.run([elide, "--version"], capture_output=True, text=True, env=env).stdout.strip()
    if not gline.startswith(pins["elide"]):
        raise SystemExit(f"elide is not the pinned {pins['elide']}: {gline}")
    mv = subprocess.run([mvn, "-v"], capture_output=True, text=True, env=env).stdout
    mline = _first_line_matching(mv, r"^Apache Maven ")
    if not mline or not mline.startswith(f"Apache Maven {pins['maven']} "):
        raise SystemExit(f"mvn is not the pinned {pins['maven']}: {mline}")
    return Toolchain(partial.java_home, partial.java, partial.javac, partial.javadoc, elide, mvn,
                     version, gline, mline)
