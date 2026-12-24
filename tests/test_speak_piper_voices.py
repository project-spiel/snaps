#!/usr/bin/env python3
"""Unit tests for the piper-voices speak action script, with everything mocked."""

import contextlib
import io
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from tasks.speak_piper_voices import main as speak_voices_main


class SpeakPiperVoicesTests(unittest.TestCase):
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
                "tasks.speak_piper_voices.run_voice_check", return_value=0
            ) as run_voice_check,
        ):
            self.assertEqual(
                speak_voices_main(["tasks.speak_piper_voices.py", "en_GB-alan-medium"]),
                0,
            )

        run_voice_check.assert_called_once_with(
            "en_GB-alan-medium", True, Path("output/test-snaps")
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
                "tasks.speak_piper_voices.run_voice_check", return_value=0
            ) as run_voice_check,
        ):
            self.assertEqual(
                speak_voices_main(
                    ["tasks.speak_piper_voices.py", "sr_RS-serbski_institut-medium#1"]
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
            patch("tasks.speak_piper_voices.run_voice_check") as run_voice_check,
            contextlib.redirect_stderr(stderr),
        ):
            self.assertEqual(
                speak_voices_main(["tasks.speak_piper_voices.py", "no-such-voice#0"]),
                1,
            )

        self.assertIn("unknown voice 'no-such-voice#0'", stderr.getvalue())
        self.assertIn('"#<speaker>" suffixes', stderr.getvalue())
        run_voice_check.assert_not_called()


if __name__ == "__main__":
    unittest.main()
