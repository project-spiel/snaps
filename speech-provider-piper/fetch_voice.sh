#!/bin/bash
#
# Downloads one Piper voice model and its config, installs the voice's
# component hooks, and validates that the config's phonemizer is one
# speech-provider-piper can synthesize with. Invoked once per voice listed
# in voices.yaml by the voice part's override-build (see
# generate_snapcraft.py), so a voice needing an unsupported phonemizer
# fails the build instead of being packaged.
#
# Usage: fetch_voice.sh <voice-dir> <hooks-dir> <base-url>
#
# <voice-dir>  directory the voice files are downloaded into; its basename
#              is the piper voice ID (e.g. ko_KR-kss-medium) and names the
#              .onnx file
# <hooks-dir>  directory with the component hooks (install, post-refresh,
#              remove) to copy into <voice-dir>/meta/hooks
# <base-url>   URL of the voice's quality directory on
#              https://huggingface.co/rhasspy/piper-voices
set -euo pipefail

voice_dir="$1"
hooks_dir="$2"
base_url="$3"

onnx_file="$(basename "$voice_dir").onnx"

mkdir -p "$voice_dir/meta/hooks"
cp -a "$hooks_dir"/install "$hooks_dir"/post-refresh "$hooks_dir"/remove \
  "$voice_dir/meta/hooks/"

curl -L --fail --retry 3 -o "$voice_dir/$onnx_file" "$base_url/$onnx_file"
curl -L --fail --retry 3 \
  -o "$voice_dir/$onnx_file.json" "$base_url/$onnx_file.json"

# The provider's phonemizer backend (sonata-piper) only implements the
# "espeak" phoneme type (Arabic's tashkeel is applied internally). A voice
# config requesting another phonemizer would be synthesized with a G2P the
# model was not trained on, so fail the build instead of packaging broken
# audio.
phonemizer="$(jq -r '.phoneme_type // "espeak"' "$voice_dir/$onnx_file.json")"
if [ "$phonemizer" != "espeak" ]; then
  echo "Error: $onnx_file needs the '$phonemizer' phonemizer, but speech-provider-piper only implements 'espeak'; see voices.yaml." >&2
  exit 1
fi
