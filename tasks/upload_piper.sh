#!/usr/bin/env bash
#
# Uploads the speech-provider-piper snap and its voice components to the
# Snap Store; the silent workshop's upload action runs this:
#
#   workshop run silent upload
#
# The set of components to pass via --component is determined automatically
# from the components section of speech-provider-piper/snapcraft.yaml; each
# one's .comp file is looked up by name in the output directory where the
# snap was built (SNAP_OUTPUT_DIR, default output/snaps).
#
# Refuses to upload with a stale manifest: the committed manifest is checked
# against the current voices.yaml first, so regenerate it and commit if that
# fails.
#
# Needs Snap Store credentials inside the workshop (its home is separate
# from the host's): run `snapcraft login` once in a `workshop shell`, or
# export a login on the host and pass it through, e.g.
#   workshop run --env SNAPCRAFT_STORE_CREDENTIALS="$(cat login.cfg)" silent upload

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

SNAP_OUTPUT_DIR=${SNAP_OUTPUT_DIR:-output/snaps}
snap_name=speech-provider-piper
manifest=$snap_name/snapcraft.yaml

# Publishing a manifest that doesn't match the voice catalog would put the
# wrong voices in the store, so verify it like CI does before uploading.
if ! tasks/check_piper_manifest.sh; then
	echo "$0: the committed $manifest is out of date with speech-provider-piper/voices.yaml; regenerate it (./speech-provider-piper/generate_snapcraft.sh) and commit" >&2
	exit 1
fi

shopt -s nullglob
snaps=("$SNAP_OUTPUT_DIR"/"$snap_name"_*.snap)
shopt -u nullglob
if [[ ${#snaps[@]} -eq 0 ]]; then
	echo "$0: no $snap_name snap in $SNAP_OUTPUT_DIR, run: make $snap_name-snap" >&2
	exit 1
fi
snap=${snaps[0]}

mapfile -t names < <(yq -r '.components | keys_unsorted[]' "$manifest")
if [[ ${#names[@]} -eq 0 ]]; then
	echo "$0: no components declared in $manifest" >&2
	exit 1
fi

args=()
for name in "${names[@]}"; do
	shopt -s nullglob
	comps=("$SNAP_OUTPUT_DIR"/"$snap_name"+"$name"_*.comp)
	shopt -u nullglob
	if [[ ${#comps[@]} -eq 0 ]]; then
		echo "$0: no .comp file for component '$name' in $SNAP_OUTPUT_DIR, run: make $snap_name-snap" >&2
		exit 1
	fi
	args+=(--component "$name=${comps[0]}")
done

set -x
snapcraft upload "$snap" "${args[@]}"
