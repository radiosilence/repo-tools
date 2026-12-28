#!/usr/bin/env python3
"""What Renovate cannot do in the one pull request a repository gets.

It cannot refresh a lockfile beside other updates, and it moves koan-kit without
the GPUI revision koan pins, which never builds. Each step is undone if cargo
refuses it, so that the updates Renovate made still go ahead.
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


def refresh(lock):
    """Move every other crate to its newest compatible release a week old."""
    before = lock.read_text()
    held = set()
    while True:
        crates = [
            f"{REGISTRY}#{p['name']}@{p['version']}"
            for p in tomllib.loads(before).get("package", [])
            if p.get("source") == REGISTRY and not OWN.match(p["name"]) and p["name"] not in held
        ]
        if not crates:
            return
        done = update(lock, *(arg for crate in crates for arg in ("-p", crate)))
        # A security fix can be younger than a week, and must not be taken back.
        # So can one that a manifest already asks for, which cargo refuses.
        young = set(re.findall(r"Downgrading (\S+) v|for the requirement `([\w-]+) = ", done.stderr))
        young = {name for pair in young for name in pair if name} - held
        if done.returncode == 0 and not young:
            return
        lock.write_text(before)
        if not young:
            print(f"{lock} is not refreshed: {done.stderr.strip()[-600:]}", file=sys.stderr)
            return
        held |= young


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


def main():
    locks = [Path(p) for p in git("ls-files", "*Cargo.lock").splitlines()]
    locks = [p for p in locks if "vendor" not in p.parts]
    move_kit(locks)
    for lock in locks:
        refresh(lock)


if __name__ == "__main__":
    main()
