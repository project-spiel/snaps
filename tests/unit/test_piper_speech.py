#!/usr/bin/env python3
"""Unit tests for the speech-test harness, with everything mocked.

These tests confirm the speech-check harness works properly: D-Bus request
parsing, voice resolution, component install checks and CLI handling. No snaps,
D-Bus, or audio are needed.
"""
import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tests.snap.speech_check import (
    PIPER_PROVIDER,
    Provider,
    SpeechCheck,
    SpeechCheckError,
    Voice,
    verify_voice,
)
from tests.snap.speak_piper_voices import main as speak_voices_main
from tests.unit.speech_fixtures import synthesis_exchange


class PiperSpeechTests(unittest.TestCase):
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

    def test_provider_voice_list_uses_last_two_columns(self) -> None:
        # The name and language columns may contain spaces; the identifier
        # and provider do not, so parse from the right. Other providers'
        # voices are ignored.
        listing = (
            "NAME                      LANGUAGES  IDENTIFIER PROVIDER\n"
            "amy                       en-US      en_US-amy-medium"
            " ai.piper.Speech.Provider\n"
            "serbski_institut: (dsb)   sr-RS      sr_RS-serbski_institut-medium#0"
            " ai.piper.Speech.Provider\n"
            "default voice             eo         default-voice"
            " org.espeak.Speech.Provider\n"
        )
        with patch(
            "tests.snap.speech_check.run_checked", return_value=listing
        ) as run_checked:
            self.assertEqual(
                Provider(PIPER_PROVIDER).listed_voices(),
                [
                    "en_US-amy-medium",
                    "sr_RS-serbski_institut-medium#0",
                ],
            )
        run_checked.assert_called_once_with(
            ["orca-spiel.spiel", "-V"], "could not list Spiel voices"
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
            with patch("tests.snap.speech_check.VOICES_DIR", voices_dir):
                self.assertEqual(
                    Voice("sr_RS-serbski_institut-medium").model_speaker_count(), 2
                )

    def test_model_speaker_count_rejects_unreadable_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch("tests.snap.speech_check.VOICES_DIR", Path(directory)):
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
            with patch("tests.snap.speech_check.VOICES_DIR", voices_dir):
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
                "tests.snap.speech_check.run_checked", return_value=components
            ) as run_checked,
            patch("tests.snap.speech_check.subprocess.run") as install,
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
        install.assert_not_called()

    def test_component_install_skips_installed_component(self) -> None:
        components = (
            "Component                                              Status"
            "     Type\n"
            "speech-provider-piper+voices-sr-rs-serbski-institut-medium"
            "  installed  standard\n"
        )
        with (
            patch(
                "tests.snap.speech_check.run_checked", return_value=components
            ),
            patch("tests.snap.speech_check.subprocess.run") as install,
        ):
            Voice("sr_RS-serbski_institut-medium").ensure_component(
                Path("output/snaps")
            )

        install.assert_not_called()

    def test_verify_voice_synthesizes_the_first_speaker_of_multi_speaker_model(
        self,
    ) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        phrase = "Dobar dan."
        with (
            patch("tests.snap.speech_check.Voice.ensure_component"),
            patch("tests.snap.speech_check.run_checked", return_value=phrase),
            patch(
                "tests.snap.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.snap.speech_check.Voice.model_speaker_count", return_value=2),
            patch("tests.snap.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.snap.speech_check.SpeechCheck._speak",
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

    def test_verify_voice_rejects_unlisted_speaker_request(self) -> None:
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        phrase = "Dobar dan."
        with (
            patch("tests.snap.speech_check.Voice.ensure_component"),
            patch("tests.snap.speech_check.run_checked", return_value=phrase),
            patch(
                "tests.snap.speech_check.Provider.listed_voices",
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

    def test_verify_voice_requires_every_declared_speaker(self) -> None:
        # An unsuffixed request must cover the whole model: a speaker
        # missing from the provider's listing fails the check before any
        # speech is attempted, instead of silently testing fewer speakers.
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        phrase = "Dobar dan."
        with (
            patch("tests.snap.speech_check.Voice.ensure_component"),
            patch("tests.snap.speech_check.run_checked", return_value=phrase),
            patch(
                "tests.snap.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.snap.speech_check.Voice.model_speaker_count", return_value=2),
            patch("tests.snap.speech_check.SpeechCheck._speak") as speak,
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

    def test_verify_voice_accepts_single_speaker_model_listing(self) -> None:
        with (
            patch("tests.snap.speech_check.Voice.ensure_component"),
            patch("tests.snap.speech_check.run_checked", return_value="Hello."),
            patch(
                "tests.snap.speech_check.Provider.listed_voices",
                return_value=["en_US-amy-medium"],
            ),
            patch("tests.snap.speech_check.Voice.model_speaker_count", return_value=1),
            patch("tests.snap.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.snap.speech_check.SpeechCheck._speak",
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

    def test_verify_voice_rejects_fallback_to_another_speaker(self) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        phrase = "Dobar dan."
        with (
            patch("tests.snap.speech_check.Voice.ensure_component"),
            patch("tests.snap.speech_check.run_checked", return_value=phrase),
            patch(
                "tests.snap.speech_check.Provider.listed_voices",
                return_value=identifiers,
            ),
            patch("tests.snap.speech_check.Provider.ensure_running", return_value=":1.6"),
            patch(
                "tests.snap.speech_check.SpeechCheck._speak",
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

    def test_workshop_speak_action_uses_shared_voice_check(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "SPEECH_CAPTURE_AUDIO": "1",
                    "SNAP_OUTPUT_DIR": "output/test-snaps",
                },
            ),
            patch(
                "tests.snap.speak_piper_voices.run_voice_check", return_value=0
            ) as run_voice_check,
        ):
            self.assertEqual(
                speak_voices_main(["tests.snap.speak_piper_voices.py", "en_GB-alan-medium"]),
                0,
            )

        run_voice_check.assert_called_once_with(
            "en_GB-alan-medium", True, Path("output/test-snaps")
        )

    def test_audible_workshop_action_does_not_capture_audio(self) -> None:
        root = Path(__file__).resolve().parents[2]
        actions = yaml.safe_load((root / ".workshop/audible.yaml").read_text())["actions"]
        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory) / "tests/snap"
            scripts.mkdir(parents=True)
            (Path(directory) / "tests/__init__.py").touch()
            (scripts / "__init__.py").touch()
            for action, module, args in (
                ("speak", "speak_piper_voices", ["en_GB-alan-medium"]),
                ("speak-espeak", "speak_espeak", ["--voice", "Alex"]),
            ):
                with self.subTest(action=action):
                    (scripts / f"{module}.py").write_text(
                        "import os, sys\n"
                        "print(os.environ.get('SPEECH_CAPTURE_AUDIO'))\n"
                        "print(*sys.argv[1:], sep='\\n')\n"
                    )
                    result = subprocess.run(
                        ["bash", "-c", actions[action], "workshop", *args],
                        cwd=directory,
                        env={**os.environ, "SPEECH_CAPTURE_AUDIO": "1"},
                        text=True,
                        capture_output=True,
                        check=True,
                    )
                    self.assertEqual(result.stdout.splitlines(), ["0", *args])

    def test_workshop_speak_action_accepts_speaker_suffix(self) -> None:
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
            patch(
                "tests.snap.speak_piper_voices.run_voice_check", return_value=0
            ) as run_voice_check,
        ):
            self.assertEqual(
                speak_voices_main(
                    ["tests.snap.speak_piper_voices.py", "sr_RS-serbski_institut-medium#1"]
                ),
                0,
            )

        run_voice_check.assert_called_once_with(
            "sr_RS-serbski_institut-medium#1", False, Path("output/snaps")
        )

    def test_workshop_speak_action_rejects_unknown_speaker_suffix(self) -> None:
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
            patch("tests.snap.speak_piper_voices.run_voice_check") as run_voice_check,
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(
                speak_voices_main(["tests.snap.speak_piper_voices.py", "no-such-voice#0"]),
                1,
            )

        self.assertIn("unknown voice 'no-such-voice#0'", stderr.getvalue())
        self.assertIn('"#<speaker>" suffixes', stderr.getvalue())
        run_voice_check.assert_not_called()

if __name__ == "__main__":
    unittest.main()
