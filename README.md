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
```

Repositories that keep a `changelog.d/` also get an `internal` fragment naming the updated crates, committed with the lock file.

Each repository is updated in a temporary worktree cut from `origin`'s default branch. The checkout's current branch and uncommitted changes are left alone, and nothing is committed to the default branch.

Resolution ignores declared `rust-version`s. Edition 2024 workspaces otherwise resolve to the newest versions compatible with their MSRV, so a stale `rust-version` makes `cargo update` downgrade crates, including past security fixes. Any update that still downgrades a crate fails for that repository instead of opening a PR.

Auto-merge only waits for checks the repository requires. In a repository without required status checks, the PR merges as soon as it is created.
