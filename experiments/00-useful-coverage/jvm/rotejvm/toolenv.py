"""Pinned JVM toolchain, allowlisted environment, and measured subprocesses.

Every Gradle, Maven, java, javac and javadoc process gets an environment built
from an allowlist (the approach of rote00/fetch.py), never the caller's shell.
Invocation records under build/ therefore hold no tokens or credentials, and
JVM-injecting variables (JAVA_TOOL_OPTIONS, _JAVA_OPTIONS, JDK_JAVA_OPTIONS,
GRADLE_OPTS, MAVEN_OPTS, MAVEN_ARGS) cannot change what a tool does. HOME points
into build/, so ~/.gradle, ~/.m2/settings.xml and ~/.mavenrc are never read.
"""

from dataclasses import dataclass
import os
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
NEVER = {"JAVA_TOOL_OPTIONS", "_JAVA_OPTIONS", "JDK_JAVA_OPTIONS", "GRADLE_OPTS", "JAVA_OPTS",
         "MAVEN_OPTS", "MAVEN_ARGS", "CLASSPATH", "GRADLE_USER_HOME", "M2_HOME"}


def tool_env(toolchain=None):
    env = {k: v for k, v in os.environ.items()
           if (k in AMBIENT_ENV or k.startswith(AMBIENT_PREFIXES)) and k not in NEVER}
    paths.HOME.mkdir(parents=True, exist_ok=True)
    env["HOME"] = str(paths.HOME)
    env["GRADLE_USER_HOME"] = str(paths.GRADLE_HOME)
    if toolchain is not None:
        env["JAVA_HOME"] = toolchain.java_home
        env["PATH"] = os.pathsep.join([os.path.join(toolchain.java_home, "bin"),
                                       os.path.dirname(toolchain.gradle),
                                       os.path.dirname(toolchain.mvn), env.get("PATH", "")])
    return env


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
    including descendants it waited for (Gradle's single-use daemon, javac),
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
    gradle: str
    mvn: str
    java_version: str
    gradle_version: str
    maven_version: str

    def identity(self):
        return {"java": self.java_version, "gradle": self.gradle_version, "maven": self.maven_version}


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
    gradle = shutil.which("gradle")
    mvn = shutil.which("mvn")
    if not gradle or not mvn:
        raise SystemExit("gradle and mvn must be on PATH (pinned in jvm/mise.toml)")
    partial = Toolchain(java_home, os.path.join(java_home, "bin", "java"),
                        os.path.join(java_home, "bin", "javac"), os.path.join(java_home, "bin", "javadoc"),
                        gradle, mvn, version, "", "")
    env = tool_env(partial)
    gv = subprocess.run([gradle, "--version", "--no-daemon"], capture_output=True, text=True, env=env).stdout
    gline = _first_line_matching(gv, r"^Gradle \d")
    if gline != f"Gradle {pins['gradle']}":
        raise SystemExit(f"gradle is not the pinned {pins['gradle']}: {gline}")
    mv = subprocess.run([mvn, "-v"], capture_output=True, text=True, env=env).stdout
    mline = _first_line_matching(mv, r"^Apache Maven ")
    if not mline or not mline.startswith(f"Apache Maven {pins['maven']} "):
        raise SystemExit(f"mvn is not the pinned {pins['maven']}: {mline}")
    return Toolchain(partial.java_home, partial.java, partial.javac, partial.javadoc, gradle, mvn,
                     version, gline, mline)
