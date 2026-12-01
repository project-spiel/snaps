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
# Voice identifiers are as shown by `orca-spiel.spiel -V`
# (<locale with _>-<name>, e.g. en_GB-alan-medium); with none given, the
# PIPER_VOICES environment variable's voices are spoken if it is set, and
# otherwise every voice in speech-provider-piper/voices.yaml. The snaps must
# already be installed and connected (the test action does that), and
# components must have been built into output/snaps (make build).
#
# Times each phrase and fails if a voice exits too quickly (<0.1s) to have
# actually spoken anything, which indicates a silent failure (e.g. bad
# voice metadata).

import glob
import os
import shlex
import subprocess
import sys
import time

import yaml

SNAP = "speech-provider-piper"
VOICES_YAML = os.path.join("speech-provider-piper", "voices.yaml")


def component_installed(comp):
    """Whether the voice component `comp` is installed."""
    result = subprocess.run(
        ["snap", "components", SNAP],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
    )
    # Table rows look like "speech-provider-piper+voices-en-us-amy-medium
    # installed standard"; a missing snap errors and prints nothing.
    for line in result.stdout.splitlines():
        fields = line.split()
        if fields[:2] == [f"{SNAP}+{comp}", "installed"]:
            return True
    return False


def main(argv):
    os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
    snap_output_dir = os.environ.get("SNAP_OUTPUT_DIR", "output/snaps")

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
        if voice not in voices:
            print(
                f"unknown voice '{voice}'; valid voices:\n" + "\n".join(voices),
                file=sys.stderr,
            )
            return 1

    for voice in requested:
        comp = "voices-" + voice.lower().replace("_", "-")
        if not component_installed(comp):
            comps = sorted(glob.glob(f"{snap_output_dir}/{SNAP}+{comp}_*.comp"))
            if not comps:
                print(
                    f"no component file for voice {voice} in {snap_output_dir}; "
                    "build it first: make speech-provider-piper-snap",
                    file=sys.stderr,
                )
                return 1
            install = subprocess.run(
                ["sudo", "snap", "install", "--dangerous", *comps]
            )
            if install.returncode:
                return install.returncode

        locale = voice.split("-", 1)[0].replace("_", "-")
        phrase = catalog[locale]["test_phrase"]

        print("+", shlex.join(["orca-spiel.spiel", "-v", voice, phrase]),
              file=sys.stderr)
        start = time.monotonic()
        spoken = subprocess.run(["orca-spiel.spiel", "-v", voice, phrase])
        if spoken.returncode:
            return spoken.returncode
        elapsed = time.monotonic() - start
        if elapsed < 0.1:
            print(
                f"{argv[0]}: voice {voice} exited after only {elapsed:.3f}s, "
                "too fast to have spoken anything",
                file=sys.stderr,
            )
            return 1

    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
