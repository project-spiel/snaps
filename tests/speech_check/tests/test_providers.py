#!/usr/bin/env python3
"""Unit tests for the speech Provider and shared subprocess helpers."""

import subprocess
import unittest
from unittest.mock import patch

from tests.speech_check import (
    ESPEAK_PROVIDER,
    PIPER_PROVIDER,
    Provider,
    SpeechCheckError,
    parse_service_owner,
)


class ProviderTests(unittest.TestCase):
    def test_parse_service_owner(self) -> None:
        output = (
            "method return time=1.24 sender=org.freedesktop.DBus "
            "-> destination=:1.21 serial=14 reply_serial=8\n"
            '   string ":1.6"\n'
        )

        self.assertEqual(parse_service_owner(output), ":1.6")

    def test_ensure_running_resolves_the_owner_of_a_running_provider(self) -> None:
        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            self.assertIn(f"string:{ESPEAK_PROVIDER}", command)
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean true\n", "")
            return subprocess.CompletedProcess(command, 0, '   string ":1.6"\n', "")

        with patch("tests.speech_check.providers.subprocess.run", side_effect=dbus_send):
            provider = Provider(ESPEAK_PROVIDER)
            self.assertEqual(provider.ensure_running(), ":1.6")

    def test_ensure_running_activates_an_inactive_provider(self) -> None:
        activations: list[list[str]] = []

        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            self.assertIn(f"string:{ESPEAK_PROVIDER}", command)
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean false\n", "")
            if "org.freedesktop.DBus.StartServiceByName" in command:
                activations.append(command)
                return subprocess.CompletedProcess(command, 0, "   uint32 1\n", "")
            return subprocess.CompletedProcess(command, 0, '   string ":1.6"\n', "")

        with patch("tests.speech_check.providers.subprocess.run", side_effect=dbus_send):
            self.assertEqual(Provider(ESPEAK_PROVIDER).ensure_running(), ":1.6")

        self.assertEqual(len(activations), 1)

    def test_ensure_running_caches_the_resolved_owner(self) -> None:
        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean true\n", "")
            return subprocess.CompletedProcess(command, 0, '   string ":1.6"\n', "")

        with (
            patch("tests.speech_check.providers.subprocess.run", side_effect=dbus_send) as run,
        ):
            provider = Provider(ESPEAK_PROVIDER)
            provider.ensure_running()
            provider.ensure_running()

        # One NameHasOwner plus one GetNameOwner; the cached owner skips the rest.
        self.assertEqual(run.call_count, 2)

    def test_ensure_running_reports_activation_failure(self) -> None:
        def dbus_send(
            command: list[str], **_kwargs: object
        ) -> subprocess.CompletedProcess[str]:
            if "org.freedesktop.DBus.NameHasOwner" in command:
                return subprocess.CompletedProcess(command, 0, "   boolean false\n", "")
            return subprocess.CompletedProcess(command, 1, "", "service unavailable")

        with (
            patch("tests.speech_check.providers.subprocess.run", side_effect=dbus_send),
            self.assertRaisesRegex(
                SpeechCheckError,
                f"could not start provider {ESPEAK_PROVIDER}: service unavailable",
            ),
        ):
            Provider(ESPEAK_PROVIDER).ensure_running()

    def test_listed_voices_uses_last_two_columns(self) -> None:
        # The name and language columns may contain spaces; the identifier
        # and provider do not, so parse from the right. Other providers'
        # voices are ignored.
        listing = (
            "NAME                      LANGUAGES  IDENTIFIER PROVIDER\n"
            "amy                       en-US      en_US-amy-medium"
            " ai.piper.Speech.Provider\n"
            "serbski_institut: (dsb)   sr-RS      sr_RS-serbski_institut-medium#0"
            " ai.piper.Speech.Provider\n"
            "default voice             eo         default-voice"
            " org.espeak.Speech.Provider\n"
        )
        with patch(
            "tests.speech_check.providers.run_checked", return_value=listing
        ) as run_checked:
            self.assertEqual(
                Provider(PIPER_PROVIDER).listed_voices(),
                [
                    "en_US-amy-medium",
                    "sr_RS-serbski_institut-medium#0",
                ],
            )
        run_checked.assert_called_once_with(
            ["orca-spiel.spiel", "-V"], "could not list Spiel voices"
        )


if __name__ == "__main__":
    unittest.main()
