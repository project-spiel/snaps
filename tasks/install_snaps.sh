#!/usr/bin/env bash
#
# Installs built snaps from the output directory; the silent workshop's
# install action runs this:
#
#   workshop run silent install                              # every snap
#   workshop run silent install orca-spiel speech-provider-piper
#
# Snap names are the directories containing a snapcraft.yaml file, as
# discovered by tasks/discover_snaps.sh. The snaps must have been built into
# the output directory first (make build). orca-spiel
# and spiel-it install with --devmode; speech providers need snapd's
# user-daemons feature flag, enabled here on first use. Voice components are
# not installed here; the speak action installs the one it speaks with on
# demand.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

SNAP_OUTPUT_DIR=${SNAP_OUTPUT_DIR:-output/snaps}

mapfile -t known < <(find . -maxdepth 2 -type f -name snapcraft.yaml -printf '%h\n' | sed 's#^\./##' | sort -u)

snaps=("$@")
if [[ ${#snaps[@]} -eq 0 ]]; then
	snaps=("${known[@]}")
fi
for snap in "${snaps[@]}"; do
	[[ -f "$snap/snapcraft.yaml" ]] || {
		echo "$0: no snap project '$snap'; known snaps: ${known[*]}" >&2
		exit 1
	}
done

user_daemons=false
for snap in "${snaps[@]}"; do
	shopt -s nullglob
	files=("$SNAP_OUTPUT_DIR"/"$snap"_*.snap)
	shopt -u nullglob
	if [[ ${#files[@]} -eq 0 ]]; then
		echo "$0: no $snap snap in $SNAP_OUTPUT_DIR, build it first: make $snap-snap" >&2
		exit 1
	fi

	# Speech providers run their services as user daemons.
	if [[ $snap == speech-provider-* ]] && ! $user_daemons; then
		sudo snap set system experimental.user-daemons=true
		user_daemons=true
	fi

	if [[ $snap == orca-spiel || $snap == spiel-it ]]; then
		set -x
		sudo snap install --devmode --dangerous "${files[@]}"
	else
		set -x
		sudo snap install --dangerous "${files[@]}"
	fi
	{ set +x; } 2>/dev/null
done
