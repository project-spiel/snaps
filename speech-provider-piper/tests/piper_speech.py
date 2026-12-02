#!/usr/bin/env python3
"""Verify that Piper receives the requested voice and produces audio."""

import argparse
import array
import json
import math
import os
import re
import select
import signal
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
VOICE_CATALOG = ROOT / "speech-provider-piper" / "voices.yaml"
# The voices directory speech-provider-piper is built with (meson
# -Dvoices_dir, populated by the voice components' install hooks).
VOICES_DIR = Path("/var/snap/speech-provider-piper/current/voices")
PIPER_PROVIDER = "ai.piper.Speech.Provider"
DBUS_INTERFACE = "org.freedesktop.Speech.Provider"
DBUS_MATCH = f"type='method_call',interface='{DBUS_INTERFACE}',member='Synthesize'"
SYNTHESIS_HEADER = re.compile(
    rf"^method call .*-> destination=(\S+).*"
    rf"interface={re.escape(DBUS_INTERFACE)}; member=Synthesize$",
    re.MULTILINE,
)
STRING_ARGUMENT = re.compile(r'^\s+string "((?:[^"\\]|\\.)*)"\s*$', re.MULTILINE)
SERVICE_OWNER = re.compile(r'^\s+string "(:\d+\.\d+)"\s*$', re.MULTILINE)
MIN_AUDIO_RMS = 50
MIN_ACTIVE_DURATION_SECONDS = 0.1
MONITOR_START_TIMEOUT_SECONDS = 5
RECORDER_START_TIMEOUT_SECONDS = 5
SPEECH_TIMEOUT_SECONDS = 300
CAPTURE_DRAIN_SECONDS = 0.2


class SpeechCheckError(RuntimeError):
    """A speech request did not meet the integration-test expectations."""


@dataclass(frozen=True)
class SynthesisCall:
    destination: str
    voice: str


@dataclass(frozen=True)
class AudioStats:
    sample_rate: int
    rms: float
    peak: int
    active_frames: int


def parse_synthesis_calls(output: str) -> list[SynthesisCall]:
    calls: list[SynthesisCall] = []
    for header in SYNTHESIS_HEADER.finditer(output):
        following_message = re.search(
            r"^(?:method call|method return|signal)\b",
            output[header.end() :],
            re.MULTILINE,
        )
        end = (
            header.end() + following_message.start()
            if following_message
            else len(output)
        )
        arguments = STRING_ARGUMENT.findall(output[header.end() : end])
        if len(arguments) < 2:
            raise SpeechCheckError(
                "Piper Synthesize request did not include a voice ID"
            )
        calls.append(SynthesisCall(destination=header.group(1), voice=arguments[1]))

    if not calls:
        raise SpeechCheckError(
            "expected at least one Piper Synthesize request, observed 0"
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
        raise SpeechCheckError("no Piper Synthesize requests were observed")
    for call in calls:
        validate_synthesis_call(call, expected_owner, requested_voice)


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
    output = run_checked(
        [
            "dbus-send",
            "--session",
            "--print-reply",
            "--dest=org.freedesktop.DBus",
            "/org/freedesktop/DBus",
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


def start_dbus_monitor() -> tuple[subprocess.Popen[str], str]:
    monitor = subprocess.Popen(
        ["dbus-monitor", "--session", DBUS_MATCH],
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
        if len(fields) >= 2 and fields[1] == "spiel-test.monitor":
            recorder_source_id = fields[0]
            break
    if recorder_source_id is None:
        raise SpeechCheckError("silent Workshop null-sink monitor is unavailable")

    recorder_name = f"piper-speech-recorder-{os.getpid()}-{time.monotonic_ns()}"
    recorder = subprocess.Popen(
        [
            "parecord",
            f"--client-name={recorder_name}",
            "--file-format=wav",
            "--device=spiel-test.monitor",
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
    voice: str, phrase: str, capture_audio: bool, recording_path: Path
) -> str:
    monitor: subprocess.Popen[str] | None = None
    monitor_output = ""
    recorder: subprocess.Popen[str] | None = None
    recorder_error = None
    monitor_error = None
    speech_result = None
    try:
        monitor, monitor_output = start_dbus_monitor()
        if capture_audio:
            recorder = start_audio_recorder(recording_path)

        command_args = [
            "orca-spiel.spiel",
            "-p",
            PIPER_PROVIDER,
            "-v",
            voice,
            phrase,
        ]
        command_process = subprocess.Popen(
            command_args,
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
            monitor_was_running = monitor.poll() is None
            monitor_stdout, monitor_stderr = stop_process(monitor, signal.SIGTERM)
            monitor_output += monitor_stdout
            if not monitor_was_running or monitor.returncode not in (
                0,
                -signal.SIGTERM,
                128 + signal.SIGTERM,
            ):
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
    return monitor_output


def verify_voice(
    voice: str, capture_audio: bool, snap_output_dir: Path
) -> list[tuple[str, AudioStats | None]]:
    ensure_voice_component(voice, snap_output_dir)
    phrase = phrase_for_voice(voice)
    # Spiel matches -v against the identifiers the provider lists, which
    # carry a "#<speaker>" suffix for multi-speaker models; an unresolved
    # ID would silently fall back to the provider's default voice. Test
    # every listed speaker unless one is requested explicitly.
    identifiers = list_provider_voices()
    variants = speaker_variants(voice, identifiers)
    if "#" not in voice:
        # An unsuffixed request covers the whole model: require the
        # provider to list every speaker the model config declares, so a
        # speaker vanishing from the listing fails the test instead of
        # silently shrinking its coverage. Single-speaker models are
        # listed without a suffix.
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
    results: list[tuple[str, AudioStats | None]] = []
    with tempfile.TemporaryDirectory() as directory:
        for number, identifier in enumerate(variants):
            recording_path = Path(directory) / f"speech-{number}.wav"
            monitor_output = run_monitored_speech(
                identifier, phrase, capture_audio, recording_path
            )
            calls = parse_synthesis_calls(monitor_output)
            validate_synthesis_calls(
                calls, get_service_owner(PIPER_PROVIDER), identifier
            )

            stats = None
            if capture_audio:
                stats = audio_stats(recording_path)
                validate_audio(stats)
            results.append((identifier, stats))
    return results


def handle_sigterm(signum: int, _frame: object) -> None:
    raise SystemExit(128 + signum)


def run_voice_check(voice: str, capture_audio: bool, snap_output_dir: Path) -> int:
    previous_sigterm_handler = signal.signal(signal.SIGTERM, handle_sigterm)
    try:
        try:
            results = verify_voice(voice, capture_audio, snap_output_dir)
        except (SpeechCheckError, OSError, EOFError, wave.Error) as error:
            print(f"{voice}: {error}", file=sys.stderr)
            return 1
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm_handler)

    for identifier, stats in results:
        if stats is not None:
            print(
                f"{identifier}: verified Piper request and audio "
                f"(RMS {stats.rms:.2f}, peak {stats.peak})"
            )
        else:
            print(f"{identifier}: verified Piper request")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--voice", required=True)
    parser.add_argument("--capture-audio", action="store_true")
    parser.add_argument("--snap-output-dir", type=Path, default=ROOT / "output/snaps")
    args = parser.parse_args()

    return run_voice_check(args.voice, args.capture_audio, args.snap_output_dir)


if __name__ == "__main__":
    raise SystemExit(main())
