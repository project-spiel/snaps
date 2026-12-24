#!/usr/bin/env python3
"""Unit tests for the speech-check CLI entry points."""

import contextlib
import io
import os
import signal
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from tests.speech_check import SpeechCheckError, main, verify_voice
from tests.speech_check.tests.speech_fixtures import synthesis_exchange


class MainTests(unittest.TestCase):
    def test_main_converts_sigterm_to_cleanup_safe_exit(self) -> None:
        old_handler = signal.getsignal(signal.SIGTERM)

        def terminate_during_verification(*_args: object) -> None:
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)

        with (
            patch(
                "tests.speech_check.cli.verify_voice", side_effect=terminate_during_verification
            ),
            patch("sys.argv", ["tests.speech_check", "--voice", "en_GB-alan-medium"]),
            self.assertRaises(SystemExit) as exit_error,
        ):
            main()

        self.assertEqual(exit_error.exception.code, 128 + signal.SIGTERM)
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def test_piper_check_uses_shared_capture_setting(self) -> None:
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "1"}, clear=True),
            patch("sys.argv", ["tests.speech_check", "--voice", "en_GB-alan-medium"]),
            patch("tests.speech_check.cli.verify_voice", return_value=[]) as verify_voice_mock,
        ):
            self.assertEqual(main(), 0)

        self.assertTrue(verify_voice_mock.call_args.args[1])

    def test_audio_file_errors_are_reported_without_traceback(self) -> None:
        for error in (OSError("missing audio"), wave.Error("invalid audio")):
            with (
                self.subTest(error=error),
                patch("tests.speech_check.cli.verify_voice", side_effect=error),
                patch("sys.argv", ["tests.speech_check", "--voice", "en_GB-alan-medium"]),
            ):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main(), 1)
                self.assertIn(str(error), stderr.getvalue())


if __name__ == "__main__":
    unittest.main()


class VerifyVoiceTests(unittest.TestCase):
    def test_synthesizes_the_first_speaker_of_multi_speaker_model(self) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        phrase = "Dobar dan."
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value=phrase),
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
                        ":1.6", phrase, "sr_RS-serbski_institut-medium#0", ""
                    ),
                ],
            ),
        ):
            results = verify_voice(
                "sr_RS-serbski_institut-medium", False, Path("output/snaps")
            )

        # Only the model's first speaker is synthesized; the listing check
        # above still required every declared speaker to be listed.
        self.assertEqual(
            [identifier for identifier, _ in results],
            ["sr_RS-serbski_institut-medium#0"],
        )
        self.assertIsNone(results[0][1])

    def test_rejects_unlisted_speaker_request(self) -> None:
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        phrase = "Dobar dan."
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value=phrase),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            self.assertRaisesRegex(
                SpeechCheckError,
                "sr_RS-serbski_institut-medium#1 is not provided by",
            ),
        ):
            verify_voice(
                "sr_RS-serbski_institut-medium#1", False, Path("output/snaps")
            )

    def test_requires_every_declared_speaker(self) -> None:
        # An unsuffixed request must cover the whole model: a speaker
        # missing from the provider's listing fails the check before any
        # speech is attempted, instead of silently testing fewer speakers.
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        phrase = "Dobar dan."
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value=phrase),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.speech_check.Voice.model_speaker_count", return_value=2),
            patch("tests.speech_check.SpeechCheck._speak") as speak,
            self.assertRaisesRegex(
                SpeechCheckError,
                "expected 2 speaker identifier\\(s\\) "
                r"\['sr_RS-serbski_institut-medium#0',"
                r" 'sr_RS-serbski_institut-medium#1'\],"
                r" provider lists \['sr_RS-serbski_institut-medium#0'\]",
            ),
        ):
            verify_voice(
                "sr_RS-serbski_institut-medium", False, Path("output/snaps")
            )

        speak.assert_not_called()

    def test_accepts_single_speaker_model_listing(self) -> None:
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value="Hello."),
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
        ):
            results = verify_voice(
                "en_US-amy-medium", False, Path("output/snaps")
            )

        self.assertEqual(
            [identifier for identifier, _ in results], ["en_US-amy-medium"]
        )

    def test_rejects_fallback_to_another_speaker(self) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        phrase = "Dobar dan."
        with (
            patch("tests.speech_check.Voice.ensure_component"),
            patch("tests.speech_check.voice.run_checked", return_value=phrase),
            patch(
                "tests.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.speech_check.SpeechCheck._speak",
                return_value=synthesis_exchange(
                    ":1.6", phrase, "sr_RS-serbski_institut-medium#0", ""
                ),
            ),
            self.assertRaisesRegex(
                SpeechCheckError,
                "requested sr_RS-serbski_institut-medium#1, "
                "but provider received sr_RS-serbski_institut-medium#0",
            ),
        ):
            verify_voice(
                "sr_RS-serbski_institut-medium#1", False, Path("output/snaps")
            )


if __name__ == "__main__":
    unittest.main()
