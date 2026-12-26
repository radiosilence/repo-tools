#!/usr/bin/env bash
# Start a patch release in each named repository that has something to release.
#
# Usage: release.sh [-n] REPO...
#   -n, --dry-run  say what would be released; start nothing
#   REPO           a repository of the logged-in user with a release.yml
#
# One is released only when its latest push to main passed CI and it has
# changelog fragments waiting. Its own release.yml opens the release PR.
set -euo pipefail

DRY=0
[[ ${1:-} == -n || ${1:-} == --dry-run ]] && DRY=1 && shift
(($#)) || { sed -n '4,6s/^# \{0,1\}//p' "$0" >&2; exit 2; }
OWNER=$(gh api user --jq .login)

for name; do
  repo=$OWNER/$name
  head=$(gh api "repos/$repo/commits/main" --jq .sha)
  ci=$(gh run list -R "$repo" --branch main --event push --commit "$head" --limit 20 \
    --json workflowName,status,conclusion \
    -q '[.[] | select(.workflowName | startswith("CI"))][0] | if . == null then "none" elif .status == "completed" then .conclusion else .status end')
  waiting=$(gh api "repos/$repo/git/trees/main?recursive=1" \
    --jq '[.tree[].path | select(test("^changelog\\.d/unreleased/.*\\.md$"))] | length')
  if [[ $ci != success ]]; then
    echo "skip     $name: main is $ci"
  elif [[ $waiting == 0 ]]; then
    echo "skip     $name: nothing unreleased"
  elif ((DRY)); then
    echo "would release $name ($waiting changelog entries)"
  else
    gh workflow run release.yml -R "$repo" -f bump=patch
    echo "started  $name"
  fi
done
