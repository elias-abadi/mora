"""The lexicon: every known word form in a trie with probabilities.

No Windows code. The trie lives in flat lists (child blocks sorted by
character) instead of nested dicts: at ~250,000 nodes that is the difference
between 15 and 60 MB, and the decoder (decoder.py) works with node numbers
instead of objects.

Per node:
    child_first[n], child_count[n]   children form the block [first, first+count)
    char[n]                          this node's character
    forms[n]                         None or list of (casing, log P)
    best[n]                          up to three best words in the subtree:
                                     list of (log P, word form), descending

log P is the unigram log probability of the word form (natural logarithm),
normalised over all loaded forms and reduced by the measured OOV mass (see
build_lm.py / lm.py).

Plus a small personal trie for learned words with the same interface (node
numbers from PERSONAL_BASE on).
"""
from __future__ import annotations

import gc
import math
import re
from array import array
from bisect import bisect_left
from heapq import heappop, heappush
from pathlib import Path
from typing import Iterable, Optional

# Below this rate (occurrences per billion) corpus entries are noise (OCR,
# typos in the source texts). A property of the data, not of the decision;
# the cut-off mass is carried along as OOV mass.
#
# 100 rather than 400: 124,000 instead of 70,000 known words. A known word is
# never corrected - the larger vocabulary brings damage to rare words down to
# zero (benchmark b) and costs two seconds at start-up. Going lower does not
# pay: dict_de.tsv has no entries below that, the list itself ends at 120,000
# words.
# The apostrophe belongs to the word when it stands BETWEEN letters: "don't",
# "it's", "l'amour". At the edge it is a quotation mark and stays outside
# ("'tis", "dogs'"). Without this rule every English contraction fell apart in
# the decoder into "don" + "'" + "t".
#
# Only the STRAIGHT apostrophe is in the trie. The typographic U+2019 counts as
# part of the word so that it does not split it, but finds nothing there - such
# a word takes the path for unknown words.
APOSTROPHES = "'’"
_WORD_FORM = re.compile(r"^[^\W\d_]+(?:['’][^\W\d_]+)*$", re.UNICODE)


# One-letter words. The bound "at least two letters" keeps corpus noise out:
# single letters from lists and enumerations, units, initials. For German that
# is right - there is no one-letter German word. In English it also removed
# words number 2 and 10: "a" and "I" were missing COMPLETELY from dict_en.tsv.
# The decoder read "I am" as "Hi am" and "a taxi" as "Ma taxi" - the right
# reading was not even in the lattice, and 47 % of real English sentences
# contain one of the two.
#
# Hence a reviewed exception instead of a length bound. Lowercase "i" is NOT
# included: in English it is the typo of "I", and it is corrected only as long
# as it stays unknown.
#
# Two questions, two lists. `is_word_form` answers the FORM ("can this be a
# word at all"), independent of language - that is ONE_LETTER_WORDS. Which
# language actually LISTS such a word is decided by the build scripts, and that
# is a different question: in the German news corpus "A" occurs 1961 times
# (Autobahn A 3, initials, enumerations) and would be pure damage at rate
# 101745.
ONE_LETTER_WORDS = frozenset({"a", "A", "I"})
ONE_LETTER_BY_LANGUAGE = {"de": frozenset(), "en": frozenset({"a", "A", "I"})}


def is_word_form(word: str) -> bool:
    """Is this a word form - letters with permitted apostrophes inside?"""
    if len(word) < 2:
        return word in ONE_LETTER_WORDS
    return _WORD_FORM.match(word) is not None


MIN_RATE = 100
PER_BILLION = 1e9
PERSONAL_BASE = 1 << 30
SUFFIX_BASE = 1 << 29
LOG_ZERO = -60.0


