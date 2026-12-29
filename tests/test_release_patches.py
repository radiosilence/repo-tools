"""release.sh against a stand-in for gh."""

import os
import subprocess
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GH = r"""#!/usr/bin/env bash
case "$1 $2" in
  "api "*/commits/HEAD) echo abc ;;
  "api "*/commits\?path=*) echo "$RELEASED" ;;
  "api "*/git/trees/*) printf '%s\n' $TREE ;;
  "run list") [[ $* == *release.yml* ]] && echo "$STARTING" || echo success ;;
  "pr list") ;;
  "workflow run") echo started >>"$STARTED" ;;
esac
"""


class ReleasePatches(unittest.TestCase):
    def release(self, *tree, released="2020-01-01T00:00:00Z", starting="completed", options=("--patch",)):
        with tempfile.TemporaryDirectory() as folder:
            gh, started = Path(folder, "gh"), Path(folder, "started")
            gh.write_text(GH)
            gh.chmod(0o755)
            env = os.environ | {
                "PATH": f"{folder}:{os.environ['PATH']}",
                "OWNER": "someone",
                "TREE": " ".join((".github/workflows/release.yml", *tree)),
                "STARTED": str(started),
                "RELEASED": released,
                "STARTING": starting,
            }
            done = subprocess.run(
                [ROOT / "release.sh", "--go", *options, "thing"],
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

    def test_a_repository_gets_one_patch_release_a_day(self):
        tree = ("changelog.d/0.1.9/fixed/1-a.md", "changelog.d/unreleased/fixed/2-b.md")
        today = datetime.now(timezone.utc).strftime("%Y-%m-%dT00:00:00Z")
        said, started = self.release(*tree, released=today)
        self.assertIn("0.1.9 was released today", said)
        self.assertFalse(started)
        self.assertTrue(self.release(*tree)[1])
        self.assertTrue(self.release(*tree, released=today, options=())[1])

    def test_a_release_that_is_starting_is_not_started_again(self):
        tree = ("changelog.d/0.1.9/fixed/1-a.md", "changelog.d/unreleased/fixed/2-b.md")
        said, started = self.release(*tree, starting="in_progress")
        self.assertIn("a release is starting", said)
        self.assertFalse(started)

    def test_a_first_release_is_left_to_a_person(self):
        said, started = self.release("changelog.d/unreleased/internal/3-c.md")
        self.assertIn("never been released", said)
        self.assertFalse(started)


if __name__ == "__main__":
    unittest.main()
