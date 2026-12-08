#!/usr/bin/env bash
# Open a Cargo.lock update PR in every Rust repo under the current directory.
#
# Usage: bump.sh [-n] [-j JOBS] [--no-merge] [--release] [--hold REPO]... [--wait MIN] [REPO...]
#   -n, --dry-run  show what would change; create no branches, push nothing
#   -j JOBS        repos to update in parallel within a tier (default 4)
#   --no-merge     open the PRs without enabling auto-merge
#   --release      fold a patch release into each PR, in repos with scripts/release.sh
#   --hold REPO    update REPO but do not release it (repeatable)
#   --wait MIN     with --release, how long to wait for a tier to publish (default 90)
#   REPO...        directories to update (default: every git repo with a Cargo.lock)
#
# Repos are updated in tiers: a repo that depends on a crate another workspace
# repo publishes is updated after that repo. With --release, each tier waits
# until the crates it released that other repos use appear on crates.io, so
# the next tier resolves against them.
#
# Each repo is updated in a throwaway worktree cut from origin's default branch,
# so the checkout's current branch and uncommitted work are never touched, and
# nothing is ever committed to the default branch itself.
#
# Resolution ignores declared `rust-version`s: an edition 2024 workspace
# otherwise resolves to versions that fit its MSRV, and `cargo update` then
# downgrades crates (including past security fixes) whenever a member's
# rust-version is stale. A repo whose update still downgrades anything fails
# instead of opening a PR.
set -euo pipefail

DATE=$(date +%Y-%m-%d)
JOBS=4 DRY=0 MERGE=1 RELEASE=0 WAIT=90
HOLD=" "
repos=()

while (($#)); do
  case $1 in
    -n | --dry-run) DRY=1 ;;
    -j) JOBS=$2; shift ;;
    -j*) JOBS=${1#-j} ;;
    --no-merge) MERGE=0 ;;
    --release) RELEASE=1 ;;
    --hold) HOLD+="${2%/} "; shift ;;
    --wait) WAIT=$2; shift ;;
    -h | --help) sed -n '2,16s/^# \{0,1\}//p' "$0"; exit 0 ;;
    -*) echo "unknown option: $1" >&2; exit 2 ;;
    *) repos+=("${1%/}") ;;
  esac
  shift
done

if [[ -t 1 ]]; then
  B=$'\e[1m' DIM=$'\e[2m' RED=$'\e[31m' GRN=$'\e[32m' YEL=$'\e[33m' R=$'\e[0m'
else
  B='' DIM='' RED='' GRN='' YEL='' R=''
fi

ROOT=$PWD
TOOLS=$(cd "$(dirname "$0")" && pwd)
LOGDIR=${TMPDIR:-/tmp}
LOGDIR=$(mktemp -d "${LOGDIR%/}/bump.XXXXXX")
# Worktrees live under LOGDIR; trust it so mise shims work there.
export MISE_TRUSTED_CONFIG_PATHS="$LOGDIR${MISE_TRUSTED_CONFIG_PATHS:+:$MISE_TRUSTED_CONFIG_PATHS}"
export ROOT LOGDIR DATE DRY MERGE RELEASE HOLD B DIM RED GRN YEL R

workspace=()
for d in */; do
  d=${d%/}
  [[ -e $d/.git && -f $d/Cargo.lock ]] && workspace+=("$d")
