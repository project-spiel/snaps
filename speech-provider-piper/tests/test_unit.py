#!/usr/bin/env python3
"""Unit tests for the speech-test harness, with everything mocked.

These tests confirm the harness itself works properly (piper_speech.py and
speak_piper_voices.py, alongside this file): D-Bus request parsing, voice
resolution, component install checks, process lifecycle, CLI handling. No
snaps, D-Bus, or audio are needed.
"""
import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from piper_speech import (
    SpeechCheckError,
    audio_stats,
    component_name_for_voice,
    ensure_voice_component,
    list_provider_voices,
    main,
    model_speaker_count,
    parse_service_owner,
    parse_synthesis_calls,
    phrase_for_voice,
    recorder_stream_is_ready,
    run_monitored_speech,
    speaker_variants,
    start_audio_recorder,
    start_dbus_monitor,
    validate_audio,
    validate_synthesis_calls,
    verify_voice,
)
from speak_piper_voices import main as speak_voices_main


def synthesis_request(destination: str, *arguments: str) -> str:
    header = (
        "method call time=1.23 sender=:1.21 -> "
        f"destination={destination} serial=13 path=/ai/piper/Speech/Provider; "
        "interface=org.freedesktop.Speech.Provider; member=Synthesize\n"
    )
    return header + "".join(f'   string "{argument}"\n' for argument in arguments)


