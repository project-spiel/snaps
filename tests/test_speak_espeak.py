#!/usr/bin/env python3
"""Unit tests for the eSpeak speech-check action script."""

import contextlib
import io
import os
import subprocess
import unittest
from unittest.mock import Mock, patch

from tests.speak_espeak import main as speak_espeak_main
from tests.speech_check import ESPEAK_PROVIDER, Provider
from tests.speech_check.tests.speech_fixtures import synthesis_exchange


class EspeakActionTests(unittest.TestCase):
    def setUp(self) -> None:
        # SpeechCheck echoes each command it is about to run on stderr, for
        # the humans watching real runs; these mocked runs would print one
        # echo per synthesized phrase.
        self.enterContext(contextlib.redirect_stderr(io.StringIO()))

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
                    patch("tests.speech_check.providers.subprocess.run", side_effect=dbus_send),
                    patch("tests.speech_check.check.Monitor", return_value=monitor),
                    patch("tests.speech_check.check.subprocess.Popen", return_value=command),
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
            patch("tests.speech_check.providers.subprocess.run", side_effect=dbus_send),
            patch("tests.speech_check.check.Monitor") as monitor_cls,
            contextlib.redirect_stderr(io.StringIO()) as stderr,
        ):
            self.assertEqual(speak_espeak_main([]), 1)

        self.assertIn("service unavailable", stderr.getvalue())
        # The activation failure happens before any monitor is started.
        monitor_cls.assert_not_called()

    def test_espeak_action_uses_default_voice_and_optional_audio_capture(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch("tests.speak_espeak.SpeechCheck") as speech_check_cls,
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


if __name__ == "__main__":
    unittest.main()
