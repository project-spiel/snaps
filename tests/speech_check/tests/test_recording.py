#!/usr/bin/env python3
"""Unit tests for captured-audio validation."""

import tempfile
import unittest
import wave
from pathlib import Path

from tests.speech_check import Recording, SpeechCheckError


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


if __name__ == "__main__":
    unittest.main()
