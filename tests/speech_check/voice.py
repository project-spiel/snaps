"""Piper catalog voices."""

import functools
import json
import re
from pathlib import Path

import yaml

from .providers import PiperProvider, SpeechCheckError, run_checked


ROOT = Path(__file__).resolve().parents[2]
VOICE_CATALOG = ROOT / "speech-provider-piper" / "voices.yaml"
# The voices directory speech-provider-piper is built with (meson
# -Dvoices_dir, populated by the voice components' install hooks).
VOICES_DIR = Path("/var/snap/speech-provider-piper/current/voices")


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
        try:
            with open(VOICE_CATALOG) as file:
                catalog = yaml.safe_load(file)
        except (OSError, yaml.YAMLError) as error:
            raise SpeechCheckError(
                f"could not read test phrase for {self.identifier}: {error}"
            ) from error
        phrase = ((catalog or {}).get(locale) or {}).get("test_phrase")
        if (
            not isinstance(phrase, str)
            or not phrase.strip()
            or phrase.strip().lower() == "null"
        ):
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
                f"voice {self.identifier} is not provided by {PiperProvider.bus_name} "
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
                f"voice {self.identifier} is not provided by {PiperProvider.bus_name} "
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