class Lexicon:
    def __init__(self) -> None:
        self.child_first = array("i", [0])
        self.child_count = array("i", [0])
        self.char = "\x00"                      # characters per node, one string
        self.forms: dict[int, list[tuple[str, float]]] = {}
        # Best words per subtree as parallel arrays indexed by rank:
        # best_lp[r][n] = log P, best_w[r][n] = index in self.words (-1 = none)
        self.words: list[str] = []
        self.best_lp: list[array] = [array("d", [LOG_ZERO])]
        self.best_w: list[array] = [array("i", [-1])]
        self.oov_mass = 0.0            # share of tokens not in the lexicon
        self.upper_mass = 1.0          # mass of capitalised forms (compound parts)
        self.log_oov = LOG_ZERO
        self.total_rate = 0.0
        self.n_words = 0
        self._forms_by_key: dict[str, list[tuple[str, float]]] = {}
        # Words from vocabulary_<lang>.tsv: editorially reviewed. They must not be
        # "corrected" even if the spell checker does not know them (Build, Merge,
        # Commit).
        self.reviewed: frozenset = frozenset()
        # Words from sentence_start_<lang>.tsv: their capitalisation in the corpus
        # occurs only at sentence start and therefore says nothing about their word
        # class. `noun_logp` and `noun_form_logp` answer "not a noun" for them.
        self.sentence_start_only: frozenset = frozenset()
        self.personal = PersonalTrie(PERSONAL_BASE)
        # Endings for inflected unknown words (forms = ending, log P(ending)), filled
        # by the language model from compound_<lang>.tsv.
        self.suffixes = PersonalTrie(SUFFIX_BASE)

    # ------------------------------------------------------------------ Bau

    @classmethod
    def from_tsv(cls, path: Path, min_rate: int = MIN_RATE, max_best: int = 3,
                 bigram_path: Optional[Path] = None) -> "Lexicon":
        # The reviewed vocabulary is read FIRST, because its rate is a FLOOR, not a
        # replacement.
        #
        # Why a floor: if a reviewed entry were only used when the corpus list lacks
        # the word, the weight of an office word would depend on whether it happened to
        # occur in the news corpus - and discontinuously:
        #
        #     "autocorrect"   corpus  82  (below MIN_RATE, dropped) -> 800
        #     "dropdown"      corpus 164  (above MIN_RATE, kept)    -> 164
        #
        # Two words of the same kind, a factor of five apart, with MIN_RATE as the
        # border. This affected 75 German and 20 English words by factors of 1.3 to 10
        # ("Kacheln" 203 -> 2000, "onboarding" 164 -> 800).
        #
        # `max` instead of replacement also means: a word the corpus sees MORE often
        # than the editorial rate claims keeps its corpus rate ("Verlängerung",
        # "deadline"). The reviewed vocabulary raises, it never lowers.
        extra_path = path.with_name(path.stem.replace("dict_", "vocabulary_") + path.suffix)
        boden: dict[str, float] = {}
        verified: set[str] = set()
        if extra_path != path and extra_path.exists():
            for line in extra_path.read_text(encoding="utf-8").splitlines():
                cells = line.split("\t")
                if len(cells) < 2 or not is_word_form(cells[0]):
                    continue
                # A word the corpus list already has also counts as reviewed - otherwise the
                # protection would depend on whether it happened to occur in the news corpus.
                verified.add(cells[0].lower())
                try:
                    rate = float(cells[1])
                except ValueError:
                    continue
                if not math.isfinite(rate) or rate <= 0:
                    continue
                boden[cells[0]] = max(boden.get(cells[0], 0.0), rate)

        rows: list[tuple[str, float]] = []
        below = 0.0
        total = 0.0
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                line = line.rstrip("\n")
                if not line or "\t" not in line:
                    continue
                word, rate_s = line.split("\t", 1)
                try:
                    rate = float(rate_s)
                except ValueError:
                    continue
                if not is_word_form(word):
                    continue
                # The floor applies here, BEFORE the threshold and before the total mass: the
                # rate of a reviewed word is counted exactly once. Otherwise a raised word
                # would go into `below` (the OOV mass) with its corpus rate AND into `total`
                # with its editorial rate.
                rate = max(rate, boden.pop(word, 0.0))
                total += rate
                if rate < min_rate:
                    below += rate
                    continue
                rows.append((word, rate))
        # Words the corpus list does not know at all. No threshold: the editorial rate
        # IS the decision to list the word.
        for word, rate in boden.items():
            rows.append((word, rate))
            total += rate
        lex = cls()
        lex.reviewed = frozenset(verified)
        lex.sentence_start_only = _read_sentence_start(
            path.with_name(path.stem.replace("dict_", "sentence_start_") + path.suffix))
        lex.total_rate = total
        # OOV mass: cut-off tail plus the same amount again for words never seen
        # (Good-Turing approximation: the mass of the rarest entries estimates the
        # mass of the unseen ones).
        # The cut-off tail underestimates the mass of unknown words once almost the
        # whole list is loaded - the list itself is capped at 120,000 words. Lower
        # bound from real typing: about 4 % of typed tokens are words the list does not
        # know (English words, names, new compounds).
        lex.oov_mass = min(0.05, max(0.03, 2.0 * below / max(total, 1.0)))
        lex.log_oov = math.log(lex.oov_mass) if lex.oov_mass > 0 else LOG_ZERO
        verb_share = _verb_share_from_bigrams(bigram_path) if bigram_path and bigram_path.exists() else {}
        rows = _add_minority_case(rows, verb_share)
        lex._build(rows, max_best)
        return lex

    def _build(self, rows: list[tuple[str, float]], max_best: int) -> None:
        known_total = sum(r for _, r in rows)
        log_known = math.log(1.0 - self.oov_mass)
        by_key: dict[str, list[tuple[str, float]]] = {}
        for word, rate in rows:
            logp = math.log(rate / known_total) + log_known
            by_key.setdefault(word.lower(), []).append((word, logp))
        for key, lst in by_key.items():
            lst.sort(key=lambda t: -t[1])
        self._forms_by_key = by_key
        self.n_words = len(rows)
        # Share of the mass on capitalised forms. The last part of a German compound
        # is a noun - the fallback distribution for unknown parts is therefore the
        # unigram distribution WITHIN nouns, not over all words (otherwise "wir" and
        # "das" would be as good parts as "Karte").
        # Noun means: the strongest form of the word is capitalised. Not "a capital
        # form exists" - the minority casing gives every word one, even "wir".
        upper = 0.0
        for forms in by_key.values():
            if forms and forms[0][0][:1].isupper():
                upper += math.exp(forms[0][1])
        self.upper_mass = max(1e-6, upper)


        keys = sorted(by_key)
        # Build the trie as nested dicts, then flatten it into blocks.
        root: dict = {}
        for key in keys:
            node = root
            for ch in key:
                node = node.setdefault(ch, {})
            node[""] = key   # word-end marker
        # Flatten (BFS, so the children of a node form one block)
        child_first = [0]
        child_count = [0]
        chars = ["\x00"]
        forms: dict[int, list[tuple[str, float]]] = {}
        queue = [(0, root)]
        qi = 0
        while qi < len(queue):
            idx, node = queue[qi]
            qi += 1
            items = sorted((c, sub) for c, sub in node.items() if c != "")
            child_first[idx] = len(chars)
            child_count[idx] = len(items)
            if "" in node:
                forms[idx] = by_key[node[""]]
            for c, sub in items:
                chars.append(c)
                child_first.append(0)
                child_count.append(0)
                queue.append((len(chars) - 1, sub))
        del root, queue
        n_nodes = len(chars)
        self.child_first = array("i", child_first)
        self.child_count = array("i", child_count)
        self.char = "".join(chars)
        self.forms = forms
        # Word index for the best fields
        words: list[str] = []
        word_index: dict[str, int] = {}
        for key in keys:
            for w, _ in by_key[key]:
                word_index[w] = len(words)
                words.append(w)
        self.words = words
        # Best words per subtree, from the leaves up (nodes in BFS order, so iterate
        # backwards). Temporary storage as a list of small lists, copied into the
        # arrays afterwards.
        best: list[list[tuple[float, int]]] = [[] for _ in range(n_nodes)]
        for idx in range(n_nodes - 1, -1, -1):
            cand: list[tuple[float, int]] = []
            fl = forms.get(idx)
            if fl:
                cand.extend((lp, word_index[w]) for w, lp in fl)
            f, n = child_first[idx], child_count[idx]
            for c in range(f, f + n):
                cand.extend(best[c])
            if len(cand) > max_best:
                cand.sort(reverse=True)
                del cand[max_best:]
            elif len(cand) > 1:
                cand.sort(reverse=True)
            best[idx] = cand
        self.best_lp = [array("d", [LOG_ZERO]) * n_nodes for _ in range(max_best)]
        self.best_w = [array("i", [-1]) * n_nodes for _ in range(max_best)]
        for idx in range(n_nodes):
            for r, (lp, wi) in enumerate(best[idx]):
                self.best_lp[r][idx] = lp
                self.best_w[r][idx] = wi
        # Subtree mass: log of the sum of all word probabilities below the node =
        # log P(the intended word starts with this prefix). That is the value of an
        # open word in the lattice - not an optimistic bound, a marginal.
        sub = array("d", [LOG_ZERO]) * n_nodes
        for idx in range(n_nodes - 1, -1, -1):
            acc = LOG_ZERO
            fl = forms.get(idx)
            if fl:
                for _, lp in fl:
                    acc = _lse(acc, lp)
            f, n = child_first[idx], child_count[idx]
            for c in range(f, f + n):
                acc = _lse(acc, sub[c])
            sub[idx] = acc
        self.sub_lp = sub
        del best, child_first, child_count, chars
        gc.collect()

    # ------------------------------------------------------------ Navigation

    def child(self, node: int, ch: str) -> int:
        """Child with character ch, or -1."""
        if node >= PERSONAL_BASE:
            return self.personal.child(node, ch)
        if node >= SUFFIX_BASE:
            return self.suffixes.child(node, ch)
        f, n = self.child_first[node], self.child_count[node]
        if n == 0:
            return -1
        # Blocks are sorted by character; for small blocks a linear search is faster
        # than bisect with a slice.
        if n <= 8:
            chars = self.char
            for i in range(f, f + n):
                if chars[i] == ch:
                    return i
            return -1
        i = bisect_left(self.char, ch, f, f + n)
        return i if i < f + n and self.char[i] == ch else -1

    def children(self, node: int) -> Iterable[tuple[str, int]]:
        if node >= PERSONAL_BASE:
            return self.personal.children(node)
        if node >= SUFFIX_BASE:
            return self.suffixes.children(node)
        f, n = self.child_first[node], self.child_count[node]
        return ((self.char[i], i) for i in range(f, f + n))

    def node_forms(self, node: int) -> Optional[list[tuple[str, float]]]:
        if node >= PERSONAL_BASE:
            return self.personal.node_forms(node)
        if node >= SUFFIX_BASE:
            return self.suffixes.node_forms(node)
        return self.forms.get(node)

    def node_best(self, node: int) -> list[tuple[float, str]]:
        """Up to three best words in the subtree: (log P, word form), descending."""
        if node >= PERSONAL_BASE:
            return self.personal.node_best(node)
        if node >= SUFFIX_BASE:
            return self.suffixes.node_best(node)
        out = []
        for r in range(len(self.best_lp)):
            wi = self.best_w[r][node]
            if wi < 0:
                break
            out.append((self.best_lp[r][node], self.words[wi]))
        return out

    def node_top(self, node: int, k: int = 3) -> list[tuple[float, str]]:
        """The k best words in the subtree, descending - any number of them, without
        per-node storage. `node_best` only keeps three precomputed slots; for the
        suggestion list that is the critical bottleneck: 93 % of the cases in which
        the right word was not even a candidate failed only because of it.

        Best-first search with `node_best_lp` as bound. The bound is exact (log P of
        the best word in the subtree), so no branch is opened that does not really
        reach one of the k slots.
        """
        if k <= 3:
            return self.node_best(node)[:k]
        out: list[tuple[float, str]] = []
        # (-bound, 0 = node / 1 = complete word, node, word form)
        heap: list[tuple[float, int, int, str]] = [(-self.node_best_lp(node), 0, node, "")]
        while heap and len(out) < k:
            neg, tag, n, form = heappop(heap)
            if tag:
                out.append((-neg, form))
                continue
            fl = self.node_forms(n)
            if fl:
                for w, lp in fl:
                    heappush(heap, (-lp, 1, 0, w))
            for _, c in self.children(n):
                lp = self.node_best_lp(c)
                if lp > LOG_ZERO:
                    heappush(heap, (-lp, 0, c, ""))
        return out

    def node_best_lp(self, node: int) -> float:
        """log P of the best word in the subtree."""
        if node >= PERSONAL_BASE:
            b = self.personal.node_best(node)
            return b[0][0] if b else LOG_ZERO
        if node >= SUFFIX_BASE:
            b = self.suffixes.node_best(node)
            return b[0][0] if b else LOG_ZERO
        return self.best_lp[0][node]

    def node_char(self, node: int) -> str:
        if node <= 0 or node >= SUFFIX_BASE:
            return ""
        return self.char[node]

    def prefix_lp(self, node: int) -> float:
        """log P(the intended word is in this node's subtree)."""
        if node >= PERSONAL_BASE:
            return self.personal.prefix_lp(node)
        if node >= SUFFIX_BASE:
            return self.suffixes.prefix_lp(node)
        return self.sub_lp[node]

    def lookup(self, word: str) -> int:
        node = 0
        for ch in word:
            node = self.child(node, ch)
            if node < 0:
                return -1
        return node

    # --------------------------------------------------------------- queries

    def forms_of(self, key: str) -> list[tuple[str, float]]:
        """All casings of a lowercase word with log P."""
        out = list(self._forms_by_key.get(key.lower(), ()))
        out.extend(self.personal.forms_of(key))
        return out

    def base_forms(self, key: str) -> tuple:
        """Like `forms_of`, but without the personal model.

        For rules that ask whether the LANGUAGE knows a word. The profile also
        learns what the engine itself wrote - a wrongly capitalised "Winning" once
        became a learned word that disabled the very rule against that error.
        """
        return tuple(self._forms_by_key.get(key.lower(), ()))

    def logp_form(self, form: str) -> Optional[float]:
        for w, lp in self._forms_by_key.get(form.lower(), ()):
            if w == form:
                return lp
        return self.personal.logp_form(form)

    def noun_logp(self, key: str) -> Optional[float]:
        """log P of the word form if the word is mostly capitalised."""
        low = key.lower()
        if low in self.sentence_start_only:
            return None
        forms = self._forms_by_key.get(low)
        if forms and forms[0][0][:1].isupper():
            return forms[0][1]
        return None

    def noun_form_logp(self, key: str) -> Optional[float]:
        """log P of the capitalised form if it really occurs in the corpus.

        `noun_logp` requires the capitalised form to be the more frequent one. For
        "Stand", "Recht" or "Grund" it is not - the lowercase form is a verb or
        adverb - which is why "der aktuelle stand" missed its capital. Computed
        minority forms (`_add_minority_case`) do not count here: they sit exactly
        MINORITY_UPPER below their lowercase form and are no evidence.

        Evidence that only occurs at sentence start is no evidence either: it tells
        where the word stood, not its word class (`sentence_start_only`,
        build_sentence_start.py).
        """
        if key.lower() in self.sentence_start_only:
            return None
        forms = self._forms_by_key.get(key.lower())
        if not forms:
            return None
        upper = [lp for w, lp in forms if w[:1].isupper()]
        if not upper:
            return None
        lower = [lp for w, lp in forms if w[:1].islower()]
        if not lower:
            return max(upper)
        if max(upper) - max(lower) > _MINORITY_MARGIN + 1e-6:
            return max(upper)
        return None

    def logp_key(self, key: str) -> float:
        """log P over all casings (sum)."""
        forms = self.forms_of(key)
        if not forms:
            return LOG_ZERO
        m = max(lp for _, lp in forms)
        return m + math.log(sum(math.exp(lp - m) for _, lp in forms))

    def is_known(self, key: str) -> bool:
        return key.lower() in self._forms_by_key or self.personal.is_known(key)

    def __len__(self) -> int:
        return self.n_words

    # ----------------------------------------------------------- Snapshot

    # What makes up a built lexicon - and only that. `personal` and `suffixes` are
    # deliberately NOT included: the personal trie belongs to the session, the
    # endings are filled by the language model. Both are empty after `from_tsv`
    # and filled afterwards.
    _STATE_ARRAYS_I = ("child_first", "child_count")
    _STATE_SCALARS = ("oov_mass", "upper_mass", "log_oov", "total_rate", "n_words")

    def dump_state(self) -> dict:
        """The built state as plain built-in types (for snapshot.py).

        `forms` and `_forms_by_key` hold the SAME lists, once by node number and once
        by key (`_build`: `forms[idx] = by_key[...]`). That stays: marshal from
        version 4 stores an object used several times once and refers to it - the
        file does not grow, and after loading they are the same lists again.
        """
        return {
            "cf": self.child_first.tobytes(),
            "cc": self.child_count.tobytes(),
            "char": self.char,
            "forms": self.forms,
            "by_key": self._forms_by_key,
            "words": self.words,
            "best_lp": [a.tobytes() for a in self.best_lp],
            "best_w": [a.tobytes() for a in self.best_w],
            "sub_lp": self.sub_lp.tobytes(),
            "reviewed": list(self.reviewed),
            "satzanfang": list(self.sentence_start_only),
            "scalars": [getattr(self, name) for name in self._STATE_SCALARS],
        }

    @classmethod
    def from_state(cls, state: dict) -> "Lexicon":
        """Restore a lexicon from `dump_state`.

        Raises on anything that does not fit - the caller catches it and rebuilds.
        A half-loaded lexicon would be worse than a slow start.
        """
        lex = cls()
        lex.child_first = array("i")
        lex.child_first.frombytes(state["cf"])
        lex.child_count = array("i")
        lex.child_count.frombytes(state["cc"])
        lex.char = state["char"]
        lex.forms = state["forms"]
        lex._forms_by_key = state["by_key"]
        lex.words = state["words"]
        lex.best_lp = []
        for raw in state["best_lp"]:
            a = array("d")
            a.frombytes(raw)
            lex.best_lp.append(a)
        lex.best_w = []
        for raw in state["best_w"]:
            a = array("i")
            a.frombytes(raw)
            lex.best_w.append(a)
        lex.sub_lp = array("d")
        lex.sub_lp.frombytes(state["sub_lp"])
        lex.reviewed = frozenset(state["reviewed"])
        lex.sentence_start_only = frozenset(state["satzanfang"])
        for name, value in zip(cls._STATE_SCALARS, state["scalars"]):
            setattr(lex, name, value)
        n = len(lex.child_first)
        if not n or len(lex.char) != n or len(lex.sub_lp) != n:
            raise ValueError("snapshot is inconsistent")
        return lex


