#!/usr/bin/env python3
"""Fix published advisories in every repository's Cargo.lock.

    security/advisories.py [--go] REPO...

Without --go it says what it would do and changes nothing. Renovate does this
for the crates a manifest names; most of a lockfile is crates that only other
crates name, which it does not see.

Each run looks at where every repository stands and takes the next step, so
nothing is remembered between runs and a run that dies loses nothing:

    an advisory with a compatible fix   a pull request that moves that crate
    its checks have passed              squash merged
    rated high or critical, and merged  released, once main's CI has passed
    that release is out                 jaritanet's updater deploys it
    no fix that can be taken            an issue, for a person

A pull request or an issue that a person closes is left closed.
"""

import argparse
import concurrent.futures
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import tomllib
import urllib.error
import urllib.request
from collections import namedtuple
from datetime import datetime, timedelta, timezone
from pathlib import Path

OWNER = os.environ.get("OWNER", "radiosilence")
TOOLS = Path(__file__).resolve().parent.parent
# A merge here deploys the cluster, so a person makes it.
BY_HAND = {"jaritanet"}
DEPLOYER, DEPLOY = "jaritanet", "update-apps.yml"
LABEL = "security-advisory"
URGENT = {"high", "critical"}
# In a fragment's name, which says after the merge that the release is urgent.
MARK = "urgent-advisory-"
# As in renovate/config.js. The fix itself does not wait; what comes with it does.
AGE = timedelta(days=7)
# How long an urgent fix may sit on main before a person hears of it.
STUCK = timedelta(hours=6)
# The runners are few, and a job that never got one fails its run.
ATTEMPTS = 3
FOOTER = "\n\n---\n_Opened by [`security/advisories.py`](https://github.com/radiosilence/repo-tools/blob/main/security/advisories.py)._"

Fix = namedtuple("Fix", "lock crate old new ids severity")
Stuck = namedtuple("Stuck", "title body")


class Refused(Exception):
    """Why an advisory cannot be fixed without a person."""


def run(*args, cwd=None, env=None, check=True, stdin=None):
    done = subprocess.run(
        args, cwd=cwd, env={**os.environ, **(env or {})}, input=stdin, capture_output=True, text=True, timeout=900
    )
    if check and done.returncode:
        raise RuntimeError(f"{' '.join(args[:4])}: {done.stderr.strip()[-600:]}")
    return done


def api(path, method="GET", **body):
    args = ["gh", "api", "-X", method, path]
    done = run(*args, *(["--input", "-"] if body else []), stdin=json.dumps(body) if body else None)
    return json.loads(done.stdout) if done.stdout.strip() else None


def pages(path, key=None):
    found, page = [], 1
    while True:
        answer = api(f"{path}{'&' if '?' in path else '?'}per_page=100&page={page}")
        batch = answer[key] if key else answer
        found += batch
        if len(batch) < 100:
            return found
        page += 1


def when(text):
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


# --- versions


def parse(version):
    """(major, minor, patch), or None for a pre-release."""
    found = re.fullmatch(r"(\d+)(?:\.(\d+))?(?:\.(\d+))?(?:\+.*)?", version.strip())
    return tuple(int(part or 0) for part in found.groups()) if found else None


def ceiling(version):
    """The first version that is not compatible with this one."""
    major, minor, patch = version
    if major:
        return (major + 1, 0, 0)
    return (0, minor + 1, 0) if minor else (0, 0, patch + 1)


def meets(version, requirement):
    """Whether a version satisfies an advisory's requirement, such as `>=1.2.3, <2`."""
    for part in requirement.split(","):
        op, text = re.fullmatch(r"\s*(>=|<=|>|<|=|\^|~)?\s*(\S+)\s*", part).groups()
        bound = parse(text)
        if bound is None:
            return False
        if not {
            ">=": version >= bound,
            "<=": version <= bound,
            ">": version > bound,
            "<": version < bound,
            "=": version == bound,
            "~": bound <= version < (bound[0], bound[1] + 1, 0),
        }.get(op, bound <= version < ceiling(bound)):
            return False
    return True


def lowest_fix(current, patched, published):
    """The lowest compatible release that has the fix, so as to change the least."""
    now = parse(current)
    if now is None:
        return None
    good = [
        (parse(version), version)
        for version in published
        if parse(version)
        and now < parse(version) < ceiling(now)
        and any(meets(parse(version), requirement) for requirement in patched)
    ]
    return min(good)[1] if good else None


