from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

from mora.persistence import atomic_write_bytes, atomic_write_text
from mora.settings import Settings
from mora.ui.ui_state import UiState


class AtomicWrites(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def test_text_and_bytes_replace_complete_files(self):
        text = self.root / "nested" / "state.json"
        binary = self.root / "secret.bin"
        atomic_write_text(text, '{"ok": true}', durable=True)
        atomic_write_bytes(binary, b"secret", durable=True)
        self.assertEqual(json.loads(text.read_text(encoding="utf-8")), {"ok": True})
        self.assertEqual(binary.read_bytes(), b"secret")
        self.assertEqual(list(self.root.rglob("*.tmp")), [])

    def test_transient_windows_sharing_violation_is_retried(self):
        path = self.root / "state.json"
        real_replace = os.replace
        attempts = []

        def briefly_locked(source, destination):
            attempts.append((source, destination))
            if len(attempts) == 1:
                raise PermissionError("temporarily locked")
            return real_replace(source, destination)

        with patch("mora.persistence.os.replace", side_effect=briefly_locked), \
             patch("mora.persistence.time.sleep") as sleep:
            atomic_write_text(path, "new")
        self.assertEqual(path.read_text(encoding="utf-8"), "new")
        self.assertEqual(len(attempts), 2)
        sleep.assert_called_once()

    def test_failed_replace_preserves_old_file_and_cleans_temporary(self):
        path = self.root / "state.json"
        path.write_text("old", encoding="utf-8")
        with patch("mora.persistence.os.replace", side_effect=PermissionError("locked")), \
             patch("mora.persistence.time.sleep"):
            with self.assertRaises(PermissionError):
                atomic_write_text(path, "new", retries=1)
        self.assertEqual(path.read_text(encoding="utf-8"), "old")
        self.assertEqual(list(self.root.glob("*.tmp")), [])


class SerialStateWrites(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def _exercise(self, state, module_name, first, second):
        entered = threading.Event()
        release = threading.Event()
        payloads = []

        def controlled_write(_path, payload, **_kwargs):
            payloads.append(json.loads(payload))
            if len(payloads) == 1:
                entered.set()
                self.assertTrue(release.wait(2))

        with patch(f"{module_name}.atomic_write_text", side_effect=controlled_write):
            one = threading.Thread(target=lambda: state.set(*first))
            two = threading.Thread(target=lambda: state.set(*second))
            one.start()
            self.assertTrue(entered.wait(2))
            two.start()
            self.assertEqual(len(payloads), 1, "second writer must wait for the first")
            release.set()
            one.join(2)
            two.join(2)
        self.assertFalse(one.is_alive())
        self.assertFalse(two.is_alive())
        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[-1][first[0]], first[1])
        self.assertEqual(payloads[-1][second[0]], second[1])

    def test_settings_writes_are_serial_and_keep_both_changes(self):
        state = Settings(self.root / "settings.json")
        self._exercise(state, "mora.settings", ("enabled", False), ("overlay", False))

    def test_ui_state_writes_are_serial_and_keep_both_changes(self):
        state = UiState(self.root / "ui_state.json")
        self._exercise(state, "mora.ui.ui_state", ("theme", "dark"), ("bubble_x", 400))

    def test_failed_state_write_is_retried_even_when_value_is_unchanged(self):
        cases = (
            (Settings(self.root / "settings.json"), "mora.settings", "enabled", False),
            (UiState(self.root / "ui_state.json"), "mora.ui.ui_state", "theme", "dark"),
        )
        for state, module_name, key, value in cases:
            with self.subTest(module=module_name):
                with patch(f"{module_name}.atomic_write_text",
                           side_effect=PermissionError("locked")):
                    self.assertFalse(state.set(key, value))
                with patch(f"{module_name}.atomic_write_text") as write:
                    self.assertTrue(state.set(key, value))
                write.assert_called_once()

    def test_damaged_settings_are_preserved_before_defaults_replace_them(self):
        path = self.root / "settings.json"
        broken = b"{not valid json"
        path.write_bytes(broken)
        state = Settings(path)
        self.assertEqual(state.get("language"), "en")
        self.assertIsNotNone(state.recovery_path)
        self.assertEqual(state.recovery_path.read_bytes(), broken)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["language"], "en")

    def test_wrong_setting_types_fall_back_without_discarding_valid_values(self):
        path = self.root / "settings.json"
        path.write_text(json.dumps({
            "enabled": "false",
            "overlay_style": ["inline"],
            "ai_prompt": 42,
            "language": "de",
        }), encoding="utf-8")
        state = Settings(path)
        self.assertIs(state.get("enabled"), True)
        self.assertEqual(state.get("overlay_style"), "bubble")
        self.assertEqual(state.get("ai_prompt"), "")
        self.assertEqual(state.get("language"), "de")

    def test_damaged_ui_state_is_preserved_before_the_next_change(self):
        path = self.root / "ui_state.json"
        broken = b"not json\x80"
        path.write_bytes(broken)
        state = UiState(path)
        self.assertEqual(state.get("theme"), "light")
        self.assertTrue(state.set("theme", "dark"))
        self.assertIsNotNone(state.recovery_path)
        self.assertEqual(state.recovery_path.read_bytes(), broken)
        self.assertEqual(json.loads(path.read_text(encoding="utf-8"))["theme"], "dark")

    def test_wrong_ui_types_fall_back_without_discarding_valid_values(self):
        path = self.root / "ui_state.json"
        path.write_text(json.dumps({
            "theme": "dark",
            "access_mode": ["notch"],
            "bubble_x": True,
            "bubble_y": "bottom",
            "bubble_visible": "yes",
        }), encoding="utf-8")
        state = UiState(path)
        self.assertEqual(state.get("theme"), "dark")
        self.assertEqual(state.get("access_mode"), "notch")   # default since 23 September 2026
        self.assertIsNone(state.get("bubble_x"))
        self.assertIsNone(state.get("bubble_y"))
        self.assertIs(state.get("bubble_visible"), True)


if __name__ == "__main__":
    unittest.main()
