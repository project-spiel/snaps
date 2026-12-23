#!/usr/bin/env python3
"""Failure, atomicity, and naming tests for the Piper manifest generator.

The generator is exercised in-process: catalog validation through
load_voices, rendering through render_manifest against the real template,
and the full generate() flow for the atomicity guarantees. Only the
generated build script itself runs in a subprocess, because it is shell.
"""

import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from generate_snapcraft import (  # noqa: E402
    GenerationError,
    generate,
    load_voices,
    render_manifest,
)

ROOT = Path(__file__).resolve().parents[2]
PIPER_DIR = ROOT / "speech-provider-piper"


class GenerateSnapcraftTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.fixture = Path(self.temp_dir.name)
        # The real template is used read-only; the catalog is written per
        # test into the fixture.
        self.template = PIPER_DIR / "snapcraft.yaml.j2"
        self.voices = self.fixture / "voices.yaml"
        self.output = self.fixture / "snapcraft.yaml"
        self.output.write_text("existing manifest\n", encoding="utf-8")
        self.expected_output = self.output.read_bytes()

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def render(self, catalog: str) -> str:
        """Write the catalog to the fixture and render the manifest."""
        self.voices.write_text(catalog, encoding="utf-8")
        return render_manifest(load_voices(self.voices), self.template)

    def assert_generation_fails(self, catalog: str, diagnostic: str) -> None:
        """The full generate() flow rejects the catalog, touching nothing."""
        self.voices.write_text(catalog, encoding="utf-8")
        with self.assertRaises(GenerationError) as raised:
            generate(self.output, template=self.template, voices_yaml=self.voices)
        self.assertIn(diagnostic, str(raised.exception))
        self.assertEqual(self.expected_output, self.output.read_bytes())

    def test_missing_input_leaves_existing_manifest_unchanged(self) -> None:
        # The fixture's voices.yaml is never written.
        with self.assertRaises(GenerationError) as raised:
            generate(self.output, template=self.template, voices_yaml=self.voices)
        self.assertIn(
            "required input is missing or unreadable", str(raised.exception)
        )
        self.assertEqual(self.expected_output, self.output.read_bytes())

    def test_invalid_yaml_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails("en-US: [\n", "invalid YAML in")

    def test_empty_file_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails("", "empty file")

    def test_duplicate_locale_leaves_existing_manifest_unchanged(self) -> None:
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: [amy-medium]}\n"
            "en-US: {test_phrase: Hello, voices: [ryan-medium]}\n",
            encoding="utf-8",
        )
        with self.assertRaises(GenerationError) as raised:
            generate(self.output, template=self.template, voices_yaml=self.voices)
        self.assertIn(
            "duplicate YAML key 'en-US' (first defined at line 1)",
            str(raised.exception),
        )
        self.assertEqual(self.expected_output, self.output.read_bytes())

    def test_duplicate_mapping_key_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails(
            "en-US:\n  test_phrase: Hello\n  voices: [amy-medium]\n"
            "  voices: [ryan-medium]\n",
            "duplicate YAML key 'voices' (first defined at line 3)",
        )

    def test_empty_voice_list_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails(
            "en-US: {test_phrase: Hello, voices: []}\n",
            "must have a non-empty test_phrase and voices list",
        )

    def test_invalid_voice_id_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails(
            'en-US: {test_phrase: Hello, voices: ["amy-medium\\nryan-medium"]}\n',
            "invalid voice ID for locale en-US",
        )

    def test_invalid_component_name_leaves_existing_manifest_unchanged(self) -> None:
        # Underscores in voice names and qualities are sanitized into
        # hyphens (see test_underscore_voice_id_sanitizes_component_name
        # and test_x_low_quality_sanitizes_component_name); a component
        # name is still rejected when it exceeds the 40-character limit.
        # The quality is hyphen-free so only the length can trip the
        # check.
        self.assert_generation_fails(
            "en-US: {test_phrase: Hello,"
            " voices: [test_voice_with_a_very_long_name-low]}\n",
            "invalid snap component name for en-US"
            " test_voice_with_a_very_long_name-low",
        )

    def test_underscore_voice_id_sanitizes_component_name(self) -> None:
        # piper voice names can contain underscores (sr_RS
        # serbski_institut); only the snap component name may not, so the
        # generated part and component use hyphens while the voice
        # directory, .onnx file name, and summary keep the piper spelling.
        manifest = self.render(
            "sr-RS: {test_phrase: Dobar dan, voices: [serbski_institut-medium]}\n"
        )
        self.assertIn("  voices-sr-rs-serbski-institut-medium:", manifest)
        self.assertIn(
            "sr_RS-serbski_institut-medium:"
            " (component/voices-sr-rs-serbski-institut-medium)",
            manifest,
        )
        self.assertIn("summary: sr-RS serbski_institut voice for Piper", manifest)

    def test_generated_components_declare_lifecycle_hooks(self) -> None:
        manifest = self.render("en-US: {test_phrase: Hello, voices: [amy-medium]}\n")

        self.assertIn(
            "en_US-amy-medium: (component/voices-en-us-amy-medium)", manifest
        )
        component = manifest.split("components:\n", 1)[1]
        self.assertIn("      remove: {}", component)

    def test_x_low_quality_sanitizes_component_name(self) -> None:
        # x_low is a valid piper quality, so its underscore must be
        # sanitized out of the component name as well; the voice
        # directory and .onnx file name keep the piper spelling.
        manifest = self.render(
            "en-US: {test_phrase: Hello, voices: [some_voice-x_low]}\n"
        )
        self.assertIn("  voices-en-us-some-voice-x-low:", manifest)
        self.assertIn(
            "en_US-some_voice-x_low: (component/voices-en-us-some-voice-x-low)",
            manifest,
        )

    def test_duplicate_component_leaves_existing_manifest_unchanged(self) -> None:
        self.assert_generation_fails(
            "en-US: {test_phrase: Hello, voices: [amy-medium, amy-medium]}\n",
            "duplicate voice component",
        )

    def test_invalid_template_leaves_existing_manifest_unchanged(self) -> None:
        broken_template = self.fixture / "broken.yaml.j2"
        broken_template.write_text("not: valid: yaml: [\n", encoding="utf-8")
        self.voices.write_text(
            "en-US: {test_phrase: Hello, voices: [amy-medium]}\n", encoding="utf-8"
        )
        with self.assertRaises(GenerationError) as raised:
            generate(self.output, template=broken_template, voices_yaml=self.voices)
        self.assertIn(
            "generated manifest must be a single YAML mapping with parts and components",
            str(raised.exception),
        )
        self.assertEqual(self.expected_output, self.output.read_bytes())

    def test_component_build_fails_on_unsupported_phonemizer(self) -> None:
        # speech-provider-piper's phonemizer backend (sonata-piper) only
        # implements the espeak phoneme type (Arabic's tashkeel is
        # applied internally). A voice trained with another phonemizer,
        # e.g. the "hebrew" one (Nakdimon + Hebrew IPA), would be
        # synthesized with a G2P it was not trained on, so the generated
        # build script must abort instead of packaging the component.
        # The whole generated override-build runs here, with the project
        # directory pointing at the fixture and curl stubbed out, against
        # local stand-ins for the files it downloads.
        manifest = self.render(
            "he-IL: {test_phrase: Shalom, voices: [saspeech-medium]}\n"
        )
        part = yaml.safe_load(manifest)["parts"]["voices"]
        build_script = part["override-build"]
        # build-environment variables are part of the environment the
        # override-build runs in.
        build_environment = {
            key: value
            for entry in part["build-environment"]
            for key, value in entry.items()
        }

        # hf stub and stand-in hooks for the voice directories the build
        # script assembles. The stub emulates `hf download`: it writes the
        # stand-in files under --local-dir with their repo paths.
        shutil.copy2(PIPER_DIR / "fetch_voices.sh", self.fixture / "fetch_voices.sh")
        bin_dir = Path(self.temp_dir.name) / "bin"
        bin_dir.mkdir()
        hf_stub = bin_dir / "hf"
        hf_stub.write_text(
            "#!/bin/sh\n"
            "# args: download <repo> [options] --local-dir <dir> <paths...>\n"
            'while [ $# -gt 2 ] && [ "$1" != "--local-dir" ]; do shift; done\n'
            'dir="$2"\n'
            "shift 2\n"
            'for path in "$@"; do\n'
            '  target="$dir/$path"\n'
            '  mkdir -p "${target%/*}"\n'
            '  case "$target" in\n'
            '    *.onnx.json) source="$STUB_CONFIG" ;;\n'
            '    *) source="$STUB_MODEL" ;;\n'
            "  esac\n"
            '  cat "$source" > "$target"\n'
            "done\n",
            encoding="utf-8",
        )
        hf_stub.chmod(hf_stub.stat().st_mode | stat.S_IEXEC)

        # Stand-in hooks for the voice directories the build script
        # assembles.
        hooks_dir = self.fixture / "component-base" / "meta" / "hooks"
        hooks_dir.mkdir(parents=True)
        for hook_name in ("install", "post-refresh", "remove"):
            hook = hooks_dir / hook_name
            hook.write_text("#!/bin/sh\ntrue\n", encoding="utf-8")
            hook.chmod(hook.stat().st_mode | stat.S_IEXEC)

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
                        **build_environment,
                        "CRAFT_PART_BUILD": str(self.fixture / "part-build"),
                        "CRAFT_PART_INSTALL": str(part_install),
                        "CRAFT_PART_SRC": str(self.fixture / "component-base"),
                        "CRAFT_PROJECT_DIR": str(self.fixture),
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
                    for hook_name in ("install", "post-refresh", "remove"):
                        self.assertTrue(
                            (installed / "meta" / "hooks" / hook_name).is_file(),
                            f"missing hook {hook_name}",
                        )
                else:
                    self.assertNotEqual(0, result.returncode)
                    self.assertIn(
                        "needs the 'hebrew' phonemizer, but"
                        " speech-provider-piper only implements 'espeak'",
                        result.stderr,
                    )


if __name__ == "__main__":
    unittest.main()
