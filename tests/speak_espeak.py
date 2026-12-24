#!/usr/bin/env python3
"""Verify that eSpeak receives the requested voice and produces audio."""

import argparse
import os
import sys

if __package__:
    from .speech_check import (
        ESPEAK_PROVIDER,
        Provider,
        SpeechCheck,
        run_provider_check,
    )
else:
    from speech_check import (
        ESPEAK_PROVIDER,
        Provider,
        SpeechCheck,
        run_provider_check,
    )

TEST_PHRASE = "Hello, world!"
DEFAULT_VOICE = "Alex"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", default=os.environ.get("ESPEAK_VOICE", DEFAULT_VOICE))
    args = parser.parse_args(argv)
    capture_audio = os.environ.get("SPEECH_CAPTURE_AUDIO") == "1"
    provider = Provider(ESPEAK_PROVIDER)

    return run_provider_check(
        "eSpeak",
        args.voice,
        lambda: [
            (
                args.voice,
                SpeechCheck(provider, args.voice, TEST_PHRASE, capture_audio).run(),
            )
        ],
    )


if __name__ == "__main__":
    sys.exit(main())
