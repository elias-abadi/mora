"""Recency: the words that are in the current text right now.

The text someone is writing says more about their next word than any corpus.
Two well-known editors build on that:

* Notepad++ (Scintilla) completes ONLY from the words of the open document.
  It collects them with a word search over the whole buffer and shows every
  word that matches what was typed. A word that is in no dictionary - a
  project name, an abbreviation - is completed from its second use on.
* VS Code ranks its suggestions by (1) match quality, (2) DISTANCE to the
  caret (`wordDistance`: words in the same block come first; words not in
  the document get the maximum distance) and (3) original order. In
  addition `suggestMemory` remembers which word was last accepted for which
  PREFIX ("co" -> console, "con" -> const) and preselects it - but only
  within the best score group, so memory never displaces a clearly better
  match.

The personal model alone cannot do either: it counts over weeks with a half
life of 20,000 words and knows no prefixes. On real texts, 25 to 65 % of the
completable words already occurred earlier in the same document - exactly
the mass this module uses.

Nothing is stored except the prefix memory (see `export_prefix`); recency
itself only lasts for the session. No Windows code.
"""
from __future__ import annotations

import math

# Half life of recency in words. VS Code measures distance in bracket blocks;
# in running text the word distance is the counterpart.
HALF_LIFE = 120.0
# Weight of the text model when mixed with the corpus:
#     P(word) = (1 - LAMBDA) * P_corpus(word) + LAMBDA * P_text(word)
# A flat bonus ("times twelve") would be wrong: it also boosts "nicht" and
# "das", which the corpus already scores correctly, and in chat and mail text
# it did more harm than good (net 638 -> 407 keystrokes saved per 1000 words).
# The mixture instead raises exactly what the corpus does NOT know - project
# names, technical terms, the topic of this text.
LAMBDA = 0.10
# Discount per word occurrence (absolute discounting). A word that occurred
# ONCE is not yet a topic - in prose a word seen once is much weaker evidence
# than in program code, where Notepad++ gets away with it. The discount lets
# repetition count and makes a single occurrence almost vanish.
DISCOUNT = 0.9
# The prefix memory may only reorder within this share of the best
# probability (VS Code: "within the best score group"). Without this bound a
# single past choice could displace a clearly better match.
MEMORY_TOLERANCE = 0.25
# Prefix lengths under which the memory is kept.
PREFIX_MIN = 2
PREFIX_MAX = 8
MAX_FORMS = 4000
MAX_PREFIXES = 8000


