#!/usr/bin/env python3
"""Verify that a speech provider receives the requested voice and produces audio.

The check is organized around the participants of one synthesis: `Provider`
(the D-Bus service), `Voice` (a Piper catalog voice), `Sink` and `Recorder`
(the silent PulseAudio sink and its capture), `Monitor` (the session-bus
traffic), and `SpeechCheck`, which runs one request end to end and validates
what the provider received and what it played.
"""

import argparse
import array
import functools
import json
import math
import os
import re
import select
import shlex
import signal
import subprocess
import sys
import tempfile
import time
import wave
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from threading import Thread


ROOT = Path(__file__).resolve().parents[2]
VOICE_CATALOG = ROOT / "speech-provider-piper" / "voices.yaml"
# The voices directory speech-provider-piper is built with (meson
# -Dvoices_dir, populated by the voice components' install hooks).
VOICES_DIR = Path("/var/snap/speech-provider-piper/current/voices")
PIPER_PROVIDER = "ai.piper.Speech.Provider"
ESPEAK_PROVIDER = "org.espeak.Speech.Provider"
DBUS_INTERFACE = "org.freedesktop.Speech.Provider"
DBUS_MATCH = f"type='method_call',interface='{DBUS_INTERFACE}',member='Synthesize'"
SYNTHESIS_HEADER = re.compile(
    rf"^method call .*?sender=(\S+) -> destination=(\S+).*?\bserial=(\d+)\b.*"
    rf"interface={re.escape(DBUS_INTERFACE)}; member=Synthesize$",
    re.MULTILINE,
)
REPLY_HEADER = re.compile(
    r"^method (return|error) .*?sender=(\S+) -> destination=(\S+).*?"
    r"\breply_serial=(\d+)\b.*$",
    re.MULTILINE,
)
DBUS_MESSAGE_START = re.compile(
    r"^(?:method call|method return|method error|signal)\b",
    re.MULTILINE,
)
ERROR_NAME = re.compile(r"\berror_name=(\S+)")
STRING_ARGUMENT = re.compile(r'^\s+string "((?:[^"\\]|\\.)*)"\s*$', re.MULTILINE)
SERVICE_OWNER = re.compile(r'^\s+string "(:\d+\.\d+)"\s*$', re.MULTILINE)
MIN_AUDIO_RMS = 50
MIN_ACTIVE_DURATION_SECONDS = 0.1
MONITOR_START_TIMEOUT_SECONDS = 5
RECORDER_START_TIMEOUT_SECONDS = 5
SPEECH_TIMEOUT_SECONDS = 300
CAPTURE_DRAIN_SECONDS = 0.2
CAPTURE_SINK = "spiel-test"


class SpeechCheckError(RuntimeError):
    """A speech request did not meet the integration-test expectations."""


@dataclass(frozen=True)
class SynthesisReply:
    sender: str
    destination: str
    error: str | None


@dataclass(frozen=True)
class SynthesisCall:
    destination: str
    voice: str
    sender: str
    serial: int
    reply: SynthesisReply | None


@dataclass(frozen=True)
class AudioStats:
    sample_rate: int
    rms: float
    peak: int
    active_frames: int


def run_checked(
    command: list[str],
    failure_message: str,
    env: dict[str, str] | None = None,
    show_output: bool = False,
) -> str:
    result = subprocess.run(
        command,
        capture_output=not show_output,
        check=False,
        env=env,
        text=True,
    )
    if result.returncode != 0:
        raise SpeechCheckError(f"{failure_message}: {result.stderr or ''}")
    return result.stdout or ""


