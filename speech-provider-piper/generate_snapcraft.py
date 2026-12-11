#!/usr/bin/env python3
"""Generates snapcraft.yaml by rendering snapcraft.yaml.j2 with the voice
catalog in voices.yaml.

The catalog is validated while loading (duplicate mapping keys are
rejected with file:line diagnostics, merged here from the former
validate_yaml.py) and each voice is checked to yield a valid snap
component name; the rendered manifest is validated and atomically
replaced, so a failure leaves any existing manifest unchanged.
"""

import json
import os
import re
import sys
import tempfile
from pathlib import Path
from typing import Any, NoReturn

import yaml

try:
    import jinja2
except ImportError as error:
    print(
        f"Error: {error}; install Jinja2 for the system Python"
        " (python3-jinja2 on Ubuntu)",
        file=sys.stderr,
    )
    raise SystemExit(1) from error

SCRIPT_DIR = Path(__file__).resolve().parent
TEMPLATE = SCRIPT_DIR / "snapcraft.yaml.j2"
VOICES_YAML = SCRIPT_DIR / "voices.yaml"
DEFAULT_OUTPUT = SCRIPT_DIR / "snapcraft.yaml"

LOCALE_PATTERN = re.compile(r"[a-z]{2}-[A-Z]{2}\Z")
VOICE_ID_PATTERN = re.compile(r"[a-z0-9_-]+-(x_low|low|medium|high)\Z")
COMPONENT_NAME_PATTERN = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*\Z")
MAX_COMPONENT_NAME_LENGTH = 40

PIPER_VOICES_URL = "https://huggingface.co/rhasspy/piper-voices/resolve/main"


class GenerationError(Exception):
    """A generation input or the rendered manifest failed validation."""


class DuplicateKeyError(ValueError):
    """Raised when a YAML mapping defines the same key more than once."""


class UniqueKeyLoader(yaml.SafeLoader):
    """Safe YAML loader that rejects duplicate mapping keys."""


def construct_unique_mapping(
    loader: UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False
) -> dict[Any, Any]:
    mapping: dict[Any, Any] = {}
    first_key_lines: dict[Any, int] = {}

    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            first_line = first_key_lines.get(key)
        except TypeError as exc:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                "found an unhashable key",
                key_node.start_mark,
            ) from exc

        if first_line is not None:
            raise DuplicateKeyError(
                f"{key_node.start_mark.name}:{key_node.start_mark.line + 1}: "
                f"duplicate YAML key {key!r} (first defined at line {first_line})"
            )

        first_key_lines[key] = key_node.start_mark.line + 1
        mapping[key] = loader.construct_object(value_node, deep=deep)

    return mapping


UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, construct_unique_mapping
)


def fail(message: str) -> NoReturn:
    raise GenerationError(message)


def load_voices(path: Path) -> list[dict[str, str]]:
    """Load voices.yaml and validate it into per-voice template data."""
    try:
        with path.open(encoding="utf-8") as file:
            catalog = yaml.load(file, Loader=UniqueKeyLoader)
    except DuplicateKeyError as error:
        fail(str(error))
    except yaml.YAMLError as error:
        fail(f"invalid YAML in {path}: {error}")
    if catalog is None:
        fail(f"invalid Piper voice catalog: {path}: empty file")
    return voice_entries(catalog, path)


