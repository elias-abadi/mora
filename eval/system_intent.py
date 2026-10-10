'Adapter between the evaluation harness and the current mora engine.'
from __future__ import annotations

import sys
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from mora.engine.core import DEFAULTS, Engine  # noqa: E402


class IntentSystem:
    def __init__(self, language: str = "de", **overrides) -> None:
        self.values = dict(DEFAULTS)
        self.values["language"] = language
        self.values.update(overrides)
        self.e = Engine(DATA, language=language, get_setting=self.values.get,
                        load_personal=False)
        self._buf: list[str] = []

    def reset(self) -> None:
        self._buf.clear()
        self.e.reset(start_certain=False)

    def new_document(self) -> None:
        """
        Begin a sample independent of all earlier samples. Resetting the lattice
        deliberately preserves recent words, which is correct within one document.
        A benchmark of 126 unrelated sentences needs to clear those words too;
        otherwise up to 400 unrelated words leak into later samples.
        """
        self.e.recent.reset()
        self.reset()

    def _apply(self, actions: list[tuple]) -> bool:
        edited = False
        for act in actions:
            if act[0] == "edit":
                _, back, text = act
                if back:
                    del self._buf[len(self._buf) - back:]
                self._buf.extend(text)
                edited = True
        return edited

    def key(self, ch: str) -> None:
        self._apply(self.e.key(ch))
        self._buf.append(ch)
        self._check("key " + repr(ch))

    def backspace(self) -> None:
        if self._apply(self.e.backspace()):
            self._check("undo")
            return
        if self._buf:
            self._buf.pop()
        self._check("backspace")

    def undo(self) -> None:
        """Ctrl+Z immediately after an edit (replacing Backspace since 23 September 2026)."""
        if self._apply(self.e.undo()):
            self._check("undo")

    def _check(self, what: str) -> None:
        """The shadow document must agree with the visible text (invariant 3)."""
        shadow = self.e.text
        screen = self.text
        if shadow and not screen.endswith(shadow):
            raise AssertionError(f"Mismatch after {what}: screen {screen[-60:]!r}, shadow {shadow[-60:]!r}")

    def tab(self) -> None:
        self._apply(self.e.accept())

    @property
    def suggestion(self):
        return self.e.decoder.current

    @property
    def text(self) -> str:
        return "".join(self._buf)