def releases(crate):
    """When each version of a crate that has not been yanked was published."""
    name = crate.lower()
    folder = {1: "1", 2: "2", 3: f"3/{name[0]}"}.get(len(name), f"{name[:2]}/{name[2:4]}")
    request = urllib.request.Request(f"https://index.crates.io/{folder}/{name}", headers={"User-Agent": "repo-tools"})
    with urllib.request.urlopen(request, timeout=30) as answer:
        lines = [json.loads(line) for line in answer.read().decode().splitlines()]
    return {line["vers"]: line.get("pubtime") for line in lines if not line["yanked"]}


# --- one repository's lockfiles


def locks(root):
    listed = run("git", "ls-files", "Cargo.lock", "*/Cargo.lock", cwd=root).stdout.split()
    return [lock for lock in listed if not {"vendor", "fixtures", "tests"} & set(Path(lock).parts)]


def packages(text):
    return {
        (package["name"], package["version"])
        for package in tomllib.loads(text).get("package", [])
        if package.get("source", "").startswith("registry+")
    }


def ignored(root):
    """What deny.toml acknowledges. cargo audit reads .cargo/audit.toml itself."""
    deny = root / "deny.toml"
    if not deny.exists():
        return []
    entries = tomllib.loads(deny.read_text()).get("advisories", {}).get("ignore", [])
    return [entry if isinstance(entry, str) else entry.get("id", "") for entry in entries]


def audit(root, lock):
    """(crate, version) -> its advisories, each (id, severity, patched, title)."""
    args = ["cargo", "audit", "--file", lock]
    for advisory in ignored(root):
        args += ["--ignore", advisory]
    done = run(*args, "--json", cwd=root, check=False)
    try:
        report = json.loads(done.stdout)
    except json.JSONDecodeError:
        raise RuntimeError(f"cargo audit of {lock}: {done.stderr.strip()[-600:]}") from None
    listed = report["vulnerabilities"]["list"]
    rated = ratings(run(*args, "--color", "never", cwd=root, check=False).stdout) if listed else {}
    found = {}
    for entry in listed:
        advisory, package = entry["advisory"], entry["package"]
        severity = rated.get(advisory["id"]) or github_rating(advisory["aliases"]) or "unrated"
        found.setdefault((package["name"], package["version"]), []).append(
            (advisory["id"], severity, entry["versions"]["patched"], advisory["title"])
        )
    return found


def ratings(text):
    """cargo audit's own reading of each CVSS vector, which its JSON leaves out."""
    return {
        found[1]: found[2].lower()
        for block in text.split("\n\n")
        if (found := re.search(r"^ID:\s+(\S+).*?^Severity:\s+[\d.]+ \((\w+)\)", block, re.M | re.S))
    }


def github_rating(aliases):
    for alias in aliases:
        if alias.startswith("GHSA-"):
            try:
                return {"moderate": "medium"}.get(rating := api(f"advisories/{alias}")["severity"], rating)
            except (RuntimeError, KeyError):
                continue
    return None


def sibling(name, crate):
    """zbus_macros is released with zbus, and is as new as it is."""
    return re.split("[-_]", name)[0] == re.split("[-_]", crate)[0]


def move(root, lock, crate, old, new, now):
    """Move one crate in a lockfile, or put the file back and say why not."""
    path = root / lock
    before = path.read_text()
    env = {"RUSTUP_TOOLCHAIN": "stable", "CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS": "allow"}
    try:
        done = run(
            "cargo", "update", "--manifest-path", str(path.with_name("Cargo.toml")),
            "-p", f"{crate}@{old}", "--precise", new, cwd=root, env=env, check=False,
        )  # fmt: skip
        if done.returncode:
            raise Refused(f"cargo cannot move it to {new}: {done.stderr.strip()[-400:]}")
        for name, version in sorted(packages(path.read_text()) - packages(before)):
            if sibling(name, crate):
                continue
            published = releases(name).get(version)
            if published is None or now - when(published) < AGE:
                raise Refused(f"{new} brings in {name} {version}, which is less than {AGE.days} days old")
    except Refused:
        path.write_text(before)
        raise


