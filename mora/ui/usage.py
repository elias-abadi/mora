"""Daily usage counts for the overview: corrections, completions, saved keys.

Only numbers per day are stored (``usage.json`` in the user data folder) -
never a word, never text. The hook's counters (``TypingAssistant.edits``,
``accepts``, ``undos``, ``keys_seen``, ``saved_keys``) start at zero with each
process; ``sample`` adds what changed since the previous sample to today's
row. Thirty days are kept.
"""
from __future__ import annotations

import datetime as _dt
import json
import threading
import time
from pathlib import Path

from mora.persistence import atomic_write_text

__all__ = ["DailyUsage", "FIELDS"]

FIELDS = ("corrections", "completions", "saved_keys", "undos", "keys")
KEEP_DAYS = 30
SAVE_EVERY = 30.0


class DailyUsage:
    def __init__(self, path: Path | str | None, today=None):
        self.path = Path(path) if path else None
        self._today = today or (lambda: _dt.date.today().isoformat())
        self._lock = threading.Lock()
        self._days: dict[str, dict[str, int]] = {}
        self._last: dict[str, int] | None = None
        self._dirty = False
        self._saved_at = 0.0
        if self.path is not None:
            try:
                stored = json.loads(self.path.read_text(encoding="utf-8"))
                for day, row in dict(stored.get("days", {})).items():
                    if isinstance(row, dict):
                        self._days[str(day)] = {k: int(row.get(k, 0) or 0) for k in FIELDS}
            except (OSError, ValueError, TypeError, AttributeError):
                pass

    def sample(self, counters: dict) -> bool:
        """Add the change since the last sample; True if anything changed."""
        now = {k: int(counters.get(k, 0) or 0) for k in FIELDS}
        with self._lock:
            last, self._last = self._last, now
            if last is None:
                # First sample of this process: the counters began at zero.
                last = {k: 0 for k in FIELDS}
            delta = {k: max(0, now[k] - last[k]) if now[k] >= last[k] else now[k] for k in FIELDS}
            if not any(delta.values()):
                return False
            row = self._days.setdefault(self._today(), {k: 0 for k in FIELDS})
            for key, value in delta.items():
                row[key] += value
            self._dirty = True
        if time.monotonic() - self._saved_at >= SAVE_EVERY:
            self.save()
        return True

    def today(self) -> dict[str, int]:
        with self._lock:
            return dict(self._days.get(self._today(), {k: 0 for k in FIELDS}))

    def last_days(self, days: int = 7) -> dict[str, int]:
        start = _dt.date.fromisoformat(self._today()) - _dt.timedelta(days=days - 1)
        total = {k: 0 for k in FIELDS}
        with self._lock:
            for day, row in self._days.items():
                try:
                    if _dt.date.fromisoformat(day) >= start:
                        for key in FIELDS:
                            total[key] += row.get(key, 0)
                except ValueError:
                    continue
        return total

    def save(self) -> bool:
        if self.path is None:
            return False
        with self._lock:
            if not self._dirty:
                return True
            cutoff = (_dt.date.fromisoformat(self._today()) - _dt.timedelta(days=KEEP_DAYS)).isoformat()
            self._days = {d: r for d, r in self._days.items() if d > cutoff}
            payload = json.dumps({"days": self._days}, indent=1, sort_keys=True)
            self._dirty = False
            self._saved_at = time.monotonic()
        try:
            atomic_write_text(self.path, payload)
            return True
        except OSError:
            with self._lock:
                self._dirty = True
            return False
