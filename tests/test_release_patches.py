"""release.sh against a stand-in for gh."""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GH = r"""#!/usr/bin/env bash
case "$1 $2" in
  "api "*/commits/HEAD) echo abc ;;
  "api "*/git/trees/*) printf '%s\n' $TREE ;;
  "run list") echo success ;;
  "pr list") ;;
  "workflow run") echo started >>"$STARTED" ;;
esac
"""


class ReleasePatches(unittest.TestCase):
    def release(self, *tree):
        with tempfile.TemporaryDirectory() as folder:
            gh, started = Path(folder, "gh"), Path(folder, "started")
            gh.write_text(GH)
            gh.chmod(0o755)
            env = os.environ | {
                "PATH": f"{folder}:{os.environ['PATH']}",
                "OWNER": "someone",
                "TREE": " ".join((".github/workflows/release.yml", *tree)),
                "STARTED": str(started),
            }
            done = subprocess.run(
                [ROOT / "release.sh", "--go", "--patch", "thing"],
                env=env, capture_output=True, text=True, check=True,
            )
            return done.stdout, started.exists()

    def test_a_waiting_fragment_is_released(self):
        said, started = self.release(
            "changelog.d/0.1.9/fixed/1-a.md",
            "changelog.d/0.1.10/fixed/2-b.md",
            "changelog.d/unreleased/internal/3-c.md",
        )
        self.assertIn("patch from 0.1.10", said)
        self.assertTrue(started)

    def test_a_first_release_is_left_to_a_person(self):
        said, started = self.release("changelog.d/unreleased/internal/3-c.md")
        self.assertIn("never been released", said)
        self.assertFalse(started)


if __name__ == "__main__":
    unittest.main()
