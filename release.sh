#!/usr/bin/env bash
# Release every repository that has something to release.
#
# Usage: release.sh [--go] [--patch] [--major] [--hold REPO]... [REPO...]
#   --go         start the releases (default: only say what they would be)
#   --patch      only patch releases, one a day in each repository; list the others
#   --major      include major releases, which are otherwise only listed
#   --hold REPO  leave REPO out (repeatable)
#   REPO...      only these (default: all of $OWNER's, or the logged-in user's)
#
# The changelog fragments waiting decide the version:
#
#              breaking, removed   added   anything else
#   from 1.0   major               minor   patch
#   below 1.0  minor               minor   patch
#
# A repository is skipped unless CI passed on its newest commit to main, if a
# release pull request is already open, or if it has never been released: some
# only hold a name on crates.io, and a first version is a choice. Its own
# release.yml opens the pull request.
set -euo pipefail

GO=0 PATCH=0 MAJOR=0 HOLD=" "
repos=()
while (($#)); do
  case $1 in
    --go) GO=1 ;;
    --patch) PATCH=1 ;;
    --major) MAJOR=1 ;;
    --hold) HOLD+="$2 "; shift ;;
    -h | --help) sed -n '2,9s/^# \{0,1\}//p' "$0"; exit 0 ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) repos+=("$1") ;;
  esac
  shift
done
OWNER=${OWNER:-$(gh api user --jq .login)}
export OWNER GO PATCH MAJOR HOLD
if ((${#repos[@]} == 0)); then
  while read -r name; do repos+=("$name"); done \
    < <(gh repo list "$OWNER" --source --no-archived --limit 1000 --json name -q '.[].name')
fi

release_one() {
  set -euo pipefail
  local name=$1 repo=$OWNER/$1 head tree waiting ci pr starting version released bump="patch"
  say() { printf '%-8s %-20s %s\n' "$1" "$name" "$2"; }

  head=$(gh api "repos/$repo/commits/HEAD" --jq .sha 2>/dev/null) || exit 0
  tree=$(gh api "repos/$repo/git/trees/$head?recursive=1" --jq '.tree[].path')
  waiting=$(grep -E '^changelog\.d/unreleased/[^/]+/.*\.md$' <<<"$tree" | cut -d/ -f3 | sort -u) || exit 0
  grep -qx '.github/workflows/release.yml' <<<"$tree" || { say skip "has no release.yml"; exit 0; }
  [[ $HOLD != *" $name "* ]] || { say held "by --hold"; exit 0; }

  ci=$(gh run list -R "$repo" --commit "$head" --limit 30 --json workflowName,event,status,conclusion \
    -q '[.[] | select(.event != "pull_request" and (.workflowName | startswith("CI")))][0]
        | if . == null then "not run" elif .status == "completed" then .conclusion else .status end')
  [[ $ci == success ]] || { say skip "CI on main: $ci"; exit 0; }
  pr=$(gh pr list -R "$repo" --state open --limit 100 --json number,headRefName \
    -q '[.[] | select(.headRefName | startswith("release-v"))][0].number // empty')
  [[ -z $pr ]] || { say skip "#$pr is already open"; exit 0; }

  # A release has no pull request until its workflow has run for a while.
  starting=$(gh run list -R "$repo" --workflow release.yml --limit 1 --json status -q '.[0].status // "completed"')
  [[ $starting == completed ]] || { say skip "a release is starting"; exit 0; }

  version=$(grep -E '^changelog\.d/[0-9]+\.[0-9]+\.[0-9]+/' <<<"$tree" | cut -d/ -f2 | sort -uV | tail -1) \
    || { say skip "has never been released; its first release is started by hand"; exit 0; }
  if ((PATCH)); then
    # The day it was merged: publishing can take hours, or days without a runner.
    released=$(gh api "repos/$repo/commits?path=changelog.d/$version&per_page=1" --jq '.[0].commit.committer.date')
    [[ $released != "$(date -u +%F)"* ]] || { say skip "$version was released today"; exit 0; }
  fi
  if grep -qxE 'breaking|removed' <<<"$waiting"; then
    if [[ $version == 0.* ]]; then bump=minor; else bump=major; fi
  elif grep -qx added <<<"$waiting"; then
    bump=minor
  fi

  local what
  what="$bump from $version ($(paste -sd, - <<<"$waiting"))"
  if [[ $bump != patch ]] && ((PATCH)); then
    say held "$what; not a patch"
  elif [[ $bump == major ]] && ((!MAJOR)); then
    say held "$what; needs --major"
  elif ((!GO)); then
    say would "$what"
  elif gh workflow run release.yml -R "$repo" -f bump="$bump" >/dev/null; then
    say started "$what"
  else
    say failed "$what"
    exit 1
  fi
}
export -f release_one
printf '%s\n' "${repos[@]}" | xargs -P 8 -I{} bash -c 'release_one "$1"' _ {} | sort
