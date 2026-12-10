#!/bin/bash
#
# Exercises the Piper voice component lifecycle in a workshop:
#   * the parent snap creates the shared voices directory with no voices
#     installed, so the provider can start with an empty voice list;
#   * installing a voice component links it into that directory;
#   * removing one of several voices leaves the others alone;
#   * removing the final voice removes its link but leaves the directory.
# Component refresh is covered by the hook-level tests.
#
# Runs after tasks/install_snaps.sh speech-provider-piper, and before the
# speech checks (which install the components they need on demand).
#
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

SNAP_NAME=speech-provider-piper
SNAP_OUTPUT_DIR=${SNAP_OUTPUT_DIR:-output/snaps}
VOICES_DIR=/var/snap/speech-provider-piper/current/voices
# component name:voice ID pairs
TEST_VOICES=(
  voices-en-us-amy-medium:en_US-amy-medium
  voices-en-us-lessac-medium:en_US-lessac-medium
)

fail() {
  echo "piper component lifecycle: $*" >&2
  exit 1
}

component_is_installed() {
  snap components "$SNAP_NAME" \
    | awk -v component="$SNAP_NAME+$1" '$1 == component && $2 == "installed" { found=1 }
      END { exit !found }'
}

install_component() {
  local component=$1
  local files=("$SNAP_OUTPUT_DIR/$SNAP_NAME+$component"_*.comp)
  if [[ ${#files[@]} -ne 1 || ! -f ${files[0]} ]]; then
    fail "expected one component file for $component in $SNAP_OUTPUT_DIR"
  fi
  sudo snap install --dangerous "${files[0]}"
  component_is_installed "$component" \
    || fail "$component is not installed"
}

remove_component() {
  sudo snap remove "$SNAP_NAME+$1"
}

assert_voice_link() {
  local voice=$1
  [[ -L $VOICES_DIR/$voice ]] \
    || fail "$VOICES_DIR/$voice is not a symlink"
}

assert_no_voice_link() {
  local voice=$1
  [[ ! -e $VOICES_DIR/$voice && ! -L $VOICES_DIR/$voice ]] \
    || fail "$VOICES_DIR/$voice should not exist"
}

assert_voices_dir_empty() {
  [[ -d $VOICES_DIR ]] || fail "$VOICES_DIR does not exist"
  [[ -z $(find "$VOICES_DIR" -mindepth 1 -maxdepth 1 -print -quit) ]] \
    || fail "$VOICES_DIR is not empty"
}

assert_no_piper_voices() {
  # The provider must start and report an empty voice list, not fail because
  # the voices directory is missing. orca-spiel may not be installed when this
  # script is run on its own.
  if ! command -v orca-spiel.spiel >/dev/null 2>&1; then
    return 0
  fi
  local voices
  voices=$(orca-spiel.spiel -p ai.piper.Speech.Provider -V) \
    || fail "could not list Piper voices with no components installed"
  if grep -q 'ai.piper.Speech.Provider' <<<"$voices"; then
    fail "Piper listed voices with no components installed"
  fi
}

# Start from the zero-voice state regardless of how this script is invoked.
while read -r component; do
  [[ -n $component ]] || continue
  sudo snap remove "$component"
done < <(
  snap components "$SNAP_NAME" \
    | awk '$2 == "installed" { print $1 }'
)

# The parent snap's install hook must have created the shared directory.
assert_voices_dir_empty
assert_no_piper_voices

for entry in "${TEST_VOICES[@]}"; do
  component=${entry%%:*}
  voice=${entry#*:}
  install_component "$component"
  assert_voice_link "$voice"
done

first_component=${TEST_VOICES[0]%%:*}
first_voice=${TEST_VOICES[0]#*:}
remove_component "$first_component"
assert_no_voice_link "$first_voice"
for entry in "${TEST_VOICES[@]:1}"; do
  assert_voice_link "${entry#*:}"
done

for entry in "${TEST_VOICES[@]:1}"; do
  remove_component "${entry%%:*}"
  assert_no_voice_link "${entry#*:}"
done
assert_voices_dir_empty
assert_no_piper_voices

echo "Piper component lifecycle checks passed"
