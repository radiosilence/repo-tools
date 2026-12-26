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

Repositories are updated in tiers, ordered by the crates they publish to one another: a repository that depends on another workspace repository's crate, from crates.io or git, is updated after it. `graph.py` works out the order from every `Cargo.toml`. Forks are not counted as publishers, since they carry upstream's crate names while the workspace depends on upstream's releases.

The PR is opened against the repository's own `origin`, so a fork's PR does not go to its upstream.

Each repository is updated in a temporary worktree cut from `origin`'s default branch. The checkout's current branch and uncommitted changes are left alone, and nothing is committed to the default branch.

Resolution ignores declared `rust-version`s. Edition 2024 workspaces otherwise resolve to the newest versions compatible with their MSRV, so a stale `rust-version` makes `cargo update` downgrade crates, including past security fixes. Any update that still downgrades a crate fails for that repository instead of opening a PR.

Auto-merge only waits for checks the repository requires, so it is enabled only where there are some. Elsewhere `land.sh` merges the PR. A repository whose last bump is still open is skipped until that one is dealt with.

## land.sh

Merges the open bump PRs whose checks have all passed, and lists the rest. `-n` only lists.

## release.sh

Starts a patch release, through the repository's `release.yml`, in each named repository that has something unreleased and whose latest `main` run passed. `-n` only lists.

```sh
./repo-tools/release.sh -n sift tomlq
```

## Weekly upkeep

`.github/workflows/upkeep.yml` runs `bump.sh` on Mondays and `land.sh` every morning, so routine updates need neither a person nor a model. What they leave open goes to the Claude job in `jobs/upkeep.md`. Releases are not scheduled.

It needs a secret, `UPKEEP_TOKEN`: a fine-grained token for the owner's repositories with read and write access to contents and pull requests. The workflow's own token reaches only this repository, and pull requests it opens start no checks.

## jobs/

Claude's cloud scheduled tasks. See [jobs/README.md](jobs/README.md).

## status.sh

Lists every PR `bump.sh` opened on a given day, with its checks, auto-merge, the checks on its merge commit (where a release is built and published) and the repository's latest release.

```sh
./repo-tools/status.sh              # today's bump PRs
./repo-tools/status.sh 2026-12-08
```

It makes one GraphQL request for all repositories. Use it instead of `gh run watch`, which polls every three seconds per run: a handful of those running for twenty minutes exhaust the 5,000-request hourly limit.

## tasks/

mise tasks shared by every repository. Each repository includes the whole directory from `main` in its `mise.toml`, ahead of its own tasks:

```toml
[settings]
experimental = true

[task_config]
includes = ["git::https://github.com/radiosilence/repo-tools.git//tasks?ref=main", "mise-tasks"]
```

They were copies in each repository that had begun to drift. A task added or fixed here reaches every repository without a pull request to each; CI here runs the tests and shellcheck before anything merges, since a broken task breaks every repository at once. A repository's own task of the same name wins, because later includes override earlier ones, so a repository that needs something different keeps its own. Including a `git::` source is experimental in mise, hence the setting.

- **changelog** writes `CHANGELOG.md` from the fragments in `changelog.d/` (`--check`, `--lint`, `--stdout`, `--release X.Y.Z`). `--unreleased` prints the sections waiting to be released and exits 1 when there are none. The format is described at the top of the script.
- **unreleased** is `changelog --unreleased`, for scripts and for a look before cutting a release.
- `changelog --notes [VERSION]` prints a release's entries, or with no version the unreleased ones since the latest release (that release's own when nothing is unreleased, so a release build shows the release; `No changes for testers since X.` when only internal or test entries are), as plain text for TestFlight's "What to Test": bullets rather than markdown, no internal or test sections, and whole entries up to App Store Connect's 4000 characters. Upload steps call it so testers read the changelog rather than a commit title.
- **release** opens a release pull request whose body is the unreleased sections, and sets it to merge once its checks pass. On a repository whose ruleset requires no checks it leaves the merge to you, since auto-merge there would publish before CI had run. It moves `version` in `Cargo.toml` (or `$RELEASE_MANIFEST`, set in the repository's `[env]`), the internal crates' pins beside a `path =` there, `Cargo.lock`'s own entries, and `deploy/pulumi`'s package version and `APP_VERSION` where they exist. A `README.md` line naming one of the workspace's crates as a dependency moves too, keeping its form, and so do the apps' own versions: XcodeGen's `MARKETING_VERSION` in a `project.yml` and a literal Gradle `versionName`, wherever one equals the current version. One at another version, such as a test harness's, is left and named in the output. Anything else that moves with the version goes in the repository's own `release:bump` task, which receives the new version and the current one; a `release:check` task, given the same, runs before anything changes and stops the release by failing. Where `deploy/pulumi/` exists, it ends with the command that deploys the release once it is published.
- **fmt** runs `cargo fmt --all`, and `askama-analyzer fmt` where `mise.toml` names askama-analyzer.
- **audit** checks `Cargo.lock` against RustSec advisories: `cargo deny` where there is a `deny.toml`, `cargo audit` otherwise.
- **setup:hooks** installs the git hooks in `hk.pkl`, and removes any that lefthook left. Where mise has an older copy of the task, `MISE_TASK_REMOTE_NO_CACHE=true mise run setup:hooks` fetches the current one.

The tasks find the repository from where they run, never from their own location, since mise keeps fetched tasks in its cache. `python3 -m unittest discover tests` runs the changelog tests.

## CI/CD

The workspace's repositories share one shape of pipeline, specified in [koan's STANDARD.md](https://github.com/radiosilence/koan/blob/main/STANDARD.md), §16 to §18. A pull request is for review, so it runs the basic checks (format, lint, tests) on Linux and builds nothing, a release or `bump.sh` pull request included. `main` runs every check and every build. A release runs the same and then publishes.

It is one workflow per repository, with each job defined once and the event deciding which run. Builds on pull requests held the few macOS and arm64 runners while `main` waited, and `main` repeated them after the merge. The cost is that a change which only breaks a build is found on `main` and fixed forward, so check that `main` is green before merging a release pull request.

## hk/

Git hooks shared by every repository, as [hk](https://hk.jdx.dev) configuration. A Rust repository's `hk.pkl` amends `rust.pkl` from `main`:

```pkl
amends "hk:/git/github.com/radiosilence/repo-tools@~main/hk/rust.pkl"
```

Before a commit, it formats the staged Rust files, leaving unstaged changes and other files alone, runs actionlint and shellcheck (errors only) on the staged workflows and scripts, and refuses merge conflict markers and, outside Rust sources, private keys. Before a push, it checks the formatting of the pushed Rust files and, when a manifest or the lockfile changed, that `Cargo.lock` is current. `vendor/` is never formatted. The repository's `mise.toml` provides `hk`, `actionlint` and `shellcheck`, and `mise run setup:hooks` installs the hooks.

A repository adds steps of its own below the `amends` line, and a step of the same name replaces the shared one. hk refreshes its copy of `main` hourly and uses the last one when offline, so a change here reaches every repository within the hour; `hk cache clear` fetches it at once.
