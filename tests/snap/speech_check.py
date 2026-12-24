#!/usr/bin/env python3
"""Verify that a speech provider receives the requested voice and produces audio."""

import argparse
import array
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
CAPTURE_SOURCE = f"{CAPTURE_SINK}.monitor"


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


def parse_synthesis_calls(output: str) -> list[SynthesisCall]:
    replies: dict[tuple[int, str], SynthesisReply] = {}
    for reply in REPLY_HEADER.finditer(output):
        error = ERROR_NAME.search(reply.group(0)) if reply.group(1) == "error" else None
        reply_error = None
        if reply.group(1) == "error":
            reply_error = error.group(1) if error else "unknown D-Bus error"
        replies[(int(reply.group(4)), reply.group(3))] = SynthesisReply(
            sender=reply.group(2),
            destination=reply.group(3),
            error=reply_error,
        )

    calls: list[SynthesisCall] = []
    for header in SYNTHESIS_HEADER.finditer(output):
        following_message = DBUS_MESSAGE_START.search(output, header.end())
        end = (
            following_message.start()
            if following_message
            else len(output)
        )
        arguments = STRING_ARGUMENT.findall(output[header.end() : end])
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


def parse_service_owner(output: str) -> str:
    owners = SERVICE_OWNER.findall(output)
    if len(owners) != 1:
        raise SpeechCheckError("could not resolve the requested D-Bus provider")
    return owners[0]


def validate_synthesis_call(
    call: SynthesisCall, expected_owner: str, requested_voice: str
) -> None:
    if call.destination != expected_owner:
        raise SpeechCheckError(
            f"Synthesize went to unexpected provider {call.destination}"
        )
    if call.voice != requested_voice:
        raise SpeechCheckError(
            f"requested {requested_voice}, but provider received {call.voice}"
        )


def validate_synthesis_calls(
    calls: list[SynthesisCall], expected_owner: str, requested_voice: str
) -> None:
    if not calls:
        raise SpeechCheckError("no Synthesize requests were observed")
    for call in calls:
        validate_synthesis_call(call, expected_owner, requested_voice)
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
                f"Synthesize failed for {requested_voice}: {call.reply.error}"
            )


def component_name_for_voice(voice: str) -> str:
    return f"voices-{voice.partition('#')[0].lower().replace('_', '-')}"


def list_provider_voices() -> list[str]:
    """Return the voice identifiers Spiel lists for the Piper provider."""
    output = run_checked(
        ["orca-spiel.spiel", "-V"], "could not list Spiel voices"
    )
    identifiers = []
    for line in output.splitlines():
        fields = line.split()
        # The last two columns are the identifier and the provider; the
        # name and language columns may contain spaces.
        if len(fields) >= 2 and fields[-1] == PIPER_PROVIDER:
            identifiers.append(fields[-2])
    return identifiers


def model_speaker_count(voice: str) -> int:
    """Speakers declared by the model config piper loads for this voice."""
    config_path = VOICES_DIR / voice / f"{voice}.onnx.json"
    try:
        config = json.loads(config_path.read_text())
    except (OSError, ValueError) as error:
        raise SpeechCheckError(
            f"could not read the model config for {voice} ({config_path}):"
            f" {error}"
        ) from error
    try:
        return int(config["num_speakers"])
    except (KeyError, TypeError, ValueError) as error:
        raise SpeechCheckError(
            f"{config_path} declares no usable speaker count: {error}"
        ) from error


def speaker_variants(voice: str, identifiers: list[str]) -> list[str]:
    """Expand a catalog voice ID to the identifiers the provider lists.

    Multi-speaker models expose one identifier per speaker, suffixed with
    "#<index>" (e.g. sr_RS-serbski_institut-medium#0): a plain ID expands
    to every listed speaker of the model, a suffixed ID selects exactly
    that speaker.
    """
    if voice in identifiers:
        return [voice]
    if "#" in voice:
        # An explicitly suffixed request must match a listed identifier.
        raise SpeechCheckError(
            f"voice {voice} is not provided by {PIPER_PROVIDER} "
            f"(listed: {', '.join(identifiers) or 'none'})"
        )
    variants = sorted(
        (
            identifier
            for identifier in identifiers
            if identifier.partition("#")[0] == voice
        ),
        key=lambda identifier: int(identifier.partition("#")[2] or 0),
    )
    if not variants:
        raise SpeechCheckError(
            f"voice {voice} is not provided by {PIPER_PROVIDER} "
            f"(listed: {', '.join(identifiers) or 'none'})"
        )
    return variants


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


