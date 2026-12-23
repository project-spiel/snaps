#!/bin/bash
#
# Downloads every Piper voice model and its config, installs the voices'
# component hooks, and validates that each config's phonemizer is one
# speech-provider-piper can synthesize with. Invoked once by the voice
# part's override-build (see generate_snapcraft.py), so a voice needing an
# unsupported phonemizer fails the build instead of being packaged.
#
# The voice list is read from the VOICES environment variable, one
# "<voice-dir> <base-url>" pair per line:

set -euo pipefail

# Create each voice directory and install its component hooks.
printf '%s' "$VOICES" |
  while read -r voice_dir base_url; do
    mkdir -p "$CRAFT_PART_INSTALL/$voice_dir/meta/hooks"
    cp -a "$CRAFT_PART_SRC/meta/hooks"/install \
      "$CRAFT_PART_SRC/meta/hooks"/post-refresh \
      "$CRAFT_PART_SRC/meta/hooks"/remove \
      "$CRAFT_PART_INSTALL/$voice_dir/meta/hooks/"
  done

# Download every model and config with one parallel curl: the voice list
# is turned into curl arguments, one "-o <file> <url>" pair per downloaded
# file. -Z downloads in parallel instead of one by one; -sS keeps the
# progress meter out of the build log (craft-parts runs the script on a
# pty) while -S still surfaces errors. Each completed transfer is logged
# as "(n/total) fetched <file> (<bytes> bytes)", in completion order.
# stdbuf line-buffers curl's stdout: write-out on a pipe is fully
# buffered otherwise, so the log lines arrive in bursts instead of as
# the downloads complete.
total=$(( $(printf '%s' "$VOICES" | wc -l) * 2 ))
downloaded=0
printf '%s' "$VOICES" |
  while read -r voice_dir base_url; do
    onnx_file="$(basename "$voice_dir").onnx"
    printf '%s\n' \
      -o "$CRAFT_PART_INSTALL/$voice_dir/$onnx_file" \
      "$base_url/$onnx_file" \
      -o "$CRAFT_PART_INSTALL/$voice_dir/$onnx_file.json" \
      "$base_url/$onnx_file.json"
  done |
  xargs -r stdbuf -oL curl -sS -Z -L --fail --retry 3 \
    --write-out '%{url} %{size_download}\n' |
  while read -r url size; do
    downloaded=$((downloaded + 1))
    echo "($downloaded/$total) fetched ${url##*/} ($size bytes)"
  done

# The provider's phonemizer backend (sonata-piper) only implements the
# "espeak" phoneme type (Arabic's tashkeel is applied internally). A voice
# config requesting another phonemizer would be synthesized with a G2P the
# model was not trained on, so fail the build instead of packaging broken
# audio.
printf '%s' "$VOICES" |
  while read -r voice_dir base_url; do
    onnx_file="$(basename "$voice_dir").onnx"
    phonemizer="$(jq -r '.phoneme_type // "espeak"' \
      "$CRAFT_PART_INSTALL/$voice_dir/$onnx_file.json")"
    if [ "$phonemizer" != "espeak" ]; then
      echo "Error: $onnx_file needs the '$phonemizer' phonemizer, but speech-provider-piper only implements 'espeak'; see voices.yaml." >&2
      exit 1
    fi
  done
