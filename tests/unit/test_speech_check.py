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

from tests.snap.speak_espeak import main as speak_espeak_main
from tests.snap.speech_check import (
    DBUS_MATCH,
    ESPEAK_PROVIDER,
    PIPER_PROVIDER,
    AudioStats,
    Monitor,
    Provider,
    Recorder,
    Recording,
    Sink,
    SpeechCheck,
    SpeechCheckError,
    SynthesisLog,
    Voice,
    main,
    parse_service_owner,
    recorder_stream_is_ready,
)
from tests.unit.speech_fixtures import (
    synthesis_exchange,
    synthesis_reply,
    synthesis_request,
)


class SynthesisLogTests(unittest.TestCase):
    def test_parse_synthesis_request(self) -> None:
        output = synthesis_exchange(
            ":1.6",
            "The quick brown fox jumps over the lazy dog.",
            "en_GB-alan-medium",
            "",
        )

        log = SynthesisLog(output)

        self.assertEqual(len(log.calls), 1)
        self.assertEqual(log.calls[0].destination, ":1.6")
        self.assertEqual(log.calls[0].voice, "en_GB-alan-medium")

    def test_reject_synthesis_method_error(self) -> None:
        output = synthesis_request(":1.6", "Hello.", "Alex", "") + synthesis_reply(
            13, "org.freedesktop.Speech.Provider.Error"
        )
        log = SynthesisLog(output)

        with self.assertRaisesRegex(SpeechCheckError, "Synthesize failed"):
            log.validate(":1.6", "Alex")

    def test_reject_unmatched_synthesis_reply(self) -> None:
        output = synthesis_request(":1.6", "Hello.", "Alex", "") + synthesis_reply(
            99
        )
        log = SynthesisLog(output)

        with self.assertRaisesRegex(SpeechCheckError, "no matching reply"):
            log.validate(":1.6", "Alex")

    def test_reject_synthesis_request_without_successful_reply(self) -> None:
        log = SynthesisLog(
            synthesis_request(":1.6", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "no matching reply"):
            log.validate(":1.6", "en_GB-alan-medium")

    def test_reject_synthesis_reply_for_another_caller(self) -> None:
        output = synthesis_request(":1.6", "Hello.", "Alex", "") + synthesis_reply(
            13, destination=":1.22"
        )
        log = SynthesisLog(output)

        with self.assertRaisesRegex(SpeechCheckError, "no matching reply"):
            log.validate(":1.6", "Alex")

    def test_reject_synthesis_sent_to_another_provider(self) -> None:
        log = SynthesisLog(
            synthesis_exchange(":1.7", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "unexpected provider"):
            log.validate(":1.6", "en_GB-alan-medium")

    def test_reject_fallback_to_a_different_voice(self) -> None:
        log = SynthesisLog(
            synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
        )

        with self.assertRaisesRegex(SpeechCheckError, "requested no-such-voice"):
            log.validate(":1.6", "no-such-voice")

    def test_parse_multiple_synthesis_requests(self) -> None:
        request = synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
        second_request = synthesis_exchange(
            ":1.6", "Hello.", "en_GB-alan-medium", "", serial=14
        )

        log = SynthesisLog(request + second_request)

        self.assertEqual(len(log.calls), 2)
        log.validate(":1.6", "en_GB-alan-medium")

    def test_reject_mismatch_in_any_synthesis_request(self) -> None:
        log = SynthesisLog(
            synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
            + synthesis_exchange(
                ":1.6", "Hello.", "other-voice", "", serial=14
            )
        )

        with self.assertRaisesRegex(SpeechCheckError, "provider received other-voice"):
            log.validate(":1.6", "en_GB-alan-medium")

    def test_reject_no_synthesis_requests(self) -> None:
        with self.assertRaisesRegex(SpeechCheckError, "observed 0"):
            SynthesisLog("")

    def test_reject_synthesis_request_without_voice_argument(self) -> None:
        output = synthesis_request(":1.6", "Hello.")

        with self.assertRaisesRegex(SpeechCheckError, "did not include a voice ID"):
            SynthesisLog(output)

    def test_phrase_with_escaped_quote_keeps_voice_argument_position(self) -> None:
        log = SynthesisLog(
            synthesis_exchange(
                ":1.6", 'Say \\"hello\\".', "en_GB-alan-medium", ""
            )
        )

        self.assertEqual(log.calls[0].voice, "en_GB-alan-medium")


class ProviderTests(unittest.TestCase):
    def test_parse_service_owner(self) -> None:
        output = (
            "method return time=1.24 sender=org.freedesktop.DBus "
            "-> destination=:1.21 serial=14 reply_serial=8\n"
            '   string ":1.6"\n'
        )

        self.assertEqual(parse_service_owner(output), ":1.6")

    def test_ensure_running_resolves_the_owner_of_a_running_provider(self) -> None:
        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            self.assertIn(f"string:{ESPEAK_PROVIDER}", command)
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean true\n", "")
            return subprocess.CompletedProcess(command, 0, '   string ":1.6"\n', "")

        with patch("tests.snap.speech_check.providers.subprocess.run", side_effect=dbus_send):
            provider = Provider(ESPEAK_PROVIDER)
            self.assertEqual(provider.ensure_running(), ":1.6")

    def test_ensure_running_activates_an_inactive_provider(self) -> None:
        activations: list[list[str]] = []

        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            self.assertIn(f"string:{ESPEAK_PROVIDER}", command)
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean false\n", "")
            if "org.freedesktop.DBus.StartServiceByName" in command:
                activations.append(command)
                return subprocess.CompletedProcess(command, 0, "   uint32 1\n", "")
            return subprocess.CompletedProcess(command, 0, '   string ":1.6"\n', "")

        with patch("tests.snap.speech_check.providers.subprocess.run", side_effect=dbus_send):
            self.assertEqual(Provider(ESPEAK_PROVIDER).ensure_running(), ":1.6")

        self.assertEqual(len(activations), 1)

    def test_ensure_running_caches_the_resolved_owner(self) -> None:
        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean true\n", "")
            return subprocess.CompletedProcess(command, 0, '   string ":1.6"\n', "")

        with (
            patch("tests.snap.speech_check.providers.subprocess.run", side_effect=dbus_send) as run,
        ):
            provider = Provider(ESPEAK_PROVIDER)
            provider.ensure_running()
            provider.ensure_running()

        # One NameHasOwner plus one GetNameOwner; the cached owner skips the rest.
        self.assertEqual(run.call_count, 2)

    def test_ensure_running_reports_activation_failure(self) -> None:
        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean false\n", "")
            return subprocess.CompletedProcess(command, 1, "", "service unavailable")

        with (
            patch("tests.snap.speech_check.providers.subprocess.run", side_effect=dbus_send),
            self.assertRaisesRegex(
                SpeechCheckError,
                f"could not start provider {ESPEAK_PROVIDER}: service unavailable",
            ),
        ):
            Provider(ESPEAK_PROVIDER).ensure_running()


class VoiceTests(unittest.TestCase):
    def test_component_name_uses_snap_format(self) -> None:
        self.assertEqual(
            Voice("en_GB-alan-medium").component_name,
            "voices-en-gb-alan-medium",
        )

    def test_phrase_reads_the_catalog_test_phrase(self) -> None:
        with patch(
            "tests.snap.speech_check.voice.run_checked", return_value="Hello.\n"
        ) as run_checked:
            self.assertEqual(Voice("en_GB-alan-medium").phrase, "Hello.")

        run_checked.assert_called_once()
        self.assertTrue(run_checked.call_args.args[0][-1].endswith("voices.yaml"))

    def test_reject_empty_or_null_test_phrase(self) -> None:
        for phrase in ("", "null\n"):
            with (
                self.subTest(phrase=phrase),
                patch(
                    "tests.snap.speech_check.voice.run_checked",
                    return_value=phrase,
                ),
                self.assertRaisesRegex(SpeechCheckError, "empty test phrase"),
            ):
                Voice("en_GB-alan-medium").phrase


class RecorderTests(unittest.TestCase):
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

    def test_start_records_from_the_sink_monitor(self) -> None:
        sources = "12 spiel-test.monitor module-null-sink.c RUNNING\n"
        process = Mock()
        process.poll.return_value = None
        with (
            patch("tests.snap.speech_check.recorder.time.monotonic_ns", return_value=1250),
            patch(
                "tests.snap.speech_check.recorder.subprocess.Popen", return_value=process
            ) as popen,
        ):
            recorder_name = f"speech-recorder-{os.getpid()}-1250"
            source_outputs = (
                "Source Output #17\n"
                "    Source: 12\n"
                "    Properties:\n"
                f'        application.name = "{recorder_name}"\n'
            )
            with patch(
                "tests.snap.speech_check.recorder.run_pactl",
                side_effect=[sources, source_outputs],
            ) as run_pactl:
                recorder = Recorder(Sink(), Path("speech.wav"))
                recorder.start()

        self.assertEqual(
            [call.args[0] for call in run_pactl.call_args_list],
            [["list", "short", "sources"], ["list", "source-outputs"]],
        )
        arguments = popen.call_args.args[0]
        self.assertEqual(arguments[0], "parecord")
        self.assertIn(f"--client-name={recorder_name}", arguments)
        self.assertIn("--file-format=wav", arguments)
        # The recorder reads the sink's monitor source, not the sink itself.
        self.assertIn("--device=spiel-test.monitor", arguments)
        self.assertIn("--rate=44100", arguments)
        self.assertIn("--channels=2", arguments)
        self.assertEqual(recorder.process, popen.return_value)

    def test_start_stops_when_startup_is_interrupted(self) -> None:
        process = Mock()
        process.poll.return_value = None
        with (
            patch(
                "tests.snap.speech_check.recorder.run_pactl",
                side_effect=[
                    "12 spiel-test.monitor module-null-sink.c RUNNING",
                    KeyboardInterrupt(),
                ],
            ),
            patch("tests.snap.speech_check.recorder.subprocess.Popen", return_value=process) as popen,
            patch("tests.snap.speech_check.recorder.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            Recorder(Sink(), Path("speech.wav")).start()

        # The recorder reads the sink's monitor source, not the sink itself.
        self.assertIn(
            "--device=spiel-test.monitor", popen.call_args.args[0]
        )
        stop_process.assert_called_once_with(process, signal.SIGINT)

    def test_start_rejects_a_recorder_that_exits_early(self) -> None:
        process = Mock()
        process.poll.return_value = 1
        with (
            patch(
                "tests.snap.speech_check.recorder.run_pactl",
                return_value="12 spiel-test.monitor module-null-sink.c RUNNING",
            ),
            patch("tests.snap.speech_check.recorder.subprocess.Popen", return_value=process),
            patch(
                "tests.snap.speech_check.recorder.stop_process", return_value=("", "parecord died")
            ) as stop_process,
            self.assertRaisesRegex(
                SpeechCheckError,
                "could not record from the silent Workshop: parecord died",
            ),
        ):
            Recorder(Sink(), Path("speech.wav")).start()

        # The failure is stopped on the way out and again by the cleanup
        # handler, mirroring the original stop-on-every-exit-path behavior.
        stop_process.assert_called_with(process, signal.SIGINT)

    def test_start_times_out_waiting_for_the_recorder_stream(self) -> None:
        process = Mock()
        process.poll.return_value = None
        with (
            patch(
                "tests.snap.speech_check.recorder.run_pactl",
                return_value="12 spiel-test.monitor module-null-sink.c RUNNING",
            ),
            patch(
                "tests.snap.speech_check.recorder.time.monotonic",
                side_effect=[time.monotonic(), time.monotonic() + 999],
            ),
            patch("tests.snap.speech_check.recorder.subprocess.Popen", return_value=process),
            patch("tests.snap.speech_check.recorder.stop_process", return_value=("", "slow")) as stop_process,
            self.assertRaisesRegex(
                SpeechCheckError,
                "timed out waiting for silent Workshop recorder stream: slow",
            ),
        ):
            Recorder(Sink(), Path("speech.wav")).start()

        stop_process.assert_called_once_with(process, signal.SIGINT)

    def test_stop_accepts_a_clean_interruption(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.returncode = -signal.SIGINT
        recorder = Recorder(Sink(), Path("speech.wav"))
        recorder.process = process
        with patch("tests.snap.speech_check.recorder.stop_process", return_value=("", "")) as stop_process:
            recorder.stop()

        stop_process.assert_called_once_with(process, signal.SIGINT)
        self.assertIsNone(recorder.error)

    def test_stop_reports_a_failed_recorder(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.returncode = 1
        recorder = Recorder(Sink(), Path("speech.wav"))
        recorder.process = process
        with patch("tests.snap.speech_check.recorder.stop_process", return_value=("", "disk full")):
            recorder.stop()

        self.assertIsNotNone(recorder.error)
        assert recorder.error is not None
        self.assertIn("audio recorder failed during speech (exit 1)", recorder.error)
        self.assertIn("disk full", recorder.error)

    def test_stop_reports_a_recorder_that_exited_before_speech(self) -> None:
        process = Mock()
        process.poll.return_value = 1
        process.returncode = 0
        recorder = Recorder(Sink(), Path("speech.wav"))
        recorder.process = process
        with patch("tests.snap.speech_check.recorder.stop_process", return_value=("", "")):
            recorder.stop()

        self.assertIsNotNone(recorder.error)
        assert recorder.error is not None
        self.assertIn("audio recorder failed during speech (exit 0)", recorder.error)


class MonitorTests(unittest.TestCase):
    def test_start_matches_the_provider_owner_traffic(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.stdout = Mock()
        process.stdout.fileno.return_value = 7
        process.stderr = None
        with (
            patch("tests.snap.speech_check.monitor.subprocess.Popen", return_value=process) as popen,
            patch("tests.snap.speech_check.monitor.select.select", return_value=([7], [], [])),
            patch("tests.snap.speech_check.monitor.os.read", return_value=b"member=NameLost\n"),
        ):
            monitor = Monitor(":1.6")
            monitor.start()

        arguments = popen.call_args.args[0]
        self.assertEqual(arguments[0], "dbus-monitor")
        self.assertIn("--session", arguments)
        self.assertIn(DBUS_MATCH, arguments)
        self.assertIn("type='method_return',sender=':1.6'", arguments)
        self.assertIn("type='error',sender=':1.6'", arguments)
        self.assertEqual(monitor.process, process)
        self.assertEqual(monitor.output, "member=NameLost\n")

    def test_start_stops_when_startup_is_interrupted(self) -> None:
        process = Mock()
        process.stdout = Mock()
        process.poll.return_value = None
        with (
            patch("tests.snap.speech_check.monitor.subprocess.Popen", return_value=process),
            patch("tests.snap.speech_check.monitor.select.select", side_effect=KeyboardInterrupt),
            patch("tests.snap.speech_check.monitor.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            Monitor(":1.6").start()

        stop_process.assert_called_once_with(process, signal.SIGTERM)

    def test_start_rejects_a_monitor_that_exits_early(self) -> None:
        process = Mock()
        process.poll.return_value = 5
        process.communicate.return_value = ("monitor out", "monitor err")
        with patch("tests.snap.speech_check.monitor.subprocess.Popen", return_value=process):
            with self.assertRaisesRegex(
                SpeechCheckError, "could not start D-Bus speech monitor: monitor outmonitor err"
            ):
                Monitor(":1.6").start()

    def test_start_times_out_waiting_for_readiness(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.stdout = Mock()
        with (
            patch("tests.snap.speech_check.monitor.subprocess.Popen", return_value=process),
            patch("tests.snap.speech_check.monitor.select.select", return_value=([], [], [])),
            patch(
                "tests.snap.speech_check.monitor.stop_process", return_value=("", "last err")
            ),
            self.assertRaisesRegex(
                SpeechCheckError, "timed out waiting for D-Bus speech monitor readiness"
            ),
        ):
            Monitor(":1.6").start()

    def test_stop_accepts_a_sigterm_terminated_monitor(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.returncode = -signal.SIGTERM
        monitor = Monitor(":1.6")
        monitor.process = process
        monitor.stop()

        process.send_signal.assert_called_once_with(signal.SIGTERM)
        self.assertIsNone(monitor.error)

    def test_stop_reports_a_failed_monitor(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.returncode = 1
        monitor = Monitor(":1.6")
        monitor.process = process
        monitor._stderr_parts.append("monitor stderr")

        monitor.stop()

        self.assertIsNotNone(monitor.error)
        assert monitor.error is not None
        self.assertIn("D-Bus speech monitor failed (exit 1)", monitor.error)
        self.assertIn("monitor stderr", monitor.error)

    def test_stop_reports_a_monitor_that_exited_before_speech(self) -> None:
        process = Mock()
        process.poll.return_value = 5
        process.returncode = 0
        monitor = Monitor(":1.6")
        monitor.process = process

        monitor.stop()

        process.send_signal.assert_not_called()
        self.assertIsNotNone(monitor.error)
        assert monitor.error is not None
        self.assertIn("D-Bus speech monitor failed (exit 0)", monitor.error)

    def test_stop_raises_on_drain_reader_errors(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.returncode = -signal.SIGTERM
        monitor = Monitor(":1.6")
        monitor.process = process
        monitor._reader_errors.append("could not read D-Bus monitor output: boom")

        with self.assertRaisesRegex(
            SpeechCheckError, "could not read D-Bus monitor output: boom"
        ):
            monitor.stop()

    def test_drains_both_output_streams_while_the_speech_runs(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            marker = Path(directory) / "written"
            script = (
                "import pathlib, sys, time; "
                "sys.stdout.write('x' * 262144); "
                "sys.stdout.write('member=NameLost\\n'); "
                "sys.stdout.flush(); "
                "sys.stderr.write('y' * 262144); "
                "sys.stderr.flush(); "
                "pathlib.Path(sys.argv[1]).touch(); "
                "time.sleep(60)"
            )
            writer = subprocess.Popen(
                [sys.executable, "-c", script, str(marker)],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            monitor = Monitor(":1.6")
            try:
                with patch(
                    "tests.snap.speech_check.monitor.subprocess.Popen", return_value=writer
                ):
                    monitor.start()
                # The readiness wait already drained everything the monitor
                # wrote to stdout.
                self.assertGreaterEqual(monitor.output.count("x"), 262144)
                self.assertIn("member=NameLost", monitor.output)
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and not marker.exists():
                    time.sleep(0.02)
            finally:
                monitor.stop()

            # The reader joined at EOF, so stderr was drained too and the
            # writer reached its marker instead of blocking on a full pipe.
            self.assertTrue(marker.exists())
            self.assertEqual(
                sum(len(part) for part in monitor._stderr_parts), 262144
            )
            self.assertIsNone(monitor.error)


class RecordingTests(unittest.TestCase):
    def test_silence_fails_audio_validation(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "silence.wav"
            with wave.open(str(path), "wb") as output:
                output.setnchannels(1)
                output.setsampwidth(2)
                output.setframerate(44100)
                output.writeframes(b"\0\0" * 44100)

            with self.assertRaisesRegex(SpeechCheckError, "no audio"):
                Recording(path).validate()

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

            stats = Recording(path).validate()

            self.assertGreater(stats.rms, 0)
            self.assertEqual(stats.peak, 1000)


class SpeechCheckTests(unittest.TestCase):
    def make_started_monitor(self, output: str) -> Mock:
        monitor = Mock()
        monitor.output = output
        monitor.error = None
        return monitor

    def test_speech_uses_the_requested_provider_and_voice(self) -> None:
        monitor = self.make_started_monitor(
            synthesis_exchange(":1.6", "Hello, world!", "Alex", "")
        )
        command = Mock()
        command.communicate.return_value = ("", "")
        command.returncode = 0
        with (
            patch("tests.snap.speech_check.Provider") as provider_cls,
            patch("tests.snap.speech_check.check.Monitor", return_value=monitor) as monitor_cls,
            patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command) as popen,
        ):
            provider = provider_cls.return_value
            provider.bus_name = ESPEAK_PROVIDER
            provider.ensure_running.return_value = ":1.6"
            stats = SpeechCheck(provider, "Alex", "Hello, world!", False).run()

        self.assertIsNone(stats)
        provider.ensure_running.assert_called_once_with()
        monitor_cls.assert_called_once_with(":1.6")
        monitor.start.assert_called_once_with()
        monitor.stop.assert_called_once_with()
        command_args = popen.call_args.args[0]
        self.assertEqual(command_args[command_args.index("-p") + 1], ESPEAK_PROVIDER)
        self.assertEqual(command_args[command_args.index("-v") + 1], "Alex")
        self.assertIsNone(popen.call_args.kwargs["env"])

    def test_speech_skips_owner_resolution_when_owner_is_known(self) -> None:
        monitor = self.make_started_monitor(
            synthesis_exchange(":1.6", "Hello, world!", "Alex", "")
        )
        command = Mock()
        command.communicate.return_value = ("", "")
        command.returncode = 0
        with (
            patch("tests.snap.speech_check.Provider") as provider_cls,
            patch("tests.snap.speech_check.check.Monitor", return_value=monitor),
            patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command),
        ):
            provider = provider_cls.return_value
            provider.bus_name = ESPEAK_PROVIDER
            stats = SpeechCheck(
                provider, "Alex", "Hello, world!", False, owner=":1.6"
            ).run()

        self.assertIsNone(stats)
        provider.ensure_running.assert_not_called()

    def test_captured_speech_plays_to_the_recorded_sink(self) -> None:
        monitor = self.make_started_monitor(
            synthesis_exchange(":1.6", "Hello, world!", "Alex", "")
        )
        recorder = Mock()
        recorder.error = None
        expected_stats = AudioStats(44100, 120.0, 2000, 4410)
        recording = Mock()
        recording.validate.return_value = expected_stats
        command = Mock()
        command.communicate.return_value = ("", "")
        command.returncode = 0
        with (
            patch("tests.snap.speech_check.Provider") as provider_cls,
            patch("tests.snap.speech_check.check.Monitor", return_value=monitor),
            patch("tests.snap.speech_check.check.Recorder", return_value=recorder) as recorder_cls,
            patch("tests.snap.speech_check.check.Recording", return_value=recording),
            patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command) as popen,
            patch("tests.snap.speech_check.check.time.sleep"),
        ):
            provider = provider_cls.return_value
            provider.bus_name = ESPEAK_PROVIDER
            provider.ensure_running.return_value = ":1.6"
            stats = SpeechCheck(provider, "Alex", "Hello, world!", True).run()

        self.assertEqual(stats, expected_stats)
        recorder_cls.assert_called_once()
        recorder.start.assert_called_once_with()
        recorder.stop.assert_called_once_with()
        self.assertEqual(popen.call_args.kwargs["env"]["PULSE_SINK"], "spiel-test")

    def test_speech_stops_children_when_interrupted(self) -> None:
        command = Mock()
        command.communicate.side_effect = SystemExit(143)
        monitor = Mock()
        recorder = Mock()
        with (
            patch("tests.snap.speech_check.Provider") as provider_cls,
            patch("tests.snap.speech_check.check.Monitor", return_value=monitor),
            patch("tests.snap.speech_check.check.Recorder", return_value=recorder),
            patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command),
            patch("tests.snap.speech_check.check.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(SystemExit),
        ):
            provider = provider_cls.return_value
            provider.bus_name = PIPER_PROVIDER
            provider.ensure_running.return_value = ":1.6"
            SpeechCheck(provider, "en_GB-alan-medium", "Hello.", True).run()

        # The speech command is stopped directly; the recorder's SIGINT and
        # the monitor's SIGTERM are owned by Recorder.stop and Monitor.stop.
        self.assertEqual(
            [call.args[0] for call in stop_process.call_args_list], [command]
        )
        self.assertEqual(
            [call.args[1] for call in stop_process.call_args_list], [signal.SIGTERM]
        )
        recorder.stop.assert_called_once_with()
        monitor.stop.assert_called_once_with()

    def test_speech_times_out_and_reaps_the_command(self) -> None:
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

            command = waiting_process(10)
            monitor = self.make_started_monitor(
                synthesis_exchange(":1.6", "Hello.", "en_GB-alan-medium", "")
            )
            recorder = Mock()
            recorder.error = None
            with (
                patch("tests.snap.speech_check.Provider") as provider_cls,
                patch("tests.snap.speech_check.check.Monitor", return_value=monitor),
                patch("tests.snap.speech_check.check.Recorder", return_value=recorder),
                patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command),
                patch("tests.snap.speech_check.check.SPEECH_TIMEOUT_SECONDS", 0.1),
                self.assertRaisesRegex(SpeechCheckError, "Spiel timed out"),
            ):
                provider = provider_cls.return_value
                provider.bus_name = PIPER_PROVIDER
                provider.ensure_running.return_value = ":1.6"
                SpeechCheck(
                    provider, "en_GB-alan-medium", "Hello.", True
                ).run()

            self.assertIsNotNone(command.returncode)
            self.assertNotEqual(command.returncode, 0)
            monitor.stop.assert_called_once_with()
            recorder.stop.assert_called_once_with()

    def test_speech_reports_a_failed_spiel_run(self) -> None:
        monitor = self.make_started_monitor("unused")
        command = Mock()
        command.communicate.return_value = ("", "boom")
        command.returncode = 1
        with (
            patch("tests.snap.speech_check.Provider") as provider_cls,
            patch("tests.snap.speech_check.check.Monitor", return_value=monitor),
            patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command),
            self.assertRaisesRegex(SpeechCheckError, "Spiel failed for Alex: boom"),
        ):
            provider = provider_cls.return_value
            provider.bus_name = ESPEAK_PROVIDER
            provider.ensure_running.return_value = ":1.6"
            SpeechCheck(provider, "Alex", "Hello, world!", False).run()

        monitor.stop.assert_called_once_with()


class EspeakActionTests(unittest.TestCase):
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

                monitor = Mock()
                monitor.output = synthesis_exchange(
                    ":1.6", "Hello, world!", "Alex", ""
                )
                monitor.error = None
                command = Mock()
                command.communicate.return_value = ("", "")
                command.returncode = 0
                with (
                    patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
                    patch("tests.snap.speech_check.providers.subprocess.run", side_effect=dbus_send),
                    patch("tests.snap.speech_check.check.Monitor", return_value=monitor),
                    patch("tests.snap.speech_check.check.subprocess.Popen", return_value=command),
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
            patch("tests.snap.speech_check.providers.subprocess.run", side_effect=dbus_send),
            patch("tests.snap.speech_check.check.Monitor") as monitor_cls,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(speak_espeak_main([]), 1)

        self.assertIn("service unavailable", stderr.getvalue())
        # The activation failure happens before any monitor is started.
        monitor_cls.assert_not_called()

    def test_espeak_action_uses_default_voice_and_optional_audio_capture(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("tests.snap.speak_espeak.SpeechCheck") as speech_check_cls,
            contextlib.redirect_stdout(io.StringIO()) as stdout,
        ):
            speech_check_cls.return_value.run.return_value = None
            self.assertEqual(speak_espeak_main([]), 0)
            with patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "1"}):
                self.assertEqual(speak_espeak_main([]), 0)

        self.assertEqual(
            [call.args[1:] for call in speech_check_cls.call_args_list],
            [
                ("Alex", "Hello, world!", False),
                ("Alex", "Hello, world!", True),
            ],
        )
        for call in speech_check_cls.call_args_list:
            self.assertIsInstance(call.args[0], Provider)
            self.assertEqual(call.args[0].bus_name, ESPEAK_PROVIDER)
        self.assertEqual(stdout.getvalue().count("Alex: verified eSpeak request"), 2)


class MainTests(unittest.TestCase):
    def test_main_converts_sigterm_to_cleanup_safe_exit(self) -> None:
        old_handler = signal.getsignal(signal.SIGTERM)

        def terminate_during_verification(*_args: object) -> None:
            handler = signal.getsignal(signal.SIGTERM)
            handler(signal.SIGTERM, None)

        with (
            patch(
                "tests.snap.speech_check.cli.verify_voice", side_effect=terminate_during_verification
            ),
            patch("sys.argv", ["tests.snap.speech_check", "--voice", "en_GB-alan-medium"]),
            self.assertRaises(SystemExit) as exit_error,
        ):
            main()

        self.assertEqual(exit_error.exception.code, 128 + signal.SIGTERM)
        self.assertIs(signal.getsignal(signal.SIGTERM), old_handler)

    def test_piper_check_uses_shared_capture_setting(self) -> None:
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "1"}, clear=True),
            patch("sys.argv", ["tests.snap.speech_check", "--voice", "en_GB-alan-medium"]),
            patch("tests.snap.speech_check.cli.verify_voice", return_value=[]) as verify_voice_mock,
        ):
            self.assertEqual(main(), 0)

        self.assertTrue(verify_voice_mock.call_args.args[1])

    def test_audio_file_errors_are_reported_without_traceback(self) -> None:
        for error in (OSError("missing audio"), wave.Error("invalid audio")):
            with (
                self.subTest(error=error),
                patch("tests.snap.speech_check.cli.verify_voice", side_effect=error),
                patch("sys.argv", ["tests.snap.speech_check", "--voice", "en_GB-alan-medium"]),
            ):
                stderr = io.StringIO()
                with contextlib.redirect_stderr(stderr):
                    self.assertEqual(main(), 1)
                self.assertIn(str(error), stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
