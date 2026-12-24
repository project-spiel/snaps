"""One end-to-end synthesis request, verified against bus and audio."""

import shlex
import signal
import subprocess
import sys
import tempfile
import time
import wave
from pathlib import Path

from .monitor import Monitor, SynthesisLog
from .providers import Provider, SpeechCheckError, stop_process
from .recorder import Recorder, Sink
from .recording import Recording
from .voice import Voice


SPEECH_TIMEOUT_SECONDS = 300
CAPTURE_DRAIN_SECONDS = 0.2


def handle_sigterm(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


class SpeechCheck:
    """Verifies synthesis requests against the bus traffic and audio.

    An instance runs one request (`run`); the `check_voice` classmethod
    verifies a whole voice, reporting each request's result.
    """

    def __init__(
        self,
        provider: Provider,
        voice: str,
        phrase: str,
        capture_audio: bool,
        owner: str | None = None,
    ) -> None:
        self.provider = provider
        self.voice = voice
        self.phrase = phrase
        self.capture_audio = capture_audio
        self.owner = owner

    def run(self) -> AudioStats | None:
        """Speak the phrase and return the captured audio's stats, or None."""
        with tempfile.TemporaryDirectory() as directory:
            recording_path = Path(directory) / "speech.wav"
            owner = (
                self.owner if self.owner is not None else self.provider.ensure_running()
            )
            monitor_output = self._speak(Monitor(owner), recording_path)
            SynthesisLog(monitor_output).validate(owner, self.voice)

            if not self.capture_audio:
                return None
            return Recording(recording_path).validate()

    def _speak(self, monitor: Monitor, recording_path: Path) -> str:
        """Speak the phrase under `monitor`, cleaning up every child."""
        sink = Sink()
        recorder = Recorder(sink, recording_path) if self.capture_audio else None
        command_env = sink.playback_environment() if self.capture_audio else None
        recorder_error: str | None = None
        monitor_error: str | None = None
        speech_result: subprocess.CompletedProcess[str] | None = None
        try:
            monitor.start()
            if recorder is not None:
                recorder.start()

            command_args = [
                "orca-spiel.spiel",
                "-p",
                self.provider.bus_name,
                "-v",
                self.voice,
                self.phrase,
            ]
            # Show the command (including the text being spoken) as it runs.
            print(shlex.join(command_args), file=sys.stderr, flush=True)
            command_process = subprocess.Popen(
                command_args,
                env=command_env,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                stdout, stderr = command_process.communicate(
                    timeout=SPEECH_TIMEOUT_SECONDS
                )
            except BaseException:
                stop_process(command_process, signal.SIGTERM)
                raise
            speech_result = subprocess.CompletedProcess(
                command_args,
                command_process.returncode,
                stdout or "",
                stderr or "",
            )
            if recorder is not None:
                # Let PulseAudio flush the final queued samples into the monitor.
                time.sleep(CAPTURE_DRAIN_SECONDS)
        except subprocess.TimeoutExpired as error:
            raise SpeechCheckError(
                f"Spiel timed out after {error.timeout} seconds"
            ) from error
        finally:
            if recorder is not None:
                recorder.stop()
                recorder_error = recorder.error
            monitor.stop()
            monitor_error = monitor.error

        if recorder_error:
            raise SpeechCheckError(recorder_error)
        if monitor_error:
            raise SpeechCheckError(monitor_error)
        if speech_result is None:
            raise SpeechCheckError("Spiel did not run")
        if speech_result.returncode != 0:
            raise SpeechCheckError(
                f"Spiel failed for {self.voice}: "
                f"{speech_result.stderr or speech_result.stdout}"
            )
        return monitor.output

    @classmethod
    def check_voice(
        cls,
        provider: Provider,
        voice: str,
        capture_audio: bool,
        snap_output_dir: Path | None = None,
        phrase: str | None = None,
    ) -> int:
        """Speak to `provider` as `voice`, verify it, and report it.

        With `snap_output_dir`, `voice` is a Piper catalog voice: its snap
        component is installed on demand, every speaker the model declares
        must be listed, and the catalog's test phrase is verified (a
        "#<speaker>" suffix selects one speaker). Without it, `phrase` is
        verified as-is.

        Prints one result line as each request is verified, or the failure
        to stderr; returns the exit status.
        """
        previous_sigterm_handler = signal.signal(signal.SIGTERM, handle_sigterm)
        try:
            if snap_output_dir is not None:
                catalog_voice = Voice(voice)
                catalog_voice.ensure_component(snap_output_dir)
                phrase = catalog_voice.phrase
                variants = catalog_voice.check_speaker_listing(
                    provider.listed_voices()
                )
                owner = provider.ensure_running()
            else:
                if phrase is None:
                    raise ValueError(
                        "checking a voice outside the Piper catalog "
                        "requires a phrase"
                    )
                variants = [voice]
                owner = None

            provider_name = provider.name
            for identifier in variants:
                stats = cls(
                    provider, identifier, phrase, capture_audio, owner=owner
                ).run()
                if stats is not None:
                    print(
                        f"{identifier}: verified {provider_name} request and audio "
                        f"(RMS {stats.rms:.2f}, peak {stats.peak})"
                    )
                else:
                    print(f"{identifier}: verified {provider_name} request")
        except (SpeechCheckError, OSError, EOFError, wave.Error) as error:
            print(f"{voice}: {error}", file=sys.stderr)
            return 1
        finally:
            signal.signal(signal.SIGTERM, previous_sigterm_handler)
        return 0
