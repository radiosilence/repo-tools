"""security/advisories.py: what it picks, and what it does at each step.

GitHub is a stand-in that answers from a dictionary and records every write.
"""

import importlib.util
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location(
    "advisories", Path(__file__).resolve().parent.parent / "security/advisories.py"
)
advisories = importlib.util.module_from_spec(spec)
spec.loader.exec_module(advisories)

NOW = datetime(2026, 12, 27, 18, tzinfo=timezone.utc)
FIX = advisories.Fix("Cargo.lock", "h2", "0.4.1", "0.4.3", ["RUSTSEC-1"], "high")
MILD = FIX._replace(severity="medium")


def ago(**age):
    return (NOW - timedelta(**age)).isoformat()


class Versions(unittest.TestCase):
    def fix(self, current, patched, *published):
        return advisories.lowest_fix(current, patched, published)

    def test_takes_the_lowest_release_with_the_fix(self):
        self.assertEqual(self.fix("1.2.0", [">=1.2.5"], "1.2.4", "1.10.0", "1.2.6", "1.2.5"), "1.2.5")

    def test_never_an_incompatible_one(self):
        self.assertIsNone(self.fix("5.19.0", [">=6.9.0"], "5.19.0", "6.9.0"))
        self.assertIsNone(self.fix("0.4.1", [">=0.5.0"], "0.5.0"))
        self.assertIsNone(self.fix("0.0.1", [">=0.0.2"], "0.0.2"))

    def test_never_a_prerelease_or_an_older_one(self):
        self.assertIsNone(self.fix("1.2.0", [">=1.3.0"], "1.3.0-rc.1"))
        self.assertIsNone(self.fix("1.5.0", [">=1.3.0, <1.4.0"], "1.3.2"))

    def test_reads_each_branch_a_fix_went_to(self):
        self.assertEqual(self.fix("1.2.0", ["^1.2.9", ">=2.0.1"], "1.2.9", "2.0.1"), "1.2.9")
        self.assertEqual(self.fix("0.10.1", ["~0.10.4"], "0.10.4", "0.10.5"), "0.10.4")

    def test_build_metadata(self):
        self.assertEqual(self.fix("1.0.0+a", [">=1.0.1"], "1.0.1+b"), "1.0.1+b")


class Severity(unittest.TestCase):
    def test_ratings_come_from_the_right_advisory(self):
        text = (
            "Crate:     a\nID:        RUSTSEC-1\nSeverity:  5.5 (medium)\n\n"
            "Crate:     b\nID:        RUSTSEC-2\nSolution:  none\n\n"
            "Crate:     c\nID:        RUSTSEC-3\nSeverity:  9.8 (critical)\n"
        )
        self.assertEqual(advisories.ratings(text), {"RUSTSEC-1": "medium", "RUSTSEC-3": "critical"})


class Move(unittest.TestCase):
    """What a fix brings with it has to have been out for a week."""

    def move(self, extra, age):
        def lock(*names):
            return "".join(f'[[package]]\nname = "{n}"\nversion = "{v}"\nsource = "registry+x"\n' for n, v in names)

        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Cargo.lock"
            before = lock(("zbus", "6.8.0"))
            path.write_text(before)

            def cargo(*args, **_):
                path.write_text(lock(("zbus", "6.9.0"), (extra, "1.0.0")))
                return mock.Mock(returncode=0)

            with (
                mock.patch.object(advisories, "run", cargo),
                mock.patch.object(advisories, "releases", lambda _: {"1.0.0": ago(**age)}),
            ):
                try:
                    advisories.move(Path(folder), "Cargo.lock", "zbus", "6.8.0", "6.9.0", NOW)
                    return "moved"
                except advisories.Refused:
                    self.assertEqual(path.read_text(), before)
                    return "refused"

    def test_a_new_stranger_is_refused_and_the_lockfile_put_back(self):
        self.assertEqual(self.move("stranger", {"days": 1}), "refused")

    def test_an_aged_one_or_a_sibling_is_not(self):
        self.assertEqual(self.move("stranger", {"days": 8}), "moved")
        self.assertEqual(self.move("zbus_macros", {"days": 1}), "moved")


