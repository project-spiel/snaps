"""Speech providers on the session bus, and the shared subprocess plumbing."""

import re
import subprocess

SERVICE_OWNER = re.compile(r'^\s+string "(:\d+\.\d+)"\s*$', re.MULTILINE)


class SpeechCheckError(RuntimeError):
    """A speech request did not meet the integration-test expectations."""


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


def parse_service_owner(output: str) -> str:
    owners = SERVICE_OWNER.findall(output)
    if len(owners) != 1:
        raise SpeechCheckError("could not resolve the requested D-Bus provider")
    return owners[0]


class Provider:
    """A speech provider service on the session bus."""

    bus_name: str
    name: str

    def __init__(self) -> None:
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


class PiperProvider(Provider):
    """The Piper speech provider."""

    bus_name = "ai.piper.Speech.Provider"
    name = "Piper"


class EspeakProvider(Provider):
    """The eSpeak speech provider."""

    bus_name = "org.espeak.Speech.Provider"
    name = "eSpeak"
