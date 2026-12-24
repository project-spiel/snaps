#!/usr/bin/env python3
"""Unit tests for Provider.check_voice, the speech-check orchestration."""

import contextlib
import io
import signal
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tests.speech_check import PiperProvider, SpeechCheck
from tests.speech_check.tests.speech_fixtures import synthesis_exchange


class CheckVoiceTests(unittest.TestCase):
    def test_synthesizes_the_first_speaker_of_multi_speaker_model(self) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value="unused"),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.speech_check.Voice.model_speaker_count", return_value=2),
            patch("tests.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.speech_check.SpeechCheck._speak",
                side_effect=[
                    synthesis_exchange(
                        ":1.6", "Dobar dan.", "sr_RS-serbski_institut-medium#0", ""
                    ),
                ],
            ),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            status = SpeechCheck.check_voice(
                PiperProvider(),
                "sr_RS-serbski_institut-medium", False, Path("output/snaps")
            )

        # Only the model's first speaker is synthesized; the listing check
        # above still required every declared speaker to be listed.
        self.assertEqual(status, 0)
        self.assertIn(
            "sr_RS-serbski_institut-medium#0: verified Piper request",
            stdout.getvalue(),
        )
        self.assertNotIn("sr_RS-serbski_institut-medium#1", stdout.getvalue())

    def test_rejects_unlisted_speaker_request(self) -> None:
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value="unused"),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = SpeechCheck.check_voice(
                PiperProvider(),
                "sr_RS-serbski_institut-medium#1", False, Path("output/snaps")
            )

        self.assertEqual(status, 1)
        self.assertIn(
            "sr_RS-serbski_institut-medium#1 is not provided by", stderr.getvalue()
        )

    def test_requires_every_declared_speaker(self) -> None:
        # An unsuffixed request must cover the whole model: a speaker
        # missing from the provider's listing fails the check before any
        # speech is attempted, instead of silently testing fewer speakers.
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value="unused"),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.speech_check.Voice.model_speaker_count", return_value=2),
            patch("tests.speech_check.SpeechCheck._speak") as speak,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = SpeechCheck.check_voice(
                PiperProvider(),
                "sr_RS-serbski_institut-medium", False, Path("output/snaps")
            )

        self.assertEqual(status, 1)
        self.assertIn("expected 2 speaker identifier(s)", stderr.getvalue())
        speak.assert_not_called()

    def test_accepts_single_speaker_model_listing(self) -> None:
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value="unused"),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=["en_US-amy-medium"],
            ),
            patch("tests.speech_check.Voice.model_speaker_count", return_value=1),
            patch("tests.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.speech_check.SpeechCheck._speak",
                return_value=synthesis_exchange(
                    ":1.6", "Hello.", "en_US-amy-medium", ""
                ),
            ),
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            status = SpeechCheck.check_voice(
                PiperProvider(),
                "en_US-amy-medium", False, Path("output/snaps")
            )

        self.assertEqual(status, 0)
        self.assertIn(
            "en_US-amy-medium: verified Piper request", stdout.getvalue()
        )

    def test_rejects_fallback_to_another_speaker(self) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value="unused"),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.speech_check.SpeechCheck._speak",
                return_value=synthesis_exchange(
                    ":1.6", "Dobar dan.", "sr_RS-serbski_institut-medium#0", ""
                ),
            ),
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            status = SpeechCheck.check_voice(
                PiperProvider(),
                "sr_RS-serbski_institut-medium#1", False, Path("output/snaps")
            )

        self.assertEqual(status, 1)
        self.assertIn(
            "requested sr_RS-serbski_institut-medium#1, "
            "but provider received sr_RS-serbski_institut-medium#0",
            stderr.getvalue(),
        )

    def test_check_voice_converts_sigterm_to_cleanup_safe_exit(self) -> None:
        old_handler = signal.getsignal(signal.SIGTERM)

        def terminate_during_component_install(*_args: object) -> None:
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)

        with (
            patch(
                "tests.speech_check.Voice.ensure_component",
                side_effect=terminate_during_component_install,
            ),
            self.assertRaises(SystemExit) as exit_error,
        ):
            SpeechCheck.check_voice(
                PiperProvider(),
                "en_GB-alan-medium", False, Path("output/snaps")
            )

        self.assertEqual(exit_error.exception.code, 128 + signal.SIGTERM)
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def test_check_voice_reports_audio_file_errors_without_traceback(self) -> None:
        for error in (OSError("missing audio"), wave.Error("invalid audio")):
            with (
                self.subTest(error=error),
                patch("tests.speech_check.Voice.ensure_component", side_effect=error),
                contextlib.redirect_stderr(io.StringIO()) as stderr,
            ):
                status = SpeechCheck.check_voice(
                PiperProvider(),
                    "en_GB-alan-medium", False, Path("output/snaps")
                )

            self.assertEqual(status, 1)
            self.assertIn(str(error), stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
