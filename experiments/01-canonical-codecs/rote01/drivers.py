"""Run the two codec drivers over JSON-lines files and collect their outputs and resource usage."""

import json
import os
import subprocess
import tempfile

from . import paths

JAVA_FLAGS = ["-XX:+UseSerialGC", "-XX:ActiveProcessorCount=2", "-Xss16m"]


def classpath():
    jars = sorted(p for p in paths.JARS.glob("*.jar") if "dsl-processor" not in p.name)
    return os.pathsep.join([str(paths.CLASSES), *map(str, jars)])


def bebop_cmd(*args, heap="2g"):
    return ["java", f"-Xmx{heap}", *JAVA_FLAGS, "-cp", classpath(), "dev.elide.truffledata.bebop.Rote01Driver", *args]


def capnp_cmd(*args):
    return [str(paths.CAPNP_BIN), *args]


def _run(cmd, env=None):
    """Run to completion; return (stdout lines, rusage of exactly this child)."""
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, stdout=out, stderr=err, env=env)
        _, status, usage = os.wait4(p.pid, 0)
        p.returncode = os.waitstatus_to_exitcode(status)
        out.seek(0)
        err.seek(0)
        text = out.read().decode()
        if p.returncode != 0:
            raise RuntimeError(f"{cmd[0]} {' '.join(cmd[-3:])} exited {p.returncode}: {err.read().decode()[-2000:]}")
    # split("\n"), not splitlines(): U+2028 inside a JSON string is not a line break here.
    rows = [json.loads(line) for line in text.split("\n") if line.strip()]
    return rows, {"maxrss_bytes": usage.ru_maxrss, "user_s": usage.ru_utime, "sys_s": usage.ru_stime}


def write_cases(name, cases):
    d = paths.BUILD / "cases"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{name}.jsonl"
    with open(path, "w") as f:
        for c in cases:
            f.write(json.dumps(c) + "\n")  # ASCII: lone surrogates stay escaped
    return path


def bebop(command, cases, name, *extra, heap="2g"):
    path = write_cases(f"bebop-{name}", cases)
    return _run(bebop_cmd(command, str(paths.SCHEMA), str(path), *extra, heap=heap))


def capnp(command, cases, name, *extra):
    path = write_cases(f"capnp-{name}", cases)
    return _run(capnp_cmd(command, str(paths.SCHEMA), str(path), *extra))


def bebop_fixtures():
    env = dict(os.environ, TEST_SRCDIR=str(paths.TRUFFLEDATA.parent), TEST_WORKSPACE=paths.TRUFFLEDATA.name)
    return _run(bebop_cmd("fixtures"), env=env)[0]


def bebop_identity():
    return _run(bebop_cmd("identity", str(paths.SCHEMA)))[0][0]


def by_name(rows):
    return {r["name"]: r for r in rows}
