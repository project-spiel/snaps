#!/usr/bin/env bash
#
# Discovers this repo's snap projects: the directories containing a
# snapcraft.yaml, printed as a single-line JSON array of {snap_dir, snap_name}
# objects on stdout; everything else goes to stderr, so the JSON can be
# captured with command substitution. CI runs it as the silent workshop's
# discover-snaps action to define the workflow's build matrix; the other
# tasks' scripts discover the same set for their default arguments.
#
#   workshop run ci discover-snaps
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

mapfile -t dirs < <(find . -name snapcraft.yaml -not -path './.git/*' -printf '%h\n' | sed 's#^\./##' | sort -u)

if [[ ${#dirs[@]} -eq 0 ]]; then
  echo 'No snapcraft.yaml files found.' >&2
  exit 1
fi

echo 'Discovered snap projects:' >&2
printf ' - %s\n' "${dirs[@]}" >&2

for dir in "${dirs[@]}"; do
  jq -cn --arg snap_dir "$dir" --arg snap_name "$(basename "$dir")" \
    '{snap_dir: $snap_dir, snap_name: $snap_name}'
done | jq -cs .