class RecentWords:
    def __init__(self, half_life: float = HALF_LIFE, lam: float = LAMBDA,
                 discount: float = DISCOUNT) -> None:
        self.half_life = half_life
        self.lam = lam
        self.discount = discount
        self._total = 0.0
        self._total_seq = 0
        self.seq = 0
        # Prefix memory can be switched off (measurements, settings).
        self.memory = True
        # word form -> (decaying count, position at last count)
        self._score: dict[str, tuple[float, int]] = {}
        # prefix (lowercase) -> (word form, position) - the most recently confirmed choice
        self._prefix: dict[str, tuple[str, int]] = {}
        # prefix (lowercase) -> all word forms of the text with this start.
        # Without the index every key would scan all remembered words (0.4 ms per key).
        self._index: dict[str, set[str]] = {}

    # ------------------------------------------------------------- counting

    def note(self, form: str) -> None:
        """A word position was confirmed and closed."""
        if len(form) < 2 or not form[:1].isalpha():
            return
        self.seq += 1
        s, last = self._score.get(form, (0.0, self.seq))
        s = s * 0.5 ** ((self.seq - last) / self.half_life) + 1.0
        self._score[form] = (s, self.seq)
        self._total = self._total * 0.5 ** ((self.seq - self._total_seq) / self.half_life) + 1.0
        self._total_seq = self.seq
        low = form.lower()
        for n in range(PREFIX_MIN, min(PREFIX_MAX, len(low) - 1) + 1):
            self._prefix[low[:n]] = (form, self.seq)
            self._index.setdefault(low[:n], set()).add(form)
        if len(self._score) > MAX_FORMS:
            self._trim()

    def _trim(self) -> None:
        keep = sorted(self._score.items(), key=lambda kv: -kv[1][1])[: MAX_FORMS // 2]
        self._score = dict(keep)
        alive = set(self._score)
        self._prefix = {p: v for p, v in self._prefix.items() if v[0] in alive}
        index: dict[str, set[str]] = {}
        for p, forms in self._index.items():
            rest = forms & alive
            if rest:
                index[p] = rest
        self._index = index

    def reset(self) -> None:
        self.seq = 0
        self._total = 0.0
        self._total_seq = 0
        self._score.clear()
        self._prefix.clear()
        self._index.clear()

    # ------------------------------------------------------------- Scoring

    def weight(self, form: str) -> float:
        """Recency between 0 and (seen several times) above."""
        e = self._score.get(form)
        if e is None:
            return 0.0
        s, last = e
        return s * 0.5 ** ((self.seq - last) / self.half_life)

    def total(self) -> float:
        if self._total <= 0.0:
            return 0.0
        return self._total * 0.5 ** ((self.seq - self._total_seq) / self.half_life)

    def p_local(self, form: str) -> float:
        """P(word) under the model "the words of this text"."""
        w = self.weight(form) - self.discount
        if w <= 0.0:
            return 0.0
        t = self.total()
        # A single word must not determine the text completely: the denominator gets a
        # small floor, otherwise the first word of a text would be more certain
        # (P = 1) than any corpus word.
        return w / (t + 20.0)

    # -------------------------------------------------------------- Saving

    def export_prefix(self, limit: int = 2000) -> list[list[str]]:
        """The prefix memory for saving: [prefix, word form], newest first.

        Only THIS part survives a restart. Recency itself (`_score`) deliberately
        does not - it describes the text currently being written, and that is a
        different one after a restart. The prefix memory is a habit of the user
        ("Rech" -> "Rechnung") and carries a large share of the saved keystrokes
        (123 of 205 in a measurement).

        Single words are stored, never word sequences - the same boundary as in the
        personal model.
        """
        # One word creates up to seven entries (prefix length 2 to 8), so 2000
        # entries are about 300 words - and less than 60 KB.
        newest = sorted(self._prefix.items(), key=lambda kv: -kv[1][1])[:limit]
        return [[p, entry[0]] for p, entry in newest]

    def import_prefix(self, entries) -> None:
        """Load the saved memory. Freshly typed words override it."""
        if not entries:
            return
        for entry in reversed(list(entries)):
            try:
                prefix, form = str(entry[0]), str(entry[1])
            except (TypeError, IndexError, ValueError):
                continue
            if not prefix or not form or not form[:1].isalpha():
                continue
            self.seq += 1
            self._prefix[prefix.lower()] = (form, self.seq)

    def pick(self, prefix: str) -> str | None:
        """The most recently confirmed word for exactly this prefix."""
        if not self.memory:
            return None
        e = self._prefix.get(prefix.lower())
        return None if e is None else e[0]

    def forms_with_prefix(self, prefix: str, limit: int = 8) -> list[str]:
        """Words from the current text that match what was typed - the Notepad++
        part. This puts words up for choice that the word list does not know.
        """
        low = prefix.lower()
        if len(low) < PREFIX_MIN:
            return []
        if len(low) <= PREFIX_MAX:
            pool = self._index.get(low, ())
        else:
            pool = self._index.get(low[:PREFIX_MAX], ())
        hits = [(self.weight(f), f) for f in pool
                if len(f) > len(low) and f.lower().startswith(low)]
        if not hits:
            return []
        hits.sort(reverse=True)
        return [f for _, f in hits[:limit]]
