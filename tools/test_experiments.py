"""Runner checks use temporary fixtures, not experiment implementations."""

from contextlib import redirect_stdout, redirect_stderr
import io
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from experiments import discover, run_suite


class ExperimentRunnerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "experiments"
        self.root.mkdir()
        self.log = self.base / "stages.log"
        # Use the real Make executable without installing toolchains in tests.
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        mise = bin_dir / "mise"
        mise.write_text('#!/bin/sh\n[ "$1" = exec ] && [ "$2" = -- ] || exit 99\nshift 2\nexec "$@"\n')
        mise.chmod(0o755)
        self.env = patch.dict(os.environ, {
            "PATH": str(bin_dir) + os.pathsep + os.environ["PATH"],
            "ROTE_TEST_LOG": str(self.log),
            "MAKEFLAGS": "",
        })
        self.env.start()
        self.addCleanup(self.env.stop)

    def experiment(self, name, implemented=False, fail_check=False):
        path = self.root / name
        path.mkdir()
        (path / "BRIEFING.md").write_text("# Fixture briefing\n")
        if implemented:
            (path / "Makefile").write_text(
                '.PHONY: build check run clean\nbuild check run clean:\n'
                '\t@echo "$(notdir $(CURDIR)):$@" >> "$$ROTE_TEST_LOG"\n'
                + ('\t@test "$@" != check\n' if fail_check else '')
            )
        return path

    def quiet_run(self, *args, **kwargs):
        with redirect_stdout(io.StringIO()) as output, redirect_stderr(io.StringIO()):
            result = run_suite(self.root, *args, **kwargs)
        return result, output.getvalue()

    def test_placeholders_skip_and_strict_mode_refuses(self):
        self.experiment("00-planned")
        result, output = self.quiet_run("run")
        self.assertEqual(result, 0)
        self.assertIn("No experiment was executed", output)
        self.assertFalse(self.log.exists())
        with self.assertRaisesRegex(ValueError, "Unimplemented"):
            self.quiet_run("run", require_implemented=True)

    def test_numeric_order_and_all_stages(self):
        for name in ("10-last", "02-middle", "00-first"):
            self.experiment(name, implemented=True)
        self.assertEqual(self.quiet_run("run")[0], 0)
        self.assertEqual(self.log.read_text().splitlines(), [
            f"{name}:{stage}" for name in ("00-first", "02-middle", "10-last")
            for stage in ("build", "check", "run")
        ])

    def test_failure_stops_run_and_later_experiments(self):
        self.experiment("00-fails", implemented=True, fail_check=True)
        self.experiment("01-later", implemented=True)
        self.assertNotEqual(self.quiet_run("run")[0], 0)
        self.assertEqual(self.log.read_text().splitlines(), ["00-fails:build", "00-fails:check"])

    def test_selection_and_unknown_name(self):
        self.experiment("00-planned")
        self.experiment("01-ready", implemented=True)
        self.assertEqual(self.quiet_run("build", only=["01-ready"], require_implemented=True)[0], 0)
        self.assertEqual(self.log.read_text().strip(), "01-ready:build")
        with self.assertRaisesRegex(ValueError, "Unknown"):
            self.quiet_run("run", only=["02-typo"])

    def test_invalid_names_and_duplicate_numbers(self):
        (self.root / "unnumbered").mkdir()
        with self.assertRaisesRegex(ValueError, "Invalid"):
            discover(self.root)
        (self.root / "unnumbered").rmdir()
        self.experiment("00-first")
        self.experiment("00-second")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            discover(self.root)

    def test_missing_briefing_and_unregistered_code(self):
        path = self.root / "00-empty"
        path.mkdir()
        with self.assertRaisesRegex(ValueError, "briefing"):
            discover(self.root)
        (path / "BRIEFING.md").write_text("Briefing")
        (path / "code.py").write_text("pass\n")
        with self.assertRaisesRegex(ValueError, "Makefile"):
            discover(self.root)


if __name__ == "__main__":
    unittest.main()
