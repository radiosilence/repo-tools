"""Runs tasks/release against a git remote on disk, with stand-ins for gh and mise."""

import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

TASK = Path(__file__).parent.parent / "tasks" / "release"

GH = r"""#!/usr/bin/env python3
import base64, json, os, subprocess, sys, tempfile
args, origin = sys.argv[1:], os.environ["ORIGIN"]
with open(os.environ["LOG"], "a") as log:
    log.write(json.dumps(args) + "\n")
def git(*a, env=None, data=None):
    return subprocess.run(["git", "-C", origin, *a], check=True, capture_output=True, input=data,
                          env={**os.environ, **(env or {})}).stdout.decode().strip()
if args[:2] == ["api", "graphql"]:
    data = json.load(sys.stdin)["variables"]["input"]
    ref = "refs/heads/" + data["branch"]["branchName"]
    base = git("rev-parse", ref)
    assert base == data["expectedHeadOid"]
    env = {"GIT_INDEX_FILE": tempfile.mktemp()}
    git("read-tree", base, env=env)
    for f in data["fileChanges"]["additions"]:
        blob = git("hash-object", "-w", "--stdin", data=base64.b64decode(f["contents"]))
        git("update-index", "--add", "--cacheinfo", f"100644,{blob},{f['path']}", env=env)
    for f in data["fileChanges"]["deletions"]:
        git("update-index", "-z", "--index-info", env=env, data=f"0 {'0' * 40}\t{f['path']}\0".encode())
    who = {f"GIT_{r}_{k}": v for r in ("AUTHOR", "COMMITTER") for k, v in (("NAME", "GitHub"), ("EMAIL", "g@h"))}
    commit = git("commit-tree", git("write-tree", env=env), "-p", base, "-m", data["message"]["headline"], env=who)
    git("update-ref", ref, commit)
    print(commit)
elif args[0] == "api" and "rules/branches" in args[1]:
    print(os.environ["REQUIRED"])
elif args[0] == "api":
    states = open(os.environ["CHECKS"]).read().split()
    print(states[0])
    open(os.environ["CHECKS"], "w").write(" ".join(states[1:] or states))
elif args[:2] == ["pr", "merge"] and "--auto" in args:
    sys.exit(int(os.environ.get("AUTO_FAILS", "0")))
"""

MISE = r'''#!/usr/bin/env bash
case "$*" in
  "tasks info"*) exit 1 ;;
  *--unreleased) echo "- **Fixed.**" ;;
  *"--release "*) mkdir -p "changelog.d/$4"; git mv changelog.d/unreleased/é.md "changelog.d/$4/"; echo "$4" >CHANGELOG.md ;;
esac
'''


class Release(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        for name, text in (("gh", GH), ("mise", MISE)):
            tool = self.root / "bin" / name
            tool.parent.mkdir(exist_ok=True)
            tool.write_text(text)
            tool.chmod(0o755)
        self.origin, self.repo = self.root / "origin.git", self.root / "repo"
        self.env = {
            **os.environ,
            "PATH": f"{self.root / 'bin'}:{os.environ['PATH']}",
            "GIT_CONFIG_GLOBAL": os.devnull,
            "ORIGIN": str(self.origin),
            "LOG": str(self.root / "log"),
            "CHECKS": str(self.root / "checks"),
            "GITHUB_REPOSITORY": "o/r",
            "GITHUB_ACTIONS": "true",
            "RELEASE_MANIFEST": "version.toml",
            "RELEASE_POLL": "0",
            "REQUIRED": "false",
        }
        for role in ("AUTHOR", "COMMITTER"):
            self.env |= {f"GIT_{role}_NAME": "runner", f"GIT_{role}_EMAIL": "r@r"}
        (self.root / "checks").write_text("success")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "main", self.origin], check=True)
        subprocess.run(["git", "clone", "-q", self.origin, self.repo], check=True, capture_output=True)
        (self.repo / "version.toml").write_text('version = "0.1.0"\n')
        (self.repo / "changelog.d/unreleased").mkdir(parents=True)
        (self.repo / "changelog.d/unreleased/é.md").write_text("- **Fixed.**\n")
        self.git("switch", "-qc", "main")
        self.git("add", "-A")
        self.git("commit", "-qm", "start")
        self.git("push", "-q", "origin", "main")

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.repo, env=self.env, check=True, capture_output=True, text=True).stdout.strip()

    def release(self, **env):
        return subprocess.run([TASK, "patch"], cwd=self.repo, env={**self.env, **env}, capture_output=True, text=True)

    def merges(self):
        calls = [json.loads(line) for line in (self.root / "log").read_text().splitlines()]
        return [call[2:] for call in calls if call[:2] == ["pr", "merge"]]

    def test_the_commit_is_githubs_and_holds_the_whole_release(self):
        done = self.release()
        self.assertEqual(done.returncode, 0, done.stderr)
        self.git("fetch", "-q")
        self.assertEqual(self.git("log", "-1", "--format=%cn %s", "origin/release-v0.1.1"), "GitHub release: v0.1.1")
        self.assertEqual(self.git("rev-parse", "origin/release-v0.1.1^"), self.git("rev-parse", "origin/main"))
        files = self.git("-c", "core.quotePath=false", "ls-tree", "-r", "--name-only", "origin/release-v0.1.1").splitlines()
        self.assertEqual(files, ["CHANGELOG.md", "changelog.d/0.1.1/é.md", "version.toml"])

    def test_without_a_required_check_it_squashes_the_commit_that_passed(self):
        (self.root / "checks").write_text("none running success")
        done = self.release()
        self.assertEqual(done.returncode, 0, done.stderr)
        head = self.git("rev-parse", "HEAD")
        self.assertEqual(self.merges(), [["release-v0.1.1", "--squash", "--match-head-commit", head]])

    def test_a_failed_check_is_not_merged(self):
        (self.root / "checks").write_text("running failure")
        done = self.release()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Checks: failure", done.stderr)
        self.assertEqual(self.merges(), [])

    def test_a_check_that_never_ends_is_not_merged(self):
        (self.root / "checks").write_text("running")
        self.assertNotEqual(self.release(RELEASE_WAIT="1").returncode, 0)
        self.assertEqual(self.merges(), [])

    def test_a_required_check_leaves_the_merge_to_github(self):
        self.assertEqual(self.release(REQUIRED="true").returncode, 0)
        self.assertEqual(self.merges(), [["release-v0.1.1", "--auto", "--squash"]])

    def test_where_the_repository_refuses_auto_merge_it_waits_itself(self):
        self.assertEqual(self.release(REQUIRED="true", AUTO_FAILS="1").returncode, 0)
        self.assertEqual([m[1] for m in self.merges()], ["--auto", "--squash"])

    def test_at_a_terminal_it_pushes_its_own_commit_and_does_not_wait(self):
        done = self.release(GITHUB_ACTIONS="")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.git("fetch", "-q")
        self.assertEqual(self.git("log", "-1", "--format=%cn", "origin/release-v0.1.1"), "runner")
        self.assertEqual(self.merges(), [])


if __name__ == "__main__":
    unittest.main()
