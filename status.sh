#!/usr/bin/env bash
# Show every PR bump.sh opened on one day, in a single GitHub API request.
#
# Usage: status.sh [DATE], from the workspace directory bump.sh ran in
#   DATE  the bump branch's date, YYYY-MM-DD (default today)
#
# Each line gives the PR's state, its checks, whether auto-merge is on, the
# checks on its merge commit (where a release builds and publishes) and the
# repo's latest release. One GraphQL search covers every repo, so running this
# every few minutes costs next to nothing against GitHub's rate limit, unlike
# `gh run watch`, which polls every three seconds per run.
set -euo pipefail

DATE=${1:-$(date +%Y-%m-%d)}

owners=$(for d in */; do
  if [[ -e $d/.git && -f $d/Cargo.lock ]]; then git -C "$d" remote get-url origin; fi
done | sed -E 's#^.*github\.com[:/]##; s#/.*##' | sort -u | sed 's/^/user:/' | paste -sd' ' -)
if [[ -z $owners ]]; then
  echo "status.sh: no Rust repos in $PWD; run it from the workspace directory" >&2
  exit 1
fi

gh api graphql -f q="is:pr head:cargo-bumps/$DATE $owners" -f query='
  query($q: String!) {
    search(query: $q, type: ISSUE, first: 100) {
      nodes {
        ... on PullRequest {
          number title state url
          repository { name latestRelease { tagName } }
          autoMergeRequest { enabledAt }
          commits(last: 1) { nodes { commit { statusCheckRollup { state } } } }
          mergeCommit { statusCheckRollup { state } }
        }
      }
    }
  }' --jq '
  .data.search.nodes | sort_by(.repository.name)[] | [
    .repository.name,
    .state + (if .autoMergeRequest then "+auto" else "" end),
    "checks:" + (.commits.nodes[0].commit.statusCheckRollup.state // "none"),
    "main:" + (.mergeCommit.statusCheckRollup.state // "-"),
    "latest:" + (.repository.latestRelease.tagName // "-"),
    .title,
    .url
  ] | @tsv' | column -t -s $'\t'
