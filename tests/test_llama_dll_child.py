"""The llama.dll child process starts from a source checkout and from the packaged app."""
from __future__ import annotations

import sys
from unittest import mock
import unittest

from mora import launcher
from mora.ai import llama_dll


class TestChildCommand(unittest.TestCase):
    def test_source_checkout_runs_the_module(self):
        with mock.patch.object(sys, "frozen", False, create=True):
            cmd, env = llama_dll.child_command()
        self.assertEqual(cmd, [sys.executable, "-m", "mora.ai.llama_dll"])
        from pathlib import Path
        root = Path(env["PYTHONPATH"].split(";")[0])
        self.assertTrue((root / "mora" / "ai" / "llama_dll.py").is_file())

    def test_packaged_app_has_no_dash_m(self):
        with mock.patch.object(sys, "frozen", True, create=True):
            cmd, _ = llama_dll.child_command()
        self.assertEqual(cmd, [sys.executable, llama_dll.FROZEN_FLAG])

    def test_launcher_hands_the_flag_to_the_server(self):
        argv = ["mora.exe", llama_dll.FROZEN_FLAG, "-m", "x.gguf", "--port", "1"]
        with mock.patch.object(sys, "argv", argv), \
                mock.patch.object(llama_dll, "main") as main, \
                mock.patch("mora.main.main") as app:
            launcher.run()
        main.assert_called_once_with(["-m", "x.gguf", "--port", "1"])
        app.assert_not_called()

    def test_packaged_app_finds_local_ai_next_to_the_exe(self):
        import os
        import tempfile
        from pathlib import Path
        from mora.ai.runtime import default_runtime_dir
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "local_ai" / "bin").mkdir(parents=True)
            (Path(tmp) / "local_ai" / "bin" / "llama.dll").write_bytes(b"")
            env = {k: v for k, v in os.environ.items() if k != "MORA_LOCAL_AI_DIR"}
            with mock.patch.object(sys, "frozen", True, create=True), \
                    mock.patch.object(sys, "executable", str(Path(tmp) / "mora.exe")), \
                    mock.patch.dict(os.environ, env, clear=True):
                self.assertEqual(default_runtime_dir(), (Path(tmp) / "local_ai").resolve())

    def test_runtime_and_editor_use_the_same_command(self):
        from pathlib import Path
        from mora.ai.editor import LocalEditor
        from mora.ai.runtime import LocalAI
        with mock.patch.object(sys, "frozen", True, create=True):
            ai = LocalAI.__new__(LocalAI)
            ai.runtime_dir, ai.threads = Path("C:/rt"), 2
            args, _ = ai._dll_args(Path("C:/rt/models/m.gguf"), 5)
            ed = LocalEditor(runtime_dir=Path("C:/rt"), model="m.gguf")
            eargs, _ = ed._dll_args(6)
        self.assertEqual(args[:2], [sys.executable, llama_dll.FROZEN_FLAG])
        self.assertEqual(eargs[:2], [sys.executable, llama_dll.FROZEN_FLAG])


if __name__ == "__main__":
    unittest.main()
