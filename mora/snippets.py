"""Snippets: name, unique abbreviation, multi-line content.

A file of its own (``snippets.json``), separate from ``settings.json`` and
from the personal language data (``personal_*.json``). This module does not
touch learned data.

A damaged file is not silently overwritten: the store then starts empty and
read-only, remembers the cause in ``load_error`` and refuses every save until
the caller deliberately calls ``discard_broken_file``. That moves the broken
file aside as ``.broken`` instead of deleting it.

Testable without GUI; no import from the typing engine.
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from dataclasses import dataclass, replace
from pathlib import Path

from mora import shortcuts
from mora.persistence import atomic_write_text

__all__ = ["Snippet", "SnippetError", "SnippetStore", "MAX_NAME", "MAX_ABBR", "MAX_TEXT"]

MAX_NAME = 80
MAX_ABBR = 24
MAX_TEXT = 20_000
MAX_SNIPPETS = 2_000
FORMAT_VERSION = 1


class SnippetError(ValueError):
    """Input the store does not accept. The message is meant for the UI."""


@dataclass(frozen=True)
class Snippet:
    id: str
    name: str
    abbr: str
    text: str
    favorite: bool = False
    # Own keyboard shortcut (shortcuts.encode), "" = none. The shortcut inserts
    # the content at the caret.
    hotkey: str = ""

    @property
    def preview(self) -> str:
        """First non-empty line, shortened - for the list in the window."""
        for line in self.text.splitlines():
            if line.strip():
                first = line.strip()
                extra = self.text.strip().count("\n")
                short = first if len(first) <= 60 else first[:59] + "…"
                return f"{short}  ·  {extra + 1} lines" if extra else short
        return "(leer)"

    def matches(self, query: str) -> bool:
        needle = query.strip().casefold()
        if not needle:
            return True
        return (needle in self.name.casefold()
                or needle in self.abbr.casefold()
                or needle in self.text.casefold())


def _clean_name(value: str) -> str:
    name = " ".join(str(value or "").split())
    if not name:
        raise SnippetError("Enter a name.")
    if len(name) > MAX_NAME:
        raise SnippetError(f"Name is too long (maximum {MAX_NAME} characters).")
    return name


def _clean_abbr(value: str) -> str:
    # The abbreviation is optional and no longer shown in the editor (it confused
    # people when creating a snippet). Existing entries keep theirs.
    abbr = str(value or "").strip()
    if not abbr:
        return ""
    if any(c.isspace() for c in abbr):
        raise SnippetError("Abbreviations cannot contain spaces.")
    if len(abbr) > MAX_ABBR:
        raise SnippetError(f"Abbreviation is too long (maximum {MAX_ABBR} characters).")
    return abbr


def _clean_hotkey(value) -> str:
    """"" or a valid, stored keyboard shortcut (shortcuts.encode)."""
    if value in (None, "", "off"):
        return ""
    binding = shortcuts.decode(value)
    if binding is None:
        raise SnippetError("Use Ctrl, Alt, Win or a function key for the shortcut.")
    return shortcuts.encode(binding)


def _clean_text(value: str) -> str:
    text = str(value or "").replace("\r\n", "\n").replace("\r", "\n")
    if not text.strip():
        raise SnippetError("Enter some content.")
    if len(text) > MAX_TEXT:
        raise SnippetError(f"Content is too long (maximum {MAX_TEXT} characters).")
    return text


class SnippetStore:
    def __init__(self, path: Path | str):
        self.path = Path(path)
        self.load_error: str | None = None
        self._items: list[Snippet] = []
        self._lock = threading.RLock()
        self._load()

    # -- File -------------------------------------------------------------

    @property
    def read_only(self) -> bool:
        """True while an unreadable file has not been deliberately set aside."""
        return self.load_error is not None

    def _load(self) -> None:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return
        except OSError as exc:
            self.load_error = f"Could not read snippets ({exc.strerror or exc})."
            return
        if not raw.strip():
            return
        try:
            stored = json.loads(raw)
        except json.JSONDecodeError as exc:
            self.load_error = f"Snippet file is damaged (line {exc.lineno}). Nothing was overwritten."
            logging.warning("Bausteindatei %s unlesbar: %s", self.path, exc)
            return
        entries = stored.get("snippets") if isinstance(stored, dict) else stored
        if not isinstance(entries, list):
            self.load_error = "Unknown snippet file format. Nothing was overwritten."
            return
        items, seen = [], set()
        for entry in entries:
            if not isinstance(entry, dict):
                self.load_error = "Unexpected entries in snippet file. Nothing was overwritten."
                return
            try:
                name = _clean_name(entry.get("name"))
                abbr = _clean_abbr(entry.get("abbr"))
                text = _clean_text(entry.get("text"))
            except SnippetError as exc:
                self.load_error = f"Incomplete entry in snippet file ({exc}). Nothing was overwritten."
                return
            key = abbr.casefold()
            if key and key in seen:
                self.load_error = f"The abbreviation “{abbr}” occurs more than once. Nothing was overwritten."
                return
            seen.add(key)
            try:
                hotkey = _clean_hotkey(entry.get("hotkey"))
            except SnippetError:
                hotkey = ""     # an unusable shortcut only costs the shortcut
            if hotkey and any(i.hotkey == hotkey for i in items):
                hotkey = ""
            items.append(Snippet(str(entry.get("id") or uuid.uuid4().hex), name, abbr, text,
                                 bool(entry.get("favorite")), hotkey))
        self._items = items

    def discard_broken_file(self) -> Path:
        """Moves the unreadable file aside as ``.broken`` and releases the store again."""
        with self._lock:
            backup = self.path.with_suffix(self.path.suffix + ".broken")
            if self.path.exists():
                if backup.exists():
                    backup.unlink()
                self.path.replace(backup)
            self.load_error = None
            self._items = []
            self.save()
            return backup

    def save(self) -> None:
        with self._lock:
            if self.read_only:
                raise SnippetError(self.load_error or "The snippet file is damaged.")
            payload = {"version": FORMAT_VERSION,
                       "snippets": [{"id": s.id, "name": s.name, "abbr": s.abbr,
                                     "text": s.text, "favorite": s.favorite,
                                     **({"hotkey": s.hotkey} if s.hotkey else {})}
                                    for s in self._items]}
            try:
                atomic_write_text(
                    self.path,
                    json.dumps(payload, ensure_ascii=False, indent=2),
                    durable=True,
                )
            except OSError as exc:
                logging.exception("Could not save snippets")
                raise SnippetError(f"Could not save snippets ({exc.strerror or exc}).") from exc

    # -- Reading ----------------------------------------------------------

    def all(self) -> list[Snippet]:
        """Favourites first, then alphabetical."""
        with self._lock:
            return sorted(self._items, key=lambda s: (not s.favorite, s.name.casefold()))

    def get(self, snippet_id: str) -> Snippet | None:
        with self._lock:
            return next((s for s in self._items if s.id == snippet_id), None)

    def by_abbr(self, abbr: str) -> Snippet | None:
        needle = str(abbr or "").strip().casefold()
        if not needle:
            return None
        with self._lock:
            return next((s for s in self._items if s.abbr.casefold() == needle), None)

    def hotkey_bindings(self) -> dict:
        """{shortcuts.Shortcut: snippet id} for the keyboard hook."""
        with self._lock:
            out = {}
            for s in self._items:
                binding = shortcuts.decode(s.hotkey) if s.hotkey else None
                if binding is not None:
                    out[binding] = s.id
            return out

    def find(self, query: str, limit: int | None = None) -> list[Snippet]:
        """Search by name, abbreviation and content. Exact abbreviation and name hits first."""
        needle = str(query or "").strip().casefold()
        hits = [s for s in self.all() if s.matches(needle)]

        def rank(s: Snippet) -> int:
            if s.abbr and s.abbr.casefold() == needle:
                return 0
            if s.name.casefold().startswith(needle):
                return 1
            if needle in s.name.casefold():
                return 2
            return 3

        hits.sort(key=lambda s: (rank(s), not s.favorite, s.name.casefold()))
        return hits[:limit] if limit else hits

    # -- Writing ----------------------------------------------------------

    def add(self, name: str, abbr: str, text: str, favorite: bool = False,
            hotkey: str = "") -> Snippet:
        name, abbr, text = _clean_name(name), _clean_abbr(abbr), _clean_text(text)
        hotkey = _clean_hotkey(hotkey)
        with self._lock:
            if len(self._items) >= MAX_SNIPPETS:
                raise SnippetError(f"More than {MAX_SNIPPETS} snippets are not supported.")
            self._require_free_abbr(abbr, None)
            self._require_free_hotkey(hotkey, None)
            snippet = Snippet(uuid.uuid4().hex, name, abbr, text, bool(favorite), hotkey)
            self._items.append(snippet)
            try:
                self.save()
            except SnippetError:
                self._items.pop()
                raise
            return snippet

    def update(self, snippet_id: str, *, name: str | None = None, abbr: str | None = None,
               text: str | None = None, favorite: bool | None = None,
               hotkey: str | None = None) -> Snippet:
        with self._lock:
            index = next((i for i, s in enumerate(self._items) if s.id == snippet_id), None)
            if index is None:
                raise SnippetError("This snippet no longer exists.")
            current = self._items[index]
            changes: dict[str, object] = {}
            if name is not None:
                changes["name"] = _clean_name(name)
            if abbr is not None:
                cleaned = _clean_abbr(abbr)
                self._require_free_abbr(cleaned, snippet_id)
                changes["abbr"] = cleaned
            if text is not None:
                changes["text"] = _clean_text(text)
            if favorite is not None:
                changes["favorite"] = bool(favorite)
            if hotkey is not None:
                cleaned_hotkey = _clean_hotkey(hotkey)
                self._require_free_hotkey(cleaned_hotkey, snippet_id)
                changes["hotkey"] = cleaned_hotkey
            updated = replace(current, **changes)  # type: ignore[arg-type]
            self._items[index] = updated
            try:
                self.save()
            except SnippetError:
                self._items[index] = current
                raise
            return updated

    def delete(self, snippet_id: str) -> None:
        with self._lock:
            remaining = [s for s in self._items if s.id != snippet_id]
            if len(remaining) == len(self._items):
                raise SnippetError("This snippet no longer exists.")
            removed, self._items = self._items, remaining
            try:
                self.save()
            except SnippetError:
                self._items = removed
                raise

    def toggle_favorite(self, snippet_id: str) -> Snippet:
        current = self.get(snippet_id)
        if current is None:
            raise SnippetError("This snippet no longer exists.")
        return self.update(snippet_id, favorite=not current.favorite)

    def _require_free_abbr(self, abbr: str, own_id: str | None) -> None:
        needle = abbr.casefold()
        if not needle:
            return
        for s in self._items:
            if s.abbr.casefold() == needle and s.id != own_id:
                raise SnippetError(f"The abbreviation “{abbr}” already belongs to “{s.name}“.")

    def _require_free_hotkey(self, hotkey: str, own_id: str | None) -> None:
        if not hotkey:
            return
        for s in self._items:
            if s.hotkey == hotkey and s.id != own_id:
                raise SnippetError(f"That shortcut already belongs to “{s.name}“.")