def stop_process(process: subprocess.Popen[str], stop_signal: int) -> tuple[str, str]:
    if process.poll() is None:
        try:
            process.send_signal(stop_signal)
        except ProcessLookupError:
            pass
    try:
        stdout, stderr = process.communicate(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        stdout, stderr = process.communicate()
    return stdout or "", stderr or ""


def pulse_environment() -> dict[str, str]:
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


def run_pactl(arguments: list[str], failure_message: str) -> str:
    return run_checked(["pactl", *arguments], failure_message, env=pulse_environment())


def parse_service_owner(output: str) -> str:
    owners = SERVICE_OWNER.findall(output)
    if len(owners) != 1:
        raise SpeechCheckError("could not resolve the requested D-Bus provider")
    return owners[0]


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


class Provider:
    """A speech provider service on the session bus."""

    def __init__(self, bus_name: str) -> None:
        self.bus_name = bus_name
        self.owner: str | None = None

    def listed_voices(self) -> list[str]:
        """Return the voice identifiers Spiel lists for this provider."""
        output = run_checked(
            ["orca-spiel.spiel", "-V"], "could not list Spiel voices"
        )
        identifiers = []
        for line in output.splitlines():
            fields = line.split()
            # The last two columns are the identifier and the provider; the
            # name and language columns may contain spaces.
            if len(fields) >= 2 and fields[-1] == self.bus_name:
                identifiers.append(fields[-2])
        return identifiers

    def ensure_running(self) -> str:
        """Return the provider's unique bus name, activating it if needed."""
        if self.owner is not None:
            return self.owner
        bus_command = [
            "dbus-send",
            "--session",
            "--print-reply",
            "--dest=org.freedesktop.DBus",
            "/org/freedesktop/DBus",
        ]
        has_owner_output = run_checked(
            [
                *bus_command,
                "org.freedesktop.DBus.NameHasOwner",
                f"string:{self.bus_name}",
            ],
            f"could not check provider {self.bus_name}",
        )
        has_owner = re.findall(
            r"^\s+boolean (true|false)\s*$", has_owner_output, re.MULTILINE
        )
        if len(has_owner) != 1:
            raise SpeechCheckError(
                f"could not determine whether provider {self.bus_name} is running"
            )
        if has_owner[0] == "false":
            run_checked(
                [
                    *bus_command,
                    "org.freedesktop.DBus.StartServiceByName",
                    f"string:{self.bus_name}",
                    "uint32:0",
                ],
                f"could not start provider {self.bus_name}",
            )
        output = run_checked(
            [
                *bus_command,
                "org.freedesktop.DBus.GetNameOwner",
                f"string:{self.bus_name}",
            ],
            f"could not resolve provider {self.bus_name}",
        )
        self.owner = parse_service_owner(output)
        return self.owner


class Voice:
    """A Piper catalog voice: its phrase, snap component, and speakers."""

    def __init__(self, identifier: str) -> None:
        self.identifier = identifier

    @property
    def component_name(self) -> str:
        base = self.identifier.partition("#")[0]
        return f"voices-{base.lower().replace('_', '-')}"

    @functools.cached_property
    def phrase(self) -> str:
        """The catalog's test phrase for this voice's locale."""
        locale = self.identifier.partition("-")[0].replace("_", "-")
        phrase = run_checked(
            [
                "yq",
                "-r",
                "--arg",
                "locale",
                locale,
                ".[$locale].test_phrase",
                str(VOICE_CATALOG),
            ],
            f"could not read test phrase for {self.identifier}",
        ).rstrip("\n")
        if not phrase.strip() or phrase.strip().lower() == "null":
            raise SpeechCheckError(f"empty test phrase for {self.identifier}")
        return phrase

    def model_speaker_count(self) -> int:
        """Speakers declared by the model config piper loads for this voice."""
        base = self.identifier.partition("#")[0]
        config_path = VOICES_DIR / base / f"{base}.onnx.json"
        try:
            config = json.loads(config_path.read_text())
        except (OSError, ValueError) as error:
            raise SpeechCheckError(
                f"could not read the model config for {self.identifier}"
                f" ({config_path}): {error}"
            ) from error
        try:
            return int(config["num_speakers"])
        except (KeyError, TypeError, ValueError) as error:
            raise SpeechCheckError(
                f"{config_path} declares no usable speaker count: {error}"
            ) from error

    def speaker_variants(self, identifiers: list[str]) -> list[str]:
        """Expand this catalog ID to the identifiers the provider lists.

        Multi-speaker models expose one identifier per speaker, suffixed with
        "#<index>" (e.g. sr_RS-serbski_institut-medium#0): a plain ID expands
        to every listed speaker of the model, a suffixed ID selects exactly
        that speaker.
        """
        if self.identifier in identifiers:
            return [self.identifier]
        if "#" in self.identifier:
            # An explicitly suffixed request must match a listed identifier.
            raise SpeechCheckError(
                f"voice {self.identifier} is not provided by {PIPER_PROVIDER} "
                f"(listed: {', '.join(identifiers) or 'none'})"
            )
        base = self.identifier.partition("#")[0]
        variants = sorted(
            (
                identifier
                for identifier in identifiers
                if identifier.partition("#")[0] == base
            ),
            key=lambda identifier: int(identifier.partition("#")[2] or 0),
        )
        if not variants:
            raise SpeechCheckError(
                f"voice {self.identifier} is not provided by {PIPER_PROVIDER} "
                f"(listed: {', '.join(identifiers) or 'none'})"
            )
        return variants

    def check_speaker_listing(self, identifiers: list[str]) -> list[str]:
        """The speaker identifier to synthesize for this voice, checked.

        A plain model ID must have every declared speaker listed by the
        provider, but only the model's first speaker is synthesized: the
        other speakers reuse the same model and phonemization, so speaking
        each of them multiplies the run for no new coverage. A suffixed
        request selects exactly that speaker.
        """
        variants = self.speaker_variants(identifiers)
        if "#" not in self.identifier:
            # A plain model ID must cover every speaker in the listing, not
            # silently test a subset.
            num_speakers = self.model_speaker_count()
            if num_speakers == 1:
                expected = {self.identifier}
            else:
                expected = {
                    f"{self.identifier}#{index}" for index in range(num_speakers)
                }
            listed = {
                identifier
                for identifier in identifiers
                if identifier.partition("#")[0] == self.identifier
            }
            if listed != expected:
                raise SpeechCheckError(
                    f"{self.identifier}: expected {num_speakers} speaker"
                    f" identifier(s) {sorted(expected)}, provider lists"
                    f" {sorted(listed)}"
                )
            return variants[:1]
        return variants

    def ensure_component(self, snap_output_dir: Path) -> None:
        """Install this voice's snap component unless it already is."""
        component = self.component_name
        installed_components = run_checked(
            ["snap", "components", "speech-provider-piper"],
            "could not list Piper components",
        )
        if re.search(
            rf"^speech-provider-piper\+{re.escape(component)}\s+installed\b",
            installed_components,
            re.MULTILINE,
        ):
            return

        # snapd rejects component files the installed snap does not declare;
        # that means the installed speech-provider-piper predates this voice.
        if not re.search(
            rf"^speech-provider-piper\+{re.escape(component)}\s",
            installed_components,
            re.MULTILINE,
        ):
            raise SpeechCheckError(
                f"the installed speech-provider-piper snap does not declare "
                f"component {component}, so it predates this voice; reinstall "
                "the snaps from the current build first (the test action does, "
                "or in a workshop: workshop run <workshop> install "
                "speech-provider-piper)"
            )

        component_files = sorted(
            snap_output_dir.glob(f"speech-provider-piper+{component}_*.comp")
        )
        if len(component_files) != 1:
            raise SpeechCheckError(
                f"expected one component file for {self.identifier} in "
                f"{snap_output_dir}, found {len(component_files)}"
            )

        run_checked(
            ["sudo", "snap", "install", "--dangerous", str(component_files[0])],
            f"could not install {component}",
            show_output=True,
        )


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


class Monitor:
    """Captures the session-bus Synthesize traffic for one provider owner."""

    def __init__(self, provider_owner: str) -> None:
        self.provider_owner = provider_owner
        self.process: subprocess.Popen[str] | None = None
        self._output_parts: list[str] = []
        self._stderr_parts: list[str] = []
        self._reader_errors: list[str] = []
        self._reader: Thread | None = None
        self.error: str | None = None

    @property
    def output(self) -> str:
        """Everything the monitor printed, drained while it was running."""
        return "".join(self._output_parts)

    def start(self) -> None:
        """Run dbus-monitor until it confirms its match rules, then drain it."""
        process = subprocess.Popen(
            [
                "dbus-monitor",
                "--session",
                DBUS_MATCH,
                f"type='method_return',sender='{self.provider_owner}'",
                f"type='error',sender='{self.provider_owner}'",
            ],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        try:
            output = ""
            ready = False
            deadline = time.monotonic() + MONITOR_START_TIMEOUT_SECONDS
            while time.monotonic() < deadline:
                if process.poll() is not None:
                    stdout, stderr = process.communicate()
                    raise SpeechCheckError(
                        f"could not start D-Bus speech monitor: "
                        f"{output}{stdout or ''}{stderr or ''}"
                    )

                remaining = max(0, deadline - time.monotonic())
                readable, _, _ = select.select([process.stdout], [], [], remaining)
                if not readable:
                    break
                chunk = os.read(process.stdout.fileno(), 4096).decode(
                    "utf-8", errors="replace"
                )
                output += chunk
                if "member=NameLost" in output:
                    ready = True
                    break
        except BaseException:
            stop_process(process, signal.SIGTERM)
            raise

        if not ready:
            stdout, stderr = stop_process(process, signal.SIGTERM)
            raise SpeechCheckError(
                "timed out waiting for D-Bus speech monitor readiness: "
                f"{output}{stdout}{stderr}"
            )
        self._output_parts.append(output)
        self.process = process
        self._begin_draining()

    def _begin_draining(self) -> None:
        self._reader = Thread(target=self._drain_output, daemon=True)
        self._reader.start()

    def _drain_output(self) -> None:
        process = self.process
        if process is None or process.stdout is None or process.stderr is None:
            self._reader_errors.append("D-Bus monitor output pipes are unavailable")
            return

        streams = {
            process.stdout.fileno(): self._output_parts,
            process.stderr.fileno(): self._stderr_parts,
        }
        while streams:
            try:
                readable, _, _ = select.select(list(streams), [], [])
            except OSError as error:
                self._reader_errors.append(
                    f"could not wait for D-Bus monitor output: {error}"
                )
                return

            for fd in readable:
                try:
                    chunk = os.read(fd, 4096)
                except OSError as error:
                    self._reader_errors.append(
                        f"could not read D-Bus monitor output: {error}"
                    )
                    streams.pop(fd)
                    continue
                if chunk:
                    streams[fd].append(chunk.decode("utf-8", errors="replace"))
                else:
                    streams.pop(fd)

    def stop(self) -> None:
        """Stop capturing; record an error if the monitor misbehaved."""
        if self.process is None:
            return
        was_running = self.process.poll() is None
        if was_running:
            try:
                self.process.send_signal(signal.SIGTERM)
            except ProcessLookupError:
                pass

        try:
            self.process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            try:
                self.process.kill()
            except ProcessLookupError:
                pass
            self.process.wait()

        if self._reader is not None:
            self._reader.join(timeout=5)
            if self._reader.is_alive():
                raise SpeechCheckError("timed out draining D-Bus monitor output")
        if self._reader_errors:
            raise SpeechCheckError(self._reader_errors[0])
        if not was_running or self.process.returncode not in (
            0,
            -signal.SIGTERM,
            128 + signal.SIGTERM,
        ):
            self.error = (
                "D-Bus speech monitor failed "
                f"(exit {self.process.returncode}): {''.join(self._stderr_parts)}"
            )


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


class SynthesisLog:
    """The Synthesize requests and replies observed by a Monitor."""

    def __init__(self, output: str) -> None:
        self.output = output
        self.calls = self._parse_calls()

    def _parse_calls(self) -> list[SynthesisCall]:
        replies: dict[tuple[int, str], SynthesisReply] = {}
        for reply in REPLY_HEADER.finditer(self.output):
            reply_error = None
            if reply.group(1) == "error":
                error = ERROR_NAME.search(reply.group(0))
                reply_error = error.group(1) if error else "unknown D-Bus error"
            replies[(int(reply.group(4)), reply.group(3))] = SynthesisReply(
                sender=reply.group(2),
                destination=reply.group(3),
                error=reply_error,
            )

        calls: list[SynthesisCall] = []
        for header in SYNTHESIS_HEADER.finditer(self.output):
            following_message = DBUS_MESSAGE_START.search(self.output, header.end())
            end = (
                following_message.start()
                if following_message
                else len(self.output)
            )
            arguments = STRING_ARGUMENT.findall(self.output[header.end() : end])
            if len(arguments) < 2:
                raise SpeechCheckError(
                    "Synthesize request did not include a voice ID"
                )
            calls.append(
                SynthesisCall(
                    destination=header.group(2),
                    voice=arguments[1],
                    sender=header.group(1),
                    serial=int(header.group(3)),
                    reply=replies.get((int(header.group(3)), header.group(1))),
                )
            )

        if not calls:
            raise SpeechCheckError(
                "expected at least one Synthesize request, observed 0"
            )
        return calls

    def validate(self, provider_owner: str, voice: str) -> None:
        """Require every call to reach the provider for the voice, and succeed."""
        for call in self.calls:
            if call.destination != provider_owner:
                raise SpeechCheckError(
                    f"Synthesize went to unexpected provider {call.destination}"
                )
            if call.voice != voice:
                raise SpeechCheckError(
                    f"requested {voice}, but provider received {call.voice}"
                )
            if (
                call.reply is None
                or call.reply.sender != call.destination
                or call.reply.destination != call.sender
            ):
                raise SpeechCheckError(
                    f"Synthesize request {call.serial} received no matching reply"
                )
            if call.reply.error:
                raise SpeechCheckError(
                    f"Synthesize failed for {voice}: {call.reply.error}"
                )


class SpeechCheck:
    """Verifies one synthesis request against the bus traffic and audio."""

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


def handle_sigterm(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def verify_voice(
    voice: str, capture_audio: bool, snap_output_dir: Path
) -> list[tuple[str, AudioStats | None]]:
    """Verify one Piper catalog voice and the speaker variant(s) requested."""
    provider = Provider(PIPER_PROVIDER)
    catalog_voice = Voice(voice)
    catalog_voice.ensure_component(snap_output_dir)
    phrase = catalog_voice.phrase
    variants = catalog_voice.check_speaker_listing(provider.listed_voices())
    owner = provider.ensure_running()
    return [
        (
            identifier,
            SpeechCheck(
                provider, identifier, phrase, capture_audio, owner=owner
            ).run(),
        )
        for identifier in variants
    ]


def run_voice_check(voice: str, capture_audio: bool, snap_output_dir: Path) -> int:
    return run_provider_check(
        "Piper",
        voice,
        lambda: verify_voice(voice, capture_audio, snap_output_dir),
    )


def run_provider_check(
    provider_name: str,
    voice: str,
    verification: Callable[[], list[tuple[str, AudioStats | None]]],
) -> int:
    previous_sigterm_handler = signal.signal(signal.SIGTERM, handle_sigterm)
    try:
        try:
            results = verification()
        except (SpeechCheckError, OSError, EOFError, wave.Error) as error:
            print(f"{voice}: {error}", file=sys.stderr)
            return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm_handler)

    for identifier, stats in results:
        if stats is not None:
            print(
                f"{identifier}: verified {provider_name} request and audio "
                f"(RMS {stats.rms:.2f}, peak {stats.peak})"
            )
        else:
            print(f"{identifier}: verified {provider_name} request")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", required=True)
    parser.add_argument("--snap-output-dir", type=Path, default=ROOT / "output/snaps")
    args = parser.parse_args()

    capture_audio = os.environ.get("SPEECH_CAPTURE_AUDIO") == "1"
    return run_voice_check(args.voice, capture_audio, args.snap_output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