def voice_entries(catalog: dict[str, Any], path: Path) -> list[dict[str, str]]:
    """Validate the catalog and flatten it to per-voice template data."""
    if not isinstance(catalog, dict) or not catalog:
        fail(
            f"invalid Piper voice catalog: {path}: "
            "expected a single non-empty mapping of locales"
        )

    entries: list[dict[str, str]] = []
    component_names: set[str] = set()

    for locale, locale_catalog in catalog.items():
        if not isinstance(locale, str) or not LOCALE_PATTERN.match(locale):
            fail(
                f"invalid Piper voice catalog: {path}: "
                f"invalid locale: {json.dumps(locale)}"
            )
        if (
            not isinstance(locale_catalog, dict)
            or not isinstance(locale_catalog.get("test_phrase"), str)
            or not locale_catalog["test_phrase"].strip()
            or not isinstance(locale_catalog.get("voices"), list)
            or not locale_catalog["voices"]
        ):
            fail(
                f"invalid Piper voice catalog: {path}: "
                f"locale {locale} must have a non-empty test_phrase and"
                " voices list"
            )

        for voice_id in locale_catalog["voices"]:
            if not isinstance(voice_id, str) or not VOICE_ID_PATTERN.match(
                voice_id
            ):
                fail(
                    f"invalid Piper voice catalog: {path}: "
                    f"invalid voice ID for locale {locale}: "
                    f"{json.dumps(voice_id)}"
                )

            # Snap component names only allow lowercase alphanumerics and
            # hyphens, so underscores in piper voice names and qualities
            # (e.g. serbski_institut, x_low) become hyphens in the
            # component name. The voice directory and .onnx file keep the
            # piper spelling: that basename is the voice ID piper and
            # Spiel use.
            name, _, quality = voice_id.rpartition("-")
            language_lower, _, country_upper = locale.partition("-")
            locale_underscore = f"{language_lower}_{country_upper}"
            comp_name = (
                f"voices-{language_lower}-{country_upper.lower()}-"
                f"{name.replace('_', '-')}-{quality.replace('_', '-')}"
            )
            if not COMPONENT_NAME_PATTERN.match(
                comp_name
            ) or len(comp_name) > MAX_COMPONENT_NAME_LENGTH:
                fail(
                    f"invalid snap component name for {locale} {voice_id}: "
                    f"{comp_name}"
                )
            if comp_name in component_names:
                fail(
                    f"duplicate voice component in {path}: {comp_name}"
                )
            component_names.add(comp_name)

            entries.append(
                {
                    "locale": locale,
                    "name": name,
                    "dir_name": f"{locale_underscore}-{name}-{quality}",
                    "comp_name": comp_name,
                    "base_url": (
                        f"{PIPER_VOICES_URL}/{language_lower}/"
                        f"{locale_underscore}/{name}/{quality}"
                    ),
                }
            )

    return entries


def render_manifest(
    voices: list[dict[str, str]], template: Path = TEMPLATE
) -> str:
    environment = jinja2.Environment(
        loader=jinja2.FileSystemLoader(template.parent),
        trim_blocks=True,
        lstrip_blocks=True,
        keep_trailing_newline=True,
        undefined=jinja2.StrictUndefined,
    )
    try:
        loaded_template = environment.get_template(template.name)
        return loaded_template.render(voices=voices)
    except jinja2.TemplateError as error:
        fail(f"invalid template {template}: {error}")


def validate_manifest(manifest: str) -> None:
    try:
        parsed = yaml.safe_load(manifest)
    except yaml.YAMLError as error:
        fail(
            "generated manifest must be a single YAML mapping with parts"
            f" and components: {error}"
        )
    if not (
        isinstance(parsed, dict)
        and isinstance(parsed.get("parts"), dict)
        and isinstance(parsed.get("components"), dict)
        and parsed["components"]
    ):
        fail("generated manifest must be a single YAML mapping with parts and components.")


def write_atomically(output: Path, manifest: str) -> None:
    descriptor, temp_name = tempfile.mkstemp(
        dir=str(output.parent), prefix=f"{output.name}.tmp."
    )
    try:
        with os.fdopen(descriptor, "w", encoding="utf-8") as temp_file:
            temp_file.write(manifest)
        os.chmod(temp_name, 0o644)
        os.replace(temp_name, output)
    except BaseException:
        os.unlink(temp_name)
        raise


def generate(
    output: Path, template: Path = TEMPLATE, voices_yaml: Path = VOICES_YAML
) -> None:
    """Validate the catalog and write the rendered manifest atomically."""
    for input_file in (template, voices_yaml):
        if not input_file.is_file() or not os.access(input_file, os.R_OK):
            fail(f"required input is missing or unreadable: {input_file}")

    voices = load_voices(voices_yaml)
    manifest = render_manifest(voices, template)
    validate_manifest(manifest)
    write_atomically(output, manifest)


def main() -> int:
    if len(sys.argv) > 2:
        print(f"Usage: {Path(sys.argv[0]).name} [output-file]", file=sys.stderr)
        return 2
    output = Path(sys.argv[1]) if len(sys.argv) == 2 else DEFAULT_OUTPUT

    try:
        generate(output)
    except GenerationError as error:
        print(f"Error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
