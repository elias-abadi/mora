"""The personal model: soft word counts, undos, channel counts, statistics.
Only counters are stored - never word sequences.

Soft counting: when a word position closes, every hypothesis receives the
increment P(hypothesis | observation). A cleanly typed word gets almost 1; a
word the decoder considered a typo gets little - and its correction gets a
lot, even if it was not applied.

Decay: a half life measured in words, so that something learned once does
not carry forever. No Windows code.
"""
from __future__ import annotations

import copy
import json
import math
import threading
from pathlib import Path
from typing import Optional

from mora.engine.lexicon import Lexicon
from mora.persistence import atomic_write_text

def _number(value) -> Optional[float]:
    """A number from the file - or None if something else is stored there."""
    try:
        z = float(value)
    except (TypeError, ValueError):
        return None
    return z if math.isfinite(z) else None


HALF_LIFE_WORDS = 20_000
# Weight of the personal model against the corpus prior: n / (n + types + PRIOR_WORDS).
# After PRIOR_WORDS own words it counts half as much as the corpus. Without this
# prior a handful of words (n = 8) dominated the model: "das" got 19 % of all
# words, and "glaube dass" lost its comma to "glaube das".
PRIOR_WORDS = 2000.0
# From this soft count on, an unknown word counts as the user's word and enters
# the personal trie (so that it is completed and found as a correction target).
# A word the decoder considers a typo every time never gets there (increment
# < 0.5 per use).
ADMIT_COUNT = 1.5
# Weight of a deliberately added word. Clearly above ADMIT_COUNT: the user said
# so explicitly, which weighs more than having typed it a few times.
DICTIONARY_COUNT = 4.0

# Words the product knows about itself. Mirrors `brand.NAME` - as a string
# here, because `brand` pulls in PIL and has no business in the engine.
#
# Why at all: typing "Mora" offered "moral" in the bubble ("moralische" in
# German). The text was never at risk - typed stays typed - but it is the
# product's own name.
#
# This is not a rule in the engine: "Mora" is in both word lists, just a
# hundred times rarer than "moral", and without context the more frequent word
# is the better bet. A deliberately added word weighs 4.0 against the 1.5 from
# which a typed word counts as the user's own; with that, "moral" disappears
# from the bubble immediately.
#
# Both casings: the name is lowercase ("mora"), but capitalised at the start
# of a sentence or in a list.
INITIAL_WORDS: tuple[str, ...] = ("mora", "Mora")


