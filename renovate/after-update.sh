#!/usr/bin/env bash
# Run by Renovate in the repository, before it commits an update.
#
# Usage: after-update.sh BRANCH CRATES
#   CRATES  comma-separated
#
# In the pull request that holds everything, refreshes the rest of the lockfile.
# In any, fails if a crate ends lower than main has it. Downloads the new crates
# through Socket Firewall, which refuses known malware. If this fails, Renovate
# marks the update failed and does not merge it. Fetching runs no build scripts.
set -euo pipefail

python3 "$(dirname "${BASH_SOURCE[0]}")/refresh.py" "$1"

while IFS= read -r lock; do
  sfw cargo fetch --quiet --locked --manifest-path "$(dirname "$lock")/Cargo.toml"
done < <(git diff --name-only -- '*Cargo.lock')

[[ -d changelog.d ]] || exit 0
# A change to workflows alone is nothing to release.
[[ -n $(git diff --name-only -- '*Cargo.toml' '*Cargo.lock') ]] || exit 0
crates=$(tr ',' '\n' <<<"${2:-}" | sed '/^$/d' | sort -u | sed 's/.*/`&`/' | paste -sd, - | sed 's/,/, /g')
# Named by its content, so the next update does not overwrite an entry that is
# still waiting for a release.
id=$(git diff -- '*Cargo.toml' '*Cargo.lock' | git hash-object --stdin | cut -c1-8)
mkdir -p changelog.d/unreleased/internal
printf -- '- **Cargo dependencies updated.** %s.\n' "${crates:-The crates in the lockfile}" \
  >"changelog.d/unreleased/internal/${1//\//-}-$id.md"
