"""The user's own recurring phrases ("let me know if that works", "Best regards, Eli").

Only with the user's consent (setting `learn_phrases`, off by default; DESIGN.md:
word sequences are persisted only when the user agrees).

How little is kept:

* A word sequence seen once is stored only as a keyed hash (HMAC with a random
  key that lives inside the encrypted file). Nobody can read it back - it only
  lets mora notice that the same sequence comes again.
* The second time a sequence comes, mora has its text in hand anyway; from then
  on it is a phrase in plain text: visible in the settings, deletable one by one
  or all at once.
* The whole file is encrypted for the Windows account (DPAPI) and never leaves
  the PC. Numbers, addresses and links break a sequence - they are never part of
  a phrase.

Phrases are learned from what ends up on screen (after corrections), sentence by
sentence. Prediction: the longest stored context (up to four tokens) that ends
the text so far, and its most frequent continuation.
"""
from __future__ import annotations

import ctypes
import hashlib
import hmac
import json
import logging
import os
import re
import threading
import time
from pathlib import Path
from typing import Optional

log = logging.getLogger(__name__)

TOKEN = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß'’-]*|[,;:]|[.!?]+|\n|\S+")
MAX_CONTEXT = 4             # tokens before the predicted one
MAX_SEEN = 60_000           # hashed sequences kept (oldest dropped first)
MAX_PHRASES = 4_000         # readable (recurring) entries kept
MIN_COUNT = 2               # a phrase is one that came back at least once
END = "."                   # every sentence end and line break, as a context token
MIN_CONTEXT = 2             # tokens of context a prediction needs ...
SHORT_CONTEXT_COUNT = 5     # ... unless the one-token habit was seen this often
START = os.environ.get("MORA_PHRASE_START", "1") != "0"   # habits at the start of a field


