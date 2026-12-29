#!/usr/bin/env python3
"""Start again the jobs that GitHub never found a runner for.

    rerun.py [--go] [--attempts N] REPO...

Without --go it says what it would do and changes nothing. When GitHub has no
runner to give, it cancels the job after a while and the run fails, though
nothing is wrong with the code. Only a run with such a job is started again:
one that failed for a reason of its own would fail the same way.

A run that a newer one has replaced is left alone, and so is a pull request's
once it has closed or moved on. Only a newer release replaces a release's run,
since what is merged after it does not publish that version.

With --attempts, a run that has been tried N times is named and left, so that a
shortage of runners is not met with more work for them without end.
"""

import argparse
import concurrent.futures
import json
import os
import re
import subprocess
import sys
from datetime import datetime, timedelta, timezone

OWNER = os.environ.get("OWNER", "radiosilence")
DAYS = 3
LOST = re.compile(r"not acquired by Runner|lost communication with the server")
RELEASE = re.compile(r"release: v?\d+\.\d+\.\d+")


def api(path, method="GET"):
    done = subprocess.run(["gh", "api", "-X", method, path], capture_output=True, text=True, timeout=60)
    if done.returncode:
        raise RuntimeError(f"{path}: {done.stderr.strip()[-300:]}")
    return json.loads(done.stdout) if done.stdout.strip() else None


def lost(path, run):
    """The names of a run's jobs that never got a runner, or lost the one they had."""
    jobs = api(f"{path}/actions/runs/{run['id']}/jobs?per_page=100")["jobs"]
    return [
        job["name"]
        for job in jobs
        if job["conclusion"] in ("cancelled", "failure")
        and any(LOST.search(note["message"] or "") for note in api(f"{path}/check-runs/{job['id']}/annotations"))
    ]


def released(run):
    """Whether it publishes a release, as a scheduled run of the same commit does not."""
    return run["event"] != "schedule" and bool(RELEASE.match((run["head_commit"] or {}).get("message") or ""))


def current(path, run, heads, seen):
    """Whether anyone still waits for this run."""
    if run["event"].startswith("pull_request"):
        return run["head_sha"] in heads
    runs = f"{path}/actions/workflows/{run['workflow_id']}/runs?branch={run['head_branch']}&per_page=100"
    if runs not in seen:
        seen[runs] = api(runs)["workflow_runs"]
    since = [each for each in seen[runs] if not released(run) or released(each)]
    return bool(since) and since[0]["id"] == run["id"]


def rerun(name, go, attempts=None):
    """What was done in one repository, a line each, and whether all of it worked."""
    path, said, worked, seen = f"repos/{OWNER}/{name}", [], True, {}
    since = (datetime.now(timezone.utc) - timedelta(days=DAYS)).strftime("%Y-%m-%d")
    try:
        failed = api(f"{path}/actions/runs?status=failure&created=%3E%3D{since}&per_page=100")["workflow_runs"]
        heads = {pull["head"]["sha"] for pull in api(f"{path}/pulls?state=open&per_page=100")} if failed else set()
        for run in failed:
            if not current(path, run, heads, seen) or not (jobs := lost(path, run)):
                continue
            what = f"{name}, {run['head_branch']}: {', '.join(jobs)}"
            if attempts and run["run_attempt"] >= attempts:
                said.append(f"left after {run['run_attempt']} attempts {what}")
                said.append(f"    {run['html_url']}")
                continue
            if go:
                try:
                    api(f"{path}/actions/runs/{run['id']}/rerun-failed-jobs", "POST")
                except (RuntimeError, subprocess.TimeoutExpired) as error:
                    said.append(f"failed {what}: {error}")
                    worked = False
                    continue
            said.append(f"{'restarted' if go else 'would restart'} {what}")
            said.append(f"    {run['html_url']}")
    except (RuntimeError, subprocess.TimeoutExpired) as error:
        said.append(f"failed {name}: {error}")
        worked = False
    return said, worked


def main():
    options = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    options.add_argument("--go", action="store_true")
    options.add_argument("--attempts", type=int, metavar="N", help="leave a run that has been tried N times")
    options.add_argument("repos", nargs="+")
    options = options.parse_args()
    with concurrent.futures.ThreadPoolExecutor(8) as pool:
        done = list(pool.map(lambda name: rerun(name, options.go, options.attempts), options.repos))
    lines = [line for said, _ in done for line in said]
    print("\n".join(lines) or "nothing is waiting on a runner that never came")
    sys.exit(not all(worked for _, worked in done))


if __name__ == "__main__":
    main()
