"""The focused interface: writing help and the AI revision, nothing else.

The other UI tests run with MORA_ARCHIVED_TOOLS=1 to keep the archived tools'
code honest. This file switches the archive on, so it must be the first to
import the UI in its process (tools/run_tests.py runs one process per file).
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest

if "mora.ui.ui_state" in sys.modules and os.environ.get("MORA_ARCHIVED_TOOLS") == "1":
    raise unittest.SkipTest("the archived interface is already loaded in this process")
os.environ["MORA_ARCHIVED_TOOLS"] = "0"

from mora.settings import DEFAULTS  # noqa: E402
from mora.ui import control_center as cc  # noqa: E402


class FakeLocal:
    ready = True

    def snapshot(self):
        return {"ready": True, "corrections": 10, "changed": 2, "ms_correct_avg": 75.0, "ms_dist_avg": 30.0}


class TestFocusedInterface(unittest.TestCase):
    def test_only_the_core_is_offered(self):
        self.assertTrue(cc.FOCUSED)
        self.assertEqual(cc.NOTCH_ICONS, ("ai", "settings"))
        self.assertEqual([k for k, *_ in cc.SETTINGS_SECTIONS], ["writing", "ai", "appearance", "words"])
        keys = {k for k, *_ in cc.SETTINGS}
        for archived in ("snippets_enabled", "calculator_enabled", "translation_enabled",
                         "translation_target", "ai_endpoint", "tools_hotkey", "calc_hotkey",
                         "translation_hotkey"):
            self.assertNotIn(archived, keys)
        self.assertIn("local_ai", keys)
        self.assertEqual({k for k, _ in cc.HOTKEY_SETTINGS}, {"ai_hotkey", "toggle_hotkey"})

    def test_home_settings_and_local_status_render(self):
        values = dict(DEFAULTS)

        class Probe(cc.ControlCenter):
            def _passive(self, passive):
                pass

            def _maybe_collapse(self, event=None):
                pass

            def _place(self, w, h):
                super()._place(w, h)
                self.root.geometry(f"{w}x{h}+-6000+-6000")

            def _poll(self):
                self.seen = {}
                self.error = None
                try:
                    self.local_ai = FakeLocal()
                    self.ui.set("access_mode", "keyboard")
                    self._open_mode("search", "")
                    self.root.update()
                    self.seen["home"] = [(i.title, i.action) for i in self.items]
                    # Alt 2 = the first switch: complete words
                    self.selected = 1
                    self._activate_selected()
                    self.seen["autofill_after"] = values.get("autofill")
                    self.entry.insert(0, "comma")
                    self._on_query()
                    self.seen["search"] = [i.title for i in self.items]
                    self._settings_page = "home"
                    self._open_settings_page("ai")
                    self.root.update()
                    self.seen["ai"] = [(i.title, i.subtitle) for i in self.items]
                except Exception as exc:
                    self.error = exc
                finally:
                    self.root.destroy()

        with tempfile.TemporaryDirectory() as folder:
            ui = Probe(values.get, lambda k, v: values.update({k: v}), lambda v: None,
                       base_dir=folder, preview=True, animate=False)
            ui._run()
        if ui.error:
            raise ui.error
        home = ui.seen["home"]
        self.assertEqual(home[0], ("Improve selection", "tool:ai"))
        self.assertEqual([a for _, a in home[1:]],
                         ["toggle:autofill", "toggle:autocorrect", "toggle:local_ai"])
        self.assertFalse(ui.seen["autofill_after"])
        self.assertIn("Add commas", ui.seen["search"])
        titles = [t for t, _ in ui.seen["ai"]]
        self.assertEqual(titles[0], "Local model")
        self.assertIn("Ready", ui.seen["ai"][0][1])
        self.assertIn("AI while typing", titles)
        self.assertNotIn("Connection", titles)


if __name__ == "__main__":
    unittest.main(verbosity=2)
