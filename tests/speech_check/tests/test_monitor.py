#!/usr/bin/env python3
"""Unit tests for the D-Bus monitor and its SynthesisLog parsing."""

import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from tests.speech_check import (
    DBUS_MATCH,
    Monitor,
    SpeechCheckError,
    SynthesisLog,
)
from tests.speech_check.tests.speech_fixtures import (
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


class MonitorTests(unittest.TestCase):
    def test_start_matches_the_provider_owner_traffic(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.stdout = Mock()
        process.stdout.fileno.return_value = 7
        process.stderr = None
        with (
            patch("tests.speech_check.monitor.subprocess.Popen", return_value=process) as popen,
            patch("tests.speech_check.monitor.select.select", return_value=([7], [], [])),
            patch("tests.speech_check.monitor.os.read", return_value=b"member=NameLost\n"),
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
            patch("tests.speech_check.monitor.subprocess.Popen", return_value=process),
            patch("tests.speech_check.monitor.select.select", side_effect=KeyboardInterrupt),
            patch("tests.speech_check.monitor.stop_process", return_value=("", "")) as stop_process,
            self.assertRaises(KeyboardInterrupt),
        ):
            Monitor(":1.6").start()

        stop_process.assert_called_once_with(process, signal.SIGTERM)

    def test_start_rejects_a_monitor_that_exits_early(self) -> None:
        process = Mock()
        process.poll.return_value = 5
        process.communicate.return_value = ("monitor out", "monitor err")
        with patch("tests.speech_check.monitor.subprocess.Popen", return_value=process):
            with self.assertRaisesRegex(
                SpeechCheckError, "could not start D-Bus speech monitor: monitor outmonitor err"
            ):
                Monitor(":1.6").start()

    def test_start_times_out_waiting_for_readiness(self) -> None:
        process = Mock()
        process.poll.return_value = None
        process.stdout = Mock()
        with (
            patch("tests.speech_check.monitor.subprocess.Popen", return_value=process),
            patch("tests.speech_check.monitor.select.select", return_value=([], [], [])),
            patch(
                "tests.speech_check.monitor.stop_process", return_value=("", "last err")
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
                    "tests.speech_check.monitor.subprocess.Popen", return_value=writer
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


if __name__ == "__main__":
    unittest.main()
