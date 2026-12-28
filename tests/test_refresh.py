"""renovate/refresh.py against a stand-in for cargo."""

import importlib.util
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("refresh", ROOT / "renovate/refresh.py")
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)

LOCK = "".join(
    f'[[package]]\nname = "{name}"\nversion = "1.0.0"\nsource = "{refresh.REGISTRY}"\n'
    for name in ("serde", "fresh", "sando")
)
CARGO = r"""#!/usr/bin/env bash
echo "$*" >>"$CALLS"
echo changed >"$(dirname "$3")/Cargo.lock"
[[ $* == *fresh@* ]] || exit 0
echo "$SAYS" >&2
exit "$CODE"
"""


class Refresh(unittest.TestCase):
    def refresh(self, says, code):
        with tempfile.TemporaryDirectory() as folder:
            cargo, lock, calls = (Path(folder, n) for n in ("cargo", "Cargo.lock", "calls"))
            cargo.write_text(CARGO)
            cargo.chmod(0o755)
            lock.write_text(LOCK)
            env = {"PATH": f"{folder}:{os.environ['PATH']}", "CALLS": str(calls), "SAYS": says, "CODE": str(code)}
            with mock.patch.dict(os.environ, env):
                refresh.refresh(lock)
            return calls.read_text().splitlines(), lock.read_text()

    def test_the_owners_crates_stay_where_they_are(self):
        calls, _ = self.refresh("", 0)
        self.assertEqual(len(calls), 1)
        self.assertIn("#serde@1.0.0", calls[0])
        self.assertNotIn("sando", calls[0])

    def test_a_young_security_fix_is_not_taken_back(self):
        calls, lock = self.refresh(" Downgrading fresh v1.0.0 -> v0.9.0", 0)
        self.assertEqual(len(calls), 2)
        self.assertNotIn("fresh", calls[1])
        self.assertEqual(lock, "changed\n")

    def test_a_young_crate_a_manifest_needs_is_held(self):
        calls, _ = self.refresh('error: failed to select a version for the requirement `fresh = "^1"`', 101)
        self.assertNotIn("fresh", calls[1])

    def test_a_refusal_leaves_the_lockfile_as_it_was(self):
        calls, lock = self.refresh("error: no network", 101)
        self.assertEqual(len(calls), 1)
        self.assertEqual(lock, LOCK)
