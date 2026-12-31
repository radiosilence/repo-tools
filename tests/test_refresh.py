"""renovate/refresh.py and after-update.sh against a stand-in for cargo."""

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("refresh", ROOT / "renovate/refresh.py")
refresh = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresh)


def lock(*crates):
    return "".join(package(crate) for crate in crates)


def package(crate):
    name, version = crate.split("@")
    return f'[[package]]\nname = "{name}"\nversion = "{version}"\nsource = "{refresh.REGISTRY}"\n'


# MOVES says what changes in the lockfile when a crate is named, and REFUSES what
# cargo says when it will not do it. Like cargo, it leaves the others alone.
CARGO = f"""#!{sys.executable}
import json, os, sys
from pathlib import Path
with open(os.environ["CALLS"], "a") as calls:
    print(*sys.argv[1:], file=calls)
named = [arg.split("#")[1] for arg in sys.argv if "#" in arg]
for crate, says in json.loads(os.environ["REFUSES"]).items():
    if crate in named:
        sys.exit(says)
lock = Path(sys.argv[3]).with_name("Cargo.lock")
text = lock.read_text()
for crate in named:
    for old, new in json.loads(os.environ["MOVES"]).get(crate, []):
        text = text.replace(old, new)
lock.write_text(text)
"""

# On 2026-12-30, main had two versions of zbus less than a week old, with fixes
# for an advisory. Only the newer one needs zocket 0.3 and zruntime 0.3.
MAIN = ["serde@1.0.0", "zbus@5.19.2", "zbus@6.10.0", "zocket@0.2.1", "zocket@0.3.0", "zruntime@0.3.1"]
MOVES = {
    "serde@1.0.0": {"serde@1.0.0": "serde@1.0.1"},
    "zbus@5.19.2": {"zbus@5.19.2": "zbus@5.19.0"},
    "zbus@6.10.0": {"zbus@6.10.0": "zbus@6.8.0", "zocket@0.3.0": None, "zruntime@0.3.1": "zruntime@0.2.5"},
}
KEPT = lock("serde@1.0.1", *MAIN[1:])


def stand_in(folder, moves, refuses):
    """The environment in which cargo is the stand-in and sfw does nothing."""
    for name, text in {"cargo": CARGO, "sfw": "#!/bin/sh\n"}.items():
        Path(folder, name).write_text(text)
        Path(folder, name).chmod(0o755)
    blocks = {
        crate: [(package(old), package(new) if new else "") for old, new in changes.items()]
        for crate, changes in moves.items()
    }
    return {
        "PATH": f"{folder}:{os.environ['PATH']}",
        "CALLS": f"{folder}/calls",
        "MOVES": json.dumps(blocks),
        "REFUSES": json.dumps(refuses),
    }


class Refresh(unittest.TestCase):
    def refresh(self, crates, moves=MOVES, refuses=()):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "Cargo.lock")
            path.write_text(lock(*crates))
            with mock.patch.dict(os.environ, stand_in(folder, moves, dict(refuses))):
                refresh.refresh(path)
            return Path(folder, "calls").read_text().splitlines(), path.read_text()

    def test_the_owners_crates_stay_where_they_are(self):
        calls, _ = self.refresh(["serde@1.0.0", "sando@1.0.0"])
        self.assertEqual(len(calls), 1)
        self.assertIn("#serde@1.0.0", calls[0])
        self.assertNotIn("sando", calls[0])

    def test_a_young_version_stays(self):
        calls, after = self.refresh(["serde@1.0.0", "zbus@5.19.2"])
        self.assertEqual(len(calls), 2)
        self.assertNotIn("zbus", calls[1])
        self.assertEqual(after, lock("serde@1.0.1", "zbus@5.19.2"))

    def test_two_young_versions_of_a_crate_stay_with_what_they_need(self):
        _, after = self.refresh(MAIN)
        self.assertEqual(after, KEPT)

    def test_an_older_version_of_a_held_crate_still_moves(self):
        moves = {**MOVES, "zbus@5.19.2": {"zbus@5.19.2": "zbus@5.19.3"}}
        _, after = self.refresh(MAIN, moves)
        self.assertEqual(after, KEPT.replace("5.19.2", "5.19.3"))

    def test_a_young_version_stays_where_a_lower_range_would_do(self):
        _, after = self.refresh(["zruntime@0.2.5", "zruntime@0.3.1"], {"zruntime@0.3.1": {"zruntime@0.3.1": None}})
        self.assertEqual(after, lock("zruntime@0.2.5", "zruntime@0.3.1"))

    def test_a_young_version_stays_when_only_it_needs_another_young_crate(self):
        both = {"zbus@6.10.0": "zbus@6.8.0", "zruntime@0.3.1": None}
        moves = {**MOVES, "zbus@6.10.0": both, "zruntime@0.3.1": both}
        _, after = self.refresh(["serde@1.0.0", "zbus@6.10.0", "zruntime@0.3.1"], moves)
        self.assertEqual(after, lock("serde@1.0.1", "zbus@6.10.0", "zruntime@0.3.1"))

    def test_a_version_nothing_needs_any_more_goes(self):
        moves = {"serde@1.0.0": {"serde@1.0.0": "serde@1.0.1", "zocket@0.3.0": None}}
        _, after = self.refresh(["serde@1.0.0", "zocket@0.2.1", "zocket@0.3.0"], moves)
        self.assertEqual(after, lock("serde@1.0.1", "zocket@0.2.1"))

    def test_a_refresh_that_only_works_with_a_lower_version_is_undone(self):
        moves = {"serde@1.0.0": {"serde@1.0.0": "serde@1.0.1", "zbus@6.10.0": "zbus@6.8.0"}}
        _, after = self.refresh(["serde@1.0.0", "zbus@6.10.0"], moves)
        self.assertEqual(after, lock("serde@1.0.0", "zbus@6.10.0"))

    def test_a_young_crate_a_manifest_needs_is_held(self):
        refuses = {"zbus@5.19.2": 'error: failed to select a version for the requirement `zbus = "^5.19.1"`'}
        calls, after = self.refresh(["serde@1.0.0", "zbus@5.19.2"], refuses=refuses)
        self.assertNotIn("zbus", calls[1])
        self.assertEqual(after, lock("serde@1.0.1", "zbus@5.19.2"))

    def test_a_refusal_leaves_the_lockfile_as_it_was(self):
        calls, after = self.refresh(MAIN, refuses={"serde@1.0.0": "error: no network"})
        self.assertEqual(len(calls), 1)
        self.assertEqual(after, lock(*MAIN))


