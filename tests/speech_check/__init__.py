"""Verify that a speech provider receives the requested voice and produces audio.

The check is organized around the participants of one synthesis: `Provider`
(the D-Bus service), `Voice` (a Piper catalog voice), `Sink` and `Recorder`
(the silent PulseAudio sink and its capture), `Monitor` (the session-bus
traffic), and `SpeechCheck`, which runs one request end to end and validates
what the provider received and what it played; its `check_voice` verifies a
whole voice and reports the results.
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
    EspeakProvider,
    PiperProvider,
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

__all__ = [
    "AudioStats",
    "DBUS_INTERFACE",
    "DBUS_MATCH",
    "EspeakProvider",
    "Monitor",
    "PiperProvider",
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
    "parse_service_owner",
    "pulse_environment",
    "recorder_stream_is_ready",
    "run_checked",
    "run_pactl",
    "stop_process",
]