class PersonalTrie:
    """Small trie for learned words (nested dicts, a few hundred entries)."""

    def __init__(self, base: int = PERSONAL_BASE) -> None:
        self.base = base
        self._nodes: list[dict[str, int]] = [{}]
        self._forms: list[Optional[list[tuple[str, float]]]] = [None]
        self._best: list[list[tuple[float, str]]] = [[]]
        self._sub: list[float] = [LOG_ZERO]
        self._keys: dict[str, list[tuple[str, float]]] = {}
        self._logp: dict[str, float] = {}

    def _recompute_sub(self, path: list[int]) -> None:
        for n in reversed(path):
            acc = LOG_ZERO
            fl = self._forms[n]
            if fl:
                for _, lp in fl:
                    acc = _lse(acc, lp)
            for c in self._nodes[n].values():
                acc = _lse(acc, self._sub[c])
            self._sub[n] = acc

    def prefix_lp(self, node: int) -> float:
        return self._sub[node - self.base]

    def add(self, form: str, logp: float) -> None:
        key = form.lower()
        forms = self._keys.setdefault(key, [])
        for i, (f, _) in enumerate(forms):
            if f == form:
                forms[i] = (form, logp)
                break
        else:
            forms.append((form, logp))
        forms.sort(key=lambda t: -t[1])
        self._logp[form] = logp
        node = 0
        path = [0]
        for ch in key:
            nxt = self._nodes[node].get(ch)
            if nxt is None:
                nxt = len(self._nodes)
                self._nodes.append({})
                self._forms.append(None)
                self._best.append([])
                self._sub.append(LOG_ZERO)
                self._nodes[node][ch] = nxt
            node = nxt
            path.append(node)
        self._forms[node] = forms
        # update the best words along the path
        for n in path:
            cand = list(self._best[n])
            cand = [c for c in cand if c[1] != form]
            cand.append((logp, form))
            cand.sort(reverse=True)
            self._best[n] = cand[:3]
        self._recompute_sub(path)

    def remove(self, form: str) -> None:
        key = form.lower()
        if key not in self._keys:
            return
        self._keys[key] = [t for t in self._keys[key] if t[0] != form]
        self._logp.pop(form, None)
        node = 0
        path = [0]
        for ch in key:
            node = self._nodes[node].get(ch, -1)
            if node < 0:
                return
            path.append(node)
        self._forms[node] = self._keys[key] or None
        if not self._keys[key]:
            del self._keys[key]
        for n in path:
            self._best[n] = [c for c in self._best[n] if c[1] != form]
        self._recompute_sub(path)

    def child(self, node: int, ch: str) -> int:
        nxt = self._nodes[node - self.base].get(ch)
        return -1 if nxt is None else nxt + self.base

    def children(self, node: int) -> Iterable[tuple[str, int]]:
        return ((c, n + self.base) for c, n in self._nodes[node - self.base].items())

    def node_forms(self, node: int) -> Optional[list[tuple[str, float]]]:
        return self._forms[node - self.base]

    def node_best(self, node: int) -> list[tuple[float, str]]:
        return self._best[node - self.base]

    def forms_of(self, key: str) -> list[tuple[str, float]]:
        return list(self._keys.get(key.lower(), ()))

    def logp_form(self, form: str) -> Optional[float]:
        return self._logp.get(form)

    def is_known(self, key: str) -> bool:
        return key.lower() in self._keys

    @property
    def root(self) -> int:
        return self.base

    def forms_all(self) -> list[tuple[str, float]]:
        """All entries as (word form, log P) - for snapshots (snapshot.py)."""
        return list(self._logp.items())

    def __len__(self) -> int:
        return len(self._keys)


