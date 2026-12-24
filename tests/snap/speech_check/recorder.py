"""The capture side: the silent sink speech plays to and its recorder."""

import os
import re
import signal
import subprocess
import time
from pathlib import Path

from .providers import SpeechCheckError, run_checked, stop_process


CAPTURE_SINK = "spiel-test"
RECORDER_START_TIMEOUT_SECONDS = 5


def pulse_environment() -> dict[str, str]:
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


def run_pactl(arguments: list[str], failure_message: str) -> str:
    return run_checked(["pactl", *arguments], failure_message, env=pulse_environment())


def recorder_stream_is_ready(
    source_outputs: str, source_id: str, recorder_name: str
) -> bool:
    for output in re.split(
        r"^Source Output #\d+\s*$", source_outputs, flags=re.MULTILINE
    )[1:]:
        source = re.search(r"^\s+Source:\s+(\d+)\s*$", output, re.MULTILINE)
        name = re.search(
            r'^\s+application\.name\s*=\s*"([^"]+)"\s*$',
            output,
            re.MULTILINE,
        )
        if (
            source
            and name
            and source.group(1) == source_id
            and name.group(1) == recorder_name
        ):
            return True
    return False


class Sink:
    """The silent PulseAudio null-sink speech is played to while recorded."""

    def __init__(self, name: str = CAPTURE_SINK) -> None:
        self.name = name

    @property
    def monitor_source(self) -> str:
        return f"{self.name}.monitor"

    def source_id(self) -> str:
        """The PulseAudio id of this sink's monitor source."""
        sources = run_pactl(
            ["list", "short", "sources"],
            "could not list PulseAudio sources",
        )
        for line in sources.splitlines():
            fields = line.split()
            if len(fields) >= 2 and fields[1] == self.monitor_source:
                return fields[0]
        raise SpeechCheckError("silent Workshop null-sink monitor is unavailable")

    def playback_environment(self) -> dict[str, str]:
        """Environment that plays into this sink without changing the default."""
        return {**os.environ, "PULSE_SINK": self.name}


class Recorder:
    """Records the sink's monitor into a WAV file while speech plays."""

    def __init__(self, sink: Sink, recording_path: Path) -> None:
        self.sink = sink
        self.recording_path = recording_path
        self.process: subprocess.Popen[str] | None = None
        self.error: str | None = None

    def start(self) -> None:
        """Start recording and wait until its stream reaches the source."""
        source_id = self.sink.source_id()
        recorder_name = f"speech-recorder-{os.getpid()}-{time.monotonic_ns()}"
        process = subprocess.Popen(
            [
                "parecord",
                f"--client-name={recorder_name}",
                "--file-format=wav",
                f"--device={self.sink.monitor_source}",
                "--rate=44100",
                "--channels=2",
                str(self.recording_path),
            ],
            env=pulse_environment(),
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
        )

        deadline = time.monotonic() + RECORDER_START_TIMEOUT_SECONDS
        try:
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    _, stderr = stop_process(process, signal.SIGINT)
                    raise SpeechCheckError(
                        f"could not record from the silent Workshop: {stderr}"
                    )
                source_outputs = run_pactl(
                    ["list", "source-outputs"],
                    "could not list PulseAudio source outputs",
                )
                if recorder_stream_is_ready(
                    source_outputs, source_id, recorder_name
                ):
                    self.process = process
                    return
                time.sleep(0.05)
        except BaseException:
            stop_process(process, signal.SIGINT)
            raise

        _, stderr = stop_process(process, signal.SIGINT)
        raise SpeechCheckError(
            f"timed out waiting for silent Workshop recorder stream: {stderr}"
        )

    def stop(self) -> None:
        """Stop recording; record an error if the recorder misbehaved."""
        if self.process is None:
            return
        was_running = self.process.poll() is None
        _, stderr = stop_process(self.process, signal.SIGINT)
        if not was_running or self.process.returncode not in (
            0,
            -signal.SIGINT,
            128 + signal.SIGINT,
        ):
            self.error = (
                "audio recorder failed during speech "
                f"(exit {self.process.returncode}): {stderr}"
            )
