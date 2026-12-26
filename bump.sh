#!/usr/bin/env bash
# Open a Cargo.lock update PR in every Rust repo under the current directory.
#
# Usage: bump.sh [-n] [-j JOBS] [--no-merge] [REPO...]
#   -n, --dry-run  show what would change; create no branches, push nothing
#   -j JOBS        repos to update in parallel within a tier (default 4)
#   --no-merge     open the PRs without enabling auto-merge
#   REPO...        directories to update (default: every git repo with a Cargo.lock)
#
# Repos are updated in tiers: a repo that depends on a crate another workspace
# repo publishes is updated after that repo.
#
# A PR is set to merge itself only where the repo requires checks. Elsewhere
# auto-merge would not wait for them, so land.sh merges it once it is green.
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
JOBS=4 DRY=0 MERGE=1
repos=()

while (($#)); do
  case $1 in
    -n | --dry-run) DRY=1 ;;
    -j) JOBS=$2; shift ;;
    -j*) JOBS=${1#-j} ;;
    --no-merge) MERGE=0 ;;
    -h | --help) sed -n '2,8s/^# \{0,1\}//p' "$0"; exit 0 ;;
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
export ROOT LOGDIR DATE DRY MERGE B DIM RED GRN YEL R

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

# shellcheck disable=SC2046 # directory names, one word each
graph=$(python3 "$TOOLS/graph.py" ${forks[@]+"${forks[@]}"} $(printf '%s\n' "${workspace[@]}" "${repos[@]}" | sort -u))
bump_one() {
  set -euo pipefail
  # Not local: the EXIT trap fires after this function returns. Each repo runs
  # in its own bash process, so globals are safe.
  repo=$1 wt="" branch="cargo-bumps/$DATE"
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

  # One at a time: a bump that did not merge is there to be fixed.
  local open
  open=$(gh pr list -R "$gh_repo" --state open --limit 100 --json number,headRefName,isCrossRepository \
    -q 'map(select((.isCrossRepository | not) and (.headRefName | startswith("cargo-bumps/"))))[0].number // empty') \
    || { result fail "could not list pull requests"; return; }
  [[ -z $open ]] || { result skip "#$open is still open"; return; }

  wt=$(mktemp -d "$LOGDIR/wt-$repo.XXXXXX")
  git worktree add --quiet --detach "$wt" "$base"
  cd "$wt"

  local out flags=()
  ((DRY)) && flags+=(--dry-run)
  if ! out=$(CARGO_RESOLVER_INCOMPATIBLE_RUST_VERSIONS=allow \
    cargo update ${flags[@]+"${flags[@]}"} 2>&1); then
    echo "$out"
    result fail "cargo update failed (see $LOGDIR/$repo.log)"
    return
  fi
  echo "$out"

  local changes
  changes=$(grep -E '^ *(Updating|Adding|Removing|Downgrading) [^ ]+ v' <<<"$out" || true)
  if grep -q Downgrading <<<"$changes"; then
    result fail "would downgrade: $(grep Downgrading <<<"$changes" | awk '{print $2" "$3"->"$5}' | paste -sd, - | sed 's/,/, /g')"
    return
  fi
  if [[ -z $changes ]] || { ((!DRY)) && git diff --quiet -- Cargo.lock; }; then
    result skip "already up to date"
    return
  fi

  local n
  n=$(wc -l <<<"$changes" | tr -d ' ')
  if ((DRY)); then
    result ok "$n crate(s) would change"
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
  )

  git switch --quiet -C "$branch"
  git add Cargo.lock
  if [[ -d changelog.d ]]; then
    local frag="changelog.d/unreleased/internal/cargo-update-$DATE.md"
    mkdir -p "${frag%/*}"
    printf -- '- **Cargo dependencies updated.** `cargo update` moves %s crate(s) to their newest releases: %s.\n' \
      "$n" "$(awk '$1 != "Removing" { print "`" $2 "`" }' <<<"$changes" | paste -sd, - | sed 's/,/, /g')" >"$frag"
    git add "$frag"
  fi
  run git commit --quiet -m "Update Cargo dependencies"

  local title="Update Cargo dependencies ($DATE)" body=$table
  run git push --quiet -u origin "HEAD:$branch" || { result fail "git push failed"; return; }

  local url
  url=$(gh pr create -R "$gh_repo" --base "${base#origin/}" --head "$branch" \
    --title "$title" --body "$body") \
    || { result fail "pushed $branch but gh pr create failed"; return; }

  local note="$n crates" required
  if ((MERGE)); then
    required=$(gh api "repos/$gh_repo/rules/branches/${base#origin/}" \
      --jq 'map(select(.type == "required_status_checks")) | length' 2>/dev/null) || required=0
    if [[ $required == 0 ]]; then
      note+="; land.sh merges it"
    elif ! gh pr merge -R "$gh_repo" "$url" --squash --auto >/dev/null 2>&1; then
      note+="; auto-merge unavailable"
    fi
  fi
  result ok "$url $DIM($note)$R"
}
export -f bump_one slug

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
