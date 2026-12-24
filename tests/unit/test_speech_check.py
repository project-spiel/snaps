#!/usr/bin/env python3
"""Unit tests for the shared speech-check harness."""

import contextlib
import io
import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from unittest.mock import Mock, patch

from tests.snap.speech_check import (
    ESPEAK_PROVIDER,
    SpeechCheckError,
    audio_stats,
    component_name_for_voice,
    main,
    parse_service_owner,
    parse_synthesis_calls,
    phrase_for_voice,
    recorder_stream_is_ready,
    run_monitored_speech,
    start_audio_recorder,
    start_dbus_monitor,
    validate_audio,
    validate_synthesis_calls,
    verify_speech,
)
from tests.snap.speak_espeak import main as speak_espeak_main
from tests.unit.speech_fixtures import (
    synthesis_exchange,
    synthesis_reply,
    synthesis_request,
)


class PiperSpeechTests(unittest.TestCase):
    def test_parse_synthesis_request(self) -> None:
        output = synthesis_exchange(
            ":1.6",
            "The quick brown fox jumps over the lazy dog.",
            "en_GB-alan-medium",
            "",
        )

        calls = parse_synthesis_calls(output)

        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0].destination, ":1.6")
        self.assertEqual(calls[0].voice, "en_GB-alan-medium")

    def test_reject_synthesis_method_error(self) -> None:
        output = synthesis_request(":1.6", "Hello.", "Alex", "") + synthesis_reply(
            13, "org.freedesktop.Speech.Provider.Error"
        )
        calls = parse_synthesis_calls(output)

        with self.assertRaisesRegex(SpeechCheckError, "Synthesize failed"):
            validate_synthesis_calls(calls, ":1.6", "Alex")

    def test_reject_unmatched_synthesis_reply(self) -> None:
        output = synthesis_request(":1.6", "Hello.", "Alex", "") + synthesis_reply(
            99
        )
        calls = parse_synthesis_calls(output)

        with self.assertRaisesRegex(SpeechCheckError, "no matching reply"):
            validate_synthesis_calls(calls, ":1.6", "Alex")

    def test_reject_synthesis_request_without_successful_reply(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_request(":1.6", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "no matching reply"):
            validate_synthesis_calls(calls, ":1.6", "en_GB-alan-medium")

    def test_reject_synthesis_reply_for_another_caller(self) -> None:
        output = synthesis_request(":1.6", "Hello.", "Alex", "") + synthesis_reply(
            13, destination=":1.22"
        )
        calls = parse_synthesis_calls(output)

        with self.assertRaisesRegex(SpeechCheckError, "no matching reply"):
            validate_synthesis_calls(calls, ":1.6", "Alex")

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

    def test_reject_synthesis_sent_to_another_provider(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_exchange(":1.7", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "unexpected provider"):
            validate_synthesis_calls(calls, ":1.6", "en_GB-alan-medium")

    def test_reject_fallback_to_a_different_voice(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "requested no-such-voice"):
            validate_synthesis_calls(calls, ":1.6", "no-such-voice")

    def test_parse_multiple_synthesis_requests(self) -> None:
        request = synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
        second_request = synthesis_exchange(
            ":1.6", "Hello.", "en_GB-alan-medium", "", serial=14
        )

        calls = parse_synthesis_calls(request + second_request)

        self.assertEqual(len(calls), 2)
        validate_synthesis_calls(calls, ":1.6", "en_GB-alan-medium")

    def test_reject_mismatch_in_any_synthesis_request(self) -> None:
        calls = parse_synthesis_calls(
            synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
            + synthesis_exchange(
                ":1.6", "Hello.", "other-voice", "", serial=14
            )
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
            synthesis_exchange(
                ":1.6", 'Say \\"hello\\".', "en_GB-alan-medium", ""
            )
        )

        self.assertEqual(calls[0].voice, "en_GB-alan-medium")

    def test_recorder_readiness_matches_source_and_own_process(self) -> None:
        source_output = (
            "Source Output #17\n"
            "    Source: 42\n"
            "    Properties:\n"
            '        application.name = "speech-recorder-1250"\n'
        )
        recorder_name = "speech-recorder-1250"

        self.assertTrue(recorder_stream_is_ready(source_output, "42", recorder_name))
        self.assertFalse(
            recorder_stream_is_ready(source_output, "42", "speech-recorder-1251")
        )
        self.assertFalse(recorder_stream_is_ready(source_output, "43", recorder_name))

    def test_monitored_speech_uses_the_requested_provider(self) -> None:
        monitor = Mock()
        monitor.poll.return_value = None
        monitor.returncode = -signal.SIGTERM
        command = Mock()
        command.communicate.return_value = ("", "")
        command.returncode = 0
        with (
            patch("tests.snap.speech_check.start_dbus_monitor", return_value=(monitor, "")),
            patch("tests.snap.speech_check._start_dbus_monitor_output_reader"),
            patch("tests.snap.speech_check._stop_dbus_monitor", return_value=True),
            patch("tests.snap.speech_check.subprocess.Popen", return_value=command) as popen,
            patch("tests.snap.speech_check.stop_process", return_value=("", "")),
        ):
            run_monitored_speech(
                "Alex",
                "Hello, world!",
                False,
                Path("speech.wav"),
                provider_owner=":1.6",
                provider=ESPEAK_PROVIDER,
            )

        command_args = popen.call_args.args[0]
        self.assertEqual(command_args[command_args.index("-p") + 1], ESPEAK_PROVIDER)
        self.assertEqual(command_args[command_args.index("-v") + 1], "Alex")
        self.assertIsNone(popen.call_args.kwargs["env"])

    def test_monitored_speech_drains_monitor_output_during_synthesis(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "written"
            monitor = subprocess.Popen(
                [
                    sys.executable,
                    "-c",
                    (
                        "import pathlib, sys, time; "
                        "sys.stdout.write('x' * 262144); "
                        "sys.stdout.flush(); "
                        "sys.stderr.write('y' * 262144); "
                        "sys.stderr.flush(); "
                        "pathlib.Path(sys.argv[1]).touch(); "
                        "time.sleep(60)"
                    ),
                    str(marker),
                ],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            command = Mock()
            command.poll.return_value = None
            command.returncode = 0
            communicate_calls = 0

            def wait_for_monitor_output(
                *, timeout: float | None = None
            ) -> tuple[str, str]:
                nonlocal communicate_calls
                communicate_calls += 1
                if communicate_calls > 1:
                    return "", ""

                deadline = time.monotonic() + 1
                while time.monotonic() < deadline:
                    if marker.exists():
                        return "", ""
                    time.sleep(0.01)
                raise subprocess.TimeoutExpired(["orca-spiel.spiel"], timeout)

            command.communicate.side_effect = wait_for_monitor_output
            try:
                with (
                    patch(
                        "tests.snap.speech_check.start_dbus_monitor",
                        return_value=(monitor, "ready"),
                    ),
                    patch("tests.snap.speech_check.subprocess.Popen", return_value=command),
                ):
                    output = run_monitored_speech(
                        "Alex",
                        "Hello, world!",
                        False,
                        Path("speech.wav"),
                        provider_owner=":1.6",
                        provider=ESPEAK_PROVIDER,
                    )

                self.assertTrue(marker.exists())
                self.assertIn("ready", output)
                self.assertGreaterEqual(output.count("x"), 262144)
            finally:
                if monitor.poll() is None:
                    monitor.kill()
                monitor.communicate()

    def test_captured_speech_plays_to_the_recorded_sink(self) -> None:
        monitor = Mock()
        monitor.poll.return_value = None
        monitor.returncode = -signal.SIGTERM
        recorder = Mock()
        recorder.poll.return_value = None
        recorder.returncode = -signal.SIGINT
        command = Mock()
        command.communicate.return_value = ("", "")
        command.returncode = 0
        with (
            patch("tests.snap.speech_check.start_dbus_monitor", return_value=(monitor, "")),
            patch("tests.snap.speech_check._start_dbus_monitor_output_reader"),
            patch("tests.snap.speech_check._stop_dbus_monitor", return_value=True),
            patch("tests.snap.speech_check.start_audio_recorder", return_value=recorder),
            patch("tests.snap.speech_check.subprocess.Popen", return_value=command) as popen,
            patch("tests.snap.speech_check.stop_process", return_value=("", "")),
            patch("tests.snap.speech_check.time.sleep"),
        ):
            run_monitored_speech(
                "Alex",
                "Hello, world!",
                True,
                Path("speech.wav"),
                provider_owner=":1.6",
                provider=ESPEAK_PROVIDER,
            )

        self.assertEqual(popen.call_args.kwargs["env"]["PULSE_SINK"], "spiel-test")

    def test_verify_speech_checks_the_selected_provider_and_voice(self) -> None:
        output = synthesis_exchange(":1.6", "Hello, world!", "Alex", "")
        with (
            patch(
                "tests.snap.speech_check.run_monitored_speech", return_value=output
            ) as monitored_speech,
            patch("tests.snap.speech_check.get_service_owner", return_value=":1.6") as owner,
        ):
            stats = verify_speech(ESPEAK_PROVIDER, "Alex", "Hello, world!", False)

        self.assertIsNone(stats)
        call_args = monitored_speech.call_args.args
        self.assertEqual(call_args[:3], ("Alex", "Hello, world!", False))
        self.assertEqual(call_args[4], ":1.6")
        self.assertEqual(call_args[5], ESPEAK_PROVIDER)
        owner.assert_called_once_with(ESPEAK_PROVIDER)

    def test_espeak_action_works_with_running_and_inactive_providers(self) -> None:
        for initially_running in (True, False):
            with self.subTest(initially_running=initially_running):
                running = initially_running
                activation_count = 0

                def dbus_send(
                    command: list[str], **_kwargs: object
                ) -> subprocess.CompletedProcess[str]:
                    nonlocal running, activation_count
                    self.assertIn(f"string:{ESPEAK_PROVIDER}", command)
                    if "org.freedesktop.DBus.NameHasOwner" in command:
                        output = f"   boolean {'true' if running else 'false'}\n"
                    elif "org.freedesktop.DBus.StartServiceByName" in command:
                        running = True
                        activation_count += 1
                        output = "   uint32 1\n"
                    elif "org.freedesktop.DBus.GetNameOwner" in command:
                        if not running:
                            return subprocess.CompletedProcess(
                                command, 1, "", "org.freedesktop.DBus.Error.NameHasNoOwner"
                            )
                        output = '   string ":1.6"\n'
                    else:
                        self.fail(f"unexpected D-Bus command: {command}")
                    return subprocess.CompletedProcess(command, 0, output, "")

                output = synthesis_exchange(":1.6", "Hello, world!", "Alex", "")
                with (
                    patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
                    patch("tests.snap.speech_check.subprocess.run", side_effect=dbus_send),
                    patch("tests.snap.speech_check.run_monitored_speech", return_value=output),
                    contextlib.redirect_stdout(io.StringIO()) as stdout,
                ):
                    self.assertEqual(speak_espeak_main([]), 0)

                self.assertEqual(activation_count, 0 if initially_running else 1)
                self.assertIn("Alex: verified eSpeak request", stdout.getvalue())

    def test_espeak_action_reports_provider_activation_failure(self) -> None:
        def dbus_send(command: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean false\n", "")
            return subprocess.CompletedProcess(command, 1, "", "service unavailable")

        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
            patch("tests.snap.speech_check.subprocess.run", side_effect=dbus_send),
            patch("tests.snap.speech_check.run_monitored_speech") as monitored_speech,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(speak_espeak_main([]), 1)

        self.assertIn("service unavailable", stderr.getvalue())
        monitored_speech.assert_not_called()

    def test_espeak_action_uses_default_voice_and_optional_audio_capture(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("tests.snap.speak_espeak.verify_speech", return_value=None) as verify_speech_mock,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            self.assertEqual(
                speak_espeak_main([]),
                0,
            )
            with patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "1"}):
                self.assertEqual(speak_espeak_main([]), 0)

        self.assertEqual(
            [call.args for call in verify_speech_mock.call_args_list],
            [
                (ESPEAK_PROVIDER, "Alex", "Hello, world!", False),
                (ESPEAK_PROVIDER, "Alex", "Hello, world!", True),
            ],
        )
        self.assertEqual(stdout.getvalue().count("Alex: verified eSpeak request"), 2)

    def test_monitored_speech_stops_children_when_interrupted(self) -> None:
        monitor = Mock()
        recorder = Mock()
        command = Mock()
        command.communicate.side_effect = SystemExit(143)
        with (
            patch("tests.snap.speech_check.start_dbus_monitor", return_value=(monitor, "ready")),
            patch("tests.snap.speech_check.start_audio_recorder", return_value=recorder),
            patch("tests.snap.speech_check.subprocess.Popen", return_value=command),
            patch("tests.snap.speech_check.stop_process", return_value=("", "")) as stop_process,
            patch("tests.snap.speech_check._start_dbus_monitor_output_reader"),
            patch("tests.snap.speech_check._stop_dbus_monitor", return_value=True) as stop_monitor,
            self.assertRaises(SystemExit),
        ):
            run_monitored_speech(
                "en_GB-alan-medium",
                "Hello.",
                True,
                Path("speech.wav"),
                provider_owner=":1.6",
            )

        self.assertEqual(
            [call.args[0] for call in stop_process.call_args_list],
            [command, recorder],
        )
        self.assertEqual(
            [call.args[1] for call in stop_process.call_args_list],
            [signal.SIGTERM, signal.SIGINT],
        )
        stop_monitor.assert_called_once()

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
                patch("tests.snap.speech_check.start_dbus_monitor", return_value=(monitor, "")),
                patch("tests.snap.speech_check.start_audio_recorder", return_value=recorder),
                patch("tests.snap.speech_check.subprocess.Popen", return_value=command),
                patch("tests.snap.speech_check.SPEECH_TIMEOUT_SECONDS", 0.1),
                self.assertRaisesRegex(SpeechCheckError, "Spiel timed out"),
            ):
                run_monitored_speech(
                    "en_GB-alan-medium",
                    "Hello.",
                    True,
                    Path("speech.wav"),
                    provider_owner=":1.6",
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
            patch("tests.snap.speech_check.subprocess.Popen", return_value=monitor),
            patch("tests.snap.speech_check.select.select", side_effect=KeyboardInterrupt),
            patch("tests.snap.speech_check.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            start_dbus_monitor(":1.6")

        stop_process.assert_called_once_with(monitor, signal.SIGTERM)

    def test_audio_recorder_stops_when_startup_is_interrupted(self) -> None:
        recorder = Mock()
        recorder.poll.return_value = None
        with (
            patch(
                "tests.snap.speech_check.run_pactl",
                side_effect=[
                    "12 spiel-test.monitor module-null-sink.c RUNNING",
                    KeyboardInterrupt(),
                ],
            ),
            patch("tests.snap.speech_check.subprocess.Popen", return_value=recorder) as popen,
            patch("tests.snap.speech_check.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            start_audio_recorder(Path("speech.wav"))

        # The recorder reads the sink's monitor source, not the sink itself.
        recorder_arguments = popen.call_args.args[0]
        self.assertIn(
            "--device=spiel-test.monitor", recorder_arguments
        )
        stop_process.assert_called_once_with(recorder, signal.SIGINT)

    def test_main_converts_sigterm_to_cleanup_safe_exit(self) -> None:
        old_handler = signal.getsignal(signal.SIGTERM)

        def terminate_during_verification(*_args: object) -> None:
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)

        with (
            patch(
                "tests.snap.speech_check.verify_voice", side_effect=terminate_during_verification
            ),
            patch("sys.argv", ["tests.snap.speech_check.py", "--voice", "en_GB-alan-medium"]),
            self.assertRaises(SystemExit) as exit_error,
        ):
            main()

        self.assertEqual(exit_error.exception.code, 128 + signal.SIGTERM)
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def test_piper_check_uses_shared_capture_setting(self) -> None:
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "1"}, clear=True),
            patch("sys.argv", ["tests.snap.speech_check", "--voice", "en_GB-alan-medium"]),
            patch("tests.snap.speech_check.verify_voice", return_value=[]) as verify_voice_mock,
        ):
            self.assertEqual(main(), 0)

        self.assertTrue(verify_voice_mock.call_args.args[1])

    def test_reject_empty_or_null_test_phrase(self) -> None:
        for phrase in ("", "null\n"):
            with (
                self.subTest(phrase=phrase),
                patch(
                    "tests.snap.speech_check.subprocess.run",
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
                patch("tests.snap.speech_check.verify_voice", side_effect=error),
                patch("sys.argv", ["tests.snap.speech_check.py", "--voice", "en_GB-alan-medium"]),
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
