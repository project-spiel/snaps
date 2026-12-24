#!/usr/bin/env bash
#
# Checks the speech tests and that the committed Piper snap manifest is up to
# date with voices.yaml.
#
# Runs inside one of the project's Canonical Workshops (see .workshop/):
#
#   workshop run ci check-manifest
#
# Also works outside a workshop with python3 and the pyyaml module installed.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

python3 -B speech-provider-piper/tests/test_generate_snapcraft.py
python3 -B speech-provider-piper/tests/test_component_hooks.py
python3 -B -m unittest discover -s tests/speech_check/tests
python3 -B -m unittest tests.test_speak_espeak
python3 -B -m unittest tests.test_speak_piper_voices

temp_dir="$(mktemp -d)"
trap 'rm -rf "$temp_dir"' EXIT
generated_manifest="$temp_dir/speech-provider-piper-snapcraft.yaml"

speech-provider-piper/generate_snapcraft.py "$generated_manifest"

diff -u speech-provider-piper/snapcraft.yaml "$generated_manifest"
