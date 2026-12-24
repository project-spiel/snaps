"""Validation of the WAV audio captured during speech."""

import array
import math
import sys
import wave
from dataclasses import dataclass
from pathlib import Path

from .providers import SpeechCheckError


MIN_AUDIO_RMS = 50
MIN_ACTIVE_DURATION_SECONDS = 0.1


@dataclass(frozen=True)
class AudioStats:
    sample_rate: int
    rms: float
    peak: int
    active_frames: int


class Recording:
    """A captured WAV recording, checked for audible speech."""

    def __init__(self, path: Path) -> None:
        self.path = path

    @property
    def stats(self) -> AudioStats:
        with wave.open(str(self.path), "rb") as recording:
            sample_rate = recording.getframerate()
            channels = recording.getnchannels()
            if recording.getsampwidth() != 2 or channels < 1:
                raise SpeechCheckError("recording must contain 16-bit PCM audio")
            data = recording.readframes(recording.getnframes())

        samples = array.array("h")
        samples.frombytes(data)
        if sys.byteorder == "big":
            samples.byteswap()

        frames = len(samples) // channels
        active_frames = sum(
            any(samples[index * channels + channel] for channel in range(channels))
            for index in range(frames)
        )
        peak = max((abs(sample) for sample in samples), default=0)
        rms = (
            math.sqrt(sum(sample * sample for sample in samples) / len(samples))
            if samples
            else 0
        )
        return AudioStats(sample_rate, rms, peak, active_frames)

    def validate(self) -> AudioStats:
        """Return the recording's stats, requiring audible speech."""
        stats = self.stats
        minimum_active_frames = int(stats.sample_rate * MIN_ACTIVE_DURATION_SECONDS)
        if stats.rms < MIN_AUDIO_RMS or stats.active_frames < minimum_active_frames:
            raise SpeechCheckError(
                f"no audio detected (RMS {stats.rms:.2f}, "
                f"{stats.active_frames} active frames)"
            )
        return stats
