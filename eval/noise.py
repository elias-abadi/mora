'Generate observed typing from intended text using the channel error model. Corrupt words or complete sentences reproducibly; the simulated typist handles backspaces separately.'
from __future__ import annotations

import random

ROWS = ("qwertzuiopü", "asdfghjklöä", "yxcvbnm")
KEYBOARD_NEIGHBOURS: dict[str, list[str]] = {}
for _r, _row in enumerate(ROWS):
    for _i, _ch in enumerate(_row):
        near = []
        for dr in (-1, 0, 1):
            rr = _r + dr
            if 0 <= rr < len(ROWS):
                for di in (-1, 0, 1):
                    ii = _i + di
                    if 0 <= ii < len(ROWS[rr]) and (dr or di):
                        near.append(ROWS[rr][ii])
        KEYBOARD_NEIGHBOURS[_ch] = near

ALPHA = "abcdefghijklmnopqrstuvwxyzäöüß"


class NoiseModel:
    def __init__(self, seed: int = 0, per_char: float = 0.02, space_omit: float = 0.012,
                 space_insert: float = 0.001, case_omit: float = 0.10, comma_omit: float = 0.5):
        self.seed = seed
        self.rng = random.Random(seed)
        self.per_char = per_char
        self.space_omit = space_omit
        self.space_insert = space_insert
        self.case_omit = case_omit
        self.comma_omit = comma_omit

    def _sub(self, c: str) -> str:
        low = c.lower()
        if self.rng.random() < 0.4 and low in KEYBOARD_NEIGHBOURS:
            return self.rng.choice(KEYBOARD_NEIGHBOURS[low])
        return self.rng.choice(ALPHA)

    def _ins(self, prev: str, nxt: str) -> str:
        u = self.rng.random()
        if u < 0.35 and prev:
            return prev
        if u < 0.65:
            pool = KEYBOARD_NEIGHBOURS.get(prev.lower(), []) + KEYBOARD_NEIGHBOURS.get(nxt.lower(), [])
            if pool:
                return self.rng.choice(pool)
        return self.rng.choice(ALPHA)

    def corrupt_word(self, word: str, sentence_start: bool = False) -> str:
        'Corrupt one word without spaces using the channel model.'
        rng = self.rng
        chars = list(word)
        if not sentence_start and word[:1].isupper() and rng.random() < self.case_omit:
            chars[0] = chars[0].lower()
        out: list[str] = []
        i = 0
        while i < len(chars):
            c = chars[i]
            u = rng.random()
            if u < self.per_char:
                kind = rng.random()
                if kind < 0.28:                       # extra
                    out.append(self._ins(out[-1] if out else "", c))
                    out.append(c)
                elif kind < 0.50:                     # Ersetzung
                    out.append(self._sub(c))
                elif kind < 0.68:                     # missing
                    pass
                elif kind < 0.83 and i + 1 < len(chars) and chars[i + 1] != c:  # Dreher
                    out.append(chars[i + 1])
                    out.append(c)
                    i += 1
                else:                                 # zweifach: zwei Ersetzungen
                    out.append(self._sub(c))
                    if i + 1 < len(chars):
                        out.append(self._sub(chars[i + 1]))
                        i += 1
            else:
                out.append(c)
                if c.isalpha() and rng.random() < self.space_insert:
                    out.append(" ")
            i += 1
        return "".join(out)

    def corrupt(self, sentence: str) -> str:
        'Convert an intended sentence into observed keystrokes; the simulated typist handles backspaces.'
        words = sentence.split(" ")
        out = []
        for i, w in enumerate(words):
            core = w.rstrip(",.;:!?")
            punct = w[len(core):]
            if punct.startswith(",") and self.rng.random() < self.comma_omit:
                punct = punct[1:]
            out.append(self.corrupt_word(core, sentence_start=(i == 0)) + punct)
            if i + 1 < len(words):
                out.append("" if self.rng.random() < self.space_omit else " ")
        return "".join(out)
