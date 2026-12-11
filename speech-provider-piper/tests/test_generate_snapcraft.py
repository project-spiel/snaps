#!/usr/bin/env python3
"""Failure, atomicity, and naming tests for the Piper manifest generator."""

import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml


ROOT = Path(__file__).resolve().parents[2]
PIPER_DIR = ROOT / "speech-provider-piper"


class GenerateSnapcraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.fixture = Path(self.temp_dir.name)
        for filename in (
            "generate_snapcraft.sh",
            "snapcraft.yaml.in",
            "validate_yaml.py",
        ):
            shutil.copy2(PIPER_DIR / filename, self.fixture / filename)

        self.output = self.fixture / "snapcraft.yaml"
        self.output.write_text("existing manifest\n", encoding="utf-8")
        self.expected_output = self.output.read_bytes()
        self.voices = self.fixture / "voices.yaml"

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def generate(self) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["bash", str(self.fixture / "generate_snapcraft.sh")],
            capture_output=True,
            check=False,
            text=True,
        )

    def assert_generation_fails(self, diagnostic: str) -> None:
        result = self.generate()

        self.assertNotEqual(result.returncode, 0)
        self.assertIn(diagnostic, result.stdout + result.stderr)
        self.assertEqual(self.expected_output, self.output.read_bytes())

    def test_missing_input_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails("required input is missing or unreadable")

    def test_invalid_yaml_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text("en-US: [\n", encoding="utf-8")
        self.assert_generation_fails("duplicate or invalid YAML in")

    def test_duplicate_locale_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            "en-US:\n  test_phrase: Hello\n  voices: [amy-medium]\n"
            "en-US:\n  test_phrase: Hello\n  voices: [ryan-medium]\n",
            encoding="utf-8",
        )
        self.assert_generation_fails(
            "duplicate YAML key 'en-US' (first defined at line 1)"
        )

    def test_duplicate_mapping_key_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            "en-US:\n  test_phrase: Hello\n  voices: [amy-medium]\n"
            "  voices: [ryan-medium]\n",
            encoding="utf-8",
        )
        self.assert_generation_fails(
            "duplicate YAML key 'voices' (first defined at line 3)"
        )

    def test_empty_voice_list_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: []}\n", encoding="utf-8"
        )
        self.assert_generation_fails(
            "must have a non-empty test_phrase and voices list"
        )

    def test_invalid_voice_id_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            'en-US: {test_phrase: Hello, voices: ["amy-medium\\nryan-medium"]}\n',
            encoding="utf-8",
        )
        self.assert_generation_fails("invalid voice ID for locale en-US")

    def test_invalid_component_name_leaves_existing_manifest_unchanged(self) -> None:
        # Underscores in voice names and qualities are sanitized into
        # hyphens (see test_underscore_voice_id_sanitizes_component_name
        # and test_x_low_quality_sanitizes_component_name); a component
        # name is still rejected when it exceeds the 40-character limit.
        # The quality is hyphen-free so only the length can trip the
        # check.
        self.voices.write_text(
            "en-US: {test_phrase: Hello,"
            " voices: [test_voice_with_a_very_long_name-low]}\n",
            encoding="utf-8",
        )
        self.assert_generation_fails(
            "invalid snap component name for en-US"
            " test_voice_with_a_very_long_name-low"
        )

    def test_underscore_voice_id_sanitizes_component_name(self) -> None:
        # piper voice names can contain underscores (sr_RS
        # serbski_institut); only the snap component name may not, so the
        # generated part and component use hyphens while the voice
        # directory, .onnx file name, and summary keep the piper spelling.
        self.voices.write_text(
            "sr-RS: {test_phrase: Dobar dan, voices: [serbski_institut-medium]}\n",
            encoding="utf-8",
        )
        result = self.generate()
        self.assertEqual(0, result.returncode, result.stderr)
        manifest = self.output.read_text(encoding="utf-8")
        self.assertIn("  voices-sr-rs-serbski-institut-medium:", manifest)
        self.assertIn(
            "sr_RS-serbski_institut-medium/sr_RS-serbski_institut-medium.onnx:",
            manifest,
        )
        self.assertIn("summary: sr-RS serbski_institut voice for Piper", manifest)

    def test_generated_components_declare_lifecycle_hooks(self) -> None:
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: [amy-medium]}\n",
            encoding="utf-8",
        )
        result = self.generate()
        self.assertEqual(0, result.returncode, result.stderr)
        manifest = self.output.read_text(encoding="utf-8")

        self.assertIn(
            "meta/hooks/remove: (component/voices-en-us-amy-medium)/meta/hooks/remove",
            manifest,
        )
        component = manifest.split("components:\n", 1)[1]
        self.assertIn("      remove: {}", component)

    def test_component_build_fails_on_unsupported_phonemizer(self) -> None:
        # speech-provider-piper's phonemizer backend (sonata-piper) only
        # implements the espeak phoneme type (Arabic's tashkeel is
        # applied internally). A voice trained with another phonemizer,
        # e.g. the "hebrew" one (Nakdimon + Hebrew IPA), would be
        # synthesized with a G2P it was not trained on, so the generated
        # build script must abort instead of packaging the component.
        # The whole generated override-build runs here, with curl and
        # craftctl stubbed out, against local stand-ins for the files it
        # downloads.
        self.voices.write_text(
            "he-IL: {test_phrase: Shalom, voices: [saspeech-medium]}\n",
            encoding="utf-8",
        )
        result = self.generate()
        self.assertEqual(0, result.returncode, result.stderr)
        with self.output.open(encoding="utf-8") as manifest_file:
            part = yaml.safe_load(manifest_file)["parts"][
                "voices-he-il-saspeech-medium"
            ]
        build_script = part["override-build"]

        bin_dir = Path(self.temp_dir.name) / "bin"
        bin_dir.mkdir()
        for name, body in (
            ("craftctl", "#!/bin/sh\nexit 0\n"),
            (
                "curl",
                "#!/bin/sh\n"
                "target=''\n"
                "while [ $# -gt 0 ]; do\n"
                '  if [ "$1" = "-o" ]; then target="$2"; shift 2; else shift; fi\n'
                "done\n"
                'case "$target" in\n'
                '  *.onnx.json) source="$STUB_CONFIG" ;;\n'
                '  *) source="$STUB_MODEL" ;;\n'
                "esac\n"
                'cat "$source" > "$target"\n',
            ),
        ):
            stub = bin_dir / name
            stub.write_text(body, encoding="utf-8")
            stub.chmod(stub.stat().st_mode | stat.S_IEXEC)

        model = Path(self.temp_dir.name) / "model.onnx"
        model.write_bytes(b"model bytes")
        config_path = Path(self.temp_dir.name) / "config.json"

        cases = [
            # phoneme_type, expected to succeed
            ({"phoneme_type": "espeak"}, True),
            # Configs without the field default to espeak.
            ({}, True),
            ({"phoneme_type": "hebrew"}, False),
        ]
        for config, should_succeed in cases:
            with self.subTest(phoneme_type=config.get("phoneme_type")):
                config_path.write_text(json.dumps(config), encoding="utf-8")
                part_install = Path(self.temp_dir.name) / "part-install"
                shutil.rmtree(part_install, ignore_errors=True)
                result = subprocess.run(
                    ["bash", "-c", build_script],
                    capture_output=True,
                    check=False,
                    text=True,
                    env={
                        **os.environ,
                        "CRAFT_PART_INSTALL": str(part_install),
                        "PATH": f"{bin_dir}:{os.environ['PATH']}",
                        "STUB_CONFIG": str(config_path),
                        "STUB_MODEL": str(model),
                    },
                )
                installed = part_install / "he_IL-saspeech-medium"
                if should_succeed:
                    self.assertEqual(0, result.returncode, result.stderr)
                    self.assertEqual(
                        b"model bytes", (installed / "he_IL-saspeech-medium.onnx").read_bytes()
                    )
                    self.assertEqual(
                        json.dumps(config),
                        (installed / "he_IL-saspeech-medium.onnx.json").read_text(),
                    )
                else:
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn(
                        "needs the 'hebrew' phonemizer, but"
                        " speech-provider-piper only implements 'espeak'",
                        result.stderr,
                    )

    def test_x_low_quality_sanitizes_component_name(self) -> None:
        # x_low is a valid piper quality, so its underscore must be
        # sanitized out of the component name as well; the .onnx file
        # name keeps the piper spelling.
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: [some_voice-x_low]}\n",
            encoding="utf-8",
        )
        result = self.generate()
        self.assertEqual(0, result.returncode, result.stderr)
        manifest = self.output.read_text(encoding="utf-8")
        self.assertIn("  voices-en-us-some-voice-x-low:", manifest)
        self.assertIn(
            "en_US-some_voice-x_low/en_US-some_voice-x_low.onnx:", manifest
        )

    def test_duplicate_component_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: [amy-medium, amy-medium]}\n",
            encoding="utf-8",
        )
        self.assert_generation_fails("duplicate voice component")

    def test_invalid_template_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: [amy-medium]}\n",
            encoding="utf-8",
        )
        (self.fixture / "snapcraft.yaml.in").write_text(
            "not: valid: yaml: [\n", encoding="utf-8"
        )
        self.assert_generation_fails(
            "generated manifest must be a single YAML mapping with parts and components"
        )


if __name__ == "__main__":
    unittest.main()
