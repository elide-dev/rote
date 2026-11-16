"""Hand-computed expectations for the shared audit machinery."""

import os
import tempfile
import unittest
from pathlib import Path

from rote11i import harness


class ClassifyOpenlog(unittest.TestCase):
    def test_counts_dependency_opens_probes_and_denials(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            dep = os.path.join(d, "registry")
            art = os.path.join(d, "artifacts")
            log = Path(d) / "log"
            log.write_text("\n".join([
                f"cwd\t0\t{d}",
                f"open\t0\t{art}/serde.stub/lib.rs",
                f"open\t1\t{dep}/serde-1.0.0/src/lib.rs",   # denied attempt still counts
                "open\t0\tregistry/x.rs",                    # relative to cwd -> dependency
                f"stat\t2\t{dep}/serde-1.0.0/Cargo.toml",    # probe
                f"opendir\t0\t{d}/own/src",
                f"open\t0\t{dep}-other/not-a-dep.rs",        # sibling prefix, not under root
            ]) + "\n")
            r = harness.classify_openlog(log, [dep], {"artifacts": art})
            self.assertTrue(r["shim_loaded"])
            self.assertEqual(r["dependency_opened"], 2)
            self.assertEqual(r["dependency_probed"], 1)
            self.assertEqual(r["denied"], 1)
            self.assertEqual(r["opened"], 5)
            self.assertEqual(r["by_area"]["artifacts:open"], 1)

    def test_refuses_log_without_shim(self):
        with tempfile.TemporaryDirectory() as d:
            log = Path(d) / "log"
            log.write_text("open\t0\t/x\n")
            with self.assertRaises(RuntimeError):
                harness.classify_openlog(log, [d])


class SandboxAndShim(unittest.TestCase):
    """End to end: a denied dependency read is refused *and* counted."""

    def test_denied_read_is_caught(self):
        with tempfile.TemporaryDirectory() as d:
            d = os.path.realpath(d)
            dep = Path(d) / "dep"
            dep.mkdir()
            (dep / "f.d.ts").write_text("export {}\n")
            log = Path(d) / "open.log"
            r = harness.run_measured(["/bin/cat", str(dep / "f.d.ts")], deny=[dep],
                                     audit=True, log=log)
            self.assertNotEqual(r["exit"], 0)          # enforced
            # /bin/cat is a SIP binary: the shim cannot load there, which the
            # classifier must refuse rather than report 0.
            with self.assertRaises(RuntimeError):
                harness.classify_openlog(log, [dep])
            py = harness.which("python3")
            node = None
            try:
                node = harness.which("node")
            except SystemExit:
                pass
            client = node or py
            code = (["-e", f"try{{require('fs').readFileSync({str(dep / 'f.d.ts')!r})}}catch(e){{}}"]
                    if node else ["-c", f"\ntry: open({str(dep / 'f.d.ts')!r})\nexcept OSError: pass"])
            r = harness.run_measured([client, *code], deny=[dep], audit=True, log=log)
            c = harness.classify_openlog(log, [dep])
            self.assertEqual(c["dependency_opened"], 1)
            self.assertEqual(c["denied"], 1)


if __name__ == "__main__":
    unittest.main()
