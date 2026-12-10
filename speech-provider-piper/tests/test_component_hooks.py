#!/usr/bin/env python3
"""Lifecycle tests for the Piper voice component hooks.

The hooks run as plain shell scripts here with SNAP_COMPONENT and SNAP_DATA
pointed at temporary directories, so install, refresh, remove, and the
zero-voice state can be tested without snapd or a workshop.
"""

import os
import subprocess
import tempfile
import unittest
from pathlib import Path


PIPER_DIR = Path(__file__).resolve().parents[1]


class HookTestCase(unittest.TestCase):
    """Run a hook from a directory with a temporary SNAP_DATA."""

    hooks_dir = Path()

    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.snap_data = Path(self.temp_dir.name) / "snap-data"
        self.env = {**os.environ, "SNAP_DATA": str(self.snap_data)}

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    def run_hook(self, name: str) -> None:
        subprocess.run(
            [str(self.hooks_dir / name)],
            check=True,
            env=self.env,
            capture_output=True,
            text=True,
        )


class ComponentHookTests(HookTestCase):
    hooks_dir = PIPER_DIR / "component-base" / "meta" / "hooks"

    def setUp(self) -> None:
        super().setUp()
        self.component = (
            Path(self.temp_dir.name) / "mnt" / "voices-en-us-amy-medium" / "x1"
        )
        self.component.mkdir(parents=True)
        (self.component / "en_US-amy-medium.onnx").touch()
        (self.component / "en_US-amy-medium.onnx.json").touch()
        self.env["SNAP_COMPONENT"] = str(self.component)
        self.voices_dir = self.snap_data / "voices"

    def test_install_links_the_component_voice(self) -> None:
        self.run_hook("install")

        voice = self.voices_dir / "en_US-amy-medium"
        self.assertTrue(voice.is_symlink())
        self.assertEqual(Path(os.readlink(voice)), self.component)

    def test_refresh_recreates_the_link(self) -> None:
        self.run_hook("install")
        (self.voices_dir / "en_US-amy-medium").unlink()

        self.run_hook("post-refresh")

        self.assertTrue((self.voices_dir / "en_US-amy-medium").is_symlink())

    def test_remove_unlinks_the_component_voice(self) -> None:
        self.run_hook("install")
        other = self.voices_dir / "en_GB-alan-medium"
        other.mkdir()

        self.run_hook("remove")

        self.assertFalse((self.voices_dir / "en_US-amy-medium").exists())
        self.assertTrue(other.exists())

    def test_remove_leaves_an_empty_voices_directory(self) -> None:
        self.run_hook("install")

        self.run_hook("remove")

        self.assertTrue(self.voices_dir.is_dir())
        self.assertEqual(list(self.voices_dir.iterdir()), [])

    def test_remove_without_installed_voices_is_a_no_op(self) -> None:
        self.run_hook("remove")

        self.assertFalse(self.voices_dir.exists())

    def test_remove_does_not_follow_a_symlinked_voices_directory(self) -> None:
        self.run_hook("install")
        target = self.voices_dir.parent / "real-voices"
        target.mkdir()
        (self.voices_dir / "en_US-amy-medium").rename(
            target / "en_US-amy-medium"
        )
        self.voices_dir.rmdir()
        self.voices_dir.symlink_to(target, target_is_directory=True)

        self.run_hook("remove")

        self.assertTrue((target / "en_US-amy-medium").exists())
        self.assertTrue(self.voices_dir.is_symlink())

    def test_remove_is_idempotent(self) -> None:
        self.run_hook("install")
        self.run_hook("remove")

        self.run_hook("remove")

        self.assertTrue(self.voices_dir.is_dir())
        self.assertEqual(list(self.voices_dir.iterdir()), [])

    def test_remove_unlinks_a_link_from_an_older_component_revision(self) -> None:
        self.run_hook("install")
        link = self.voices_dir / "en_US-amy-medium"
        link.unlink()
        old_revision = self.component.parent / "x0"
        old_revision.mkdir()
        link.symlink_to(old_revision, target_is_directory=True)

        self.run_hook("remove")

        self.assertFalse(link.is_symlink())

    def test_remove_unlinks_a_stale_voice_missing_from_the_component(self) -> None:
        self.run_hook("install")
        (self.component / "en_US-amy-medium.onnx").unlink()
        stale_target = self.component / "removed-voice"
        stale_target.mkdir()
        stale_link = self.voices_dir / "removed-voice"
        stale_link.symlink_to(stale_target, target_is_directory=True)

        self.run_hook("remove")

        self.assertFalse(stale_link.is_symlink())
        self.assertFalse((self.voices_dir / "en_US-amy-medium").exists())

    def test_remove_leaves_another_components_link_alone(self) -> None:
        self.run_hook("install")
        link = self.voices_dir / "en_US-amy-medium"
        link.unlink()
        other_component = (
            self.component.parent.parent / "voices-en-gb-alan-medium" / "x1"
        )
        other_component.mkdir(parents=True)
        link.symlink_to(other_component, target_is_directory=True)

        self.run_hook("remove")

        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), str(other_component))


class SnapHookTests(HookTestCase):
    hooks_dir = PIPER_DIR / "snap" / "hooks"

    @property
    def voices_dir(self) -> Path:
        return self.snap_data / "voices"

    def test_install_creates_the_shared_voices_directory(self) -> None:
        self.run_hook("install")

        self.assertTrue(self.voices_dir.is_dir())

    def test_post_refresh_recreates_the_shared_voices_directory(self) -> None:
        self.run_hook("install")
        self.voices_dir.rmdir()

        self.run_hook("post-refresh")

        self.assertTrue(self.voices_dir.is_dir())

    def test_install_is_idempotent(self) -> None:
        self.run_hook("install")
        voice = self.voices_dir / "en_GB-alan-medium"
        voice.mkdir()

        self.run_hook("install")

        self.assertTrue(voice.is_dir())


if __name__ == "__main__":
    unittest.main()
