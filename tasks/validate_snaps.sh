#!/bin/bash -x
#
# Validates the spiel snaps and their slots/plugs: installs them, connects
# their interfaces, and speaks test phrases.
# Runs inside one of the project's Canonical Workshops (see .workshop/),
# which provide a clean, preconfigured environment: snapd, the base snaps,
# build tools, and the workshop user's session are set up once by the SDK's
# setup-base hook (.workshop/spiel-snaps/hooks/setup-base), and Workshop
# reuses that state on every test run. Reset to it with: workshop restore
#
#   workshop run silent test        plays to a local PulseAudio null sink,
#                                   so no host audio hardware or session
#                                   is needed; this is what CI runs
#   workshop run audible test   same test, but audible: speech plays
#                                   through the host's PulseAudio, which
#                                   the audible workshop tunnels in
#
# Assumes that the orca-spiel, speech-provider-piper (with its voice
# components), and speech-provider-espeak snaps have been built and are
# available in the output/snaps directory, e.g. via:
#   make SNAPS="speech-provider-piper speech-provider-espeak orca-spiel" build
#
# 1. Make sure snapd is up; it is socket-activated and may still be
#    starting right after the workshop itself has (re)started.
# 2. Make sure a PulseAudio server is reachable at <user runtime
#    dir>/pulse/native, the path the snaps' PULSE_SERVER expects: either
#    the audible workshop's tunneled host server (--host-audio), or a
#    local null-sink daemon started here.
# 3. Install the orca and speech-provider snaps, connect their slots and
#    plugs, and verify speech requests and audio.
#
set -euo pipefail

HOST_AUDIO=false
if [ "${1:-}" = "--host-audio" ]; then
  HOST_AUDIO=true
elif [ -n "${1:-}" ]; then
  echo "usage: $0 [--host-audio]" >&2
  exit 2
fi

command -v workshopctl >/dev/null 2>&1 || {
  echo "This test must run inside one of the project's workshops; use: workshop run silent|audible test" >&2
  exit 1
}

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
cd "$SCRIPT_DIR/.."

# Environment needed for spiel to find the dbus and pulseaudio sockets (the
# same variables the setup-base hook exports in /etc/profile.d; repeated
# here so the test also works from shells that didn't source it).
USER_RUNTIME_DIR=/run/user/$(id -u)
export XDG_RUNTIME_DIR="$USER_RUNTIME_DIR/snap.orca-spiel"
export DBUS_SESSION_BUS_ADDRESS="unix:path=$USER_RUNTIME_DIR/bus"

pactl_user() {
  XDG_RUNTIME_DIR="$USER_RUNTIME_DIR" pactl "$@"
}

# Wait for snapd, retrying instead of failing the whole test run.
tries=0
until snap changes >/dev/null 2>&1; do
  tries=$((tries + 1))
  if [ "$tries" -ge 30 ]; then
    echo "Timed out waiting for snapd to become ready" >&2
    exit 1
  fi
  sleep 1
done

# Make sure a PulseAudio server is reachable where the snaps will look for
# it. pactl connects a full client, so this proves the path the snaps will
# take actually works.
if [ "$HOST_AUDIO" = true ]; then
  # The audible workshop tunnels the host's pulse server in; its socket
  # needs a one-time setup (see the README's Testing section).
  if ! pactl_user info >/dev/null 2>&1; then
    echo "No reachable PulseAudio server at $USER_RUNTIME_DIR/pulse/native" >&2
    echo "(the audible workshop's pulse tunnel isn't set up; see the README's Testing section, or run the test in the silent workshop)" >&2
    exit 1
  fi
else
  # Use a local null sink so CI does not need host audio hardware. The Pulse
  # server may survive a Workshop restart without retaining this sink.
  if ! pactl_user info >/dev/null 2>&1; then
    XDG_RUNTIME_DIR="$USER_RUNTIME_DIR" pulseaudio --daemonize --exit-idle-time=-1 \
      -n \
      --load='module-null-sink sink_name=spiel-test sink_properties=device.description="spiel-test"' \
      --load='module-native-protocol-unix'
  fi
  if ! pactl_user list short sinks \
    | awk '$2 == "spiel-test" { found = 1 } END { exit !found }'; then
    pactl_user load-module module-null-sink \
      sink_name=spiel-test sink_properties=device.description=spiel-test
  fi
fi

SNAP_NAMES=(speech-provider-piper speech-provider-espeak orca-spiel)

# Uninstall any previous copies of the test snaps: reinstalling a local
# component with unchanged content over its existing revision fails in
# snapd. `snap remove` also leaks the seccomp profiles of the snaps'
# component hooks, and snapd intermittently fails to regenerate the
# stale profiles on reinstall, so clear them out too and give every run
# the same fresh-install state that the old test got by restoring the
# container snapshot.
for snap_name in "${SNAP_NAMES[@]}"; do
  sudo snap remove --purge "$snap_name" 2>/dev/null || true
  sudo find /var/lib/snapd/seccomp/bpf -maxdepth 1 -type f \
    \( -name "snap.$snap_name.*" -o -name "snap.$snap_name+*" \) \
    -delete 2>/dev/null || true
done

# Install the snaps; the install action enables the user-daemons feature
# flag the speech providers need and installs orca-spiel in devmode. Then
# connect both providers to orca, and speak with every Piper voice plus
# eSpeak's selected voice (PIPER_VOICES selects the Piper subset).
export SPEECH_CAPTURE_AUDIO=0
if [ "$HOST_AUDIO" = false ]; then
  export SPEECH_CAPTURE_AUDIO=1
fi

tasks/install_snaps.sh "${SNAP_NAMES[@]}"

# Verify voice component install/remove behavior before the speech
# checks install the components they need on demand.
tasks/test_piper_component_lifecycle.sh

sudo snap connect orca-spiel:speech-provider-piper speech-provider-piper:speech-provider
sudo snap connect orca-spiel:speech-provider-espeak speech-provider-espeak:speech-provider
python3 -m tasks.check_speech piper
python3 -m tasks.check_speech espeak