class PiperSpeechTests(unittest.TestCase):
    def test_parse_synthesis_request(self) -> None:
        output = synthesis_request(
            ":1.6",
            "The quick brown fox jumps over the lazy dog.",
            "en_GB-alan-medium",
            "",
        )

        calls = parse_synthesis_calls(output)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].destination, ":1.6")
        self.assertEqual(calls[0].voice, "en_GB-alan-medium")

    def test_parse_service_owner(self) -> None:
        output = (
            "method return time=1.24 sender=org.freedesktop.DBus "
            "-> destination=:1.21 serial=14 reply_serial=8\n"
            '   string ":1.6"\n'
        )

        self.assertEqual(parse_service_owner(output), ":1.6")

    def test_component_name_uses_snap_format(self) -> None:
        self.assertEqual(
            component_name_for_voice("en_GB-alan-medium"),
            "voices-en-gb-alan-medium",
        )

    def test_component_name_sanitizes_underscores(self) -> None:
        self.assertEqual(
            component_name_for_voice("sr_RS-serbski_institut-medium"),
            "voices-sr-rs-serbski-institut-medium",
        )
        self.assertEqual(
            component_name_for_voice("sr_RS-serbski_institut-medium#1"),
            "voices-sr-rs-serbski-institut-medium",
        )
        self.assertEqual(
            component_name_for_voice("en_US-some_voice-x_low"),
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
            "piper_speech.run_checked", return_value=listing
        ) as run_checked:
            self.assertEqual(
                list_provider_voices(),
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
            speaker_variants(
                "en_US-amy-medium",
                ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"],
            ),
            ["en_US-amy-medium"],
        )

    def test_variants_of_multi_speaker_voice_list_every_speaker(self) -> None:
        # A plain catalog ID speaks every listed speaker, in speaker order
        # regardless of the listing's order.
        self.assertEqual(
            speaker_variants(
                "sr_RS-serbski_institut-medium",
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
            speaker_variants("sr_RS-serbski_institut-medium#1", identifiers),
            ["sr_RS-serbski_institut-medium#1"],
        )

    def test_variants_reject_voices_the_provider_does_not_list(self) -> None:
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        for voice in ("no-such-voice", "sr_RS-serbski_institut-medium#1"):
            with self.subTest(voice=voice):
                with self.assertRaisesRegex(
                    SpeechCheckError, f"{voice} is not provided by"
                ):
                    speaker_variants(voice, identifiers)

    def test_model_speaker_count_reads_the_model_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            voices_dir = Path(directory)
            voice_dir = voices_dir / "sr_RS-serbski_institut-medium"
            voice_dir.mkdir()
            (voice_dir / "sr_RS-serbski_institut-medium.onnx.json").write_text(
                '{"num_speakers": 2}'
            )
            with patch("piper_speech.VOICES_DIR", voices_dir):
                self.assertEqual(
                    model_speaker_count("sr_RS-serbski_institut-medium"), 2
                )

    def test_model_speaker_count_rejects_unreadable_config(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            with patch("piper_speech.VOICES_DIR", Path(directory)):
                with self.assertRaisesRegex(
                    SpeechCheckError, "could not read the model config"
                ):
                    model_speaker_count("no-such-voice")

    def test_model_speaker_count_rejects_config_without_speaker_count(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory() as directory:
            voices_dir = Path(directory)
            voice_dir = voices_dir / "some-voice"
            voice_dir.mkdir()
            (voice_dir / "some-voice.onnx.json").write_text("{}")
            with patch("piper_speech.VOICES_DIR", voices_dir):
                with self.assertRaisesRegex(
                    SpeechCheckError, "declares no usable speaker count"
                ):
                    model_speaker_count("some-voice")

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
                "piper_speech.run_checked", return_value=components
            ) as run_checked,
            patch("piper_speech.subprocess.run") as install,
            self.assertRaisesRegex(
                SpeechCheckError, "does not declare component"
            ),
        ):
            ensure_voice_component(
                "sr_RS-serbski_institut-medium", Path("output/snaps")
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
                "piper_speech.run_checked", return_value=components
            ) as run_checked,
            patch("piper_speech.subprocess.run") as install,
        ):
            ensure_voice_component(
                "sr_RS-serbski_institut-medium", Path("output/snaps")
            )

        install.assert_not_called()

    def test_verify_voice_tests_every_speaker_of_multi_speaker_model(
        self,
    ) -> None:
        identifiers = [
            "en_US-amy-medium",
            "sr_RS-serbski_institut-medium#0",
            "sr_RS-serbski_institut-medium#1",
        ]
        phrase = "Dobar dan."
        with (
            patch("piper_speech.ensure_voice_component"),
            patch("piper_speech.phrase_for_voice", return_value=phrase),
            patch("piper_speech.list_provider_voices", return_value=identifiers),
            patch("piper_speech.model_speaker_count", return_value=2),
            patch("piper_speech.get_service_owner", return_value=":1.6"),
            patch(
                "piper_speech.run_monitored_speech",
                side_effect=[
                    synthesis_request(
                        ":1.6", phrase, "sr_RS-serbski_institut-medium#0", ""
                    ),
                    synthesis_request(
                        ":1.6", phrase, "sr_RS-serbski_institut-medium#1", ""
                    ),
                ],
            ) as run_monitored,
        ):
            results = verify_voice(
                "sr_RS-serbski_institut-medium", False, Path("output/snaps")
            )

        self.assertEqual(
            [identifier for identifier, _ in results],
            [
                "sr_RS-serbski_institut-medium#0",
                "sr_RS-serbski_institut-medium#1",
            ],
        )
        self.assertIsNone(results[0][1])
        self.assertEqual(
            [call.args[0] for call in run_monitored.call_args_list],
            [
                "sr_RS-serbski_institut-medium#0",
                "sr_RS-serbski_institut-medium#1",
            ],
        )

    def test_verify_voice_rejects_unlisted_speaker_request(self) -> None:
        identifiers = ["en_US-amy-medium", "sr_RS-serbski_institut-medium#0"]
        phrase = "Dobar dan."
        with (
            patch("piper_speech.ensure_voice_component"),
            patch("piper_speech.phrase_for_voice", return_value=phrase),
            patch("piper_speech.list_provider_voices", return_value=identifiers),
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
            patch("piper_speech.ensure_voice_component"),
            patch("piper_speech.phrase_for_voice", return_value=phrase),
            patch("piper_speech.list_provider_voices", return_value=identifiers),
            patch("piper_speech.model_speaker_count", return_value=2),
            patch("piper_speech.run_monitored_speech") as run_monitored,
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

        run_monitored.assert_not_called()

    def test_verify_voice_accepts_single_speaker_model_listing(self) -> None:
        with (
            patch("piper_speech.ensure_voice_component"),
            patch("piper_speech.phrase_for_voice", return_value="Hello."),
            patch(
                "piper_speech.list_provider_voices",
                return_value=["en_US-amy-medium"],
            ),
            patch("piper_speech.model_speaker_count", return_value=1),
            patch("piper_speech.get_service_owner", return_value=":1.6"),
            patch(
                "piper_speech.run_monitored_speech",
                return_value=synthesis_request(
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
            patch("piper_speech.ensure_voice_component"),
            patch("piper_speech.phrase_for_voice", return_value=phrase),
            patch("piper_speech.list_provider_voices", return_value=identifiers),
            patch("piper_speech.get_service_owner", return_value=":1.6"),
            patch(
                "piper_speech.run_monitored_speech",
                return_value=synthesis_request(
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

    def test_reject_synthesis_sent_to_another_provider(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_request(":1.7", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "unexpected provider"):
            validate_synthesis_calls(calls, ":1.6", "en_GB-alan-medium")

    def test_reject_fallback_to_a_different_voice(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_request(":1.6", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "requested no-such-voice"):
            validate_synthesis_calls(calls, ":1.6", "no-such-voice")

    def test_parse_multiple_synthesis_requests(self) -> None:
        request = synthesis_request(":1.6", "Hello.", "en_GB-alan-medium", "")

        calls = parse_synthesis_calls(request + request)

        self.assertEqual(len(calls), 2)
        validate_synthesis_calls(calls, ":1.6", "en_GB-alan-medium")

    def test_reject_mismatch_in_any_synthesis_request(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_request(":1.6", "Hello.", "en_GB-alan-medium", "")
            + synthesis_request(":1.6", "Hello.", "other-voice", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "provider received other-voice"):
            validate_synthesis_calls(calls, ":1.6", "en_GB-alan-medium")

    def test_reject_no_synthesis_requests(self) -> None:
        with self.assertRaisesRegex(SpeechCheckError, "observed 0"):
            parse_synthesis_calls("")

    def test_reject_synthesis_request_without_voice_argument(self) -> None:
        output = synthesis_request(":1.6", "Hello.")

        with self.assertRaisesRegex(SpeechCheckError, "did not include a voice ID"):
            parse_synthesis_calls(output)

    def test_phrase_with_escaped_quote_keeps_voice_argument_position(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_request(":1.6", 'Say \\"hello\\".', "en_GB-alan-medium", "")
        )

        self.assertEqual(calls[0].voice, "en_GB-alan-medium")

    def test_recorder_readiness_matches_source_and_own_process(self) -> None:
        source_output = (
            "Source Output #17\n"
            "    Source: 42\n"
            "    Properties:\n"
            '        application.name = "piper-speech-recorder-1250"\n'
        )
        recorder_name = "piper-speech-recorder-1250"

        self.assertTrue(recorder_stream_is_ready(source_output, "42", recorder_name))
        self.assertFalse(
            recorder_stream_is_ready(source_output, "42", "piper-speech-recorder-1251")
        )
        self.assertFalse(recorder_stream_is_ready(source_output, "43", recorder_name))

    def test_monitored_speech_stops_children_when_interrupted(self) -> None:
        monitor = Mock()
        recorder = Mock()
        command = Mock()
        command.communicate.side_effect = SystemExit(143)
        with (
            patch("piper_speech.start_dbus_monitor", return_value=(monitor, "ready")),
            patch("piper_speech.start_audio_recorder", return_value=recorder),
            patch("piper_speech.subprocess.Popen", return_value=command),
            patch("piper_speech.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(SystemExit),
        ):
            run_monitored_speech(
                "en_GB-alan-medium", "Hello.", True, Path("speech.wav")
            )

        self.assertEqual(
            [call.args[0] for call in stop_process.call_args_list],
            [command, recorder, monitor],
        )
        self.assertEqual(
            [call.args[1] for call in stop_process.call_args_list],
            [signal.SIGTERM, signal.SIGINT, signal.SIGTERM],
        )

    def test_monitored_speech_times_out_and_reaps_children(self) -> None:
        with contextlib.ExitStack() as cleanup:

            def waiting_process(seconds: int) -> subprocess.Popen[str]:
                process = cleanup.enter_context(
                    subprocess.Popen(
                        [sys.executable, "-c", f"import time; time.sleep({seconds})"],
                        stdout=subprocess.PIPE,
                        stderr=subprocess.PIPE,
                        text=True,
                    )
                )
                cleanup.callback(process.kill)
                return process

            monitor = waiting_process(60)
            recorder = waiting_process(60)
            command = waiting_process(2)
            with (
                patch("piper_speech.start_dbus_monitor", return_value=(monitor, "")),
                patch("piper_speech.start_audio_recorder", return_value=recorder),
                patch("piper_speech.subprocess.Popen", return_value=command),
                patch("piper_speech.SPEECH_TIMEOUT_SECONDS", 0.1),
                self.assertRaisesRegex(SpeechCheckError, "Spiel timed out"),
            ):
                run_monitored_speech(
                    "en_GB-alan-medium", "Hello.", True, Path("speech.wav")
                )

            for process in (command, recorder, monitor):
                self.assertIsNotNone(process.returncode)
            self.assertNotEqual(command.returncode, 0)

    def test_dbus_monitor_stops_when_startup_is_interrupted(self) -> None:
        monitor = Mock()
        monitor.stdout = Mock()
        monitor.poll.return_value = None
        monitor.communicate.return_value = ("", "")
        with (
            patch("piper_speech.subprocess.Popen", return_value=monitor),
            patch("piper_speech.select.select", side_effect=KeyboardInterrupt),
            patch("piper_speech.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            start_dbus_monitor()

        stop_process.assert_called_once_with(monitor, signal.SIGTERM)

    def test_audio_recorder_stops_when_startup_is_interrupted(self) -> None:
        recorder = Mock()
        recorder.poll.return_value = None
        with (
            patch(
                "piper_speech.run_pactl",
                side_effect=[
                    "12 spiel-test.monitor module-null-sink.c RUNNING",
                    KeyboardInterrupt(),
                ],
            ),
            patch("piper_speech.subprocess.Popen", return_value=recorder),
            patch("piper_speech.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            start_audio_recorder(Path("speech.wav"))

        stop_process.assert_called_once_with(recorder, signal.SIGINT)

    def test_main_converts_sigterm_to_cleanup_safe_exit(self) -> None:
        old_handler = signal.getsignal(signal.SIGTERM)

        def terminate_during_verification(*_args: object) -> None:
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)

        with (
            patch(
                "piper_speech.verify_voice", side_effect=terminate_during_verification
            ),
            patch("sys.argv", ["piper_speech.py", "--voice", "en_GB-alan-medium"]),
            self.assertRaises(SystemExit) as exit_error,
        ):
            main()

        self.assertEqual(exit_error.exception.code, 128 + signal.SIGTERM)
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def test_workshop_speak_action_uses_shared_voice_check(self) -> None:
        with (
            patch.dict(
                os.environ,
                {
                    "PIPER_CAPTURE_AUDIO": "1",
                    "SNAP_OUTPUT_DIR": "output/test-snaps",
                },
            ),
            patch(
                "speak_piper_voices.run_voice_check", return_value=0
            ) as run_voice_check,
        ):
            self.assertEqual(
                speak_voices_main(["speak_piper_voices.py", "en_GB-alan-medium"]),
                0,
            )

        run_voice_check.assert_called_once_with(
            "en_GB-alan-medium", True, Path("output/test-snaps")
        )

    def test_workshop_speak_action_accepts_speaker_suffix(self) -> None:
        with (
            patch.dict(os.environ, {"PIPER_CAPTURE_AUDIO": "0"}),
            patch(
                "speak_piper_voices.run_voice_check", return_value=0
            ) as run_voice_check,
        ):
            self.assertEqual(
                speak_voices_main(
                    ["speak_piper_voices.py", "sr_RS-serbski_institut-medium#1"]
                ),
                0,
            )

        run_voice_check.assert_called_once_with(
            "sr_RS-serbski_institut-medium#1", False, Path("output/snaps")
        )

    def test_workshop_speak_action_rejects_unknown_speaker_suffix(self) -> None:
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {"PIPER_CAPTURE_AUDIO": "0"}),
            patch("speak_piper_voices.run_voice_check") as run_voice_check,
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(
                speak_voices_main(["speak_piper_voices.py", "no-such-voice#0"]),
                1,
            )

        self.assertIn("unknown voice 'no-such-voice#0'", stderr.getvalue())
        self.assertIn('"#<speaker>" suffixes', stderr.getvalue())
        run_voice_check.assert_not_called()

    def test_reject_empty_or_null_test_phrase(self) -> None:
        for phrase in ("", "null\n"):
            with (
                self.subTest(phrase=phrase),
                patch(
                    "piper_speech.subprocess.run",
                    return_value=subprocess.CompletedProcess(
                        args=["yq"], returncode=0, stdout=phrase, stderr=""
                    ),
                ),
                self.assertRaisesRegex(SpeechCheckError, "empty test phrase"),
            ):
                phrase_for_voice("en_GB-alan-medium")

    def test_audio_file_errors_are_reported_without_traceback(self) -> None:
        for error in (OSError("missing audio"), wave.Error("invalid audio")):
            with (
                self.subTest(error=error),
                patch("piper_speech.verify_voice", side_effect=error),
                patch("sys.argv", ["piper_speech.py", "--voice", "en_GB-alan-medium"]),
            ):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main(), 1)
                self.assertIn(str(error), stderr.getvalue())

    def test_silence_fails_audio_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "silence.wav"
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(44100)
                output.writeframes(b"\0\0" * 44100)

            with self.assertRaisesRegex(SpeechCheckError, "no audio"):
                validate_audio(audio_stats(path))

    def test_speech_passes_audio_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "speech.wav"
            samples = (1000, -1000) * 4410
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(44100)
                frames = b"".join(
                    sample.to_bytes(2, "little", signed=True) for sample in samples
                )
                output.writeframes(frames)

            validate_audio(audio_stats(path))


if __name__ == "__main__":
    unittest.main()
