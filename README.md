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

Repositories that keep a `changelog.d/` also get an `internal` fragment naming the updated crates, committed with the lock file.

Repositories are updated in tiers, ordered by the crates they publish to one another: a repository that depends on another workspace repository's crate, from crates.io or git, is updated after it. `graph.py` works out the order from every `Cargo.toml`. Forks are not counted as publishers, since they carry upstream's crate names while the workspace depends on upstream's releases.

With `--release`, each repository that has a `scripts/release.sh` runs it with `patch` on top of the update commit, so the PR carries both and merging it releases. After each tier, the script waits (up to `--wait` minutes, default 90) until the crates that tier released, and that later tiers use, appear in the crates.io index, so the next tier resolves against them. The wait reads the crates.io sparse index, never the GitHub API. `--hold` keeps a repository out of the release step, for one whose release ships more than its dependencies, such as an app.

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

## release.sh

Releases every repository that has something to release. The changelog fragments waiting decide the version, by the table at the top of the script, and each repository's own `release.yml` opens its release PR.

```sh
./repo-tools/release.sh                   # say what would be released
./repo-tools/release.sh --go --hold koan  # release all but koan
```

A repository is skipped while CI on its newest `main` commit has not passed. Major releases are listed but need `--major`, and `--patch` starts only patch releases. `release-patches.yml` runs it with `--patch` for the repositories in `renovate/config.js` after each scheduled run of Renovate on a Tuesday, from 08:00 UTC, since GitHub can drop a weekly schedule's only run. A repository whose `main` was red the first time is released at a later run that day, and `--patch` releases none twice in a day.

### An urgent fix

[`security/`](#security) does all of this by itself for a Rust advisory with a compatible fix. By hand:

1. Get the fixed crate onto `main`. Before there is an advisory, open the pull request by hand: `cargo update -p CRATE --precise VERSION`.
2. When CI on `main` has passed, release at once, with a feature waiting or not:

```sh
gh workflow run release-patches.yml -R radiosilence/repo-tools -f go=true -f repos="koan seanced"
```

3. For a service, deploy it once the release is out: `gh workflow run update-apps.yml -R radiosilence/jaritanet`.

## renovate/

[Renovate](https://docs.renovatebot.com) keeps Cargo dependencies and GitHub Actions current in the repositories listed in `config.js`, which holds the settings for all of them. `renovate.yml` runs it every hour, and a pull request that may merge by itself does so at the first run after its checks pass.

- Each repository gets one pull request, on Monday morning, with everything in it: breaking updates, the owner's crates and a refresh of the rest of the lockfile. It merges once every check passes. One that fails is fixed by [jobs/upkeep.md](jobs/upkeep.md).
- To have them at once, run the workflow with `now` ticked and `dry-run` not.
- Everything waits seven days, except the owner's own crates and security fixes, which have pull requests of their own and do not wait for Monday.
- `refresh.py` refreshes the lockfile, which Renovate cannot do beside other updates, and moves koan-kit with the GPUI revision koan pins. A crate that only the lockfile names moves in a week when something else does, or when an advisory names it.
- No update takes a crate below the version `main` has. A version that is already there stays, whatever its age, because a security fix may have put it there. If a crate would still end lower in the same compatible range, the update fails, naming the crate and both versions, and does not merge.
- Actions are updated monthly and wait for a person, since a workflow can reach a repository's secrets. `blit-workflows` moves at once and merges.
- séanced's npm packages, and the base images of séanced, koan-push-relay and metamuse, are in the same pull request. npm and Docker are off everywhere else.
- No repository has a `dependabot.yml`: Renovate does not read one, and the two would open the same updates. A dependency to hold back is a rule in `config.js`.
- Nothing merges by itself in jaritanet, which deploys from `main`, or in repo-tools and blit-workflows, which every repository uses.
- `after-update.sh` downloads the crates through [Socket Firewall](https://github.com/SocketDev/sfw-free) and writes the changelog fragment. An update the firewall blocks does not merge.

It runs as a GitHub App, whose key is in the `renovate` environment, which only `main` can use. The app needs read and write access to actions, contents, pull requests, issues, commit statuses and workflows, and read access to checks and Dependabot alerts. To add a repository, list it in `config.js` and install the app on it.

`bump.sh` remains for repositories not listed there.

## security/

`advisories.py` audits every `Cargo.lock` of the repositories in `renovate/config.js` against RustSec and fixes what it can without a person. Renovate sees only the crates a manifest names, which are about one in ten of those in a lockfile. `advisories.yml` runs it every half hour, and after each run of Renovate, since GitHub drops scheduled runs when it is busy; started by hand it changes nothing unless `go` is ticked.

- It moves the crate to the lowest compatible release with the fix, whatever that release's age. Any other crate that comes with it has to be seven days old, and everything is downloaded through Socket Firewall.
- The pull request is squash merged once every check has passed. An advisory rated high or critical is then released as soon as `main`'s CI passes, with whatever else is waiting short of a major, and deployed. One rated lower, or not rated, goes out with the next release.
- It runs a failed job again, up to three attempts in all, since most failures on `main` are a runner that never came.
- It opens an issue, labelled `security-advisory`, in the repository when there is no compatible fix, when the checks keep failing or when an urgent fix has not been released after six hours, and closes it once that is over. An issue or pull request that a person closes stays closed.
- In jaritanet it only opens the pull request, since a merge there deploys.
- An advisory acknowledged in `.cargo/audit.toml` or `deny.toml` is left alone.

It does not submit to the App Store, change code for a breaking release, or see anything but Rust crates.

## rerun.py

GitHub sometimes has no macOS runner to give, cancels the job and fails the run. The **Restart lost jobs** workflow finds those runs from the last three days, on `main` and on open pull requests, in every repository in `renovate/config.js`, and runs their failed jobs again. It follows each run of Renovate, and then leaves a run that has had five attempts, naming it in the log. Started by hand it has no limit. A run that failed for a reason of its own, or that a newer one has replaced, is left alone. At a terminal, `./rerun.py REPO...` only says what it would do, until given `--go`.

## jobs/

Claude's cloud scheduled tasks. See [jobs/README.md](jobs/README.md).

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
- **release** opens a release pull request whose body is the unreleased sections, and squash merges it once its checks pass: by GitHub's auto-merge where the ruleset requires a check, otherwise the workflow waits up to ten minutes for `Checks` and merges it. At a terminal it leaves that second case to you. In Actions the commit is made through GitHub's API, which signs it, since a ruleset that requires signatures refuses to squash unsigned commits. It moves `version` in `Cargo.toml` (or `$RELEASE_MANIFEST`, set in the repository's `[env]`), the internal crates' pins beside a `path =` there, `Cargo.lock`'s own entries, and `deploy/pulumi`'s package version and `APP_VERSION` where they exist. A `README.md` line naming one of the workspace's crates as a dependency moves too, keeping its form, and so do the apps' own versions: XcodeGen's `MARKETING_VERSION` in a `project.yml` and a literal Gradle `versionName`, wherever one equals the current version. One at another version, such as a test harness's, is left and named in the output. Anything else that moves with the version goes in the repository's own `release:bump` task, which receives the new version and the current one; a `release:check` task, given the same, runs before anything changes and stops the release by failing. Where `deploy/pulumi/` exists, it ends with the command that deploys the release once it is published.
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