class Converge(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        for args in (["init", "-qb", "main"], ["-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "x", "--allow-empty"]):
            advisories.run("git", *args, cwd=self.root)
        (self.root / "Cargo.lock").write_text("lock")
        self.writes, self.pulls, self.runs, self.issues = [], [], [], []
        self.closed, self.closer, self.state = [], "Bot", "clean"
        self.fixes, self.stuck = [], []
        for name, stand_in in {
            "api": self.api,
            "fetch": lambda *_: None,
            "repair": lambda *_: (list(self.fixes), list(self.stuck)),
        }.items():
            patch = mock.patch.object(advisories, name, stand_in)
            patch.start()
            self.addCleanup(patch.stop)

    def api(self, path, method="GET", **body):
        if method != "GET":
            self.writes.append((method, path.split("?")[0].split("/", 3)[-1], body))
            return {"sha": "new", "number": 9}
        for part, answer in {
            "/pulls?state=open": self.pulls,
            "/pulls?state=closed": self.closed,
            "/actions/runs?": {"workflow_runs": self.runs},
            "/issues?": self.issues,
            "/issues/": {"closed_by": {"type": self.closer}},
            "/pulls/": {"mergeable_state": self.state},
            "/git/commits/": {"tree": {"sha": "base"}},
            "/git/matching-refs/": [],
            "/commits?path=": [{"commit": {"committer": {"date": ago(hours=self.hours)}}}],
            "/releases/latest": {"tag_name": "v1.0.1", "published_at": ago(hours=1)},
            "/update-apps.yml/runs": {"workflow_runs": [{"created_at": ago(hours=self.deployed)}]},
        }.items():
            if part in path:
                return answer
        raise AssertionError(path)

    hours, deployed = 1, 5

    def go(self, name="app", go=True):
        self.writes.clear()
        with mock.patch("builtins.print"):
            advisories.Repository(name, self.root, go, NOW).converge()
        return [(method, path) for method, path, _ in self.writes]

    def add(self, path):
        (self.root / path).parent.mkdir(parents=True, exist_ok=True)
        (self.root / path).write_text("x")
        advisories.run("git", "add", "-A", cwd=self.root)

    def opened(self):
        """The pull request that a first run opened, as GitHub would list it."""
        self.go()
        ref = next(body["head"] for _, path, body in self.writes if path == "pulls")
        self.pulls = [
            {"number": 9, "user": {"type": "Bot"}, "head": {"ref": ref, "sha": "s", "repo": {"full_name": "radiosilence/app"}}}
        ]

    def ran(self, conclusion, attempt=1, status="completed", name="CI/CD"):
        self.runs = [
            {"id": 5, "name": name, "status": status, "conclusion": conclusion, "run_attempt": attempt, "html_url": "u"}
        ]

    MERGE = ("PUT", "pulls/9/merge")
    RERUN = ("POST", "actions/runs/5/rerun-failed-jobs")

    def test_a_clean_repository_is_left_alone(self):
        self.assertEqual(self.go(), [])

    def test_a_dry_run_writes_nothing(self):
        self.fixes, self.stuck = [FIX], [advisories.Stuck("t", "b")]
        self.add("changelog.d/unreleased/security/urgent-advisory-1.md")
        self.assertEqual(self.go(go=False), [])

    def test_only_an_urgent_fix_is_marked_for_release(self):
        (self.root / "changelog.d").mkdir()
        for fix, prefix in ((FIX, "urgent-advisory-"), (MILD, "advisory-")):
            self.fixes = [fix]
            self.go()
            tree = next(body["tree"] for _, path, body in self.writes if path == "git/trees")
            self.assertEqual([entry["path"] for entry in tree][0], "Cargo.lock")
            self.assertTrue(tree[1]["path"].startswith(f"changelog.d/unreleased/security/{prefix}"))

    def test_merges_only_once_checks_have_passed(self):
        self.fixes = [FIX]
        self.opened()
        self.assertEqual(self.go(), [])
        self.ran(None, status="in_progress")
        self.assertEqual(self.go(), [])
        self.ran("success")
        self.assertEqual(self.go(), [self.MERGE])
        self.assertEqual(self.writes[0][2], {"merge_method": "squash", "sha": "s"})

    def test_never_merges_a_failure_and_asks_for_a_person_in_the_end(self):
        self.fixes = [FIX]
        self.opened()
        self.ran("failure")
        self.assertEqual(self.go(), [self.RERUN])
        self.ran("failure", attempt=3)
        self.assertEqual(self.go(), [("POST", "issues")])

    def test_never_merges_jaritanet(self):
        self.fixes = [FIX]
        self.opened()
        self.pulls[0]["head"]["repo"]["full_name"] = "radiosilence/jaritanet"
        self.ran("success")
        self.assertEqual(self.go("jaritanet"), [])

    def test_never_touches_a_pull_request_from_a_fork_or_a_person(self):
        self.fixes = [FIX]
        self.opened()
        self.ran("success")
        self.pulls[0]["head"]["repo"]["full_name"] = "someone/app"
        self.assertNotIn(self.MERGE, self.go())
        self.pulls[0]["head"]["repo"]["full_name"] = "radiosilence/app"
        self.pulls[0]["user"]["type"] = "User"
        self.assertNotIn(self.MERGE, self.go())

    def test_a_pull_request_that_a_person_closed_stays_closed(self):
        self.fixes, self.closed = [FIX], [{"number": 9, "merged_at": None}]
        self.closer = "User"
        self.assertEqual(self.go(), [])
        self.closer = "Bot"
        self.assertIn(("POST", "pulls"), self.go())

    def test_closes_a_pull_request_that_is_out_of_date(self):
        self.fixes = [FIX]
        self.opened()
        self.fixes = []
        self.assertEqual(self.go(), [("PATCH", "pulls/9")])

    def test_remakes_a_conflicting_one(self):
        self.fixes = [FIX]
        self.opened()
        self.state = "dirty"
        self.ran("success")
        self.assertNotIn(self.MERGE, self.go())
        self.assertIn(("POST", "git/refs"), self.go())

    def released(self):
        with mock.patch.object(advisories.Repository, "start") as start:
            return self.go(), start.called

    def test_releases_an_urgent_fix_once_main_has_passed(self):
        self.add(".github/workflows/release.yml")
        self.add("changelog.d/unreleased/security/urgent-advisory-1.md")
        self.ran(None, status="queued")
        self.assertEqual(self.released(), ([], False))
        self.ran("success")
        self.assertEqual(self.released(), ([], True))
        self.ran("failure")
        self.assertEqual(self.released(), ([self.RERUN], False))
        self.ran("failure", attempt=3)
        self.assertEqual(self.released(), ([("POST", "issues")], False))

    def test_says_when_a_release_is_stuck(self):
        self.add(".github/workflows/release.yml")
        self.add("changelog.d/unreleased/security/urgent-advisory-1.md")
        self.ran(None, status="queued")
        self.hours = 7
        self.assertEqual(self.go(), [("POST", "issues")])

    def test_other_changes_wait_for_the_weekly_release(self):
        self.add(".github/workflows/release.yml")
        self.add("changelog.d/unreleased/security/advisory-1.md")
        self.add("changelog.d/unreleased/added/2-x.md")
        self.ran("success")
        self.assertEqual(self.released(), ([], False))

    def test_deploys_an_urgent_release_once(self):
        self.add("changelog.d/1.0.1/security/01-urgent-advisory-1.md")
        self.assertEqual(self.go(), [("POST", "actions/workflows/update-apps.yml/dispatches")])
        self.deployed = 0
        self.assertEqual(self.go(), [])

    def test_an_older_release_is_not_deployed_again(self):
        self.add("changelog.d/1.0.0/security/01-urgent-advisory-1.md")
        self.assertEqual(self.go(), [])

    def test_one_issue_for_each_thing_and_none_a_person_closed(self):
        self.stuck = [advisories.Stuck("t", "b")]
        self.assertEqual(self.go(), [("POST", "issues")])
        self.issues = [{"number": 4, "title": "t", "state": "open"}]
        self.assertEqual(self.go(), [])
        self.issues[0]["state"], self.closer = "closed", "User"
        self.assertEqual(self.go(), [])
        self.issues[0]["state"], self.stuck = "open", []
        self.assertEqual(self.go(), [("PATCH", "issues/4")])


if __name__ == "__main__":
    unittest.main()
