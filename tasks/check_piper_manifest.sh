#!/usr/bin/env bash
#
# Checks that the committed Piper snap manifest is up to date: runs the
# manifest generator's unit tests, regenerates the manifest from the current
# voices.yaml, and diffs it against the committed
# speech-provider-piper/snapcraft.yaml.
#
# Runs inside one of the project's Canonical Workshops (see .workshop/),
# which provide yq:
#
#   workshop run silent check-manifest
#
# Also works outside a workshop where the jq-based yq is installed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

python3 tasks/test_generate_snapcraft.py

temp_dir="$(mktemp -d)"
trap 'rm -rf "$temp_dir"' EXIT
generated_manifest="$temp_dir/speech-provider-piper-snapcraft.yaml"

speech-provider-piper/generate_snapcraft.sh "$generated_manifest"

diff -u speech-provider-piper/snapcraft.yaml "$generated_manifest"
