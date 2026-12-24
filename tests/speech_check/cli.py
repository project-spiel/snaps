"""Entry points for verifying a provider, a voice, or a whole run."""

import argparse
import os
import signal
import sys
import wave
from collections.abc import Callable
from pathlib import Path

from .check import SpeechCheck
from .providers import PIPER_PROVIDER, Provider, SpeechCheckError
from .recording import AudioStats
from .voice import Voice


ROOT = Path(__file__).resolve().parents[2]


def handle_sigterm(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def verify_voice(
    voice: str, capture_audio: bool, snap_output_dir: Path
) -> list[tuple[str, AudioStats | None]]:
    """Verify one Piper catalog voice and the speaker variant(s) requested."""
    provider = Provider(PIPER_PROVIDER)
    catalog_voice = Voice(voice)
    catalog_voice.ensure_component(snap_output_dir)
    phrase = catalog_voice.phrase
    variants = catalog_voice.check_speaker_listing(provider.listed_voices())
    owner = provider.ensure_running()
    return [
        (
            identifier,
            SpeechCheck(
                provider, identifier, phrase, capture_audio, owner=owner
            ).run(),
        )
        for identifier in variants
    ]


def run_voice_check(voice: str, capture_audio: bool, snap_output_dir: Path) -> int:
    return run_provider_check(
        "Piper",
        voice,
        lambda: verify_voice(voice, capture_audio, snap_output_dir),
    )


def run_provider_check(
    provider_name: str,
    voice: str,
    verification: Callable[[], list[tuple[str, AudioStats | None]]],
) -> int:
    previous_sigterm_handler = signal.signal(signal.SIGTERM, handle_sigterm)
    try:
        try:
            results = verification()
        except (SpeechCheckError, OSError, EOFError, wave.Error) as error:
            print(f"{voice}: {error}", file=sys.stderr)
            return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm_handler)

    for identifier, stats in results:
        if stats is not None:
            print(
                f"{identifier}: verified {provider_name} request and audio "
                f"(RMS {stats.rms:.2f}, peak {stats.peak})"
            )
        else:
            print(f"{identifier}: verified {provider_name} request")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", required=True)
    parser.add_argument("--snap-output-dir", type=Path, default=ROOT / "output/snaps")
    args = parser.parse_args()

    capture_audio = os.environ.get("SPEECH_CAPTURE_AUDIO") == "1"
    return run_voice_check(args.voice, capture_audio, args.snap_output_dir)