class AfterUpdate(unittest.TestCase):
    """The whole step, with MAIN committed and Renovate's changes in the working tree."""

    def after_update(self, *crates, branch="renovate/zbus"):
        with tempfile.TemporaryDirectory() as folder, tempfile.TemporaryDirectory() as tools:
            path = Path(folder, "Cargo.lock")
            path.write_text(lock(*MAIN))
            for args in (
                ["init", "-q"],
                ["add", "."],
                ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false",
                 "-c", "core.hooksPath=/dev/null", "commit", "-qm", "main"],
            ):  # fmt: skip
                subprocess.run(["git", *args], cwd=folder, check=True)
            path.write_text(lock(*crates))
            done = subprocess.run(
                [ROOT / "renovate/after-update.sh", branch, "zbus,"],
                cwd=folder, env=os.environ | stand_in(tools, MOVES, {}), capture_output=True, text=True,
            )  # fmt: skip
            return done, path.read_text()

    def test_it_fails_naming_each_crate_that_ends_lower(self):
        done, _ = self.after_update("serde@1.0.0", "zbus@5.19.0", "zbus@6.8.0", "zocket@0.2.1", "zruntime@0.2.5")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(
            done.stderr.splitlines(),
            [
                "Cargo.lock: zbus would go from 5.19.2 on main down to 5.19.0",
                "Cargo.lock: zbus would go from 6.10.0 on main down to 6.8.0",
            ],
        )

    def test_one_version_of_several_ending_lower_is_enough(self):
        done, _ = self.after_update("zbus@5.19.2", "zbus@6.8.0")
        self.assertNotEqual(done.returncode, 0)
        self.assertNotIn("5.19", done.stderr)
        self.assertIn("6.10.0 on main down to 6.8.0", done.stderr)

    def test_a_version_that_is_gone_or_higher_passes(self):
        for crates in (["zbus@5.19.2"], ["zbus@6.10.0"], ["zbus@5.19.3", "zbus@6.11.1", "zbus@7.0.0"], []):
            with self.subTest(crates):
                done, _ = self.after_update(*crates)
                self.assertEqual((done.returncode, done.stderr), (0, ""))

    def test_the_refresh_keeps_what_main_has(self):
        done, after = self.after_update(*MAIN, branch="renovate/dependencies")
        self.assertEqual((done.returncode, done.stderr), (0, ""))
        self.assertEqual(after, KEPT)


class Versions(unittest.TestCase):
    def test_a_version_is_lower_only_in_its_own_compatible_range(self):
        for old, new, expected in (
            ("6.10.0", "6.9.0", True),
            ("6.9.0", "6.10.0", False),
            ("0.3.1", "0.3.0", True),
            ("0.0.2", "0.0.1", False),
            ("6.10.0", "5.19.2", False),
            ("1.0.0", "1.0.0-rc.10", True),
            ("1.0.0-rc.10", "1.0.0-rc.9", True),
            ("1.0.0-rc.9", "1.0.0", False),
            ("2.2.1+zstd.1.6.0", "2.2.0+zstd.1.6.0", True),
        ):
            with self.subTest(old=old, new=new):
                found = refresh.lowered(package(f"zbus@{old}"), package(f"zbus@{new}"))
                self.assertEqual([each for each in found if each[2]], [("zbus", old, new)] if expected else [])


if __name__ == "__main__":
    unittest.main()
