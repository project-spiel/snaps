#!/usr/bin/env python3
"""Unit tests for the speak action script, with everything mocked."""

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

import yaml

from tasks.check_speech import main as speak_main
from tests.speech_check import EspeakProvider, PiperProvider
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
                    self.assertIn("string:org.espeak.Speech.Provider", command)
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
                    self.assertEqual(speak_main(["espeak"]), 0)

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
            self.assertEqual(speak_main(["espeak"]), 1)

        self.assertIn("service unavailable", stderr.getvalue())
        # The activation failure happens before any monitor is started.
        monitor_cls.assert_not_called()

    def test_espeak_action_uses_default_voice_and_optional_audio_capture(self) -> None:
        with (
            patch.dict(os.environ, {}, clear=True),
            patch(
                "tests.speech_check.SpeechCheck.check_voice", return_value=0
            ) as check_voice,
        ):
            self.assertEqual(speak_main(["espeak"]), 0)
            with patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "1"}):
                self.assertEqual(speak_main(["espeak"]), 0)

        self.assertEqual(
            [call.args[1:] for call in check_voice.call_args_list],
            [
                ("Alex", False),
                ("Alex", True),
            ],
        )
        for call in check_voice.call_args_list:
            self.assertIsInstance(call.args[0], EspeakProvider)
            self.assertEqual(call.kwargs, {"phrase": "Hello, world!"})


class PiperActionTests(unittest.TestCase):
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
                "tests.speech_check.SpeechCheck.check_voice", return_value=0
            ) as check_voice,
        ):
            self.assertEqual(
                speak_main(["piper", "en_GB-alan-medium"]),
                0,
            )

        check_voice.assert_called_once()
        self.assertIsInstance(check_voice.call_args.args[0], PiperProvider)
        self.assertEqual(
            check_voice.call_args.args[1:],
            ("en_GB-alan-medium", True, Path("output/test-snaps")),
        )

    def test_audible_workshop_action_does_not_capture_audio(self) -> None:
        # The audible workshop's speak actions run the scripts with audio
        # capture off; the actions are checked against stub scripts that
        # print their capture setting and arguments.
        root = Path(__file__).resolve().parents[1]
        actions = yaml.safe_load((root / ".workshop/audible.yaml").read_text())["actions"]
        with tempfile.TemporaryDirectory() as directory:
            scripts = Path(directory) / "tasks"
            scripts.mkdir(parents=True)
            (Path(directory) / "tasks/__init__.py").touch()
            (scripts / "check_speech.py").write_text(
                "import os, sys\n"
                "print(os.environ.get('SPEECH_CAPTURE_AUDIO'))\n"
                "print(*sys.argv[1:], sep='\\n')\n"
            )
            for action, args in (
                ("speak", ["en_GB-alan-medium"]),
                ("speak-espeak", ["--voice", "Alex"]),
            ):
                with self.subTest(action=action):
                    result = subprocess.run(
                        ["bash", "-c", actions[action], "workshop", *args],
                        cwd=directory,
                        env={**os.environ, "SPEECH_CAPTURE_AUDIO": "1"},
                        text=True,
                        capture_output=True,
                        check=True,
                    )
                    provider = "piper" if action == "speak" else "espeak"
                    self.assertEqual(
                        result.stdout.splitlines(), ["0", provider, *args]
                    )

    def test_workshop_speak_action_accepts_speaker_suffix(self) -> None:
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
            patch(
                "tests.speech_check.SpeechCheck.check_voice", return_value=0
            ) as check_voice,
        ):
            self.assertEqual(
                speak_main(["piper", "sr_RS-serbski_institut-medium#1"]),
                0,
            )

        check_voice.assert_called_once()
        self.assertIsInstance(check_voice.call_args.args[0], PiperProvider)
        self.assertEqual(
            check_voice.call_args.args[1:],
            ("sr_RS-serbski_institut-medium#1", False, Path("output/snaps")),
        )

    def test_workshop_speak_action_rejects_unknown_speaker_suffix(self) -> None:
        stderr = io.StringIO()
        with (
            patch.dict(os.environ, {"SPEECH_CAPTURE_AUDIO": "0"}),
            patch("tests.speech_check.SpeechCheck.check_voice") as check_voice,
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(speak_main(["piper", "no-such-voice#0"]), 1)

        self.assertIn("unknown voice 'no-such-voice#0'", stderr.getvalue())
        self.assertIn('"#<speaker>" suffixes', stderr.getvalue())
        check_voice.assert_not_called()


if __name__ == "__main__":
    unittest.main()
