#!/bin/bash
#
# Downloads every Piper voice model and its config from
# https://huggingface.co/rhasspy/piper-voices with the hf CLI, installs the
# voices' component hooks, and validates that each config's phonemizer is
# one speech-provider-piper can synthesize with. Invoked once by the voice
# part's override-build (see generate_snapcraft.py), so a voice needing an
# unsupported phonemizer fails the build instead of being packaged.
#
# Usage: fetch_voices.sh
#
# The voice list is read from the VOICES environment variable, one
# "<voice-dir> <voice-path>" pair per line:
#
# <voice-dir>   directory the voice files are placed in, relative to
#               $CRAFT_PART_INSTALL; its basename is the piper voice ID
#               (e.g. ko_KR-kss-medium) and names the .onnx file
# <voice-path>  path of the voice's quality directory in the piper-voices
#               repo (e.g. ko/ko_KR/kss/medium)
#
# The component hooks (install, post-refresh, remove) are taken from
# $CRAFT_PART_SRC/meta/hooks.
set -euo pipefail

piper_repo="rhasspy/piper-voices"
download_dir="$CRAFT_PART_BUILD/hf-download"

# Create each voice directory and install its component hooks.
printf '%s' "$VOICES" |
  while read -r voice_dir voice_path; do
    mkdir -p "$CRAFT_PART_INSTALL/$voice_dir/meta/hooks"
    cp -a "$CRAFT_PART_SRC/meta/hooks"/install \
      "$CRAFT_PART_SRC/meta/hooks"/post-refresh \
      "$CRAFT_PART_SRC/meta/hooks"/remove \
      "$CRAFT_PART_INSTALL/$voice_dir/meta/hooks/"
  done

# Download every model and config with one hf download: the voice list is
# turned into hf arguments, one repo path per downloaded file. The files
# land under the download dir with their repo paths (plus .cache resume
# metadata); they are moved into the voice directories below, so nothing
# of the download layout reaches the part install dir.
printf '%s' "$VOICES" |
  while read -r voice_dir voice_path; do
    onnx_file="$(basename "$voice_dir").onnx"
    printf '%s\n' "$voice_path/$onnx_file" "$voice_path/$onnx_file.json"
  done |
  xargs -r hf download "$piper_repo" --repo-type model \
    --local-dir "$download_dir"

# Move each downloaded pair into its voice directory. The provider's
# phonemizer backend (sonata-piper) only implements the "espeak" phoneme
# type (Arabic's tashkeel is applied internally). A voice config
# requesting another phonemizer would be synthesized with a G2P the model
# was not trained on, so fail the build instead of packaging broken audio.
printf '%s' "$VOICES" |
  while read -r voice_dir voice_path; do
    onnx_file="$(basename "$voice_dir").onnx"
    mv "$download_dir/$voice_path/$onnx_file" \
      "$download_dir/$voice_path/$onnx_file.json" \
      "$CRAFT_PART_INSTALL/$voice_dir/"
    phonemizer="$(jq -r '.phoneme_type // "espeak"' \
      "$CRAFT_PART_INSTALL/$voice_dir/$onnx_file.json")"
    if [ "$phonemizer" != "espeak" ]; then
      echo "Error: $onnx_file needs the '$phonemizer' phonemizer, but speech-provider-piper only implements 'espeak'; see voices.yaml." >&2
      exit 1
    fi
  done
