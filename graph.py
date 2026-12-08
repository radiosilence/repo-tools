#!/usr/bin/env python3
"""Order workspace repositories by the crates they publish to one another.

Usage: graph.py [--fork REPO]... REPO...

Reads every Cargo.toml in the named repositories, finds which repository
publishes each crate, and prints two kinds of tab-separated line:

    tier  N  REPO          REPO depends on nothing below tier N
    uses  REPO  CRATE      another repository depends on REPO's CRATE

A dependency counts whether it comes from crates.io or git; path
dependencies stay inside their own repository. Forks are left out as owners,
since they publish under upstream's crate names and the workspace uses
upstream's releases.
"""

import argparse
import pathlib
import sys
import tomllib

SKIP = {"target", "node_modules", ".git"}


def manifests(repo):
    for path in repo.rglob("Cargo.toml"):
        if SKIP.intersection(path.relative_to(repo).parts):
            continue
        try:
            yield tomllib.loads(path.read_text())
        except (OSError, tomllib.TOMLDecodeError):
            continue


def dependencies(manifest):
    tables = [manifest.get(k) for k in ("dependencies", "dev-dependencies", "build-dependencies")]
    tables.append(manifest.get("workspace", {}).get("dependencies"))
    for target in manifest.get("target", {}).values():
        tables += [target.get(k) for k in ("dependencies", "dev-dependencies", "build-dependencies")]
    for table in filter(None, tables):
        for name, spec in table.items():
            if isinstance(spec, dict):
                if "path" in spec:
                    continue
                name = spec.get("package", name)
            yield name


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--fork", action="append", default=[])
    parser.add_argument("repos", nargs="+")
    args = parser.parse_args()

    parsed = {name: list(manifests(pathlib.Path(name))) for name in args.repos}

    owner = {}
    for name, items in parsed.items():
        if name in args.fork:
            continue
        for manifest in items:
            package = manifest.get("package")
            if package and package.get("publish", True) is not False:
                owner.setdefault(package["name"], name)

    deps = {name: set() for name in parsed}
    used = set()
    for name, items in parsed.items():
        for manifest in items:
            for crate in dependencies(manifest):
                upstream = owner.get(crate)
                if upstream and upstream != name:
                    deps[name].add(upstream)
                    used.add((upstream, crate))

    tier = {}
    visiting = set()

    def depth(name):
        if name in tier:
            return tier[name]
        if name in visiting:
            print(f"graph.py: dependency cycle through {name}", file=sys.stderr)
            return 0
        visiting.add(name)
        tier[name] = max((depth(d) + 1 for d in deps[name]), default=0)
        visiting.discard(name)
        return tier[name]

    for name in sorted(parsed):
        print(f"tier\t{depth(name)}\t{name}")
    for upstream, crate in sorted(used):
        print(f"uses\t{upstream}\t{crate}")


main()
