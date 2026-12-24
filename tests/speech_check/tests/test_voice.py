#!/usr/bin/env python3
"""Unit tests for Piper catalog voices."""

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests.speech_check import SpeechCheckError, Voice


class VoiceTests(unittest.TestCase):
    def test_component_name_uses_snap_format(self) -> None:
        self.assertEqual(
            Voice("en_GB-alan-medium").component_name,
            "voices-en-gb-alan-medium",
        )

    def test_phrase_reads_the_catalog_test_phrase(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            catalog = Path(directory) / "voices.yaml"
            catalog.write_text(
                "en-GB:\n  test_phrase: Hello.\n  voices: [alan-medium]\n"
            )
            with patch("tests.speech_check.voice.VOICE_CATALOG", catalog):
                self.assertEqual(Voice("en_GB-alan-medium").phrase, "Hello.")

    def test_reject_empty_or_null_test_phrase(self) -> None:
        for phrase in ('""', "null"):
            with (
                self.subTest(phrase=phrase),
                tempfile.TemporaryDirectory() as directory,
            ):
                catalog = Path(directory) / "voices.yaml"
                catalog.write_text(f"en-GB:\n  test_phrase: {phrase}\n")
                with (
                    patch("tests.speech_check.voice.VOICE_CATALOG", catalog),
                    self.assertRaisesRegex(SpeechCheckError, "empty test phrase"),
                ):
                    Voice("en_GB-alan-medium").phrase

    def test_reject_unreadable_catalog(self) -> None:
        with (
            patch(
                "tests.speech_check.voice.VOICE_CATALOG",
                Path("no-such-voices.yaml"),
            ),
            self.assertRaisesRegex(
                SpeechCheckError, "could not read test phrase for en_GB-alan-medium"
            ),
        ):
            Voice("en_GB-alan-medium").phrase

    def test_component_name_sanitizes_underscores(self) -> None:
        self.assertEqual(
            Voice("sr_RS-serbski_institut-medium").component_name,
            "voices-sr-rs-serbski-institut-medium",
        )
        self.assertEqual(
            Voice("sr_RS-serbski_institut-medium#1").component_name,
            "voices-sr-rs-serbski-institut-medium",
        )
        self.assertEqual(
            Voice("en_US-some_voice-x_low").component_name,
            "voices-en-us-some-voice-x-low",
        )

    def test_variants_of_single_speaker_voice(self) -> None:
        self.assertEqual(
            Voice("en_US-amy-medium").speaker_variants(
                ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"],
            ),
            ["en_US-amy-medium"],
        )

    def test_variants_of_multi_speaker_voice_list_every_speaker(self) -> None:
        # A plain catalog ID speaks every listed speaker, in speaker order
        # regardless of the listing's order.
        self.assertEqual(
            Voice("sr_RS-serbski_institut-medium").speaker_variants(
                [
                    "en_US-amy-medium",
                    "sr_RS-serbski_institut-medium#1",
                    "sr_RS-serbski_institut-medium#0",
                ],
            ),
            [
                "sr_RS-serbski_institut-medium#0",
                "sr_RS-serbski_institut-medium#1",
            ],
        )

    def test_suffixed_request_selects_one_speaker(self) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]

        self.assertEqual(
            Voice("sr_RS-serbski_institut-medium#1").speaker_variants(identifiers),
            ["sr_RS-serbski_institut-medium#1"],
        )

    def test_variants_reject_voices_the_provider_does_not_list(self) -> None:
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        for voice in ("no-such-voice", "sr_RS-serbski_institut-medium#1"):
            with self.subTest(voice=voice):
                with self.assertRaisesRegex(
                    SpeechCheckError, f"{voice} is not provided by"
                ):
                    Voice(voice).speaker_variants(identifiers)

    def test_model_speaker_count_reads_the_model_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            voices_dir = Path(directory)
            voice_dir = voices_dir / "sr_RS-serbski_institut-medium"
            voice_dir.mkdir()
            (voice_dir / "sr_RS-serbski_institut-medium.onnx.json").write_text(
                '{"num_speakers": 2}'
            )
            with patch("tests.speech_check.voice.VOICES_DIR", voices_dir):
                self.assertEqual(
                    Voice("sr_RS-serbski_institut-medium").model_speaker_count(), 2
                )

    def test_model_speaker_count_rejects_unreadable_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch("tests.speech_check.voice.VOICES_DIR", Path(directory)):
                with self.assertRaisesRegex(
                    SpeechCheckError, "could not read the model config"
                ):
                    Voice("no-such-voice").model_speaker_count()

    def test_model_speaker_count_rejects_config_without_speaker_count(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            voices_dir = Path(directory)
            voice_dir = voices_dir / "some-voice"
            voice_dir.mkdir()
            (voice_dir / "some-voice.onnx.json").write_text("{}")
            with patch("tests.speech_check.voice.VOICES_DIR", voices_dir):
                with self.assertRaisesRegex(
                    SpeechCheckError, "declares no usable speaker count"
                ):
                    Voice("some-voice").model_speaker_count()

    def test_component_install_rejects_undeclared_component(self) -> None:
        # snapd refuses component files the installed snap does not declare,
        # which happens when the installed snap predates the voice; the
        # check must fire before the install attempt, with a useful hint.
        components = (
            "Component                                              Status"
            "     Type\n"
            "speech-provider-piper+voices-en-us-amy-medium"
            "  available  standard\n"
        )
        with (
            patch(
                "tests.speech_check.voice.run_checked",
                return_value=components,
            ) as run_checked,
            self.assertRaisesRegex(
                SpeechCheckError, "does not declare component"
            ),
        ):
            Voice("sr_RS-serbski_institut-medium").ensure_component(
                Path("output/snaps")
            )

        run_checked.assert_called_once_with(
            ["snap", "components", "speech-provider-piper"],
            "could not list Piper components",
        )

    def test_component_install_skips_installed_component(self) -> None:
        components = (
            "Component                                              Status"
            "     Type\n"
            "speech-provider-piper+voices-sr-rs-serbski-institut-medium"
            "  installed  standard\n"
        )
        with patch(
            "tests.speech_check.voice.run_checked", return_value=components
        ):
            Voice("sr_RS-serbski_institut-medium").ensure_component(
                Path("output/snaps")
            )


if __name__ == "__main__":
    unittest.main()
