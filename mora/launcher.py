"""Windowed entry point for desktop and Start menu shortcuts."""
import ctypes
import json
from pathlib import Path
import sys

if __package__ in (None, ""):
    # Started as a script (``pythonw mora/launcher.py``), e.g. from the
    # autostart entry of a source checkout: make the package importable.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from mora.app_paths import data_dir, user_data_dir

DATA = user_data_dir()


def _self_test(output: Path) -> None:
    """Prove that a packaged build can import its UI and load both models."""
    from mora.app_version import APP_VERSION
    from mora.engine.core import Engine
    from mora.settings import DEFAULTS
    import tkinter as tk
    from mora.ui import control_center  # noqa: F401 - verifies tkinter/UI packaging
    from mora import main  # noqa: F401 - verifies Windows hook/overlay packaging
    from mora.ui import tray  # noqa: F401 - verifies Pillow/pystray packaging
    from mora.ui import shell, flyout, app_window  # noqa: F401 - the tray flyout and the app window

    window = tk.Tk()
    window.withdraw()
    window.update_idletasks()
    window.destroy()
    # Verify the interface used by the password guard without inspecting any
    # focused element, installing hooks or opening the real user's profile.
    import threading
    accessibility = {}
    def check_accessibility():
        from mora.win.caret_win import UiaCaret
        accessibility["ui_automation"] = UiaCaret().available
    check_thread = threading.Thread(target=check_accessibility, daemon=True)
    check_thread.start()
    check_thread.join(10)
    if not accessibility.get("ui_automation"):
        raise RuntimeError("UI Automation required by the privacy guard is unavailable.")
    values = dict(DEFAULTS)
    engines = [Engine(data_dir(), language=language, get_setting=values.get,
                      load_personal=False) for language in ("de", "en")]
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps({
        "ok": True,
        "ui_automation": True,
        "version": APP_VERSION,
        "languages": [engine.language for engine in engines],
        "word_forms": {engine.language: len(engine.lexicon) for engine in engines},
    }, sort_keys=True), encoding="utf-8")

def run() -> None:
    """Entry point for ``python -m mora``, the ``mora`` command and the build."""
    if sys.argv[1:2] == ["--llama-dll"]:
        # the packaged app as the local AI's child process (mora/ai/llama_dll.child_command)
        from mora.ai import llama_dll
        llama_dll.main(sys.argv[2:])
        return
    try:
        if "--self-test" in sys.argv:
            index = sys.argv.index("--self-test")
            if index + 1 >= len(sys.argv):
                raise ValueError("--self-test requires an output path")
            _self_test(Path(sys.argv[index + 1]))
            sys.exit(0)
        if "--quit" in sys.argv:
            from mora.win.app_lifecycle import request
            sys.exit(0 if request("quit", timeout=.5) else 1)
        if "--uninstall" in sys.argv:
            from mora.win.app_lifecycle import request, set_start_with_windows
            request("quit", timeout=.5)
            set_start_with_windows(False)
            sys.exit(0)
        from mora.main import main
        main()
    except Exception as exc:
        import traceback
        error_path = DATA / "startup-error.log"
        try:
            DATA.mkdir(parents=True, exist_ok=True)
            error_path.write_text(traceback.format_exc(), encoding="utf-8")
        except OSError:
            pass
        ctypes.windll.user32.MessageBoxW(None,
            f"mora could not start.\n\n{exc}\n\nDetails: {error_path}",
            "mora — Startup failed", 0x10)
        sys.exit(1)


if __name__ == "__main__":
    run()