def repair(root, now):
    """Fix what can be fixed in place. Returns the fixes, and what a person has to do."""
    fixes, stuck = [], []
    for lock in locks(root):
        for (crate, old), advisories in sorted(audit(root, lock).items()):
            ids = sorted(advisory[0] for advisory in advisories)
            order = ["unrated", "none", "low", "medium", "high", "critical"]
            severity = max((advisory[1] for advisory in advisories), key=order.index)
            published = releases(crate)
            try:
                # One release has to fix them all: take the highest that any needs.
                needs = [lowest_fix(old, advisory[2], published) for advisory in advisories]
                if None in needs:
                    raise Refused("no compatible release has a fix")
                new = max(needs, key=parse)
                move(root, lock, crate, old, new, now)
                left = {version for name, version in packages((root / lock).read_text()) if name == crate}
                if old in left:
                    raise Refused(f"{old} is still in the lockfile after moving to {new}")
                fixes.append(Fix(lock, crate, old, new, ids, severity))
            except Refused as why:
                about = "\n".join(
                    f"- [{ident}](https://rustsec.org/advisories/{ident}) ({rating}): {title}"
                    for ident, rating, _, title in sorted(advisories)
                )
                stuck.append(
                    Stuck(
                        f"{crate} {old} has an advisory: {', '.join(ids)}",
                        f"`{lock}` has {crate} {old}.\n\n{about}\n\nIt was not fixed automatically: {why}.\n\n"
                        "Once it has been judged harmless here, acknowledge it with its reason in "
                        "`.cargo/audit.toml`, or in `deny.toml` where there is one.",
                    )
                )
    return fixes, stuck


def fetch(root, lock):
    """Download through Socket Firewall, which refuses known malware. Builds nothing."""
    run("sfw", "cargo", "fetch", "--quiet", "--locked", "--manifest-path", str((root / lock).with_name("Cargo.toml")),
        cwd=root, env={"RUSTUP_TOOLCHAIN": "stable"})  # fmt: skip


# --- one repository on GitHub