# The word list keeps a casing only if its corpus share was above 22 %
# (build_dict.py, BOTH_CASES_MIN). Single-casing words therefore have the other
# casing with a share somewhere between 0 and 22 %; the expected value is the
# prior. For the lowercase form of a capitalised word (verb/noun pairs such as
# "fragen") it is higher than for the capitalised form of a lowercase word
# (nominalisations such as "das Ganze"), because sentence starts inflate the
# capitalised share.
# The context signal (lm.log_case_after) practically rules out capitalisation
# after "dich", which is why this share can stay small.
MINORITY_LOWER = 0.06
MINORITY_UPPER = 0.05
# Distance between a computed capitalised form and its lowercase form. This is
# exactly how `Lexicon.noun_form_logp` tells an invented capitalisation from
# one attested in the corpus.
_MINORITY_MARGIN = math.log(MINORITY_UPPER / (1.0 - MINORITY_UPPER))

# Predecessors after which a word is a verb (or adjective/adverb) and therefore
# lowercase: "zu fragen", "wir fragen", "nicht fragen". If a capitalised word
# often follows such predecessors, it has a lowercase form that the word list
# does not show because of sentence starts.
_VERB_CONTEXT = frozenset({
    "zu", "sich", "ich", "du", "er", "es", "wir", "ihr", "sie", "nicht", "kann", "kannst",
    "muss", "musst", "will", "willst", "soll", "sollte", "wird", "werden", "wurde", "würde",
    "möchte", "darf", "mal", "noch", "auch", "schon", "mich", "dich", "uns", "euch", "immer",
    "nie", "gerne", "gern", "einfach", "dann", "jetzt", "bitte", "man", "wer", "wie",
})


