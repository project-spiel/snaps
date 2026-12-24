#!/usr/bin/env python3
"""Unit tests for the capture sink and its recorder."""

import os
import signal
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.speech_check import (
    Recorder,
    Sink,
    SpeechCheckError,
    recorder_stream_is_ready,
)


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
            patch("tests.speech_check.recorder.time.monotonic_ns", return_value=1250),
            patch(
                "tests.speech_check.recorder.subprocess.Popen", return_value=process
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
                "tests.speech_check.recorder.run_pactl",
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
                "tests.speech_check.recorder.run_pactl",
                side_effect=[
                    "12 spiel-test.monitor module-null-sink.c RUNNING",
                    KeyboardInterrupt(),
                ],
            ),
            patch("tests.speech_check.recorder.subprocess.Popen", return_value=process) as popen,
            patch("tests.speech_check.recorder.stop_process", return_value=("", "")) as stop_process,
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
                "tests.speech_check.recorder.run_pactl",
                return_value="12 spiel-test.monitor module-null-sink.c RUNNING",
            ),
            patch("tests.speech_check.recorder.subprocess.Popen", return_value=process),
            patch(
                "tests.speech_check.recorder.stop_process", return_value=("", "parecord died")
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
                "tests.speech_check.recorder.run_pactl",
                return_value="12 spiel-test.monitor module-null-sink.c RUNNING",
            ),
            patch(
                "tests.speech_check.recorder.time.monotonic",
                side_effect=[time.monotonic(), time.monotonic() + 999],
            ),
            patch("tests.speech_check.recorder.subprocess.Popen", return_value=process),
            patch("tests.speech_check.recorder.stop_process", return_value=("", "slow")) as stop_process,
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
        with patch("tests.speech_check.recorder.stop_process", return_value=("", "")) as stop_process:
            recorder.stop()

        stop_process.assert_called_once_with(process, signal.SIGINT)
        self.assertIsNone(recorder.error)

    def test_stop_reports_a_failed_recorder(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.returncode = 1
        recorder = Recorder(Sink(), Path("speech.wav"))
        recorder.process = process
        with patch("tests.speech_check.recorder.stop_process", return_value=("", "disk full")):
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
        with patch("tests.speech_check.recorder.stop_process", return_value=("", "")):
            recorder.stop()

        self.assertIsNotNone(recorder.error)
        assert recorder.error is not None
        self.assertIn("audio recorder failed during speech (exit 0)", recorder.error)


if __name__ == "__main__":
    unittest.main()