done
((${#repos[@]})) || repos=("${workspace[@]}")
((${#repos[@]})) || { echo "no Rust repos found under $ROOT" >&2; exit 1; }

# GitHub "owner/name" of a checkout's origin.
slug() { git -C "$1" remote get-url origin | sed -E 's#^.*github\.com[:/]##; s#\.git$##'; }

forks=()
for owner in $(for d in "${workspace[@]}"; do slug "$d"; done | cut -d/ -f1 | sort -u); do
  while read -r name; do
    [[ -n $name ]] && forks+=(--fork "$name")
  done < <(gh repo list "$owner" --fork --limit 1000 --json name -q '.[].name' 2>/dev/null \
    || echo "warning: could not list forks of $owner" >&2)
done

graph=$(python3 "$TOOLS/graph.py" ${forks[@]+"${forks[@]}"} $(printf '%s\n' "${workspace[@]}" "${repos[@]}" | sort -u))
# Crates of each repo that other workspace repos depend on, as "REPO CRATE" lines.
USES=$(awk -F'\t' '$1 == "uses" { print $2, $3 }' <<<"$graph")
export USES

bump_one() {
  set -euo pipefail
  # Not local: the EXIT trap fires after this function returns. Each repo runs
  # in its own bash process, so globals are safe.
  repo=$1 wt="" branch="cargo-bumps/$DATE" relbranch=""
  local res="$LOGDIR/$repo.result"
  exec 3>&1 >"$LOGDIR/$repo.log" 2>&1

  result() {
    printf '%s\t%s\n' "$1" "$2" >"$res"
    local c=$GRN
    [[ $1 == skip ]] && c=$YEL
    [[ $1 == fail ]] && c=$RED
    printf '%s%-6s%s %s%s%s %s\n' "$c" "$1" "$R" "$B" "$repo" "$R" "$2" >&3
  }
  cleanup() {
    [[ -n $wt ]] && git -C "$ROOT/$repo" worktree remove --force "$wt" || true
    if ((!DRY)); then
      git -C "$ROOT/$repo" branch -D "$branch" 2>/dev/null || true
      [[ -n $relbranch ]] && git -C "$ROOT/$repo" branch -D "$relbranch" 2>/dev/null || true
    fi
  }
  trap cleanup EXIT

  # Repo tools (just, for hooks) resolve from the repo's own mise config.
  run() { if command -v mise >/dev/null; then mise -C "$wt" exec -- "$@"; else "$@"; fi; }

  cd "$ROOT/$repo"
  git ls-files --error-unmatch Cargo.lock >/dev/null 2>&1 \
    || { result skip "Cargo.lock is not tracked"; return; }
  git fetch --quiet --prune origin || { result fail "git fetch failed"; return; }
  git remote set-head origin --auto >/dev/null 2>&1 || true
  local base gh_repo
  base=$(git symbolic-ref --short refs/remotes/origin/HEAD 2>/dev/null) || base=origin/main
  gh_repo=$(slug .)

  if ((!DRY)) && git ls-remote --exit-code --heads origin "$branch" >/dev/null 2>&1; then
    result skip "$branch already exists on origin"
    return
  fi

  wt=$(mktemp -d "$LOGDIR/wt-$repo.XXXXXX")
  git worktree add --quiet --detach "$wt" "$base"
  cd "$wt"

  # The root lock file and any nested ones: fuzz targets, sub-projects, test fixtures.
  local locks lock out="" o flags=()
  locks=$(git ls-files 'Cargo.lock' '*/Cargo.lock')
  ((DRY)) && flags+=(--dry-run)
  for lock in $locks; do
    if ! o=$(cd "$(dirname "$lock")" && CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=allow \
      cargo update ${flags[@]+"${flags[@]}"} 2>&1); then
      echo "$o"
      result fail "cargo update failed for $lock (see $LOGDIR/$repo.log)"
      return
    fi
    out+="$o"$'\n'
  done
  echo "$out"

  # Advisories left after the update. The database was fetched once up front;
  # an audit that produces no report is a failure, never a clean result.
  local vulns="" v
  for lock in $locks; do
    if ! v=$({ cargo audit --no-fetch --json -f "$lock" 2>/dev/null || true; } \
      | jq -er '[.vulnerabilities.list[] | "\(.advisory.id) \(.package.name)@\(.package.version)"] | unique | join(", ")'); then
      result fail "cargo audit produced no report for $lock"
      return
    fi
    [[ -n $v ]] && vulns+="${vulns:+; }$lock: $v"
  done
  local affected=""
  [[ -n $vulns ]] && affected=" ${RED}$( ((DRY)) && echo "affected before the update" || echo "still affected"): $vulns$R"

  local changes
  changes=$(grep -E '^ *(Updating|Adding|Removing|Downgrading) [^ ]+ v' <<<"$out" | sed 's/^ *//' | sort -u || true)
  if grep -q Downgrading <<<"$changes"; then
    result fail "would downgrade: $(grep Downgrading <<<"$changes" | awk '{print $2" "$3"->"$5}' | paste -sd, - | sed 's/,/, /g')"
    return
  fi
  if [[ -z $changes ]] || { ((!DRY)) && git diff --quiet -- $locks; }; then
    result skip "already up to date$affected"
    return
  fi

  local n releasing=0
  n=$(wc -l <<<"$changes" | tr -d ' ')
  ((RELEASE)) && [[ -f scripts/release.sh && $HOLD != *" $repo "* ]] && releasing=1
  # A release script that records the default branch's commit (a pinned
  # grammar rev, say) needs that commit on main, which a squashed PR branch
  # cannot give it: that repo is released on its own, after the update merges.
  if ((releasing)) && grep -q "rev-parse $base" scripts/release.sh; then
    releasing=0
    local own=" (release with its own script once merged: it pins a commit on ${base#origin/})"
  fi
  if ((DRY)); then
    result ok "$n crate(s) would change$( ((releasing)) && echo ', with a patch release')${own:-}$affected"
    return
  fi

  local table
  table=$(
    printf '`cargo update` against `%s`, resolving the newest versions regardless of declared `rust-version`.\n\n' "${base#origin/}"
    printf '| Crate | From | To |\n|---|---|---|\n'
    awk '
      $1 == "Updating" { printf "| %s | %s | %s |\n", $2, $3, $5 }
      $1 == "Adding"   { printf "| %s | | %s |\n", $2, $3 }
      $1 == "Removing" { printf "| %s | %s | |\n", $2, $3 }
    ' <<<"$changes"
    [[ -n $vulns ]] && printf '\nStill affected after the update: %s\n' "$vulns"
  )

  git switch --quiet -C "$branch"
  git add $locks
  if [[ -d changelog.d ]]; then
    local frag="changelog.d/unreleased/internal/cargo-update-$DATE.md"
    mkdir -p "${frag%/*}"
    printf -- '- **Cargo dependencies updated.** `cargo update` moves %s crate(s) to their newest releases: %s.\n' \
      "$n" "$(awk '$1 != "Removing" { print "`" $2 "`" }' <<<"$changes" | paste -sd, - | sed 's/,/, /g')" >"$frag"
    git add "$frag"
  fi
  run git commit --quiet -m "Update Cargo dependencies"

  local title="Update Cargo dependencies ($DATE)" body=$table tag=""
  if ((releasing)); then
    # The repo's own release script, cut from this commit rather than from the
    # default branch, so the release carries the update.
    local head script="$LOGDIR/release-$repo.sh"
    head=$(git rev-parse HEAD)
    sed "s#$base#$head#g" scripts/release.sh >"$script"
    if ! run bash "$script" patch --no-push; then
      result fail "release script failed (see $LOGDIR/$repo.log)"
      return
    fi
    relbranch=$(git branch --show-current)
    title=$(git log -1 --format=%s)
    tag=${title#release: }
    local section
    section=$(awk -v h="## ${tag#v}" '$0==h{f=1;next} f&&/^## /{exit} f' CHANGELOG.md 2>/dev/null || true)
    body=$(printf '%s\n\n---\n\n%s\n' "$section" "$table")
    # Crates other workspace repos depend on, and the version they wait for.
    local wanted
    wanted=$(awk -v r="$repo" '$1 == r { print $2 }' <<<"$USES")
    if [[ -n $wanted ]]; then
      cargo metadata --no-deps --format-version 1 \
        | jq -r '.packages[] | "\(.name) \(.version)"' \
        | awk 'NR == FNR { w[$1]; next } $1 in w' <(echo "$wanted") - >"$LOGDIR/$repo.publish"
    fi
  fi

  run git push --quiet -u origin "HEAD:$branch" || { result fail "git push failed"; return; }

  local url
  url=$(gh pr create -R "$gh_repo" --base "${base#origin/}" --head "$branch" \
    --title "$title" --body "$body") \
    || { result fail "pushed $branch but gh pr create failed"; return; }

  local note="$n crates${tag:+, $tag}${own:-}"
  if ((MERGE)) && ! gh pr merge -R "$gh_repo" "$url" --squash --auto >/dev/null 2>&1; then
    note+="; auto-merge unavailable"
  fi
  result ok "$url $DIM($note)$R$affected"
}
export -f bump_one slug

# The crates.io sparse index path of a crate.
index_path() {
  local c
  c=$(tr '[:upper:]' '[:lower:]' <<<"$1")
  case ${#c} in
    1) echo "1/$c" ;;
    2) echo "2/$c" ;;
    3) echo "3/${c:0:1}/$c" ;;
    *) echo "${c:0:2}/${c:2:2}/$c" ;;
  esac
}

wait_published() {
  local deadline=$((SECONDS + WAIT * 60)) pending
  pending=$(cat "$@")
  printf '%swaiting for %s%s\n' "$DIM" "$(awk '{ print $1 " " $2 }' <<<"$pending" | paste -sd, - | sed 's/,/, /g')" "$R"
  while [[ -n $pending ]] && ((SECONDS < deadline)); do
    local left=""
    while read -r crate version; do
      curl -fsS -A "repo-tools-bump" "https://index.crates.io/$(index_path "$crate")" 2>/dev/null \
        | grep -q "\"vers\":\"$version\"" || left+="$crate $version"$'\n'
    done <<<"$pending"
    pending=${left%$'\n'}
    [[ -n $pending ]] && sleep 30
  done
  if [[ -n $pending ]]; then
    printf '%snot published after %s minutes: %s%s\n' "$YEL" "$WAIT" "$(paste -sd, - <<<"$pending")" "$R"
  fi
}

# One advisory database fetch for the whole run; the per-repo audits only read it.
cargo audit --json -f "${workspace[0]}/Cargo.lock" >/dev/null 2>&1 \
  || [[ -d ${CARGO_HOME:-$HOME/.cargo}/advisory-db ]] \
  || { echo "could not fetch the RustSec advisory database" >&2; exit 1; }

printf '%sBumping %d repo(s)%s%s, %d at a time%s\n' "$B" "${#repos[@]}" \
  "$( ((DRY)) && echo ' (dry run)')" "$R$DIM" "$JOBS" "$R"

tiers=$(awk -F'\t' '$1 == "tier" { print $2 }' <<<"$graph" | sort -nu)
for t in $tiers; do
  tier=()
  for repo in "${repos[@]}"; do
    awk -F'\t' -v t="$t" -v r="$repo" '$1 == "tier" && $2 == t && $3 == r { f=1 } END { exit !f }' <<<"$graph" \
      && tier+=("$repo")
  done
  ((${#tier[@]})) || continue
  printf '\n%sTier %s%s\n' "$B" "$t" "$R"
  printf '%s\n' "${tier[@]}" | xargs -P "$JOBS" -I{} bash -c 'bump_one "$1"' _ {} || true
  published=()
  for repo in "${tier[@]}"; do
    [[ -s $LOGDIR/$repo.publish ]] && published+=("$LOGDIR/$repo.publish")
  done
  ((${#published[@]})) && wait_published "${published[@]}"
done

ok=0 skip=0 fail=0
for repo in "${repos[@]}"; do
  if [[ ! -f $LOGDIR/$repo.result ]]; then
    printf '%sfail%s   %s%s%s crashed (see %s)\n' "$RED" "$R" "$B" "$repo" "$R" "$LOGDIR/$repo.log"
    fail=$((fail + 1))
    continue
  fi
  case $(cut -f1 "$LOGDIR/$repo.result") in
    ok) ok=$((ok + 1)) ;;
    skip) skip=$((skip + 1)) ;;
    *) fail=$((fail + 1)) ;;
  esac
done

printf '\n%s%d ok%s, %s%d skipped%s, %s%d failed%s %s(logs: %s)%s\n' \
  "$GRN" "$ok" "$R" "$YEL" "$skip" "$R" "$RED" "$fail" "$R" "$DIM" "$LOGDIR" "$R"
((fail == 0))