def pulse_environment() -> dict[str, str]:
    env = os.environ.copy()
    env["XDG_RUNTIME_DIR"] = f"/run/user/{os.getuid()}"
    return env


def run_pactl(arguments: list[str], failure_message: str) -> str:
    return run_checked(["pactl", *arguments], failure_message, env=pulse_environment())


def check_speaker_listing(voice: str, identifiers: list[str]) -> list[str]:
    """The speaker identifier to synthesize for this voice, checked.

    A plain model ID must have every declared speaker listed by the
    provider, but only the model's first speaker is synthesized: the
    other speakers reuse the same model and phonemization, so speaking
    each of them multiplies the run for no new coverage. A suffixed
    request selects exactly that speaker.
    """
    variants = speaker_variants(voice, identifiers)
    if "#" not in voice:
        # A plain model ID must cover every speaker in the listing, not
        # silently test a subset.
        num_speakers = model_speaker_count(voice)
        if num_speakers == 1:
            expected = {voice}
        else:
            expected = {f"{voice}#{index}" for index in range(num_speakers)}
        listed = {
            identifier
            for identifier in identifiers
            if identifier.partition("#")[0] == voice
        }
        if listed != expected:
            raise SpeechCheckError(
                f"{voice}: expected {num_speakers} speaker identifier(s)"
                f" {sorted(expected)}, provider lists {sorted(listed)}"
            )
        return variants[:1]
    return variants


def ensure_voice_component(voice: str, snap_output_dir: Path) -> None:
    component = component_name_for_voice(voice)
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
            f"expected one component file for {voice} in {snap_output_dir}, "
            f"found {len(component_files)}"
        )

    run_checked(
        ["sudo", "snap", "install", "--dangerous", str(component_files[0])],
        f"could not install {component}",
        show_output=True,
    )


def audio_stats(path: Path) -> AudioStats:
    with wave.open(str(path), "rb") as recording:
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


def validate_audio(stats: AudioStats) -> None:
    minimum_active_frames = int(stats.sample_rate * MIN_ACTIVE_DURATION_SECONDS)
    if stats.rms < MIN_AUDIO_RMS or stats.active_frames < minimum_active_frames:
        raise SpeechCheckError(
            f"no audio detected (RMS {stats.rms:.2f}, "
            f"{stats.active_frames} active frames)"
        )


def phrase_for_voice(voice: str) -> str:
    locale = voice.partition("-")[0].replace("_", "-")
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
        f"could not read test phrase for {voice}",
    )
    phrase = phrase.rstrip("\n")
    if not phrase.strip() or phrase.strip().lower() == "null":
        raise SpeechCheckError(f"empty test phrase for {voice}")
    return phrase


def get_service_owner(provider: str) -> str:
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
            f"string:{provider}",
        ],
        f"could not check provider {provider}",
    )
    has_owner = re.findall(
        r"^\s+boolean (true|false)\s*$", has_owner_output, re.MULTILINE
    )
    if len(has_owner) != 1:
        raise SpeechCheckError(
            f"could not determine whether provider {provider} is running"
        )
    if has_owner[0] == "false":
        run_checked(
            [
                *bus_command,
                "org.freedesktop.DBus.StartServiceByName",
                f"string:{provider}",
                "uint32:0",
            ],
            f"could not start provider {provider}",
        )
    output = run_checked(
        [
            *bus_command,
            "org.freedesktop.DBus.GetNameOwner",
            f"string:{provider}",
        ],
        f"could not resolve provider {provider}",
    )
    return parse_service_owner(output)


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


def _drain_dbus_monitor_output(
    monitor: subprocess.Popen[str],
    stdout_parts: list[str],
    stderr_parts: list[str],
    reader_errors: list[str],
) -> None:
    if monitor.stdout is None or monitor.stderr is None:
        reader_errors.append("D-Bus monitor output pipes are unavailable")
        return

    streams = {
        monitor.stdout.fileno(): stdout_parts,
        monitor.stderr.fileno(): stderr_parts,
    }
    while streams:
        try:
            readable, _, _ = select.select(list(streams), [], [])
        except OSError as error:
            reader_errors.append(f"could not wait for D-Bus monitor output: {error}")
            return

        for fd in readable:
            try:
                chunk = os.read(fd, 4096)
            except OSError as error:
                reader_errors.append(f"could not read D-Bus monitor output: {error}")
                streams.pop(fd)
                continue
            if chunk:
                streams[fd].append(chunk.decode("utf-8", errors="replace"))
            else:
                streams.pop(fd)