def _read_sentence_start(path: Path) -> frozenset:
    """Read sentence_start_<lang>.tsv: words that are capitalised only at sentence
    start.

    Built by build_sentence_start.py from whole corpus sentences. The word list
    itself cannot answer this question - it counts casings, not positions, which
    is why "Ansonsten" (14,650) against "ansonsten" (13,070) looked like a noun.

    If the file is missing the set stays empty and everything behaves as before.
    It is an improvement, not a requirement.
    """
    if not path.exists():
        return frozenset()
    words = set()
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return frozenset()
    for line in text.splitlines():
        if not line or line.startswith("#"):
            continue
        word = line.split("\t", 1)[0]
        if is_word_form(word):
            words.add(word.lower())
    return frozenset(words)


def _verb_share_from_bigrams(path: Path) -> dict[str, float]:
    """Per next word: share of the predecessor rate from verb contexts."""
    verb: dict[str, float] = {}
    total: dict[str, float] = {}
    with path.open("r", encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            prev = cells[0].lower()
            is_verb_ctx = prev in _VERB_CONTEXT
            for i in range(2, len(cells) - 1, 2):
                key = cells[i].lower()
                try:
                    r = float(cells[i + 1])
                except ValueError:
                    continue
                total[key] = total.get(key, 0.0) + r
                if is_verb_ctx:
                    verb[key] = verb.get(key, 0.0) + r
    return {k: verb.get(k, 0.0) / t for k, t in total.items() if t >= 100.0}


def _add_minority_case(rows: list[tuple[str, float]],
                       verb_share: dict[str, float]) -> list[tuple[str, float]]:
    by_key: dict[str, list[tuple[str, float]]] = {}
    for w, r in rows:
        by_key.setdefault(w.lower(), []).append((w, r))
    out: list[tuple[str, float]] = []
    for key, forms in by_key.items():
        if len(forms) == 1 and len(key) >= 2:
            form, rate = forms[0]
            if form[:1].isupper():
                # Verb contexts in the word pairs RAISE the lowercase share ("zu fragen");
                # noun contexts do not lower it - the word list comes from news, where nouns
                # dominate anyway. A corpus with casings in mid-sentence would replace this.
                share = max(MINORITY_LOWER, min(0.5, verb_share.get(key, 0.0)))
                out.append((form, rate * (1.0 - share)))
                out.append((key, rate * share))
            elif form[:1].islower():
                out.append((form, rate * (1.0 - MINORITY_UPPER)))
                out.append((key[:1].upper() + key[1:], rate * MINORITY_UPPER))
            else:
                out.append((form, rate))
        else:
            out.extend(forms)
    return out


def _lse(a: float, b: float) -> float:
    if a < b:
        a, b = b, a
    if b <= LOG_ZERO:
        return a
    return a + math.log1p(math.exp(b - a))
