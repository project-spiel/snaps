"""Verify that a speech provider receives the requested voice and produces audio.

The check is organized around the participants of one synthesis: `Provider`
(the D-Bus service), `Voice` (a Piper catalog voice), `Sink` and `Recorder`
(the silent PulseAudio sink and its capture), `Monitor` (the session-bus
traffic), and `SpeechCheck`, which runs one request end to end and validates
what the provider received and what it played.
"""

from .check import SpeechCheck
from .monitor import (
    DBUS_INTERFACE,
    DBUS_MATCH,
    Monitor,
    SynthesisCall,
    SynthesisLog,
    SynthesisReply,
)
from .providers import (
    ESPEAK_PROVIDER,
    PIPER_PROVIDER,
    Provider,
    SpeechCheckError,
    parse_service_owner,
    run_checked,
    stop_process,
)
from .recorder import (
    Recorder,
    Sink,
    pulse_environment,
    run_pactl,
    recorder_stream_is_ready,
)
from .recording import AudioStats, Recording
from .voice import Voice
from .cli import main, run_provider_check, run_voice_check, verify_voice

__all__ = [
    "AudioStats",
    "DBUS_INTERFACE",
    "DBUS_MATCH",
    "ESPEAK_PROVIDER",
    "Monitor",
    "PIPER_PROVIDER",
    "Provider",
    "Recorder",
    "Recording",
    "Sink",
    "SpeechCheck",
    "SpeechCheckError",
    "SynthesisCall",
    "SynthesisLog",
    "SynthesisReply",
    "Voice",
    "main",
    "parse_service_owner",
    "pulse_environment",
    "recorder_stream_is_ready",
    "run_checked",
    "run_pactl",
    "run_provider_check",
    "run_voice_check",
    "stop_process",
    "verify_voice",
]