def _start_dbus_monitor_output_reader(
    monitor: subprocess.Popen[str],
    stdout_parts: list[str],
    stderr_parts: list[str],
    reader_errors: list[str],
) -> Thread:
    reader = Thread(
        target=_drain_dbus_monitor_output,
        args=(monitor, stdout_parts, stderr_parts, reader_errors),
        daemon=True,
    )
    reader.start()
    return reader


def _stop_dbus_monitor(
    monitor: subprocess.Popen[str],
    reader: Thread,
    reader_errors: list[str],
) -> bool:
    was_running = monitor.poll() is None
    if was_running:
        try:
            monitor.send_signal(signal.SIGTERM)
        except ProcessLookupError:
            pass

    try:
        monitor.wait(timeout=5)
    except subprocess.TimeoutExpired:
        try:
            monitor.kill()
        except ProcessLookupError:
            pass
        monitor.wait()

    reader.join(timeout=5)
    if reader.is_alive():
        raise SpeechCheckError("timed out draining D-Bus monitor output")
    if reader_errors:
        raise SpeechCheckError(reader_errors[0])
    return was_running


def start_dbus_monitor(provider_owner: str) -> tuple[subprocess.Popen[str], str]:
    monitor = subprocess.Popen(
        [
            "dbus-monitor",
            "--session",
            DBUS_MATCH,
            f"type='method_return',sender='{provider_owner}'",
            f"type='error',sender='{provider_owner}'",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        if monitor.stdout is None:
            raise SpeechCheckError("could not capture D-Bus monitor output")

        output = ""
        deadline = time.monotonic() + MONITOR_START_TIMEOUT_SECONDS
        while time.monotonic() < deadline:
            if monitor.poll() is not None:
                stdout, stderr = monitor.communicate()
                raise SpeechCheckError(
                    f"could not start D-Bus speech monitor: "
                    f"{output}{stdout or ''}{stderr or ''}"
                )

            remaining = max(0, deadline - time.monotonic())
            readable, _, _ = select.select([monitor.stdout], [], [], remaining)
            if not readable:
                break
            chunk = os.read(monitor.stdout.fileno(), 4096).decode(
                "utf-8", errors="replace"
            )
            output += chunk
            if "member=NameLost" in output:
                return monitor, output
    except BaseException:
        stop_process(monitor, signal.SIGTERM)
        raise

    stdout, stderr = stop_process(monitor, signal.SIGTERM)
    raise SpeechCheckError(
        "timed out waiting for D-Bus speech monitor readiness: "
        f"{output}{stdout}{stderr}"
    )


def start_audio_recorder(recording_path: Path) -> subprocess.Popen[str]:
    recorder_source_id = None
    sources = run_pactl(
        ["list", "short", "sources"],
        "could not list PulseAudio sources",
    )
    for line in sources.splitlines():
        fields = line.split()
        if len(fields) >= 2 and fields[1] == CAPTURE_SOURCE:
            recorder_source_id = fields[0]
            break
    if recorder_source_id is None:
        raise SpeechCheckError("silent Workshop null-sink monitor is unavailable")

    recorder_name = f"speech-recorder-{os.getpid()}-{time.monotonic_ns()}"
    recorder = subprocess.Popen(
        [
            "parecord",
            f"--client-name={recorder_name}",
            "--file-format=wav",
            f"--device={CAPTURE_SOURCE}",
            "--rate=44100",
            "--channels=2",
            str(recording_path),
        ],
        env=pulse_environment(),
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
    )

    deadline = time.monotonic() + RECORDER_START_TIMEOUT_SECONDS
    try:
        while time.monotonic() < deadline:
            if recorder.poll() is not None:
                _, stderr = stop_process(recorder, signal.SIGINT)
                raise SpeechCheckError(
                    f"could not record from the silent Workshop: {stderr}"
                )
            source_outputs = run_pactl(
                ["list", "source-outputs"],
                "could not list PulseAudio source outputs",
            )
            if recorder_stream_is_ready(
                source_outputs, recorder_source_id, recorder_name
            ):
                return recorder
            time.sleep(0.05)
    except BaseException:
        stop_process(recorder, signal.SIGINT)
        raise

    _, stderr = stop_process(recorder, signal.SIGINT)
    raise SpeechCheckError(
        f"timed out waiting for silent Workshop recorder stream: {stderr}"
    )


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


def run_monitored_speech(
    voice: str,
    phrase: str,
    capture_audio: bool,
    recording_path: Path,
    provider_owner: str,
    provider: str = PIPER_PROVIDER,
) -> str:
    monitor: subprocess.Popen[str] | None = None
    monitor_output_parts: list[str] = []
    monitor_stderr_parts: list[str] = []
    monitor_reader_errors: list[str] = []
    monitor_reader: Thread | None = None
    recorder: subprocess.Popen[str] | None = None
    recorder_error = None
    monitor_error = None
    speech_result = None
    try:
        monitor, initial_monitor_output = start_dbus_monitor(provider_owner)
        monitor_output_parts.append(initial_monitor_output)
        monitor_reader = _start_dbus_monitor_output_reader(
            monitor,
            monitor_output_parts,
            monitor_stderr_parts,
            monitor_reader_errors,
        )
        if capture_audio:
            recorder = start_audio_recorder(recording_path)

        command_args = [
            "orca-spiel.spiel",
            "-p",
            provider,
            "-v",
            voice,
            phrase,
        ]
        command_env = None
        if capture_audio:
            # Play to the recorded sink without changing the server default.
            command_env = {**os.environ, "PULSE_SINK": CAPTURE_SINK}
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
            stdout, stderr = command_process.communicate(timeout=SPEECH_TIMEOUT_SECONDS)
        except BaseException:
            stop_process(command_process, signal.SIGTERM)
            raise
        speech_result = subprocess.CompletedProcess(
            command_args,
            command_process.returncode,
            stdout or "",
            stderr or "",
        )
        if capture_audio:
            # Let PulseAudio flush the final queued samples into the monitor.
            time.sleep(CAPTURE_DRAIN_SECONDS)
    except subprocess.TimeoutExpired as error:
        raise SpeechCheckError(
            f"Spiel timed out after {error.timeout} seconds"
        ) from error
    finally:
        if recorder is not None:
            recorder_was_running = recorder.poll() is None
            _, recorder_stderr = stop_process(recorder, signal.SIGINT)
            if not recorder_was_running or recorder.returncode not in (
                0,
                -signal.SIGINT,
                128 + signal.SIGINT,
            ):
                recorder_error = (
                    "audio recorder failed during speech "
                    f"(exit {recorder.returncode}): {recorder_stderr}"
                )
        if monitor is not None:
            if monitor_reader is None:
                monitor_was_running = monitor.poll() is None
                monitor_stdout, monitor_stderr = stop_process(
                    monitor, signal.SIGTERM
                )
                monitor_output_parts.append(monitor_stdout)
                monitor_stderr_parts.append(monitor_stderr)
            else:
                monitor_was_running = _stop_dbus_monitor(
                    monitor, monitor_reader, monitor_reader_errors
                )
            if not monitor_was_running or monitor.returncode not in (
                0,
                -signal.SIGTERM,
                128 + signal.SIGTERM,
            ):
                monitor_stderr = "".join(monitor_stderr_parts)
                monitor_error = (
                    "D-Bus speech monitor failed "
                    f"(exit {monitor.returncode}): {monitor_stderr}"
                )

    if recorder_error:
        raise SpeechCheckError(recorder_error)
    if monitor_error:
        raise SpeechCheckError(monitor_error)
    if speech_result is None:
        raise SpeechCheckError("Spiel did not run")
    if speech_result.returncode != 0:
        raise SpeechCheckError(
            f"Spiel failed for {voice}: {speech_result.stderr or speech_result.stdout}"
        )
    return "".join(monitor_output_parts)


def verify_voice(
    voice: str, capture_audio: bool, snap_output_dir: Path
) -> list[tuple[str, AudioStats | None]]:
    ensure_voice_component(voice, snap_output_dir)
    phrase = phrase_for_voice(voice)
    identifiers = list_provider_voices()
    variants = check_speaker_listing(voice, identifiers)
    owner = get_service_owner(PIPER_PROVIDER)
    return [
        (
            identifier,
            verify_speech(PIPER_PROVIDER, identifier, phrase, capture_audio, owner),
        )
        for identifier in variants
    ]


def verify_speech(
    provider: str,
    voice: str,
    phrase: str,
    capture_audio: bool,
    provider_owner: str | None = None,
) -> AudioStats | None:
    with tempfile.TemporaryDirectory() as directory:
        recording_path = Path(directory) / "speech.wav"
        owner = (
            provider_owner if provider_owner is not None else get_service_owner(provider)
        )
        monitor_output = run_monitored_speech(
            voice, phrase, capture_audio, recording_path, owner, provider
        )
        calls = parse_synthesis_calls(monitor_output)
        validate_synthesis_calls(calls, owner, voice)

        if not capture_audio:
            return None
        stats = audio_stats(recording_path)
        validate_audio(stats)
        return stats


def handle_sigterm(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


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
