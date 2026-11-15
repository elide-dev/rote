"""Record one compiler invocation, then run it.

Invoked by generated shims as `wrapper.py rustc <real-rustc> args...` (Cargo's
RUSTC_WRAPPER convention) or `wrapper.py rustdoc args...` (Cargo's RUSTDOC
override). Writes one JSON file per invocation into $ROTE00_LOG. Only the
child's resource usage is measured, so wrapper overhead is excluded.
This module must stay stdlib-only and import nothing from the package.
"""

import hashlib
import json
import os
import resource
import subprocess
import sys
import time
import uuid


def normalizer():
    """Byte-level replacement of machine-specific path prefixes, longest first.

    OUT_DIR itself goes first: it embeds Cargo's per-project metadata hash.
    """
    pairs = json.loads(os.environ.get("ROTE00_NORMALIZE", "[]"))
    out_dir = os.environ.get("OUT_DIR")
    if out_dir:
        pairs = [[out_dir, "$OUT_DIR"], *pairs]
    pairs = [(a.encode(), b.encode()) for a, b in pairs if a]

    def apply(data):
        for prefix, placeholder in pairs:
            data = data.replace(prefix, placeholder)
        return data
    return apply


def digest_tree(root, normalize=lambda b: b):
    """Content digest of a generated directory (relative names, normalized bytes)."""
    return digest_and_size(root, normalize)[0]


def digest_and_size(root, normalize=lambda b: b):
    """(content digest, total bytes) of a generated directory; (None, None) if absent."""
    if not root or not os.path.isdir(root):
        return None, None
    h = hashlib.sha256()
    size = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames.sort()
        for name in sorted(filenames):
            full = os.path.join(dirpath, name)
            rel = os.path.relpath(full, root)
            h.update(rel.encode() + b"\0")
            with open(full, "rb") as handle:
                data = handle.read()
            size += len(data)
            h.update(normalize(data))
            h.update(b"\0")
    return h.hexdigest(), size


def _run(cmd, quiet=False):
    t0 = time.perf_counter()
    sink = subprocess.DEVNULL if quiet else None
    child = subprocess.Popen(cmd, stdout=sink, stderr=sink)
    _, status, usage = os.wait4(child.pid, 0)
    return os.waitstatus_to_exitcode(status), time.perf_counter() - t0, usage


def _is_doc_unit(args):
    """A documentation unit has a crate name; Cargo's probes (-vV, --print) do not."""
    return "--crate-name" in args and "-" not in args


def main():
    tool = sys.argv[1]
    if tool == "rustc":
        real, args = sys.argv[2], sys.argv[3:]
    elif tool == "rustdoc":
        real, args = os.environ["ROTE00_REAL_RUSTDOC"], sys.argv[2:]
    else:
        raise SystemExit(f"unknown tool {tool}")
    log_dir = os.environ["ROTE00_LOG"]
    inv_id = uuid.uuid4().hex
    run_args = list(args)
    out_override = None
    if tool == "rustdoc" and "--output-format" not in run_args:
        # Cargo does not pass RUSTDOCFLAGS to host units (proc-macros) when
        # --target is given, so JSON output is requested here for every unit.
        run_args += ["-Z", "unstable-options", "--output-format", "json"]
    if tool == "rustdoc" and "-o" in run_args:
        # Give each rustdoc invocation a private JSON output directory so
        # duplicate crate names (two versions in one closure) cannot collide.
        out_override = os.path.join(os.environ["ROTE00_DOC_OUT"], inv_id)
        os.makedirs(out_override)
        run_args[run_args.index("-o") + 1] = out_override
    out_dir_digest, out_dir_bytes = digest_and_size(os.environ.get("OUT_DIR"), normalizer())
    started = time.time()
    code, elapsed, usage = _run([real, *run_args])
    refs = None
    if tool == "rustdoc" and code == 0 and out_override and _is_doc_unit(args):
        # References baseline: the same invocation rendered as HTML with
        # compiler-resolved source links. Timed separately; never fatal to
        # Cargo, but its failure is recorded and counted.
        html_args = list(args)
        html_out = os.path.join(os.environ["ROTE00_REFS_OUT"], inv_id)
        html_args[html_args.index("-o") + 1] = html_out
        html_args += ["-Z", "unstable-options", "--generate-link-to-definition"]
        # Point each dependency's links at a placeholder naming the exact
        # artifact it was compiled against, so links identify the defining unit.
        for i, arg in enumerate(args):
            if arg == "--extern" and "=" in args[i + 1]:
                name, path = args[i + 1].split("=", 1)
                html_args += ["--extern-html-root-url",
                              f"{name}=rote-extern://{os.path.basename(path)}/"]
        rcode, relapsed, rusage = _run([real, *html_args], quiet=True)
        refs = {"out": html_out, "exit": rcode, "wall_s": relapsed,
                "user_s": rusage.ru_utime, "sys_s": rusage.ru_stime,
                "maxrss_bytes": rusage.ru_maxrss}
    record = {
        "id": inv_id,
        "tool": tool,
        "args": args,
        "cwd": os.getcwd(),
        "env": dict(os.environ),
        "out_dir_digest": out_dir_digest,
        "out_dir_bytes": out_dir_bytes,  # raw generated bytes (evaluation-v2 transfer model)
        "doc_out": out_override,
        "started": started,
        "wall_s": elapsed,
        "user_s": usage.ru_utime,
        "sys_s": usage.ru_stime,
        "maxrss_bytes": usage.ru_maxrss,  # bytes on macOS
        "exit": code,
        "refs": refs,
    }
    tmp = os.path.join(log_dir, f".{inv_id}.tmp")
    with open(tmp, "w") as handle:
        json.dump(record, handle)
    os.rename(tmp, os.path.join(log_dir, f"{inv_id}.json"))
    sys.exit(code)


if __name__ == "__main__":
    main()
