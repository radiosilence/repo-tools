#!/usr/bin/env python3
"""What Renovate cannot do in the one pull request a repository gets.

    renovate/refresh.py BRANCH

It cannot refresh a lockfile beside other updates, and it moves koan-kit without
the GPUI revision koan pins, which never builds. Each step is undone if cargo
refuses it, so that the updates Renovate made still go ahead.

On any branch, it fails if a crate ends lower than main has it: the lower version
may be one that a security fix left behind, and advisories are looked for on main
only.
"""

import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

REGISTRY = "registry+https://github.com/rust-lang/crates.io-index"
# Released too often to be a week old. Renovate moves the ones a manifest names.
OWN = re.compile(r"askamastar|askama[-_](datastar|gettext|analyzer)|sando|koan-|sift-music")
GITHUB = "https://github.com/radiosilence"
AGE = {
    "CARGO_REGISTRY_GLOBAL_MIN_PUBLISH_AGE": "7 days",
    "CARGO_RESOLVER_INCOMPATIBLE_PUBLISH_AGE": "deny",
}


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True, check=True).stdout


def update(lock, *args):
    return subprocess.run(
        ["cargo", "update", "--manifest-path", str(lock.with_name("Cargo.toml")), *args],
        env=os.environ | AGE, capture_output=True, text=True,
    )


def order(version):
    """Sorts as semver does: a pre-release comes before its release."""
    release, _, pre = version.partition("+")[0].partition("-")
    parts = [(0, int(part), "") if part.isdigit() else (1, 0, part) for part in pre.split(".")]
    return [int(part) for part in release.split(".")], not pre, parts


def span(version):
    """The compatible range a version is in, by its first number that is not zero."""
    numbers = order(version)[0]
    return tuple(numbers[: next((i for i, number in enumerate(numbers) if number), 2) + 1])


def copies(text):
    """The version of each crate in each compatible range. Cargo keeps at most one."""
    return {
        (p["name"], span(p["version"])): p["version"]
        for p in tomllib.loads(text).get("package", [])
        if p.get("source") == REGISTRY
    }


def lowered(before, after):
    """(crate, old, new) for each version that a lower one may have replaced.

    new is None where the old version's range is empty and the crate is left in a
    lower one. Whatever used it may use that one now, or be gone.
    """
    was, now = copies(before), copies(after)
    found = []
    for (name, old_span), old in was.items():
        new = now.get((name, old_span))
        if new and order(new) < order(old) or not new and any(n == name and s < old_span for n, s in now):
            found.append((name, old, new))
    return found


def refresh(lock):
    """Move every other crate to its newest compatible release a week old."""
    before = lock.read_text()
    held = set()
    while True:
        crates = [
            (name, version)
            for (name, _), version in copies(before).items()
            if not OWN.match(name) and (name, version) not in held
        ]
        if not crates:
            return
        done = update(lock, *(arg for name, version in crates for arg in ("-p", f"{REGISTRY}#{name}@{version}")))
        after = lock.read_text()
        down = lowered(before, after)
        # A security fix can be younger than a week, and must not be taken back.
        # So can one that a manifest already asks for, which cargo refuses. Cargo
        # keeps a young version only if it is not named. What it prints does not
        # say that a crate went down when two versions of it change at once.
        needed = re.findall(r"for the requirement `([\w-]+) = ", done.stderr)
        young = {crate for crate in crates if crate[0] in needed} | {(name, old) for name, old, _ in down}
        if down and not young - held:
            # A held crate still goes down if a young one that only it uses is named.
            left = copies(after)
            young = {(name, version) for name, version in crates if (name, span(version)) not in left}
        if young - held:
            lock.write_text(before)
            held |= young
            continue
        why = ", ".join(f"{name} would go from {old} down to {new}" for name, old, new in down if new)
        if done.returncode:
            why = done.stderr.strip()[-600:]
        if why:
            lock.write_text(before)
            print(f"{lock} is not refreshed: {why}", file=sys.stderr)
        return


def pins():
    """koan's newest commit, and the GPUI revision it pins."""
    koan = git("ls-remote", f"{GITHUB}/koan", "HEAD").split()[0]
    manifest = subprocess.run(
        ["curl", "-fsSL", "--retry", "3", f"https://raw.githubusercontent.com/radiosilence/koan/{koan}/Cargo.toml"],
        capture_output=True, text=True, check=True,
    ).stdout
    return {"koan": koan, "gpui": tomllib.loads(manifest)["workspace"]["dependencies"]["gpui"]["rev"]}


def move_kit(locks):
    pinned = re.compile(rf'(git = "{re.escape(GITHUB)}/(koan|gpui)(?:\.git)?", rev = ")[0-9a-f]+')
    manifests = [Path(p) for p in git("ls-files", "*Cargo.toml").splitlines()]
    manifests = [p for p in manifests if "vendor" not in p.parts and f'{GITHUB}/koan"' in p.read_text()]
    if not manifests:
        return
    before = {p: p.read_text() for p in [*manifests, *locks]}
    revisions = pins()
    for path in manifests:
        path.write_text(pinned.sub(lambda m: m[1] + revisions[m[2]], before[path]))
    for lock in locks:
        done = update(lock, "--workspace")
        if done.returncode:
            for path, text in before.items():
                path.write_text(text)
            print(f"koan-kit stays where it is: {done.stderr.strip()[-600:]}", file=sys.stderr)
            return


def main(branch):
    locks = [Path(p) for p in git("ls-files", "*Cargo.lock").splitlines()]
    locks = [p for p in locks if "vendor" not in p.parts]
    if branch == "renovate/dependencies":
        move_kit(locks)
        for lock in locks:
            refresh(lock)
    # Renovate runs this with main checked out and its own changes uncommitted.
    down = [
        f"{lock}: {name} would go from {old} on main down to {new}"
        for lock in locks
        for name, old, new in lowered(git("show", f"HEAD:{lock}"), lock.read_text())
        if new
    ]
    if down:
        sys.exit("\n".join(down))


if __name__ == "__main__":
    main(sys.argv[1])