class Repository:
    def __init__(self, name, root, go, now):
        self.name, self.root, self.go, self.now = name, root, go, now
        self.path = f"repos/{OWNER}/{name}"
        self.head = run("git", "rev-parse", "HEAD", cwd=root).stdout.strip()
        self.main = run("git", "branch", "--show-current", cwd=root).stdout.strip()

    def say(self, what):
        print(f"{'' if self.go else 'would: '}{self.name}: {what}", flush=True)

    def converge(self):
        fixes, stuck = repair(self.root, self.now)
        stuck += self.propose(fixes)
        stuck += self.release()
        self.tell(stuck)

    def ci(self, sha, only=""):
        """How a commit's workflow runs stand: running, passed or failed."""
        runs = pages(f"{self.path}/actions/runs?head_sha={sha}", "workflow_runs")
        runs = [each for each in runs if each["name"].startswith(only)]
        if not runs or any(each["status"] != "completed" for each in runs):
            return "running", []
        failed = [each for each in runs if each["conclusion"] not in ("success", "skipped", "neutral")]
        return ("failed" if failed else "passed"), failed

    def retry(self, failed):
        """Run failed jobs again. False once they have had their chances."""
        again = [each for each in failed if each["run_attempt"] < ATTEMPTS]
        for each in again:
            self.say(f"run the failed jobs of {each['html_url']} again")
            if self.go:
                api(f"{self.path}/actions/runs/{each['id']}/rerun-failed-jobs", "POST")
        return bool(again)

    def propose(self, fixes):
        """Open, refresh or merge the pull request that makes these fixes."""
        what = "\n".join(sorted(f"{fix.lock} {fix.crate} {fix.old} {fix.new}" for fix in fixes))
        branch = f"security/{hashlib.sha256(what.encode()).hexdigest()[:10]}"
        pulls = [
            pull
            for pull in pages(f"{self.path}/pulls?state=open")
            if pull["head"]["ref"].startswith("security/")
            and pull["user"]["type"] == "Bot"
            and pull["head"]["repo"]
            and pull["head"]["repo"]["full_name"] == f"{OWNER}/{self.name}"
        ]
        for pull in pulls:
            if not fixes or pull["head"]["ref"] != branch:
                self.say(f"close #{pull['number']}, which is out of date")
                if self.go:
                    api(f"{self.path}/pulls/{pull['number']}", "PATCH", state="closed")
        if not fixes:
            return []

        names = ", ".join(sorted({f"{fix.crate} {fix.new}" for fix in fixes}))
        severity = "high or critical" if self.urgent(fixes) else "medium or below"
        mine = next((pull for pull in pulls if pull["head"]["ref"] == branch), None)
        if mine is None:
            if self.refused(branch):
                self.say(f"leave {names}: a person closed its pull request")
                return []
            self.say(f"open a pull request for {names} ({severity})")
            if self.go:
                self.push(branch, fixes, names)
                self.open(branch, fixes, names)
            return []

        number, sha = mine["number"], mine["head"]["sha"]
        detail = api(f"{self.path}/pulls/{number}")
        if detail["mergeable_state"] == "dirty":
            self.say(f"make #{number} again, since main has moved")
            if self.go:
                self.push(branch, fixes, names)
            return []
        state, failed = self.ci(sha)
        if state == "failed" and not self.retry(failed):
            return [Stuck(f"Security update #{number} fails its checks", f"#{number} moves {names} and does not pass.")]
        if state == "passed" and self.name in BY_HAND:
            self.say(f"leave #{number} for a person to merge")
        elif state == "passed":
            self.say(f"squash merge #{number}")
            if self.go:
                api(f"{self.path}/pulls/{number}/merge", "PUT", merge_method="squash", sha=sha)
        else:
            self.say(f"wait for #{number}'s checks")
        return []

    @staticmethod
    def urgent(fixes):
        return any(fix.severity in URGENT for fix in fixes)

    def refused(self, branch):
        """Whether a person closed this very change."""
        for pull in api(f"{self.path}/pulls?state=closed&head={OWNER}:{branch}"):
            if not pull["merged_at"] and self.closed_by_person(pull["number"]):
                return True
        return False

    def closed_by_person(self, number):
        by = api(f"{self.path}/issues/{number}")["closed_by"]
        return bool(by) and by["type"] != "Bot"

    def push(self, branch, fixes, names):
        """Commit through the API, which signs it as the app. Only lockfiles and a changelog entry go in."""
        files = sorted({fix.lock for fix in fixes})
        for lock in files:
            fetch(self.root, lock)
        content = {lock: (self.root / lock).read_text() for lock in files}
        if (self.root / "changelog.d").is_dir():
            name = f"{MARK if self.urgent(fixes) else 'advisory-'}{branch.split('/')[1]}.md"
            ids = ", ".join(sorted({ident for fix in fixes for ident in fix.ids}))
            content[f"changelog.d/unreleased/security/{name}"] = f"- **{names}.** Fixes {ids}.\n"
        tree = [
            {
                "path": path,
                "mode": "100644",
                "type": "blob",
                "sha": api(f"{self.path}/git/blobs", "POST", content=text, encoding="utf-8")["sha"],
            }
            for path, text in content.items()
        ]
        base = api(f"{self.path}/git/commits/{self.head}")["tree"]["sha"]
        tree = api(f"{self.path}/git/trees", "POST", base_tree=base, tree=tree)["sha"]
        commit = api(f"{self.path}/git/commits", "POST", message=f"Update {names}", tree=tree, parents=[self.head])
        ref = f"heads/{branch}"
        if any(each["ref"] == f"refs/{ref}" for each in api(f"{self.path}/git/matching-refs/{ref}")):
            api(f"{self.path}/git/refs/{ref}", "PATCH", sha=commit["sha"], force=True)
        else:
            api(f"{self.path}/git/refs", "POST", ref=f"refs/{ref}", sha=commit["sha"])

    def open(self, branch, fixes, names):
        rows = "\n".join(
            f"| `{fix.lock}` | {fix.crate} | {fix.old} | {fix.new} | {fix.severity} | "
            + ", ".join(f"[{ident}](https://rustsec.org/advisories/{ident})" for ident in fix.ids)
            + " |"
            for fix in fixes
        )
        after = (
            "A person merges it here, since a merge deploys."
            if self.name in BY_HAND
            else "It merges once its checks pass, and is then released at once."
            if self.urgent(fixes)
            else "It merges once its checks pass, and goes out with the next release."
        )
        body = (
            "Moves each crate to the lowest compatible release that has the fix.\n\n"
            f"| Lockfile | Crate | From | To | Severity | Advisory |\n|---|---|---|---|---|---|\n{rows}\n\n{after}{FOOTER}"
        )
        pull = api(f"{self.path}/pulls", "POST", title=f"Update {names}", head=branch, base=self.main, body=body)
        api(f"{self.path}/issues/{pull['number']}/assignees", "POST", assignees=[OWNER])

    def release(self):
        """Release an urgent fix that is on main, and deploy one that is out."""
        entries = [Path(path) for path in run("git", "ls-files", "changelog.d", cwd=self.root).stdout.splitlines()]
        marked = [path for path in entries if MARK in path.name]
        waiting = [path for path in marked if path.parts[1] == "unreleased"]
        if waiting and (self.root / ".github/workflows/release.yml").exists():
            since = min(
                when(api(f"{self.path}/commits?path={path}&per_page=1")[0]["commit"]["committer"]["date"])
                for path in waiting
            )
            state, failed = self.ci(self.head, "CI")
            exhausted = state == "failed" and not self.retry(failed)
            if state == "passed":
                self.start()
            else:
                self.say(f"release an urgent fix once main's CI has passed ({state})")
            if exhausted or self.now - since > STUCK:
                why = "main's CI fails" if exhausted else f"it has been on `{self.main}` for {STUCK.seconds // 3600} hours"
                return [
                    Stuck(
                        "An urgent security fix is not released",
                        f"`{waiting[0]}` is waiting, and {why}. To release it by hand, run Release patches in repo-tools "
                        f"with `go` and `repos` set to `{self.name}`.",
                    )
                ]
        if any(path.parts[1] != "unreleased" for path in marked):
            self.deploy({path.parts[1] for path in marked})
        return []

    def start(self):
        done = run(str(TOOLS / "release.sh"), *(["--go"] if self.go else []), self.name, env={"OWNER": OWNER}, check=False)
        self.say(f"release: {(done.stdout or done.stderr).strip()}")

    def deploy(self, versions):
        """Run the updater now if it has not run since the release, rather than at its next turn."""
        try:
            latest = api(f"{self.path}/releases/latest")
        except RuntimeError:
            return
        if latest["tag_name"].removeprefix("v") not in versions:
            return
        workflow = f"repos/{OWNER}/{DEPLOYER}/actions/workflows/{DEPLOY}"
        runs = api(f"{workflow}/runs?per_page=1")["workflow_runs"]
        if runs and when(runs[0]["created_at"]) > when(latest["published_at"]):
            return
        self.say(f"deploy {latest['tag_name']}")
        if self.go:
            api(f"{workflow}/dispatches", "POST", ref="main")

    def tell(self, stuck):
        """One issue for each thing that needs a person, closed once it no longer does."""
        issues = [each for each in pages(f"{self.path}/issues?state=all&labels={LABEL}") if "pull_request" not in each]
        wanted = {each.title: each.body for each in stuck}
        for issue in issues:
            if issue["state"] == "open" and issue["title"] not in wanted:
                self.say(f"close issue #{issue['number']}: {issue['title']}")
                if self.go:
                    api(f"{self.path}/issues/{issue['number']}", "PATCH", state="closed")
        for title, body in wanted.items():
            same = [issue for issue in issues if issue["title"] == title]
            if any(issue["state"] == "open" or self.closed_by_person(issue["number"]) for issue in same):
                continue
            self.say(f"open an issue: {title}")
            if self.go:
                api(f"{self.path}/issues", "POST", title=title, body=body + FOOTER, labels=[LABEL], assignees=[OWNER])


def clone(name, folder):
    root = Path(folder) / name
    run("git", "-c", "credential.helper=!gh auth git-credential", "clone", "--quiet", "--depth", "1",
        f"https://github.com/{OWNER}/{name}.git", str(root))  # fmt: skip
    return root


def main():
    parser = argparse.ArgumentParser(description="Fix published advisories in every repository's Cargo.lock.")
    parser.add_argument("--go", action="store_true", help="make the changes, rather than say what they would be")
    parser.add_argument("repos", nargs="+")
    options = parser.parse_args()
    now, failures = datetime.now(timezone.utc), 0
    with tempfile.TemporaryDirectory() as folder, concurrent.futures.ThreadPoolExecutor(8) as pool:
        clones = {name: pool.submit(clone, name, folder) for name in options.repos}
        # One at a time from here: they share cargo's caches and GitHub's limits.
        for name, cloned in clones.items():
            try:
                Repository(name, cloned.result(), options.go, now).converge()
            except (RuntimeError, OSError, subprocess.TimeoutExpired, urllib.error.URLError) as error:
                failures += 1
                print(f"::error::{name}: {str(error).replace(chr(10), ' ')}", flush=True)
    print(f"{len(options.repos)} repositories checked, {failures} failed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