class PersonalModel:
    def __init__(self, lexicon: Lexicon, path: Optional[Path] = None) -> None:
        self.lex = lexicon
        self.path = path
        # What was last written to disk (save only writes when something changed).
        self._saved: Optional[str] = None
        self._lock = threading.Lock()
        # A periodic flush and shutdown can overlap.  Serialising the complete
        # snapshot/write operation prevents an older snapshot from winning.
        self._save_lock = threading.Lock()
        self.counts: dict[str, float] = {}        # word form -> soft count
        # Deliberately added words ("add to dictionary"). Unlike `counts` these are
        # not observations that fade (`_decay`) but decisions: they stay until the
        # user removes them.
        self.dictionary: set[str] = set()
        self.undo: dict[str, float] = {}          # "typed\treplaced" -> undos
        self.total = 0.0
        self.words_seen = 0
        # w_* : observation of suggestions in real use (core._score_offer).
        # w_words   completable words (longer than three letters)
        # w_shown   of those, with a visible suggestion
        # w_taken   of those, accepted with Tab
        # w_right   not accepted, but the suggestion was right
        # w_wrong   not accepted, and the suggestion was wrong
        # w_missed_keys  keystrokes the right but unused suggestions would have saved
        #
        # In addition, the buckets from which the display threshold `offers` can be
        # calibrated (core._slots, evaluated with `eval/offer_stats.py`). They are
        # NOT part of the initial set but appear when first counted - older profiles
        # stay readable, and `_load` takes them in through `stats.update` like the
        # flat counters:
        # w_k1..w_k4   shown, by length of the typed prefix (4 = four or more)
        # w_p0..w_p8   shown, by confidence p in fifths
        # w_karte      the card without prefix ("next word")
        # plus an "_ok" variant each: the shown form was the intended word.
        self.stats: dict[str, float] = {"keys": 0, "backspaces": 0, "edits": 0, "undos": 0,
                                        "accepts": 0, "offers": 0,
                                        "w_words": 0, "w_shown": 0, "w_taken": 0,
                                        "w_right": 0, "w_wrong": 0, "w_missed_keys": 0}
        self.channel_counts: dict[str, list[float]] = {}
        # Prefix memory from earlier sessions (recent.RecentWords):
        # [[prefix, word form], ...]. Single words only, no sequences.
        self.prefixes: list[list[str]] = []
        # Called when the personal trie changes (the language model's caches would
        # otherwise keep the old value of a word that is now known).
        self.on_trie_change = None
        # Which initial words have already been seeded. Stored in the profile so that
        # a word added in a later version is seeded once - and so that a word the
        # user removed does not come back on the next start.
        self.seeded: set[str] = set()
        # One-time cleanups that have already run (profile version).
        self.cleaned: set[str] = set()
        if path and path.exists():
            self._load(path)
        self._initial_words()
        self._clean_backspace_learning()
        self._clean_offer_buckets()
        self._sync_trie()

    # ---------------------------------------------------------------- Laden

    def _load(self, path: Path) -> None:
        """Load the profile - and never fail doing so.

        An unusable file may at most cost learned data, never the start. A single
        unexpected value under `stats`, `undo` or `channel` used to raise from
        `float()` inside `Engine.__init__`, and the application would not start at
        all. Reproduced with

            personal_en.json = {"stats": {"keys": null}, "counts": {}}
            -> TypeError: float() argument must be ... not 'NoneType'

        Broken JSON was never the problem (caught above); valid JSON with an
        unexpected value was.
        """
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(data, dict):
            return
        counts = data.get("counts", {})
        if isinstance(counts, dict):
            for w, c in counts.items():
                z = _number(c)
                if z is not None:
                    self.counts[str(w)] = z
        undo = data.get("undo", {})
        if isinstance(undo, dict):
            self.undo = {str(k): z for k, v in undo.items()
                         if (z := _number(v)) is not None}
        stats = data.get("stats", {})
        if isinstance(stats, dict):
            self.stats.update({k: z for k, v in stats.items()
                               if (z := _number(v)) is not None})
        ch = data.get("channel", {})
        if isinstance(ch, dict):
            self.channel_counts = {}
            for k, v in ch.items():
                if not isinstance(v, (list, tuple)) or len(v) != 2:
                    continue
                a, b = _number(v[0]), _number(v[1])
                if a is not None and b is not None:
                    self.channel_counts[str(k)] = [a, b]
            self._fix_channel_denominators()
        own_ = data.get("dictionary", [])
        if isinstance(own_, list):
            self.dictionary = {str(w) for w in own_ if isinstance(w, str) and w}
        placed = data.get("seeded", [])
        if isinstance(placed, list):
            self.seeded = {str(w) for w in placed if isinstance(w, str) and w}
        already = data.get("bereinigt", [])
        if isinstance(already, list):
            self.cleaned = {str(w) for w in already if isinstance(w, str) and w}
        pref = data.get("prefix", [])
        if isinstance(pref, list):
            self.prefixes = [p for p in pref if isinstance(p, list) and len(p) == 2]
        self.total = sum(self.counts.values())
        seen = _number(data.get("words_seen", 0))
        self.words_seen = int(seen) if seen is not None else 0

    # The denominators that older versions counted wrongly, and the quantity from
    # which they can be corrected.
    _DENOMINATORS_FROM_KEYSTROKES = ("sub", "ins", "del", "transp", "space_ins")

    def _fix_channel_denominators(self) -> None:
        """A profile from the time when the channel only counted corrections.

        `channel.learn_pair` used to count opportunities only inside a correction
        (the length of the retyped text). A correction contains an error by
        construction, so the denominator approached the number of errors and the
        learned rate approached one:

            German   omission 805 / 2,325 = 34.6 %, correct 805 / 132,642 = 0.61 %
            English  omission 349 /   992 = 35.2 %, correct 349 /  70,708 = 0.49 %

        Both numbers are in the same file - `stats["keys"]` is the number of
        keystrokes and was always tracked correctly. The counters stay as they are;
        only the denominator is set to what it should have been. Nothing is lost,
        and the arithmetic is the same that applies from now on.

        Only upwards: a denominator already larger than the keystroke count comes
        from the new path and is left alone.
        """
        keystrokes = float(self.stats.get("keys") or 0.0)
        if keystrokes <= 0.0:
            return
        for name in self._DENOMINATORS_FROM_KEYSTROKES:
            pair = self.channel_counts.get(name)
            if pair and 0.0 < pair[1] < keystrokes:
                pair[1] = keystrokes
        pair = self.channel_counts.get("space_omit")
        limits = float(self.stats.get("w_words") or 0.0)
        if pair and limits > 0.0 and 0.0 < pair[1] < limits:
            pair[1] = limits

    def save(self, channel_counts: Optional[dict] = None,
             prefixes: Optional[list] = None) -> None:
        if not self.path:
            return
        with self._save_lock:
            with self._lock:
                payload = {
                    "counts": {w: round(c, 3) for w, c in self.counts.items() if c >= 0.05},
                    "undo": dict(self.undo),
                    "dictionary": sorted(self.dictionary),
                    "seeded": sorted(self.seeded),
                    "bereinigt": sorted(self.cleaned),
                    "stats": dict(self.stats),
                    "words_seen": self.words_seen,
                    "channel": copy.deepcopy(
                        channel_counts if channel_counts is not None else self.channel_counts),
                    "prefix": copy.deepcopy(
                        prefixes if prefixes is not None else self.prefixes),
                }
            text = json.dumps(payload, ensure_ascii=False, indent=0)
            # main.diagnostics_loop saves every minute, even if nothing was typed since
            # the last time - that would be ~100 KB plus fsync for the same content.
            if text == self._saved:
                return
            try:
                atomic_write_text(self.path, text, durable=True)
                self._saved = text
            except OSError:
                pass

    # ------------------------------------------------------------- counting

    def observe(self, form: str, weight: float) -> None:
        """Soft increment for a word form."""
        if weight <= 0.0 or len(form) < 2:
            return
        with self._lock:
            self.counts[form] = self.counts.get(form, 0.0) + weight
            self.total += weight
            self.words_seen += 1
            if self.words_seen % 500 == 0:
                self._decay()
        if not self.lex.is_known(form) or self.lex.personal.is_known(form):
            self._sync_form(form)

    def _decay(self) -> None:
        f = 0.5 ** (500.0 / HALF_LIFE_WORDS)
        for w in list(self.counts):
            self.counts[w] *= f
            if self.counts[w] < 0.02:
                del self.counts[w]
        self.total = sum(self.counts.values())

    def record_undo(self, typed: str, replaced: str) -> None:
        key = f"{typed}\t{replaced}"
        with self._lock:
            self.undo[key] = self.undo.get(key, 0.0) + 1.0
            self.stats["undos"] += 1
        # Undo = the typed form was meant: full increment
        self.observe(typed, 1.0)

    def undo_count(self, typed: str, replaced: str) -> float:
        return self.undo.get(f"{typed}\t{replaced}", 0.0)

    # -------------------------------------------------------------- Probability

    @property
    def weight(self) -> float:
        """Witten-Bell weight of the personal model against the prior."""
        n = self.total
        t = len(self.counts)
        if n <= 0:
            return 0.0
        return n / (n + t + PRIOR_WORDS)

    def logp(self, form: str) -> Optional[float]:
        c = self.counts.get(form)
        if not c:
            return None
        return math.log(c / (self.total + 1.0))

    # ----------------------------------------------------- personal trie

    def _initial_words(self) -> None:
        """Seed the product's own name once - and never again.

        Once, not on every start: if the user removes "Mora", it stays removed.
        The profile remembers what was seeded (`seeded`), so an existing profile
        still receives a word added in a later version.
        """
        for form in INITIAL_WORDS:
            if form in self.seeded:
                continue
            self.seeded.add(form)
            if len(form) >= 2:
                self.dictionary.add(form)

    BACKSPACE = "ruecktaste-2026-09-23"

    OFFER_BUCKETS = "angebote-2026-10-24"

    def _clean_offer_buckets(self) -> None:
        """Forget the model's offer counts (ai_p*, w_k*, w_p*) once: until 24 October an
        offer counted as right whenever a later card for the word was taken, so low
        confidence tenths looked right and core.ai_threshold learned 0.3, where cards
        were right 36 % of the time. Counts only - no words are touched."""
        if self.OFFER_BUCKETS in self.cleaned:
            return
        self.cleaned.add(self.OFFER_BUCKETS)
        for key in [k for k in self.stats if k.startswith(("ai_p", "w_p")) or k[:4] in ("w_k1", "w_k2", "w_k3", "w_k4")]:
            del self.stats[key]

    def _clean_backspace_learning(self) -> None:
        """Forget typos that an older Backspace behaviour learned as "intended".

        Backspace right after a correction used to undo it, and `record_undo`
        learned the typed form with full weight. Whoever only wanted to delete the
        space after it taught the model their typo; the second time it was admitted
        (ADMIT_COUNT) and never corrected again. Real profiles contained about 50
        such forms ("werdeb", "korrgiert", "hwo", "understnad").

        Only what the undos contributed is forgotten, and only where it clearly was
        a typo: the language does not know the typed form, it does know the
        correction (every word of it), and the user did not add it to the
        dictionary. Casings ("schreibt" -> "Schreibt") and known words stay. Runs
        once per profile (stored under the key "bereinigt").
        """
        if self.BACKSPACE in self.cleaned:
            return
        self.cleaned.add(self.BACKSPACE)
        reason = getattr(self.lex, "base_forms", None)
        if reason is None:
            return

        def known(word: str) -> bool:
            return bool(word) and all(reason(w) for w in word.split())

        with self._lock:
            for key in list(self.undo):
                typed, _, replaced = key.partition("\t")
                if (not any(c.isalpha() for c in typed)
                        or typed.casefold() == replaced.casefold()
                        or typed in self.dictionary
                        or known(typed) or not known(replaced)):
                    continue
                # Subtract only the undo contribution (1.0 each, see `record_undo`): anything
                # counted beyond that the user typed that way without Backspace ("autofill").
                rest = self.counts.get(typed, 0.0) - self.undo.pop(key)
                if rest >= 0.05:
                    self.counts[typed] = rest
                else:
                    self.counts.pop(typed, None)
            self.total = sum(self.counts.values())

    def add_word(self, form: str) -> bool:
        """Add a word permanently. True if it was new."""
        if len(form) < 2:
            return False
        with self._lock:
            if form in self.dictionary:
                return False
            self.dictionary.add(form)
        self._sync_form(form)
        return True

    def remove_word(self, form: str) -> bool:
        """Remove an added word. True if the word was present."""
        with self._lock:
            if form not in self.dictionary:
                return False
            self.dictionary.discard(form)
        self._sync_form(form)
        return True

    def own_words(self) -> list[str]:
        """The user's added words, for managing them in the window."""
        with self._lock:
            return sorted(self.dictionary)

    def _sync_trie(self) -> None:
        for form in self.dictionary:
            if not self.lex.is_known(form):
                self.lex.personal.add(form, self._trie_logp(DICTIONARY_COUNT))
        for form, c in self.counts.items():
            if c >= ADMIT_COUNT and not self.lex.is_known(form):
                self.lex.personal.add(form, self._trie_logp(c))

    def _sync_form(self, form: str) -> None:
        c = self.counts.get(form, 0.0)
        if form in self.dictionary:
            c = max(c, DICTIONARY_COUNT)
        changed = False
        if c >= ADMIT_COUNT:
            self.lex.personal.add(form, self._trie_logp(c))
            changed = True
        elif self.lex.personal.is_known(form):
            self.lex.personal.remove(form)
            changed = True
        if changed and self.on_trie_change is not None:
            self.on_trie_change()

    def _trie_logp(self, count: float) -> float:
        # Probability of an own word as the next word: its count against all own
        # words plus the prior size - the same scale as the mixture in the language
        # model (lm.logp_unigram_form).
        return math.log(count / (self.total + PRIOR_WORDS))