def _plain(tok: str) -> bool:
    return bool(re.fullmatch(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß'’-]*|[,;:]", tok))


def _tokens(text: str) -> list[str]:
    """Words, commas and END; anything else (numbers, addresses, links) as None."""
    out: list = []
    for tok in TOKEN.findall(text):
        if _plain(tok):
            out.append(tok)
        elif tok == "\n" or re.fullmatch(r"[.!?]+", tok):
            if out and out[-1] != END:
                out.append(END)
        else:
            out.append(None)
    return out


def _join(tokens: list[str]) -> str:
    out = ""
    for t in tokens:
        out += t if (t in ",;:." or not out) else " " + t
    return out


class PhraseMemory:
    def __init__(self, path: Optional[Path] = None) -> None:
        self.path = Path(path) if path else None
        self._lock = threading.Lock()
        self._save_lock = threading.Lock()
        self.key = os.urandom(32)
        self.seen: dict[str, list] = {}                     # hash -> [count, last seen]
        self.next: dict[tuple, dict[str, float]] = {}       # context (lower) -> {next token: count}
        self.enabled = True
        self._tail: list[str] = []      # end of the last learned text (RAM only)
        self._dirty = False
        self._saved_at = 0.0
        if self.path is not None and self.path.exists():
            self._load()

    # ------------------------------------------------------------- learning

    def _h(self, tokens: list[str]) -> str:
        return hmac.new(self.key, " ".join(t.lower() for t in tokens).encode("utf-8"),
                        hashlib.sha256).hexdigest()[:24]

    def learn(self, text: str, continues: bool = False) -> int:
        """Learn the sequences of `text` (a sentence or line as it ended up on screen).
        `continues`: it follows the previously learned text in the same field, so the
        end of that one is context ("... works for you." -> "Best regards").
        Returns how many sequences are readable phrases now."""
        if not self.enabled or not text:
            return 0
        now = time.time()
        made = 0
        toks = _tokens(text)
        if continues and self._tail:
            toks = self._tail + toks
        elif START and toks and toks[0] != END:
            # A fresh field starts like a sentence: "Liebe Grüße" or "Kannst du mal" as
            # the very first words are habits too (predict reads an empty start as END).
            toks = [END] + toks
        self._tail = [t for t in toks[-MAX_CONTEXT:] if t is not None]
        if self._tail and self._tail[-1] != END:
            self._tail.append(END)
        with self._lock:
            for run in self._runs(toks):
                for i in range(len(run) - 1):
                    for n in range(2, MAX_CONTEXT + 2):
                        gram = run[i:i + n]
                        if len(gram) < n:
                            break
                        if not gram[-1][0].isalpha() and gram[-1] != ",":
                            continue
                        if (not any(t[0].isalpha() for t in gram[:-1]) and len(gram) < 3
                                and gram[0] != END):
                            continue        # "," -> word is no habit; a sentence start may be
                        h = self._h(gram)
                        entry = self.seen.setdefault(h, [0, now])
                        entry[0] += 1
                        entry[1] = now
                        if entry[0] >= MIN_COUNT:
                            ctx = tuple(t.lower() for t in gram[:-1])
                            nxt = self.next.setdefault(ctx, {})
                            nxt[gram[-1]] = float(entry[0])
                            made += 1
            self._trim()
            self._dirty = True
        self._maybe_save()
        return made

    @staticmethod
    def _runs(toks: list) -> list[list[str]]:
        """Token runs without numbers, addresses or links inside."""
        runs, cur = [], []
        for tok in toks:
            if tok is not None:
                cur.append(tok)
            else:
                if len(cur) >= 2:
                    runs.append(cur)
                cur = []
        if len(cur) >= 2:
            runs.append(cur)
        return runs

    def _trim(self) -> None:
        if len(self.seen) > MAX_SEEN:
            keep = sorted(self.seen.items(), key=lambda kv: kv[1][1])[len(self.seen) - int(MAX_SEEN * 0.8):]
            self.seen = dict(keep)
        if len(self.next) > MAX_PHRASES:
            ranked = sorted(self.next.items(), key=lambda kv: -max(kv[1].values()))
            self.next = dict(ranked[:int(MAX_PHRASES * 0.8)])

    # ----------------------------------------------------------- prediction

    def predict(self, before: str) -> Optional[tuple[str, float, int, int]]:
        """The user's own next token after `before`: (token, confidence, count, context
        length) or None.
        Longest matching context first; confidence = count / (total + 1)."""
        if not self.enabled or not self.next:
            return None
        tail = []
        for t in reversed(_tokens(before[-200:])):
            if t is None:
                break
            tail.insert(0, t.lower())
        if before.endswith("\n") and tail and tail[-1] != END:
            tail.append(END)
        if START and not before.strip():
            tail = [END]
        with self._lock:
            for k in range(min(MAX_CONTEXT, len(tail)), 0, -1):
                nxt = self.next.get(tuple(tail[-k:]))
                if nxt:
                    tok, n = max(nxt.items(), key=lambda kv: kv[1])
                    # One word of context ("the" -> ?) is a habit only when it is strong:
                    # otherwise it guessed wrong on text without repetition.
                    if k < MIN_CONTEXT and n < SHORT_CONTEXT_COUNT:
                        return None
                    return tok, n / (sum(nxt.values()) + 1.0), int(n), k
        return None

    def candidates(self, before: str) -> dict[str, float]:
        """Every word the user wrote after this context, with how sure (0..1) - not
        only the top one: the model's own ranking is tilted towards them
        (runtime.LocalAI.completion_near). Shorter contexts count half."""
        if not self.enabled or not self.next:
            return {}
        tail = []
        for t in reversed(_tokens(before[-200:])):
            if t is None:
                break
            tail.insert(0, t.lower())
        if START and not before.strip():
            tail = [END]
        out: dict[str, float] = {}
        with self._lock:
            for k in range(min(MAX_CONTEXT, len(tail)), 0, -1):
                nxt = self.next.get(tuple(tail[-k:]))
                if not nxt:
                    continue
                total = sum(nxt.values()) + 1.0
                scale = 1.0 if k >= MIN_CONTEXT else 0.5
                for tok, n in nxt.items():
                    if tok[:1].isalpha():
                        w = tok.lower()
                        out[w] = max(out.get(w, 0.0), scale * n / total)
        return out

    def continuation(self, before: str, first: str, bound: float = 0.5, words: int = 4) -> str:
        """Greedy continuation after `before` + `first` while the user's own phrases
        are sure enough. Returns the text to append (with leading space), or ""."""
        out, text = [], (before.rstrip() + " " + first).strip()
        for _ in range(words):
            got = self.predict(text)
            if got is None or got[1] < bound or (got[3] < 2 and got[2] < 3):
                break
            tok = got[0]
            out.append(tok)
            text += tok if tok in ",;:" else " " + tok
        if out and out[-1] in ",;:":
            out.pop()
        if not out:
            return ""
        s = _join(out)
        return s if s[0] in ",;:" else " " + s

    # ------------------------------------------------------------ settings

    def phrases(self) -> list[tuple[str, int]]:
        """Readable phrases for the settings, longest contexts only, most used first."""
        with self._lock:
            rows = [(list(ctx) + [tok], int(n)) for ctx, nxt in self.next.items() for tok, n in nxt.items()]
        rows.sort(key=lambda r: (-len(r[0]), -r[1]))
        shown: list[tuple[list[str], int]] = []
        for toks, n in rows:
            low = [t.lower() for t in toks]
            if any(_contains([t.lower() for t in s], low) for s, _ in shown):
                continue
            shown.append((toks, n))
        # Overlapping pieces ("let me know if that", "me know if that works", ...) are
        # one phrase for the reader: chain them where they overlap by all but one token.
        merged = True
        while merged:
            merged = False
            for i, (a, na) in enumerate(shown):
                for j, (b, nb) in enumerate(shown):
                    if i == j:
                        continue
                    for k in range(min(len(a), len(b)) - 1, 2, -1):
                        if [t.lower() for t in a[-k:]] == [t.lower() for t in b[:k]]:
                            shown[i] = (a + b[k:], min(na, nb))
                            del shown[j]
                            merged = True
                            break
                    if merged:
                        break
                if merged:
                    break
        shown.sort(key=lambda r: -r[1])
        out = []
        for toks, n in shown:
            while toks and toks[0] in (END, ","):
                toks = toks[1:]
            if len([t for t in toks if t[0].isalpha()]) >= 2:
                out.append((_join(toks).strip(), n))
        return out

    def forget(self, phrase: str) -> int:
        """Delete a phrase: every entry inside it, readable and hashed."""
        toks = [t.lower() for t in _tokens(phrase) if t is not None]
        gone = 0
        with self._lock:
            for ctx in list(self.next):
                for tok in list(self.next[ctx]):
                    seq = list(ctx) + [tok.lower()]
                    while seq and seq[0] == END:        # the start of a field (START)
                        seq = seq[1:]
                    if seq and _contains(toks, seq):
                        del self.next[ctx][tok]
                        gone += 1
                if not self.next[ctx]:
                    del self.next[ctx]
            for seq in (toks, [END] + toks):
                for i in range(len(seq)):
                    for n in range(2, MAX_CONTEXT + 2):
                        if i + n <= len(seq):
                            self.seen.pop(self._h(seq[i:i + n]), None)
            self._dirty = True
        self.save()
        return gone

    def clear(self) -> None:
        with self._lock:
            self.seen.clear()
            self.next.clear()
            self.key = os.urandom(32)
            self._dirty = True
        self.save()

    # ------------------------------------------------------------- storage

    def _maybe_save(self) -> None:
        if self.path is not None and self._dirty and time.time() - self._saved_at > 60:
            threading.Thread(target=self.save, daemon=True, name="mora-phrases-save").start()

    def save(self) -> None:
        if self.path is None:
            return
        with self._save_lock:           # one writer at a time (autosave thread vs. exit)
            with self._lock:
                raw = json.dumps({"v": 1, "key": self.key.hex(), "seen": self.seen,
                                  "next": [[list(ctx), nxt] for ctx, nxt in self.next.items()]})
                self._dirty = False
                self._saved_at = time.time()
            try:
                blob = _protect(raw.encode("utf-8"))
                tmp = self.path.with_suffix(".tmp")
                self.path.parent.mkdir(parents=True, exist_ok=True)
                tmp.write_bytes(blob)
                os.replace(tmp, self.path)
            except Exception:
                log.exception("phrases could not be saved")

    def _load(self) -> None:
        try:
            data = json.loads(_unprotect(self.path.read_bytes()).decode("utf-8"))
            self.key = bytes.fromhex(data["key"])
            self.seen = {h: list(v) for h, v in data.get("seen", {}).items()}
            self.next = {tuple(ctx): {t: float(n) for t, n in nxt.items()} for ctx, nxt in data.get("next", [])}
        except Exception:
            log.warning("phrases file unreadable - starting empty", exc_info=True)
            self.seen, self.next = {}, {}


def _contains(seq: list[str], sub: list[str]) -> bool:
    n = len(sub)
    return any(seq[i:i + n] == sub for i in range(len(seq) - n + 1))


# DPAPI, for the current Windows account (same as mora/ai_improver.py)
class _Blob(ctypes.Structure):
    _fields_ = [("cbData", ctypes.c_uint32), ("pbData", ctypes.POINTER(ctypes.c_char))]


def _blob(data: bytes):
    buf = ctypes.create_string_buffer(data, len(data))
    return _Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_char))), buf


def _protect(data: bytes) -> bytes:
    source, keep = _blob(data)
    target = _Blob()
    if not ctypes.windll.crypt32.CryptProtectData(ctypes.byref(source), "mora phrases", None, None,
                                                  None, 0x1, ctypes.byref(target)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)


def _unprotect(data: bytes) -> bytes:
    source, keep = _blob(data)
    target = _Blob()
    if not ctypes.windll.crypt32.CryptUnprotectData(ctypes.byref(source), None, None, None, None,
                                                    0x1, ctypes.byref(target)):
        raise ctypes.WinError()
    try:
        return ctypes.string_at(target.pbData, target.cbData)
    finally:
        ctypes.windll.kernel32.LocalFree(target.pbData)
