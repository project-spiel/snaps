#!/usr/bin/env python3
#
# Speak test phrases with piper voices through the spiel-enabled orca snap,
# installing each voice's snap component on demand first. This is the script
# the workshops' speak action runs (.workshop/), e.g.:
#
#   workshop run silent speak                                # every voice
#   workshop run silent speak en_GB-alan-medium              # one voice
#   workshop run silent speak en_GB-alan-medium fr_FR-siwis-medium
#
# Voice identifiers are the catalog IDs as shown by `orca-spiel.spiel -V`
# (<locale with _>-<name>, e.g. en_GB-alan-medium). Multi-speaker models list
# one identifier per speaker with a "#<speaker>" suffix (e.g.
# sr_RS-serbski_institut-medium#1): a plain catalog ID synthesizes the
# model's first speaker, while still requiring every declared speaker to be
# listed; a suffixed ID speaks just that one. With none given, the
# PIPER_VOICES environment variable's voices are spoken if it is set, and
# otherwise every voice in speech-provider-piper/voices.yaml. The snaps must
# already be installed and connected (the test action does that), and
# components must have been built into output/snaps (make build).
#
# Verifies each requested voice in the D-Bus request, and can also validate
# captured audio when SPEECH_CAPTURE_AUDIO=1.

import os
import shlex
import sys
from pathlib import Path

import yaml

if __package__:
    from .speech_check import run_voice_check
else:
    from speech_check import run_voice_check

VOICES_YAML = os.path.join("speech-provider-piper", "voices.yaml")


def main(argv):
    os.chdir(
        os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")
    )
    snap_output_dir = Path(os.environ.get("SNAP_OUTPUT_DIR", "output/snaps"))
    capture_audio = os.environ.get("SPEECH_CAPTURE_AUDIO") == "1"

    with open(VOICES_YAML) as file:
        catalog = yaml.safe_load(file)
    # Every voice identifier defined in the catalog.
    voices = [
        f"{locale.replace('-', '_')}-{voice}"
        for locale, locale_catalog in catalog.items()
        for voice in locale_catalog["voices"]
    ]

    # PIPER_VOICES selects the default subset, e.g. via
    # `workshop run --env PIPER_VOICES=... <workshop> test|speak`.
    requested = argv[1:] or shlex.split(os.environ.get("PIPER_VOICES", "")) or voices
    for voice in requested:
        base, separator, suffix = voice.partition("#")
        # "#<speaker>" selects one speaker of a multi-speaker model; the
        # speaker index itself is validated against the provider later.
        if base not in voices or (separator and not suffix.isdigit()):
            print(
                f"unknown voice '{voice}'; valid voices:\n" + "\n".join(voices)
                + "\n(multi-speaker models also accept \"#<speaker>\" suffixes,"
                ' e.g. sr_RS-serbski_institut-medium#1)',
                file=sys.stderr,
            )
            return 1

    for voice in requested:
        status = run_voice_check(voice, capture_audio, snap_output_dir)
        if status:
            return status

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
