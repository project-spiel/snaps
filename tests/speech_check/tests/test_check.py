#!/usr/bin/env python3
"""Unit tests for the end-to-end SpeechCheck orchestration."""

import contextlib
import io
import signal
import subprocess
import sys
import unittest
from unittest.mock import Mock, patch

from tests.speech_check import (
    AudioStats,
    EspeakProvider,
    PiperProvider,
    SpeechCheck,
    SpeechCheckError,
)
from tests.speech_check.tests.speech_fixtures import synthesis_exchange


class SpeechCheckTests(unittest.TestCase):
    def setUp(self) -> None:
        # SpeechCheck echoes each command it is about to run on stderr, for
        # the humans watching real runs; these mocked runs would print one
        # echo per test.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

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
            patch("tests.speech_check.Provider") as provider_cls,
            patch("tests.speech_check.check.Monitor", return_value=monitor) as monitor_cls,
            patch("tests.speech_check.check.subprocess.Popen", return_value=command) as popen,
        ):
            provider = provider_cls.return_value
            provider.bus_name = EspeakProvider.bus_name
            provider.ensure_running.return_value = ":1.6"
            stats = SpeechCheck(provider, "Alex", "Hello, world!", False).run()

        self.assertIsNone(stats)
        provider.ensure_running.assert_called_once_with()
        monitor_cls.assert_called_once_with(":1.6")
        monitor.start.assert_called_once_with()
        monitor.stop.assert_called_once_with()
        command_args = popen.call_args.args[0]
        self.assertEqual(command_args[command_args.index("-p") + 1], EspeakProvider.bus_name)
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
            patch("tests.speech_check.Provider") as provider_cls,
            patch("tests.speech_check.check.Monitor", return_value=monitor),
            patch("tests.speech_check.check.subprocess.Popen", return_value=command),
        ):
            provider = provider_cls.return_value
            provider.bus_name = EspeakProvider.bus_name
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
            patch("tests.speech_check.Provider") as provider_cls,
            patch("tests.speech_check.check.Monitor", return_value=monitor),
            patch("tests.speech_check.check.Recorder", return_value=recorder) as recorder_cls,
            patch("tests.speech_check.check.Recording", return_value=recording),
            patch("tests.speech_check.check.subprocess.Popen", return_value=command) as popen,
            patch("tests.speech_check.check.time.sleep"),
        ):
            provider = provider_cls.return_value
            provider.bus_name = EspeakProvider.bus_name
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
            patch("tests.speech_check.Provider") as provider_cls,
            patch("tests.speech_check.check.Monitor", return_value=monitor),
            patch("tests.speech_check.check.Recorder", return_value=recorder),
            patch("tests.speech_check.check.subprocess.Popen", return_value=command),
            patch("tests.speech_check.check.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(SystemExit),
        ):
            provider = provider_cls.return_value
            provider.bus_name = PiperProvider.bus_name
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
                patch("tests.speech_check.Provider") as provider_cls,
                patch("tests.speech_check.check.Monitor", return_value=monitor),
                patch("tests.speech_check.check.Recorder", return_value=recorder),
                patch("tests.speech_check.check.subprocess.Popen", return_value=command),
                patch("tests.speech_check.check.SPEECH_TIMEOUT_SECONDS", 0.1),
                self.assertRaisesRegex(SpeechCheckError, "Spiel timed out"),
            ):
                provider = provider_cls.return_value
                provider.bus_name = PiperProvider.bus_name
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
            patch("tests.speech_check.Provider") as provider_cls,
            patch("tests.speech_check.check.Monitor", return_value=monitor),
            patch("tests.speech_check.check.subprocess.Popen", return_value=command),
            self.assertRaisesRegex(SpeechCheckError, "Spiel failed for Alex: boom"),
        ):
            provider = provider_cls.return_value
            provider.bus_name = EspeakProvider.bus_name
            provider.ensure_running.return_value = ":1.6"
            SpeechCheck(provider, "Alex", "Hello, world!", False).run()

        monitor.stop.assert_called_once_with()


if __name__ == "__main__":
    unittest.main()
