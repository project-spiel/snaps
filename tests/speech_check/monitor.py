"""Capture of the session-bus Synthesize traffic and its parsing."""

import os
import re
import select
import signal
import subprocess
import time
from dataclasses import dataclass
from threading import Thread

from .providers import SpeechCheckError, stop_process


DBUS_INTERFACE = "org.freedesktop.Speech.Provider"
DBUS_MATCH = f"type='method_call',interface='{DBUS_INTERFACE}',member='Synthesize'"
MONITOR_START_TIMEOUT_SECONDS = 5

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
        # The reader has drained both pipes to EOF; close them instead of
        # leaving the descriptors to be closed by the garbage collector.
        if self.process.stdout is not None:
            self.process.stdout.close()
        if self.process.stderr is not None:
            self.process.stderr.close()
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
