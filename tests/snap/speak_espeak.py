#!/usr/bin/env python3
"""Verify that eSpeak receives the requested voice and produces audio."""

import argparse
import os
import sys

if __package__:
    from .speech_check import ESPEAK_PROVIDER, run_provider_check, verify_speech
else:
    from speech_check import ESPEAK_PROVIDER, run_provider_check, verify_speech

TEST_PHRASE = "Hello, world!"
DEFAULT_VOICE = "Alex"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", default=os.environ.get("ESPEAK_VOICE", DEFAULT_VOICE))
    capture = parser.add_mutually_exclusive_group()
    capture.add_argument("--capture-audio", action="store_true")
    capture.add_argument(
        "--playback-only",
        action="store_true",
        help="never record audio, even if ESPEAK_CAPTURE_AUDIO=1",
    )
    args = parser.parse_args(argv)
    if not args.playback_only and os.environ.get("ESPEAK_CAPTURE_AUDIO") == "1":
        args.capture_audio = True

    return run_provider_check(
        "eSpeak",
        args.voice,
        lambda: [
            (
                args.voice,
                verify_speech(
                    ESPEAK_PROVIDER, args.voice, TEST_PHRASE, args.capture_audio
                ),
            )
        ],
    )


if __name__ == "__main__":
    sys.exit(main())
