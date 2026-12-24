#!/usr/bin/env python3
"""Speak test phrases through the spiel-enabled orca snap, verifying what the
speech providers received.

This is the script the workshops' speak actions run (.workshop/):

  workshop run silent speak                                # every Piper voice
  workshop run silent speak en_GB-alan-medium              # one Piper voice
  workshop run silent speak en_GB-alan-medium fr_FR-siwis-medium
  workshop run silent speak-espeak                         # eSpeak's Alex voice

`piper` speaks the given catalog voice identifiers (as shown by
`orca-spiel.spiel -V`: <locale with _>-<name>, e.g. en_GB-alan-medium), or,
with none given, the PIPER_VOICES environment variable's voices if it is
set, and otherwise every voice in speech-provider-piper/voices.yaml. Each
voice's snap component is installed on demand first. Multi-speaker models
list one identifier per speaker with a "#<speaker>" suffix (e.g.
sr_RS-serbski_institut-medium#1): a plain catalog ID synthesizes the model's
first speaker, while still requiring every declared speaker to be listed; a
suffixed ID speaks just that one.

`espeak` verifies the eSpeak provider with its --voice (default
$ESPEAK_VOICE, then Alex).

The snaps must already be installed and connected (the test action does
that), and Piper voice components must have been built into output/snaps
(make build). Verifies each requested voice in the D-Bus request, and can
also validate captured audio when SPEECH_CAPTURE_AUDIO=1.
"""

import argparse
import os
import shlex
import sys
from pathlib import Path

import yaml

from tests.speech_check import EspeakProvider, PiperProvider, SpeechCheck

ESPEAK_PHRASE = "Hello, world!"
DEFAULT_ESPEAK_VOICE = "Alex"
VOICES_YAML = Path("speech-provider-piper") / "voices.yaml"


def catalog_voices() -> list[str]:
    """Every voice identifier defined in the catalog."""
    with open(VOICES_YAML) as file:
        catalog = yaml.safe_load(file)
    return [
        f"{locale.replace('-', '_')}-{voice}"
        for locale, locale_catalog in catalog.items()
        for voice in locale_catalog["voices"]
    ]


def check_piper_voices(
    requested: list[str], capture_audio: bool, snap_output_dir: Path
) -> int:
    voices = catalog_voices()
    # PIPER_VOICES selects the default subset, e.g. via
    # `workshop run --env PIPER_VOICES=... <workshop> test|speak`.
    requested = requested or shlex.split(os.environ.get("PIPER_VOICES", "")) or voices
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

    provider = PiperProvider()
    for voice in requested:
        status = SpeechCheck.check_voice(
            provider, voice, capture_audio, snap_output_dir
        )
        if status:
            return status
    return 0


def check_espeak(voice: str, capture_audio: bool) -> int:
    provider = EspeakProvider()
    return SpeechCheck.check_voice(
        provider, voice, capture_audio, phrase=ESPEAK_PHRASE
    )


def main(argv: list[str] | None = None) -> int:
    os.chdir(Path(__file__).resolve().parent.parent)

    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="provider", required=True)

    piper = commands.add_parser(
        "piper", help="speak Piper catalog voices, installing components on demand"
    )
    piper.add_argument(
        "voices",
        nargs="*",
        help="voice identifiers; default: $PIPER_VOICES, then every voice in "
        "speech-provider-piper/voices.yaml",
    )

    espeak = commands.add_parser("espeak", help="verify the eSpeak provider")
    espeak.add_argument(
        "--voice",
        default=os.environ.get("ESPEAK_VOICE", DEFAULT_ESPEAK_VOICE),
        help="eSpeak voice; default: $ESPEAK_VOICE, then Alex",
    )

    args = parser.parse_args(argv)
    capture_audio = os.environ.get("SPEECH_CAPTURE_AUDIO") == "1"

    if args.provider == "piper":
        return check_piper_voices(
            args.voices, capture_audio, Path(os.environ.get("SNAP_OUTPUT_DIR", "output/snaps"))
        )
    return check_espeak(args.voice, capture_audio)


if __name__ == "__main__":
    sys.exit(main())
