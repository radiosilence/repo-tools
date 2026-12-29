"""rerun.py, against answers GitHub gave."""

import importlib.util
import unittest
from pathlib import Path
from unittest import mock

spec = importlib.util.spec_from_file_location("rerun", Path(__file__).resolve().parent.parent / "rerun.py")
rerun = importlib.util.module_from_spec(spec)
spec.loader.exec_module(rerun)

NO_RUNNER = "The job was not acquired by Runner of type hosted even after multiple attempts"


class Rerun(unittest.TestCase):
    def go(self, note=NO_RUNNER, newest=1, heads=(), go=True, newer="Fix another", attempts=None, **run):
        run = {
            "id": 1, "event": "push", "head_sha": "abc", "head_branch": "main", "workflow_id": 9,
            "html_url": "url", "head_commit": {"message": "Fix a thing"}, "run_attempt": 1,
        } | run
        posted = []

        def api(path, method="GET"):
            if method == "POST":
                return posted.append(path)
            if "/jobs" in path:
                return {"jobs": [
                    {"id": 5, "name": "Mac", "conclusion": "cancelled"},
                    {"id": 6, "name": "Linux", "conclusion": "success"},
                ]}
            if "/annotations" in path:
                return [{"message": note}]
            if "/pulls" in path:
                return [{"head": {"sha": head}} for head in heads]
            if "/workflows/" in path:
                newer_run = {"id": newest, "event": "push", "head_commit": {"message": newer}}
                return {"workflow_runs": [run] if newest == 1 else [newer_run, run]}
            return {"workflow_runs": [run]}

        with mock.patch.object(rerun, "api", api):
            said, worked = rerun.rerun("thing", go, attempts)
        self.assertTrue(worked)
        return bool(posted), said

    def test_a_job_that_got_no_runner_is_started_again(self):
        started, said = self.go()
        self.assertTrue(started)
        self.assertIn("Mac", said[0])
        self.assertNotIn("Linux", said[0])

    def test_nothing_is_started_without_go(self):
        started, said = self.go(go=False)
        self.assertFalse(started)
        self.assertIn("would restart", said[0])

    def test_a_failure_of_its_own_is_left(self):
        self.assertEqual(self.go(note="Process completed with exit code 1."), (False, []))

    def test_a_run_that_was_replaced_is_left(self):
        self.assertFalse(self.go(newest=2)[0])

    def test_only_a_newer_release_replaces_a_release(self):
        release = {"message": "release: v1.2.3 (#4)"}
        self.assertTrue(self.go(newest=2, head_commit=release)[0])
        self.assertFalse(self.go(newest=2, newer="release: v1.2.4 (#5)", head_commit=release)[0])

    def test_a_scheduled_run_of_a_release_is_replaced_like_any_other(self):
        release = {"message": "release: v1.2.3 (#4)"}
        self.assertFalse(self.go(newest=2, event="schedule", head_commit=release)[0])

    def test_a_run_is_left_once_it_has_had_its_attempts(self):
        self.assertTrue(self.go(attempts=5, run_attempt=4)[0])
        started, said = self.go(attempts=5, run_attempt=5)
        self.assertFalse(started)
        self.assertIn("left after 5 attempts thing, main: Mac", said[0])

    def test_a_refused_restart_does_not_stop_the_next(self):
        runs = [
            {"id": each, "event": "pull_request", "head_sha": "abc", "head_branch": "fix", "html_url": "url", "run_attempt": 1}
            for each in (1, 2)
        ]
        posted = []

        def api(path, method="GET"):
            if method == "POST":
                posted.append(path)
                if "/runs/1/" in path:
                    raise RuntimeError("already running")
                return None
            return [{"head": {"sha": "abc"}}] if "/pulls" in path else {"workflow_runs": runs}

        with mock.patch.object(rerun, "api", api), mock.patch.object(rerun, "lost", lambda *_: ["Mac"]):
            said, worked = rerun.rerun("thing", True)
        self.assertEqual(len(posted), 2)
        self.assertFalse(worked)
        self.assertIn("restarted thing", said[1])

    def test_a_person_may_go_on_past_the_limit(self):
        self.assertTrue(self.go(run_attempt=9)[0])

    def test_a_pull_request_counts_while_it_is_open_at_that_commit(self):
        self.assertTrue(self.go(event="pull_request", heads=["abc"])[0])
        self.assertFalse(self.go(event="pull_request", heads=["def"])[0])


if __name__ == "__main__":
    unittest.main()
