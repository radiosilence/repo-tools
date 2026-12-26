#!/usr/bin/env bash
# Merge the bump PRs whose checks have passed, and list the others.
#
# Usage: land.sh [-n] [OWNER]
#   -n, --dry-run  list them; merge nothing
#   OWNER          whose repositories to look in (default: the logged-in user)
#
# Branches from forks are ignored: anyone can name one cargo-bumps/.
set -euo pipefail

DRY=0
[[ ${1:-} == -n || ${1:-} == --dry-run ]] && DRY=1 && shift
OWNER=${1:-$(gh api user --jq .login)}

prs=$(gh api graphql -f q="is:pr is:open user:$OWNER author:$OWNER in:title \"Update Cargo dependencies\"" -f query='
  query($q: String!) {
    search(query: $q, type: ISSUE, first: 100) {
      nodes {
        ... on PullRequest {
          url headRefName headRefOid isCrossRepository isDraft mergeable
          commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
        }
      }
    }
  }' --jq '.data.search.nodes[]
    | select((.isCrossRepository or .isDraft | not) and (.headRefName | startswith("cargo-bumps/")))
    | [.url, .headRefOid, .mergeable, (.commits.nodes[0].commit.statusCheckRollup.state // "NONE")] | @tsv')
[[ -n $prs ]] || { echo "no open bump PRs"; exit 0; }

failed=0
while IFS=$'\t' read -r url head mergeable checks; do
  if [[ $checks != SUCCESS || $mergeable == CONFLICTING ]]; then
    echo "left    $url checks:$checks $mergeable"
  elif ((DRY)); then
    echo "would merge $url"
  elif gh pr merge "$url" --squash --match-head-commit "$head"; then
    echo "merged  $url"
  else
    echo "failed  $url"
    failed=1
  fi
done <<<"$prs"
exit "$failed"
