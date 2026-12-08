# repo-tools

Scripts that act on every repository checked out under a workspace directory. Clone this repo into that directory and run the scripts from there:

```sh
cd ~/workspace/radiosilence
git clone git@github.com:radiosilence/repo-tools.git
./repo-tools/bump.sh -n
```

Each script treats the current directory as the workspace, so the clone's location does not matter as long as it is invoked from the workspace root.

## bump.sh

Opens a `Cargo.lock` update PR in every Rust repository in the workspace, and enables squash auto-merge on it.

```sh
./repo-tools/bump.sh                    # every repo with a tracked Cargo.lock
./repo-tools/bump.sh -n                 # dry run: report changes, push nothing
./repo-tools/bump.sh -j8 --no-merge koan sift
./repo-tools/bump.sh --release --hold koan   # also cut a patch release in each PR, except koan's
```

Every tracked `Cargo.lock` is updated, nested ones included (fuzz targets, sub-projects, test fixtures), and each is checked with `cargo audit` afterwards. Advisories that survive the update are printed with the result and listed in the PR body. The advisory database is fetched once per run; an audit that produces no report fails the repository rather than passing as clean, since concurrent audits contending for the database otherwise print nothing.

Repositories that keep a `changelog.d/` also get an `internal` fragment naming the updated crates, committed with the lock file.

Repositories are updated in tiers, ordered by the crates they publish to one another: a repository that depends on another workspace repository's crate, from crates.io or git, is updated after it. `graph.py` works out the order from every `Cargo.toml`. Forks are not counted as publishers, since they carry upstream's crate names while the workspace depends on upstream's releases.

With `--release`, each repository that has a `scripts/release.sh` runs it with `patch` on top of the update commit, so the PR carries both and merging it releases. After each tier, the script waits (up to `--wait` minutes, default 90) until the crates that tier released, and that later tiers use, appear in the crates.io index, so the next tier resolves against them. The wait reads the crates.io sparse index, never the GitHub API. A repository whose release script records the default branch's commit (zed-askama pins its grammar to one) is left out of this step, since a squashed PR branch's commits never reach main; release it with its own script once the update merges. `--hold` keeps a repository out of the release step, for one whose release ships more than its dependencies, such as an app.

The PR is opened against the repository's own `origin`, so a fork's PR does not go to its upstream.

Each repository is updated in a temporary worktree cut from `origin`'s default branch. The checkout's current branch and uncommitted changes are left alone, and nothing is committed to the default branch.

Resolution ignores declared `rust-version`s. Edition 2024 workspaces otherwise resolve to the newest versions compatible with their MSRV, so a stale `rust-version` makes `cargo update` downgrade crates, including past security fixes. Any update that still downgrades a crate fails for that repository instead of opening a PR.

Auto-merge only waits for checks the repository requires. In a repository without required status checks, the PR merges as soon as it is created.

## status.sh

Lists every PR `bump.sh` opened on a given day, with its checks, auto-merge, the checks on its merge commit (where a release is built and published) and the repository's latest release.

```sh
./repo-tools/status.sh              # today's bump PRs
./repo-tools/status.sh 2026-12-08
```

It makes one GraphQL request for all repositories. Use it instead of `gh run watch`, which polls every three seconds per run: a handful of those running for twenty minutes exhaust the 5,000-request hourly limit.
