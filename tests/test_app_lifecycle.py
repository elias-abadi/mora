import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest.mock import patch
from mora.win import app_lifecycle as lifecycle


class TestAppLifecycle(unittest.TestCase):
    def test_second_process_opens_existing_app_and_quits(self):
        prefix = f"Local\\mora.Test.{os.getpid()}."
        opened, stopped = threading.Event(), threading.Event()
        with patch.object(lifecycle, "PREFIX", prefix):
            listener = lifecycle.AppRequests()
            listener.listen(opened.set, stopped.set)
            try:
                code = f"from mora.win import app_lifecycle as a; a.PREFIX={prefix!r}; assert a.request('open')"
                result = subprocess.run([sys.executable, "-B", "-c", code], cwd=Path(__file__).resolve().parents[1], timeout=10)
                self.assertEqual(result.returncode, 0)
                self.assertTrue(opened.wait(2))
                self.assertTrue(lifecycle.request("quit"))
                self.assertTrue(stopped.wait(2))
            finally:
                self.assertTrue(listener.close())
                self.assertFalse(listener.thread.is_alive())

    def test_login_startup_is_reversible_and_background_only(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"APPDATA": tmp}):
            self.assertFalse(lifecycle.starts_with_windows())
            lifecycle.set_start_with_windows(True)
            self.assertTrue(lifecycle.starts_with_windows())
            self.assertIn("--background", lifecycle.startup_path().read_text())
            lifecycle.set_start_with_windows(False)
            self.assertFalse(lifecycle.startup_path().exists())

    def test_new_name_is_in_start_menu(self):
        self.assertEqual(lifecycle.startup_path().name, "mora.cmd")

    def test_does_not_overwrite_unrelated_startup(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"APPDATA": tmp}):
            path = lifecycle.startup_path()
            path.parent.mkdir(parents=True)
            path.write_text("another app")
            with self.assertRaises(RuntimeError):
                lifecycle.set_start_with_windows(True)
            self.assertEqual(path.read_text(), "another app")

    def test_unreadable_startup_entry_is_treated_as_unrelated(self):
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"APPDATA": tmp}):
            path = lifecycle.startup_path()
            path.parent.mkdir(parents=True)
            path.write_bytes(b"\xff\xfe\x00")
            self.assertFalse(lifecycle.starts_with_windows())
            with self.assertRaises(RuntimeError):
                lifecycle.set_start_with_windows(True)


if __name__ == '__main__':
    unittest.main()
