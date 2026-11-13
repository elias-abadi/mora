"""The decoder: a lattice over the typed characters on two levels (characters
in the trie, words in the sentence), updated incrementally on every key.

See docs/ARCHITECTURE.md, sections 2 and 3. No Windows code.

Terms:
  O            the observed characters of the current sentence (after
               backspaces), identical to the text before the caret
  Hyp          closed word chain (sentence hypothesis), a linked list
  state        (score, hyp, node, o_start, prev_node, prev_logp, logp, cm, acc)
               node >= 0: trie node (lexicon, endings, personal)
               node == OOV: unknown word via the character model
               logp: channel and transition cost of the open word
               cm:   character model cost (OOV only)
               acc:  None, or the finished parts of a compound /
                     inflected unknown word
               score: hyp.logp + logp + marginal of the open word
  o_fixed      position before which no WORD is revised any more
  o_comma      position before which no COMMA is inserted any more. Separate
               from o_fixed because a comma touches no word: it only puts a
               character between two finished words. An edit of a word ("i"
               -> "I", "wiel" -> "weil") therefore fixes the words but not
               the comma positions before them - otherwise exactly the
               sentence in which something was just corrected would lose its
               comma.
"""
from __future__ import annotations

import math
import os
import re
from typing import Optional

from mora.engine.channel import Channel
from mora.engine.recent import MEMORY_TOLERANCE
from mora.engine.lexicon import (APOSTROPHES, LOG_ZERO, PERSONAL_BASE, SUFFIX_BASE, Lexicon,
                     is_word_form)
from mora.engine.lm import BOS, COMMA, LanguageModel

# Compute budgets (a budget, not a decision)
BEAM_SIZE = 48
BEAM_WINDOW = 16.0        # states more than this many nats behind the best are dropped
OOV_WINDOW = 30.0         # the null hypothesis "unknown word" is kept longer
SUB_WINDOW = 10.0         # substitutions only for states within this window
DEL_WINDOW = 8.0          # omissions / word boundaries only for states within this window
CLOSE_TOP = 6             # candidates per state when closing with missing final letters
# Comma after a corrected word (23 September 2026). A/B:
# MORA_COMMA_SURVIVES=0 / MORA_COMMA_AT_WINDOW=0 = alter Stand.
import os as _os
_COMMA_SURVIVES = _os.environ.get("MORA_COMMA_SURVIVES", "1") != "0"
_COMMA_AT_WINDOW = _os.environ.get("MORA_COMMA_AT_WINDOW", "1") != "0"
REVISION_DEPTH = 2        # this many closed words stay revisable
# Next-word suggestion without a prefix: expected saving in keystrokes (P times
# missing characters minus Tab), share among the known followers, and how many
# followers must be known at all - a word with a single stored follower would
# otherwise look certain without being so. The values follow the cost rule,
# not tuning: showing costs 0.5 keystrokes, and without a prefix the
# distraction is larger - so the expected saving must be at least a whole
# keystroke and the candidate must hold a quarter of the known followers.
NEXT_WORD_VALUE = 1.0
NEXT_WORD_SHARE = 0.25
NEXT_WORD_MIN_FOLLOWERS = 3
MIN_PART = 2              # minimum length of a compound part (characters): "um-planen", "ab-bauen"
# How certain the position must be this word for a NAME to get its casing
# ("chatgpt" -> "ChatGPT"). Lower than `theta` because no letter changes - see
# the long explanation in `_decide`. "More likely this word than not."
BRAND_MASS = 0.5
# The same reasoning for a casing decided by GRAMMAR ("hast du morgen zeit." ->
# "Zeit"): no letter changes, and `_case_by_grammar` already requires a factor
# of four and a closed phrase. `theta` (95.2 %) additionally asked whether the
# position is this word at all - and failed on a reading that does not even
# contradict the letters: "Morgenzeit" (11 %).
# A/B: MORA_SPELLING_MASS=1 restores the old behaviour (theta again).
CASING_MASS = float(os.environ.get("MORA_SPELLING_MASS", "0.5"))
# After a rejected replacement, grammar still decides the casing of the typed
# word (`_decide`). A/B: =0 switches that off.
CASING_AFTER_VETO = os.environ.get("MORA_SPELLING_AFTER_VETO", "1") != "0"
# Capitalize a joined noun immediately (24 September 2026).
JOINED_CAPITAL = os.environ.get("MORA_MERGE_CAPITALIZED", "1") != "0"

SENTENCE_END = ".!?"
WORD_BREAK = ";:"
# A line break is a sentence end without punctuation. Without this case it fell
# into `_step_other`: the lattice only knew unknown characters, and the first
# word of the new line became part of an OOV token. There was then neither
# correction nor capitalisation - the first word after Enter always stayed as
# typed, and the English "i" stayed lowercase.
LINE_BREAK = "\n\r"
# A word piece inside a region (for address protection).
_WORD_PIECE = re.compile(r"[^\W\d_]+(?:['\u2019][^\W\d_]+)*")
OOV = -1


# From this probability on a suggestion is considered safe enough to show the
# whole word; below it the cautious mode shows only the common start of all
# serious candidates.
# Maximum number of forms the grammar contributes to a prefix.
GRAMMAR_LIMIT = 30

# Auxiliaries that look like an infinitive but are not nominalised. Empty
# without a language module.
_AUXILIARY_VERBS = frozenset({"sein", "haben", "werden", "tun", "be", "have", "do"})
# Characters that close a noun phrase. No trailing subject that could turn the
# noun back into a verb can follow them ("das machen wir").
_PHRASE_END = frozenset('.,;:!?)]}»"\n\r')

SAFE_FULL_P = 0.80
# "Serious" means: at least this share of the best probability.
SAFE_GROUP = 0.10


class Hyp:
    __slots__ = ("parent", "token", "o_start", "o_end", "logp", "depth", "first", "typed_upper")

    def __init__(self, parent: Optional["Hyp"], token: Optional[str], o_start: int, o_end: int,
                 logp: float, first: bool, typed_upper: bool = False) -> None:
        self.parent = parent
        self.token = token          # Wortform / "," / "." / None (Satzanfang)
        self.o_start = o_start
        self.o_end = o_end
        self.logp = logp
        self.depth = 0 if parent is None else parent.depth + 1
        self.first = first          # first word of a sentence
        self.typed_upper = typed_upper

    def lm_prev(self) -> str:
        if self.token is None or self.token in SENTENCE_END or self.token in WORD_BREAK:
            return BOS
        return self.token

    def lm_prev2(self) -> str:
        """The token before lm_prev() - the second context of the trigram model."""
        if self.token is None or (len(self.token) == 1
                                  and self.token in SENTENCE_END + WORD_BREAK + LINE_BREAK):
            return BOS
        return self.parent.lm_prev() if self.parent is not None else BOS

    def is_sentence_start(self) -> bool:
        if self.token == "." and self._after_date():
            return False            # "until 15.11. the numbers" (core._DATE_END)
        return self.token is None or (len(self.token) == 1
                                      and self.token in SENTENCE_END + LINE_BREAK)

    def _after_date(self) -> bool:
        """This period closes a date "15.11." (day and month of one or two digits)."""
        tokens, h = [], self.parent
        while h is not None and h.token is not None and len(tokens) < 4:
            tokens.append(h.token)
            h = h.parent
        return (len(tokens) >= 3 and tokens[0].isdigit() and len(tokens[0]) <= 2 and tokens[1] == "."
                and tokens[2].isdigit() and len(tokens[2]) <= 2
                and not (len(tokens) > 3 and (tokens[3] == "." or tokens[3].isdigit())))

    def chain(self, o_from: int) -> list["Hyp"]:
        """Tokens with o_start >= o_from, in text order."""
        out = []
        h: Optional[Hyp] = self
        while h is not None and h.token is not None and h.o_start >= o_from:
            out.append(h)
            h = h.parent
        out.reverse()
        return out


class Suggestion:
    __slots__ = ("form", "typed", "suffix", "replaces", "p")

    def __init__(self, form: str, typed: str, suffix: str, replaces: bool, p: float) -> None:
        self.form = form
        self.typed = typed
        self.suffix = suffix
        self.replaces = replaces
        self.p = p


class Edit:
    """Replace O[o_a:o_b] with `text`."""
    __slots__ = ("o_a", "o_b", "text", "p", "comma")

    def __init__(self, o_a: int, o_b: int, text: str, p: float, comma: bool = False) -> None:
        self.o_a = o_a
        self.o_b = o_b
        self.text = text
        self.p = p
        self.comma = comma      # region includes an inserted comma


def is_punct_token(tok: Optional[str]) -> bool:
    """A typed separator - punctuation or line break.

    The line break belongs here: otherwise it counted as a word and got a space
    in front ("Hallo" + Enter became "Hallo \n").
    """
    return bool(tok) and len(tok) == 1 and (tok == COMMA or tok in SENTENCE_END
                                            or tok in WORD_BREAK or tok in LINE_BREAK)


def render(tokens: list[Hyp], first_certain: bool, obs: Optional[list[str]] = None) -> str:
    """Text of a token sequence.

    Two tokens are separated by a space if the user typed one (it is in `obs`
    between them), or if two WORDS touch directly - then the channel explained a
    missing space ("testenwir" -> "testen wir"). After typed punctuation a space
    is never invented: "12,50" stays "12,50", "8:30" stays "8:30". Without `obs`
    (single token, tests) the old rule applies.
    """
    out: list[str] = []
    prev: Optional[Hyp] = None
    for t in tokens:
        tok = t.token
        if is_punct_token(tok):
            out.append(tok)
            prev = t
            continue
        if prev is not None:
            if obs is None:
                need_space = True
            else:
                gap = "".join(obs[prev.o_end:t.o_start])
                need_space = " " in gap or (not gap and not is_punct_token(prev.token))
            if need_space and out and out[-1] != " ":
                out.append(" ")
        if t.first:
            if first_certain:
                if tok[:1].islower():
                    tok = tok[:1].upper() + tok[1:]
            elif t.typed_upper != tok[:1].isupper() and not has_inner_capital(tok):
                # Uncertain sentence start: the user's casing applies - except for a name whose
                # casing is part of the word ("ChatGPT" must not become "chatGPT" at sentence
                # start).
                tok = (tok[:1].upper() if t.typed_upper else tok[:1].lower()) + tok[1:]
        out.append(tok)
        prev = t
    return "".join(out)


class Decoder:
    def __init__(self, lexicon: Lexicon, lm: LanguageModel, channel: Channel,
                 theta: float = 20.0 / 21.0, commas: bool = True, show_cost: float = 0.5,
                 switch_cost: float = 1.0) -> None:
        self.lex = lexicon
        self.lm = lm
        self.ch = channel
        self.theta = theta
        self.commas = commas
        self.show_cost = show_cost
        # Minimum confidence of a suggestion (core.DEFAULTS "offer_floor").
        # `show_cost` cuts by expected SAVING p*r - a long word passes even at p = 0.15.
        # In real use the bubble was almost always wrong there (buckets w_p*).
        self.min_p = 0.0
        # How many words from the subtree of the typed prefix are candidates at all.
        # Three was the number of precomputed slots in the lexicon, not a decision -
        # so it was measured, since `lexicon.node_top` can search arbitrarily wide
        # (best-first, exact bound). Result: **wider is worse**, clearly.
        #
        # | width | first suggestion correct de | en | p50 per key |
        # |-------|------|------|--------|
        # |  3    | 68.2 % | 52.1 % | 1.88 ms |
        # |  6    | 67.8 % | 51.4 % | 2.23 ms |
        # | 12    | 64.9 % | 51.1 % | 2.58 ms |
        # | 24    | 64.3 % | 51.8 % | 3.19 ms |
        #
        # The share of words WITH a suggestion hardly changes (66.2 -> 66.6 % de) - the
        # extra candidates rarely bring a missing word into the list; they only take
        # mass from the right one. The right word did not lack width, it loses on
        # context. Three stays, now as a measured decision.
        self.suggest_width = 3
        # Recency: the words of the current text (recent.RecentWords).
        # Set by core; None means "corpus only".
        self.recent = None
        # Cautious suggestion: instead of a whole word only as far as all serious
        # candidates agree. That is the completion command lines have always done and
        # Notepad++ offers as "common prefix". Its value: it cannot be wrong. "kra"
        # becomes "krank" (krank, Krankenhaus, Krankheit agree that far), "Zeit"
        # becomes nothing.
        self.safe_prefix = False
        self.switch_cost = switch_cost
        self.grammar = None
        # German: after a line ending in a comma ("Hallo Frau Weber,") the text
        # continues in lowercase - the line break is no sentence start then. The
        # engine sets this per language; in English one continues with a capital.
        self.comma_line_continuation = False
        self.edit_guard = None
        # Is this position inside an address, a file name, an identifier? The rule
        # belongs to the engine (`core._is_inside_address`), which passes it in;
        # without it the brand rule turned "youtube.com" into "YouTube.com".
        self.inside_address = None
        # "ae" -> "ä": transliteration pairs of the language, reversed for the search
        self._translit = {v: k for k, v in getattr(lm, "transcriptions", {}).items()}
        # Second characters of the transliterations ("e", "s"): only these are worth checking.
        self._translit_second = frozenset(p[1] for p in self._translit)
        self.reset(start_certain=False)

    # ------------------------------------------------------------ State

    def reset(self, start_certain: bool = False, clean_start: bool = True) -> None:
        """start_certain: the caret is certainly at a sentence start (after punctuation,
        Enter, in an empty field) - then the start is capitalised.
        clean_start:   no word fragment before the caret (whitespace or nothing).
        If unknown (click, focus change without oracle), the first typed word could
        continue an existing one: it is never touched (invariant 3), only completed.
        """
        self.O: list[str] = []
        self.context_prefix = ""
        self.start_certain = start_certain
        self.unsafe_first = not clean_start
        root = Hyp(None, None, 0, 0, 0.0, False)
        self.beam: list[tuple] = self._seeds(root, 0)
        self.o_fixed = 0
        self.o_comma = 0
        self._corrected_until = None
        self.history: list[list[tuple]] = [list(self.beam)]
        self.current: Optional[Suggestion] = None
        self.observed: list[tuple[str, float]] = []   # (form, weight) for the personal model

    @property
    def cur(self) -> int:
        return len(self.O)

    @property
    def text(self) -> str:
        return "".join(self.O)

    def _sentence_start(self, hyp: Hyp) -> bool:
        """Does a new sentence really start here?

        `Hyp.is_sentence_start` only sees the punctuation before. A period between
        two letters is none: "www.beispiel.de" would become "WWW.Beispiel.de",
        "test@beispiel.de" a "test@Beispiel.de". And a period after an abbreviation
        does not end a sentence: "z.B. morgen", "bzw. wir".
        """
        if not hyp.is_sentence_start():
            return False
        if hyp.token is None:
            return True
        if hyp.token in LINE_BREAK:
            # The line break IS the separation; no space is needed after it. Without this
            # case no sentence started after Enter.
            if self.comma_line_continuation:
                before_ = hyp.parent
                while before_ is not None and before_.token is not None and before_.token in LINE_BREAK:
                    before_ = before_.parent
                if before_ is not None and before_.token == ",":
                    return False     # Briefanrede: "Hallo Frau Weber,\n\nich wollte ..."
            return True
        pos = hyp.o_end
        if pos < len(self.O) and self.O[pos] != " ":
            return False
        if hyp.token == "." and self.grammar is not None:
            before_ = hyp.parent
            word = before_.token if before_ is not None else None
            if word and (len(word) == 1 or word.lower() in self.grammar.abbreviations):
                return False
        return True

    def _seeds(self, hyp: Hyp, o_start: int) -> list[tuple]:
        """Start states of a new word; their marginals split the mass."""
        base = hyp.logp
        seeds = [
            (base + self.lex.prefix_lp(0), hyp, 0, o_start, -2, 0.0, 0.0, 0.0, None),
            (base + self.lm.logp_oov_prefix(), hyp, OOV, o_start, -2, 0.0, 0.0, 0.0, None),
        ]
        if len(self.lex.personal):
            seeds.append((base + self.lex.prefix_lp(PERSONAL_BASE), hyp, PERSONAL_BASE,
                          o_start, -2, 0.0, 0.0, 0.0, None))
        return seeds

    # ---------------------------------------------------------------- Input

    def feed(self, c: str, decide: bool = True) -> Optional[Edit]:
        """One character. Returns a due edit or None."""
        if c == " ":
            self._step_space()
        elif c == COMMA or c in SENTENCE_END or c in WORD_BREAK or c in LINE_BREAK:
            self._step_punct(c)
        elif c.isalpha() or (c in APOSTROPHES and self.O and self.O[-1].isalpha()):
            # An apostrophe after a letter continues the word ("don't"); at the start of a
            # word it is a quotation mark.
            self._step_letter(c)
        else:
            self._step_other(c)
        self.O.append(c)
        self._snapshot()
        self._advance_fixed()
        if decide:
            return self._decide(limit=self.cur - 1)
        return None

    def _snapshot(self) -> None:
        """history[i] = lattice after i characters; gaps (None) after edits."""
        while len(self.history) < self.cur:
            self.history.append(None)
        del self.history[self.cur:]
        self.history.append(list(self.beam))

    def backspace(self) -> None:
        if not self.O:
            return
        self.O.pop()
        pos = self.cur
        snap = self.history[pos] if pos < len(self.history) else None
        if snap is not None:
            self.beam = list(snap)
            del self.history[pos + 1:]
        else:
            # No snapshot (the position was inside an edit): decode again from the last
            # known state, without decisions.
            known = pos
            while known > 0 and (known >= len(self.history) or self.history[known] is None):
                known -= 1
            tail = self.O[known:pos]
            self.O = self.O[:known]
            self.beam = list(self.history[known])
            del self.history[known + 1:]
            fixed = self.o_fixed
            for ch in tail:
                self.feed(ch, decide=False)
            self.o_fixed = min(fixed, self.cur)
        if self.o_fixed > self.cur:
            self.o_fixed = self.cur
        if self.o_comma > self.cur:
            self.o_comma = self.cur
        self.current = None

    def restore(self, pos: int) -> None:
        """Set the lattice to the state after `pos` characters (O must already be truncated)."""
        snap = self.history[pos] if pos < len(self.history) else None
        if snap is None:
            known = pos
            while known > 0 and (known >= len(self.history) or self.history[known] is None):
                known -= 1
            tail = self.O[known:pos]
            self.O = self.O[:known]
            self.beam = list(self.history[known])
            del self.history[known + 1:]
            for ch in tail:
                self.feed(ch, decide=False)
        else:
            self.beam = list(snap)
            del self.history[pos + 1:]
        self.current = None

    def refeed(self, text: str) -> None:
        for ch in text:
            self.feed(ch, decide=False)

    # -------------------------------------------------------------- Steps

    def _junctions(self, st: tuple, cur: int, extra: float) -> list[tuple]:
        """A word ends at this node but the token continues: as a compound (next part
        from the root) or as an inflection (ending). `extra` is the additional cost
        of the boundary (e.g. a typed space).
        """
        score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
        lex = self.lex
        if cur - o_start < MIN_PART or node >= PERSONAL_BASE:
            return []
        base = hyp.logp
        out: list[tuple] = []
        forms = lex.node_forms(node)
        # The casing of the whole token is decided at the first part; the cost is paid
        # here so that open and closed hypotheses stay comparable (not again when
        # closing).
        typed_upper = self.O[o_start].isupper()
        first = self._sentence_start(hyp)
        certain = self.start_certain or hyp.token is not None

        def case_cost(form_upper: bool) -> float:
            if acc is not None:
                return 0.0
            if first and certain and not typed_upper and form_upper:
                return 0.0
            return self.ch.log_case(form_upper, typed_upper, first and not certain)

        if node >= SUFFIX_BASE:
            # Ending finished (linking element or inflection), then another part:
            # "Bildung-s-angebot", "Arbeit-s-zeit".
            if forms and acc is not None:
                new_acc = acc + forms[0][0]
                join = self.lm.log_join_more
                out.append((base + logp + join + extra + lex.prefix_lp(0), hyp, 0, o_start, -2, 0.0,
                            logp + join + extra, 0.0, new_acc))
            return out
        if forms:
            part = forms[0][0]
            if acc is None:
                # The casing of the whole word is decided at the END (the last part determines
                # the word class), not here.
                join = self.lm.log_join_first + self.lm.logp_part(part, head=True)
                new_acc = part
            else:
                join = self.lm.log_join_more + self.lm.logp_part(part, head=True)
                new_acc = acc + part.lower()
            out.append((base + logp + join + extra + lex.prefix_lp(0), hyp, 0, o_start, -2, 0.0,
                        logp + join + extra, 0.0, new_acc))
        if len(lex.suffixes) and extra == 0.0:
            # Inflection: known word + ending ("Sinfonie-n"), or verb stem + ending
            # ("kritisier-st": the stem is the verb without -e/-en/-t). The stem gets the
            # probability of the lemma (sum of its forms).
            stem_form = None
            stem_lp = LOG_ZERO
            if forms:
                stem_form = forms[0][0]
                stem_lp = lex.logp_key(stem_form)
            else:
                for tail in ("en", "e", "t"):
                    n = node
                    for c in tail:
                        n = lex.child(n, c)
                        if n < 0:
                            break
                    if n >= 0 and lex.node_forms(n):
                        f = lex.node_forms(n)[0][0]
                        if stem_form is None:
                            stem_form = f[:len(f) - len(tail)]
                        stem_lp = _lse(stem_lp, lex.logp_key(f))
            if stem_form is not None:
                infl = self.lm.log_inflect + stem_lp
                new_acc = stem_form if acc is None else acc + stem_form.lower()
                out.append((base + logp + infl + lex.prefix_lp(SUFFIX_BASE), hyp,
                            SUFFIX_BASE, o_start, -2, 0.0, logp + infl, 0.0, new_acc))
        return out

    def _step_letter(self, c: str) -> None:
        cl = c.lower()
        lex = self.lex
        ch = self.ch
        cur = self.cur
        O = self.O
        beam = self.beam
        best_score = max(s[0] for s in beam) if beam else 0.0
        out: dict[tuple, tuple] = {}
        # The intended character of an ASCII transliteration depends only on the typed
        # pair, not on the state - determine it once per key.
        translit_target = None
        if cl in self._translit_second and cur >= 1:
            translit_target = self._translit.get(O[cur - 1].lower() + cl)

        def add(st: tuple) -> None:
            key = (id(st[1]), st[2], st[3], st[8])
            old = out.get(key)
            if old is None or st[0] > old[0]:
                out[key] = st

        # Words that could end here: without a space (missing space) as a new word, or
        # as part of a longer word.
        pre = list(beam)
        for st in beam:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            if node == OOV or score < best_score - DEL_WINDOW or o_start >= cur:
                continue
            if lex.node_forms(node) is not None:
                if acc is None and node < SUFFIX_BASE:
                    for nh in self._close(hyp, node, o_start, cur, logp, ch.log_space_omit, None,
                                          allow_comma=False,
                                          floor=best_score - BEAM_WINDOW):
                        pre.extend(self._seeds(nh, cur))
                pre.extend(self._junctions(st, cur, 0.0))

        for st in pre:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            if score < best_score - BEAM_WINDOW and node != OOV:
                continue
            base = hyp.logp
            if node == OOV:
                prefix = "".join(O[o_start:cur])
                if len(prefix) > 30:
                    continue
                cm2 = cm + self.lm.cm.logp_prefix_char(prefix, cl)
                add((base + self.lm.logp_oov_prefix() + cm2, hyp, OOV, o_start, -2, 0.0, 0.0, cm2, None))
                continue
            # match
            child = lex.child(node, cl)
            if child >= 0:
                lp = logp + ch.log_match
                add((base + lp + lex.prefix_lp(child), hyp, child, o_start, node, logp, lp, 0.0, acc))
            # insertion: c is noise
            lp = logp + ch.log_ins(cl, lex.node_char(node), "")
            add((base + lp + lex.prefix_lp(node), hyp, node, o_start, -2, 0.0, lp, 0.0, acc))
            if score >= best_score - SUB_WINDOW:
                do_del = score >= best_score - DEL_WINDOW
                for chr_, ch_node in lex.children(node):
                    if chr_ == cl:
                        continue
                    # Ersetzung
                    lp = logp + ch.log_sub(chr_, cl)
                    add((base + lp + lex.prefix_lp(ch_node), hyp, ch_node, o_start, node, logp, lp, 0.0, acc))
                    # omission: chr_ is missing, then match c
                    if do_del:
                        gc = lex.child(ch_node, cl)
                        if gc >= 0:
                            lp2 = logp + ch.log_del + ch.log_match
                            add((base + lp2 + lex.prefix_lp(gc), hyp, gc, o_start, ch_node,
                                 logp + ch.log_del, lp2, 0.0, acc))
            # ASCII transliteration: two typed characters ("ae") for one intended ("ä").
            # Like a transposition a transition over two characters, hence here - at the
            # second character, from the node before.
            if translit_target is not None and pnode >= 0 and o_start < cur:
                n1 = lex.child(pnode, translit_target)
                if n1 >= 0:
                    lp = plogp + ch.log_translit
                    add((base + lp + lex.prefix_lp(n1), hyp, n1, o_start, -2, 0.0, lp, 0.0, acc))
            # transposition: intended (c p), typed (p c)
            if pnode >= 0 and o_start < cur:
                p = O[cur - 1].lower()
                if p != cl:
                    n1 = lex.child(pnode, cl)
                    if n1 >= 0:
                        n2 = lex.child(n1, p)
                        if n2 >= 0:
                            lp = plogp + ch.log_transp
                            add((base + lp + lex.prefix_lp(n2), hyp, n2, o_start, -2, 0.0, lp, 0.0, acc))
        self.beam = self._prune(out.values())

    def _step_space(self) -> None:
        cur = self.cur
        ch = self.ch
        lex = self.lex
        out: dict[tuple, tuple] = {}

        # The floor moves along. `_prune` keeps only what lies at most BEAM_WINDOW
        # behind the best; while no new hypothesis exists, the best OLD state is the
        # only known lower bound for it. As soon as the first new state exists it is
        # the better one - and because `self.beam` is sorted descending (`_prune`), it
        # is known after the first pass. The bound stays exact: `floor` is always a
        # LOWER bound of the later top score, so nothing is dropped that `_prune` would
        # have kept.
        boden = -math.inf

        def add(st: tuple) -> None:
            nonlocal boden
            key = (id(st[1]), st[2], st[3], st[8])
            old = out.get(key)
            if old is None or st[0] > old[0]:
                out[key] = st
            if st[0] - BEAM_WINDOW > boden:
                boden = st[0] - BEAM_WINDOW

        best_score = max(s[0] for s in self.beam) if self.beam else 0.0
        boden = best_score - BEAM_WINDOW
        for st in self.beam:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            if score < best_score - BEAM_WINDOW and node != OOV:
                continue
            if o_start >= cur:
                # Nothing typed yet. The first space after typed punctuation or at the start
                # is a separator (free); every further one is noise like everywhere else.
                prev_char = self.O[cur - 1] if cur > 0 else ""
                cost = 0.0 if (cur == 0 or prev_char in ",.;:!?") else ch.log_space_ins
                add((score + cost, hyp, node, cur + 1, -2, 0.0, logp + cost, cm, acc))
                continue
            if node == OOV:
                for nh in self._close_oov(hyp, o_start, cur, ch.log_space_keep):
                    for s in self._seeds(nh, cur + 1):
                        add(s)
                continue
            for nh in self._close(hyp, node, o_start, cur, logp, ch.log_space_keep, acc,
                                  allow_comma=self.commas, floor=boden):
                for s in self._seeds(nh, cur + 1):
                    add(s)
            # space as noise: the word continues
            lp = logp + ch.log_space_ins
            add((hyp.logp + lp + lex.prefix_lp(node), hyp, node, o_start, -2, 0.0, lp, 0.0, acc))
            # compound written apart: boundary with a space
            if score >= best_score - DEL_WINDOW:
                for js in self._junctions(st, cur, ch.log_compound_split):
                    add(js)
        self.beam = self._prune(out.values())

    def _step_punct(self, p: str) -> None:
        """Comma, sentence end or word break: closes the word and appends the token."""
        cur = self.cur
        ch = self.ch
        out: dict[tuple, tuple] = {}

        boden = -math.inf

        def add(st: tuple) -> None:
            nonlocal boden
            key = (id(st[1]), st[2], st[3], st[8])
            old = out.get(key)
            if old is None or st[0] > old[0]:
                out[key] = st
            if st[0] - BEAM_WINDOW > boden:
                boden = st[0] - BEAM_WINDOW

        best_score = max(s[0] for s in self.beam) if self.beam else 0.0
        boden = best_score - BEAM_WINDOW    # as in `_step_space`
        for st in self.beam:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            if score < best_score - BEAM_WINDOW and node != OOV:
                continue
            closed: list[Hyp]
            if o_start >= cur:
                closed = [hyp]
            elif node == OOV:
                closed = self._close_oov(hyp, o_start, cur, 0.0)
            else:
                closed = self._close(hyp, node, o_start, cur, logp, 0.0, acc,
                                     allow_comma=False, floor=boden)
            for h in closed:
                if p == COMMA:
                    lp = (h.logp + self.lm.logp_lattice(h.lm_prev(), COMMA, h.lm_prev2())
                          + ch.log_comma_keep)
                    tok = Hyp(h, COMMA, cur, cur + 1, lp, False)
                else:
                    tok = Hyp(h, p, cur, cur + 1, h.logp, False)
                for s in self._seeds(tok, cur + 1):
                    add(s)
        self.beam = self._prune(out.values())

    def _step_other(self, c: str) -> None:
        """Digits, symbols: part of an unknown token; only OOV states survive."""
        cur = self.cur
        out = []
        for st in self.beam:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            if node == OOV or o_start >= cur:
                out.append((hyp.logp + self.lm.logp_oov_prefix() + cm, hyp, OOV, o_start, -2, 0.0, 0.0, cm, None))
        if not out:
            best = max(self.beam, key=lambda s: s[0])
            out.append((best[1].logp + self.lm.logp_oov_prefix(), best[1], OOV, best[3], -2, 0.0, 0.0, 0.0, None))
        self.beam = self._prune(out)

    # ----------------------------------------------------------- Closing

    def _close(self, hyp: Hyp, node: int, o_start: int, o_end: int, logp: float,
               boundary_cost: float, acc: Optional[str], allow_comma: bool,
               floor: float = -math.inf) -> list[Hyp]:
        """All word forms that end at this node (or up to two characters deeper).

        `floor` is the score below which a hypothesis would not survive the lattice
        anyway (`_prune`: `top - BEAM_WINDOW`). It cuts the search for missing final
        letters BEFORE it is computed, and exactly so: every hypothesis of this group
        scores

            hyp.logp + logp + extra + lm_lp + case_cost + boundary_cost

        and `lm_lp` and `case_cost` are logarithms of probabilities, i.e. at most 0.
        So `hyp.logp + logp + extra + boundary_cost` is an upper bound for the whole
        group. If that is already below the floor, no form from it can survive.

        In one benchmark run 33 % of all groups are skipped this way. The branch for
        the EXACTLY typed word (`extra = 0`) is never skipped - it carries the
        ordinary reading and, via `_seeds`, the null hypothesis "unknown word", which
        `_prune` keeps in a wider window (OOV_WINDOW).
        """
        if o_start >= o_end:
            return []
        lex = self.lex
        typed_first = self.O[o_start]
        typed_upper = typed_first.isupper()
        first = self._sentence_start(hyp)
        certain = self.start_certain or hyp.token is not None
        prev, prev2 = hyp.lm_prev(), hyp.lm_prev2()
        out: list[Hyp] = []
        # `_seeds` can only lower a completed hypothesis: both the known-word
        # and OOV prefix masses are log probabilities <= 0.  OOV seeds get the
        # wider OOV_WINDOW in `_prune`; anything already below that boundary
        # cannot survive either seed and need not allocate Hyp objects or run
        # the comma branch.  `floor` is a lower bound for top-BEAM_WINDOW, so
        # subtracting the window difference remains a conservative bound.
        seed_floor = floor - (OOV_WINDOW - BEAM_WINDOW)

        def case_cost(form_upper: bool) -> float:
            if first and certain and not typed_upper and form_upper:
                return 0.0   # at a certain sentence start a capital is right anyway
            return self.ch.log_case(form_upper, typed_upper, first and not certain)

        def emit(forms: list[tuple[str, float]], extra: float) -> None:
            if acc is not None:
                # Part of a compound or inflected word: token = acc + part.
                # The word class of the WHOLE word depends on the last part: "leer" + "Zeichen"
                # gives the noun "Leerzeichen", "zusammen" + "gefügt" the participle
                # "zusammengefügt". The casing follows from that - at the first part it is not
                # known yet.
                if node >= SUFFIX_BASE:
                    sfx, sfx_lp = forms[0]
                    token = acc + sfx
                    tail = sfx_lp
                    is_noun = acc[:1].isupper()
                else:
                    form = forms[0][0]
                    token = acc + form.lower()
                    tail = self.lm.log_join_end + self.lm.logp_part(form, head=False)
                    is_noun = form[:1].isupper()
                token = (token[:1].upper() if is_noun else token[:1].lower()) + token[1:]
                lp_case = case_cost(is_noun)
                if not first:
                    lp_case += self.lm.log_case_after(prev, is_noun)
                total = hyp.logp + logp + extra + tail + lp_case + boundary_cost
                if total >= seed_floor:
                    out.append(Hyp(hyp, token, o_start, o_end, total, first, typed_upper))
                return
            for form, _uni in forms:
                lm_lp = self.lm.logp_lattice(prev, form, prev2)
                if not first:
                    lm_lp += self.lm.log_case_after(prev, form[:1].isupper())
                total = hyp.logp + logp + extra + lm_lp + case_cost(form[:1].isupper()) + boundary_cost
                if total < seed_floor:
                    continue
                nh = Hyp(hyp, form, o_start, o_end, total, first, typed_upper)
                out.append(nh)
                if allow_comma and not first:
                    # The context of the comma is "prev form", not just "form" - and it goes
                    # through logp_lattice so that the sentence model applies here exactly when it
                    # applies to the word pairs (ngram_correction).
                    c_lp = (total + self.lm.logp_lattice(form, COMMA, prev)
                            + self.ch.log_comma_omit)
                    if c_lp >= seed_floor:
                        out.append(Hyp(nh, COMMA, o_end, o_end, c_lp, False))

        forms = lex.node_forms(node)
        if forms:
            emit(forms, 0.0)
        # Missing final letters: children / grandchildren with a word end, limited to
        # the best subtrees.
        if o_end - o_start >= 3 and node < SUFFIX_BASE:
            basis = hyp.logp + logp + boundary_cost
            log_del = self.ch.log_del
            if basis + log_del >= floor:
                kids = sorted(lex.children(node), key=lambda t: -lex.prefix_lp(t[1]))[:CLOSE_TOP]
                grandchild = basis + 2 * log_del >= floor
                for _, k in kids:
                    kf = lex.node_forms(k)
                    if kf:
                        emit(kf, log_del)
                    if not grandchild:
                        continue
                    for _, g in list(lex.children(k))[:CLOSE_TOP]:
                        gf = lex.node_forms(g)
                        if gf:
                            emit(gf, 2 * log_del)
        return out

    def _close_oov(self, hyp: Hyp, o_start: int, o_end: int, boundary_cost: float) -> list[Hyp]:
        typed = "".join(self.O[o_start:o_end])
        if not typed or self.lex.is_known(typed):
            return []          # known words go through the lexicon
        first = self._sentence_start(hyp)
        lm_lp = self.lm.logp_lattice(hyp.lm_prev(), typed, hyp.lm_prev2())
        # Casing as evidence: unknown words are mostly names and compounds, i.e.
        # capitalised; a lowercase unknown word is correspondingly rarer (build_lm.py
        # measures the share).
        if not (first and not self.start_certain):
            lm_lp += self.lm.log_oov_case(typed[:1].isupper())
        total = hyp.logp + lm_lp + boundary_cost
        return [Hyp(hyp, typed, o_start, o_end, total, first, typed[:1].isupper())]

    def _prune(self, states) -> list[tuple]:
        beam = sorted(states, key=lambda s: -s[0])
        if not beam:
            # Must not happen; to be safe, a fresh start instead of an empty lattice.
            root = Hyp(None, None, self.cur, self.cur, 0.0, False)
            return self._seeds(root, self.cur)
        top = beam[0][0]
        kept = []
        oov_kept = 0
        for i, s in enumerate(beam):
            if s[2] == OOV:
                # The null hypothesis "unknown word" is not pruned while it is within the wide
                # window - otherwise it would be missing from the posterior.
                if s[0] >= top - OOV_WINDOW and oov_kept < 6:
                    kept.append(s)
                    oov_kept += 1
                continue
            if len(kept) - oov_kept >= BEAM_SIZE or s[0] < top - BEAM_WINDOW:
                continue
            kept.append(s)
        return kept

    # ------------------------------------------------------------ Decisions

    def best_state(self) -> tuple:
        return max(self.beam, key=lambda s: s[0])

    def _mass(self) -> float:
        m = max(s[0] for s in self.beam)
        return m + math.log(sum(math.exp(s[0] - m) for s in self.beam))

    @staticmethod
    def _is_word(h: Hyp) -> bool:
        # Like any punctuation, the line break does NOT count; counted as a word it
        # moved the revision barrier one step ahead and fixed the first word of the new
        # line too early.
        return not is_punct_token(h.token)

    def _advance_fixed(self) -> None:
        """Words with REVISION_DEPTH more closed words behind them become fixed."""
        best = self.best_state()
        hyp: Hyp = best[1]
        words = [h for h in hyp.chain(self.o_fixed) if self._is_word(h)]
        if len(words) > REVISION_DEPTH:
            position = words[-REVISION_DEPTH - 1].o_end
            limit = getattr(self.grammar, "revision_limit", None)
            if limit:
                # The language decides which position must stay open - for a comma before a
                # conjunction and for a pair that may still be contracted. The barrier can only
                # fix LESS, never more.
                position = limit(self.text, position)
            self._fix_upto(position, best)

    def _fix_upto(self, pos: int, best: tuple) -> None:
        # The comma barrier always moves along, even if the words before were already
        # fixed by an edit (then the shortcut below applies). Otherwise comma positions
        # ten words back would stay open.
        comma_pos = pos
        comma_limit = getattr(self.grammar, "comma_limit", None)
        if comma_limit:
            # Some commas are only certain once their clause has ended ("..., um den Bus
            # zu erwischen"): the language may keep the COMMA position open longer than
            # the words around it. It can only hold the barrier back, never push it on.
            comma_pos = min(pos, comma_limit(self.text, pos))
        self.o_comma = max(self.o_comma, comma_pos)
        if pos <= self.o_fixed:
            return
        logZ = self._mass()
        best_hyp: Hyp = best[1]
        fixing = [h for h in best_hyp.chain(self.o_fixed) if h.o_end <= pos and self._is_word(h)]
        for h in fixing:
            masses: dict[str, float] = {}
            for st in self.beam:
                tok = self._token_at(st[1], h.o_start, h.o_end)
                if tok is None:
                    continue
                masses[tok] = masses.get(tok, 0.0) + math.exp(st[0] - logZ)
            for tok, m in sorted(masses.items(), key=lambda kv: -kv[1])[:3]:
                if is_word_form(tok):
                    self.observed.append((tok, m))
        ref_prefix = self._render_upto(best_hyp, pos)
        keep = [st for st in self.beam if self._render_upto(st[1], pos) == ref_prefix]
        if keep:
            self.beam = keep
        self.o_fixed = pos

    def _token_at(self, hyp: Hyp, o_start: int, o_end: int) -> Optional[str]:
        h: Optional[Hyp] = hyp
        while h is not None and h.token is not None and h.o_end >= o_end:
            if h.o_start == o_start and h.o_end == o_end and h.token != COMMA:
                return h.token
            if h.o_start < o_start:
                return None
            h = h.parent
        return None

    def _render_upto(self, hyp: Hyp, pos: int) -> Optional[str]:
        toks = [h for h in hyp.chain(self.o_fixed) if h.o_end <= pos]
        return render(toks, self.start_certain, self.O)

    def _region_render(self, hyp: Hyp, o_a: int, o_b: int, comma: bool = False) -> Optional[str]:
        """Rendering of the tokens of hyp that cover exactly [o_a, o_b), else None.
        An inserted comma (width 0) at the end of the region only counts if `comma`
        is set - otherwise this is about the word, not the comma.
        """
        toks = []
        h: Optional[Hyp] = hyp
        has_comma = False
        while h is not None and h.token is not None and h.o_end >= o_a:
            if h.o_start == h.o_end == o_b and h.token == COMMA:
                has_comma = True
                if comma:
                    toks.append(h)
            elif h.o_start >= o_a and h.o_end <= o_b and h.o_end > o_a:
                toks.append(h)
            elif h.o_end <= o_b and h.o_start < o_a:
                return None
            elif h.o_end <= o_a:
                break
            h = h.parent
        if comma and not has_comma:
            return None
        if not toks:
            return None
        toks.reverse()
        if toks[0].o_start != o_a or toks[-1].o_end != o_b:
            return None
        return render(toks, self.start_certain, self.O)

    def _decide(self, limit: int) -> Optional[Edit]:
        """Due edit in the open window; tokens behind `limit` (the key itself) are left out."""
        best = self.best_state()
        hyp: Hyp = best[1]
        window = [h for h in hyp.chain(self.o_fixed) if h.o_end <= limit]
        if not window:
            return None
        o_a_all = window[0].o_start
        o_b_all = window[-1].o_end
        if o_b_all <= o_a_all:
            return None
        regions: list[tuple[int, int, bool]] = []
        # If a word AND the comma before it must be repaired together, the smaller word
        # correction must not fix the comma candidate prematurely. Example: "glaube
        # wwwwwwweil" has, with very high mass, the joint reading "glaube, weil".
        # Correcting the word alone first would insert only "weil" and make the comma
        # unreachable afterwards.
        all_target = self._region_render(hyp, o_a_all, o_b_all, False)
        all_typed = "".join(self.O[o_a_all:o_b_all])
        combined_first = bool(
            all_target is not None
            and all_target.count(COMMA) > all_typed.count(COMMA)
            and all_target.replace(COMMA, "") != all_typed.replace(COMMA, "")
        )
        if combined_first:
            regions.append((o_a_all, o_b_all, False))
        # Smallest region first: a single word, then a word with an inserted comma,
        # finally the whole window (segmentation).
        for h in window:
            if self._is_word(h) and (h.o_start, h.o_end) != (o_a_all, o_b_all):
                regions.append((h.o_start, h.o_end, False))
        for i, h in enumerate(window):
            if h.token == COMMA and h.o_start == h.o_end and i > 0:
                regions.append((window[i - 1].o_start, h.o_end, True))
            elif (_COMMA_AT_WINDOW and h.token == COMMA and h.o_start == h.o_end and i == 0
                  and h.o_start == self._corrected_until
                  and h.o_start >= self.o_comma and h.parent is not None
                  and self._is_word(h.parent) and h.parent.o_end == h.o_start
                  and "".join(self.O[h.parent.o_start:h.parent.o_end]) == h.parent.token):
                # The word before is already fixed - typically right after a correction
                # ("nciht" -> "nicht" fixes up to behind "nicht"). The comma itself is still
                # open (o_comma). The region includes the fixed word because a region of width
                # zero is not rendered - but only if it stands unchanged: only the comma is
                # touched ("weiss nciht ob er kommt" used to get no comma).
                regions.append((h.parent.o_start, h.o_end, True))
        if not combined_first:
            regions.append((o_a_all, o_b_all, False))
        logZ = self._mass()
        case_only: Optional[Edit] = None
        for o_a, o_b, with_comma in regions:
            if self.unsafe_first and o_a == 0:
                continue
            target = self._region_render(hyp, o_a, o_b, with_comma)
            if target is None:
                continue
            typed = "".join(self.O[o_a:o_b])
            # A NAME inside an address stays as typed. The lattice used to ignore the
            # engine's address protection (`core._is_inside_address`): "youtube.com" became
            # "YouTube.com", "paypal.pdf" a "PayPal.pdf".
            #
            # Why only for names and not every casing: a capital at the start of a word is
            # a sentence rule ("haus." -> "Haus." at the end of a sentence) and has nothing
            # to do with identifiers. A capital INSIDE the word is a name, and names in
            # identifiers belong to the user. Applying the barrier to all casings cost the
            # German correction 17.7 points (89.4 -> 71.7 %), because the period at the end
            # of a sentence carries the same ambiguity as the period before ".com" - only
            # it is never resolved there.
            if self._brand_in_address(o_a, o_b):
                continue
            # Casing inside the word belongs to the user. With complete equality this rule
            # does not apply - right below it is about the FIRST letter.
            #
            # Exception: if the word list has the word as a name, the inner casing is not a
            # matter of taste but the correct spelling. Without the exception this rule
            # protected exactly its own example: "iphone" and "iPhone" both start with
            # "i", so "iphone" stayed, while "paypal" -> "PayPal" passed because the first
            # letter already differs.
            if (target != typed and _inner_case_only(typed, target)
                    and self._brand_form(typed) != target):
                continue
            if target == typed and (case_only is not None
                                    or self.grammar is None or not typed[:1].isalpha()):
                continue
            # First the word (without casing), then the casing.
            by_case: dict[str, float] = {}
            for st in self.beam:
                r = self._region_render(st[1], o_a, o_b, with_comma)
                if r is not None and r.lower() == target.lower():
                    by_case[r] = by_case.get(r, 0.0) + math.exp(st[0] - logZ)
            mass = sum(by_case.values())
            if target == typed:
                # The word is right - but maybe not its casing. The best hypothesis usually
                # just takes over the typed case because another one counts as a typo. If the
                # word class clearly says otherwise ("beim laufen" -> "beim Laufen"), it
                # decides.
                #
                # Queued, not applied immediately: a casing is the smallest of all corrections
                # and must not take the place of a typo or a comma - there is only one edit per
                # keystroke. Here too the name comes before grammar: even if the word is right,
                # its casing is wrong if the word list has it as a name ("mit chatgpt und").
                #
                # A name uses a different bound than everything else, for one reason: `mass`
                # measures whether the position is THIS word at all. For a name that is already
                # settled (`target == typed`), and only the casing changes - no letter comes,
                # goes or becomes another. With `theta` (caution 20:1 = 95.2 %):
                #
                #     "chatgpt "                 mass 0.996  -> ChatGPT
                #     "made chatgpt "            mass 0.677  -> stayed lowercase
                #     "i use chatgpt and openai" mass 0.82 / 0.87 -> partly
                #
                # Right at sentence start, not mid-sentence. The missing mass does not come
                # from another reading of the word but from the channel - typing lowercase
                # instead of capitals is common (case_omit 0.5), so the typed lowercase form is
                # almost level. For a name it is therefore enough that the position is more
                # likely this word than not. The veto in core._allow_edit still applies.
                brand = self._mandatory_form(typed)
                if brand is not None and self._in_address(o_a, o_b):
                    brand = None      # "youtube.com" belongs to the user
                if brand is not None and mass >= BRAND_MASS:
                    chosen = brand
                elif mass < min(self.theta, CASING_MASS if brand is None else self.theta):
                    continue
                else:
                    chosen = brand or self._case_by_grammar(o_a, o_b, typed, by_case)
                if chosen is None or chosen == typed:
                    continue
                if self.edit_guard is None or self.edit_guard(typed, chosen, o_a):
                    case_only = Edit(o_a, o_b, chosen, mass, with_comma)
                continue
            else:
                if mass < self.theta:
                    # If the best reading differs only in the first letter, it is a casing
                    # question (see CASING_MASS) - queued as above, not applied immediately.
                    if (mass >= CASING_MASS and case_only is None
                            and target.lower() == typed.lower() and target[1:] == typed[1:]
                            and self._mandatory_form(typed) is None):
                        chosen = self._case_by_grammar(o_a, o_b, typed, by_case)
                        if (chosen is not None and chosen != typed
                                and (self.edit_guard is None or self.edit_guard(typed, chosen, o_a))):
                            case_only = Edit(o_a, o_b, chosen, mass, with_comma)
                    continue
                best_case = max(by_case, key=by_case.get)
                if by_case[best_case] / mass < self.theta:
                    # Statistics alone do not decide the casing reliably enough. If grammar clearly
                    # says which word class stands here, that is the decision - the same bound as
                    # in the protection against corrections (core._allow_edit): a factor of four.
                    brand = self._mandatory_form(typed)
                    if brand is not None and self._in_address(o_a, o_b):
                        brand = None
                    if brand is not None:
                        # A name carries its casing in the word. That the mass does not carry it is the
                        # channel's doing: typing lowercase instead of capitals is common (case_omit
                        # 0.5), so the typed lowercase form is almost level ("mit chatgpt" -18.463
                        # against "mit ChatGPT" -18.558). For a name this is no casing question but a
                        # spelling question. The veto in core._allow_edit lets exactly this case
                        # through anyway.
                        best_case = brand
                    else:
                        chosen = self._case_by_grammar(o_a, o_b, typed, by_case)
                        best_case = chosen if chosen else _apply_case_of(typed, target)
            if best_case == typed:
                continue
            if self.edit_guard is not None and not self.edit_guard(typed, best_case, o_a):
                # The replacement is rejected ("call" -> "Fall" is rightly vetoed by the check),
                # the typed word stays. Its casing is not decided yet, though: after "der",
                # "call" is a noun. The decision used to end here, and "der call war lang"
                # stayed lowercase.
                if (CASING_AFTER_VETO and case_only is None
                        and typed[:1].islower() and typed.isalpha()
                        and best_case.lower() != typed.lower()):
                    chosen = self._case_by_grammar(o_a, o_b, typed, {typed: mass})
                    if chosen is not None and self.edit_guard(typed, chosen, o_a):
                        case_only = Edit(o_a, o_b, chosen, mass, with_comma)
                continue
            best_case = self._joined_capital(o_a, typed, best_case)
            return Edit(o_a, o_b, best_case, mass, with_comma)
        return case_only

    def _joined_capital(self, o_a: int, typed: str, target: str) -> str:
        """Casing of a joined word ("tastatur belegung" -> "Tastaturbelegung").

        Capitalisation otherwise waits for the next word (`_case_by_grammar`). But
        joining fixes the region (`apply_edit`), and capitalisation never came
        afterwards: "wir brauchen eine tastatur belegung und" became
        "tastaturbelegung und". So decide right here - only for a word the lexicon
        lists as a noun and that grammar wants capitalised at this position.
        """
        if (not JOINED_CAPITAL or self.grammar is None or " " not in typed or " " in target
                or not target.isalpha() or not target[:1].islower()
                or typed.replace(" ", "").lower() != target.lower()):
            return target
        upper_value = target[:1].upper() + target[1:]
        if self.lex.noun_logp(target) is None or not self.lex.is_known(upper_value):
            return target
        before = self.context_prefix + "".join(self.O[:o_a])
        if not self._may_capitalize(before, target):
            return target
        forbidden = getattr(self.grammar, "forbids_capital", None)
        if forbidden is not None and forbidden(before, target, ""):
            return target
        if self.grammar.factor(before, upper_value) < 4.0 * self.grammar.factor(before, target):
            return target
        if self.edit_guard is not None and not self.edit_guard(typed, upper_value, o_a):
            return target
        return upper_value

    # ---------------------------------------------------------------- Edit

    def _may_capitalize(self, before: str, typed: str) -> bool:
        """May this word be capitalised at this position?

        The question belongs to the language, not to the engine (`may_capitalise`).
        Until a language module answers it, the cautious rule applies: only
        nominalised infinitives, no modal or auxiliary verbs.
        """
        question = getattr(self.grammar, "may_capitalise", None)
        if question is not None:
            return bool(question(before, typed))
        low = typed.lower()
        if low not in self.grammar.lemmas:
            return False
        return low not in self.grammar.modals and low not in _AUXILIARY_VERBS

    def _brand_form(self, word: str) -> Optional[str]:
        brand = _brand_form_of(self.lex, word)
        return brand if brand is not None and brand != word else None

    def _abbreviation_form(self, word: str) -> Optional[str]:
        form = _abbreviation_form_of(self.lex, word)
        return form if form is not None and form != word else None

    def _mandatory_form(self, word: str) -> Optional[str]:
        """The casing that is not up for debate - or None.

        Two cases, both spelling rather than statistics:

        * a NAME that the word list has with a capital inside the word
          ("chatgpt" -> "ChatGPT", `_brand_form`);
        * a word from the language's closed list of always-capitalised words -
          weekdays and months (`grammar.always_capital`).

        Without the second case "montag" was decided by the same mass as any other
        word, with unpredictable results: "bis montag" became "bis Montag", "am
        dienstag kommt er" stayed lowercase, and in a list only the first element got
        its capital ("on Monday, tuesday and friday"). A weekday is always
        capitalised in both languages - there is nothing to weigh.
        """
        brand = self._brand_form(word)
        if brand is not None:
            return brand
        # An abbreviation carries its casing in the word like a name, just without the
        # lower-to-upper change ("cpu" used to become "cup"). See
        # `_abbreviation_form_of`.
        abbreviation = self._abbreviation_form(word)
        if abbreviation is not None:
            return abbreviation
        if self.grammar is None or not word[:1].islower():
            return None
        always = getattr(self.grammar, "always_capital", None)
        if always and word.lower() in always:
            return word[:1].upper() + word[1:]
        return None

    def _brand_in_address(self, o_a: int, o_b: int) -> bool:
        """Does this region contain a name that sits inside an identifier?

        Checked word by word, not for the whole region: the lattice also decides over
        several words at once ("auf youtube"), and then the region is neither a name
        nor is the address protection applicable to it.
        """
        if self.inside_address is None:
            return False
        text = "".join(self.O)
        for m in _WORD_PIECE.finditer(text[o_a:o_b]):
            start, end = o_a + m.start(), o_a + m.end()
            if self._mandatory_form(m.group()) is not None and self._in_address(start, end):
                return True
        return False

    def _in_address(self, o_a: int, o_b: int) -> bool:
        """Is this position inside an address? Asks the engine's rule."""
        if self.inside_address is None:
            return False
        return bool(self.inside_address(self.context_prefix + self.text,
                                        len(self.context_prefix) + o_a,
                                        len(self.context_prefix) + o_b))

    def _phrase_after(self, o_b: int) -> Optional[str]:
        """The finished next word, "" after punctuation, None while still open."""
        after = "".join(self.O[o_b:o_b + 40]).lstrip()
        next_word = ""
        for c in after:
            if c.isalpha():
                next_word += c
            elif next_word:
                break
            elif c in _PHRASE_END:
                # Punctuation closes the noun phrase just like a following word - more clearly
                # even, because no verb with a fronted object can follow it. Without this
                # branch every noun at the end of a sentence stayed lowercase: "das ist ein
                # haus.", "ich habe eine frage."
                break
            else:
                return None
        if not next_word and after[:1] not in _PHRASE_END:
            return None      # no character that closes the phrase yet
        if next_word and len(next_word) == len(after):
            return None      # the next word is not finished yet
        return next_word

    def _case_by_grammar(self, o_a: int, o_b: int, typed: str, by_case: dict) -> Optional[str]:
        """Which casing does grammar say?

        Statistics alone often do not decide the casing reliably enough (caution
        20:1). If the word class clearly says what stands here - "das Schreiben"
        after the article, "wir fragen" after the subject - that is the decision. The
        same bound as in the protection against corrections (core._allow_edit): a
        factor of four.

        Only the first letter may differ; casing inside the word (iPhone) belongs to
        the user.
        """
        if self.grammar is None or not by_case:
            return None
        variants = [v for v in by_case if v.lower() == typed.lower() and v[1:] == typed[1:]]
        if typed[:1].islower() and self._phrase_after(o_b) is None:
            # Typed in lowercase, the only possible outcome here is "capitalised", which
            # requires a closed phrase (below). That question is cheap, grammar is not - so
            # it comes first.
            return None
        if len(variants) == 1 and typed[:1].islower():
            # After an edit before this word the lattice only keeps the reading of the best
            # hypothesis (`apply_edit`) - the other casing is then not refuted but gone. In
            # "hast du heute abend zeit?" the edit to "Abend" took the decision away from
            # "Zeit". If the lexicon knows the capitalised form, grammar may choose
            # between both.
            #
            # First the cheap question (is the phrase closed?), then lexicon and grammar:
            # this branch hits almost every word on every key. In the opposite order the
            # p99 key latency rose from below 10 to 11.1 ms.
            for form, _rate in self.lex.forms_of(typed.lower()):
                if form not in variants and form[:1].isupper() and form[1:] == typed[1:]:
                    variants.append(form)
        if len(variants) < 2:
            return None
        before = self.context_prefix + "".join(self.O[:o_a])
        values = {v: self.grammar.factor(before, v) for v in variants}
        best_value = max(values, key=values.get)
        rest = max(w for v, w in values.items() if v != best_value)
        if values[best_value] < 4.0 * rest or best_value == typed:
            return None
        if best_value[:1].isupper() and typed[:1].islower():
            # Only once the next word is there is the word class clear. "das machen" can be
            # "das Machen" (noun) or the start of "das machen wir wieder" (verb with a
            # fronted object). Deciding later costs a keystroke; a wrongly capitalised word
            # costs trust.
            next_word = self._phrase_after(o_b)
            if next_word is None:
                return None
            if next_word.lower() in self.grammar.subjects:
                # "das machen WIR": fronted object, the verb is the finite form, not a noun.
                return None
            governs = getattr(self.grammar, "governs_infinitive", None)
            if (governs is not None and next_word and governs(next_word)
                    and typed.lower() in self.grammar.lemmas):
                # Verb-final subordinate clause, the modal is at the end: "wie du diese lösen
                # KANNST". The infinitive before it is not a noun.
                return None
            # Only the language knows whether a word MAY be capitalised here. In German
            # these are nouns and nominalised infinitives ("den Bericht", "das Schreiben"),
            # but not an inflected verb form - otherwise "das ist" becomes "das Ist". In
            # English nothing may.
            if not self._may_capitalize(before, typed):
                return None
        if best_value[:1].islower() and typed[:1].isupper():
            # Lowercase means: it is a verb. The expectation "a finite verb stands here"
            # penalises every noun, even one without any verb form - which turned "und
            # Kleinschreibung" into "und kleinschreibung".
            if best_value not in self.grammar.forms:
                return None
        return best_value

    def _shifted_comma(self, edit: Edit, delta: int) -> int:
        """The comma barrier after an edit.

        An inserted comma moves it behind itself - the same position must not come up
        a second time. An edit of a WORD only moves it if it was behind it anyway;
        the positions before stay open so that a corrected conjunction still gets its
        comma.
        """
        if edit.comma or COMMA in edit.text:
            return max(self.o_comma, edit.o_a + len(edit.text))
        if self.o_comma >= edit.o_b:
            return self.o_comma + delta
        return min(self.o_comma, edit.o_a)

    def _hyp_with_comma(self, hyp: Hyp, pos: int) -> Optional[tuple[Hyp, float]]:
        """The same hypothesis with a comma at position `pos`, and how much its score
        drops because of it.

        None if this reading does not see the position as a word boundary - then one
        of its tokens runs across it, and a comma inside a word would be nonsense.
        """
        root = hyp
        while root.parent is not None:
            root = root.parent
        built = root
        dlp = 0.0
        set_ = False
        for h in hyp.chain(0):
            if h.token == COMMA and h.o_start == h.o_end == pos:
                # This reading already has the comma; it only gets a width.
                built = Hyp(built, COMMA, pos, pos + 1, h.logp, h.first, h.typed_upper)
                set_ = True
                continue
            if h.o_start < pos < h.o_end:
                return None
            if not set_ and h.o_start >= pos:
                before = built.logp
                alt_prev, alt_prev2 = built.lm_prev(), built.lm_prev2()
                lp = (before + self.lm.logp_lattice(alt_prev, COMMA, alt_prev2)
                      + self.ch.log_comma_omit)
                built = Hyp(built, COMMA, pos, pos + 1, lp, False)
                # The word after the comma used to follow `alt_prev`; now it follows the comma.
                # The difference between the two transitions is added so that the score equals
                # that of a full re-decode.
                dlp = (lp - before
                       + self.lm.logp_lattice(COMMA, h.token, alt_prev)
                       - self.lm.logp_lattice(alt_prev, h.token, alt_prev2))
                set_ = True
            o_s = h.o_start + 1 if h.o_start >= pos else h.o_start
            o_e = h.o_end + 1 if h.o_end > pos else h.o_end
            built = Hyp(built, h.token, o_s, o_e, h.logp + dlp, h.first, h.typed_upper)
        if not set_:
            # The comma sits behind all closed words.
            before = built.logp
            lp = (before + self.lm.logp_lattice(built.lm_prev(), COMMA, built.lm_prev2())
                  + self.ch.log_comma_omit)
            built = Hyp(built, COMMA, pos, pos + 1, lp, False)
            dlp = lp - before
        return built, dlp

    def _splice_comma(self, edit: Edit) -> bool:
        """Splice a rule comma at a word boundary into ALL hypotheses instead of
        re-decoding the text behind it.

        Why this path is needed: a comma proposed by grammar (`core`:
        `grammar.comma_edit`) is in no hypothesis of the lattice - `own` is false,
        and the path below used to **throw away everything from the comma position
        and replay it character by character**. In one measurement 12 of 5,817
        keystrokes hit that, with on average 11 characters behind - and each of them
        cost 18 to 61 ms instead of 2. Those were the slowest keystrokes of the whole
        run, at exactly the moment the screen changes too.

        Nothing needs to be replayed. A comma at a word boundary changes nothing about
        the reading of the text behind it - it shifts it by one character and changes
        a single transition in the language model (the next word now follows the
        comma instead of the word before). Both can be computed.

        What remains is an approximation, and it should be named: the SECOND context
        of the trigram model (`lm_prev2`) also shifts for the word after next, which
        is not updated. Its share is small - the trigram is the weakest term anyway -
        and no number of the benchmark changes.

        Hypotheses that do not read the position as a word boundary are dropped: a
        comma inside a word is no reading but an error. If none remains, the method
        returns False and the old path runs.
        """
        if not edit.comma or edit.text != "," or edit.o_a != edit.o_b:
            return False
        pos = edit.o_a
        new_value: list[tuple] = []
        for st in self.beam:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            if o_start < pos:
                continue        # the current word runs across the position
            built = self._hyp_with_comma(hyp, pos)
            if built is None:
                continue
            new_hypothesis, dlp = built
            new_value.append((score + dlp, new_hypothesis, node, o_start + 1,
                        pnode, plogp, logp, cm, acc))
        if not new_value:
            return False
        self.beam = self._prune(new_value)
        return True

    def apply_edit(self, edit: Edit) -> None:
        """Adjust O, commit the hypotheses to the edit, fix the region."""
        best = self.best_state()
        best_hyp: Hyp = best[1]
        delta = len(edit.text) - (edit.o_b - edit.o_a)
        # Where the most recently CORRECTED word ends: only there may a comma come on
        # its own at the start of the window (`_decide`). Not behind arbitrary fixed
        # words - otherwise it produced "wir treffen uns, Montagdienstag und Mittwoch".
        self._corrected_until = None if edit.comma else edit.o_a + len(edit.text)
        # An edit can now lie BEFORE the word barrier: a comma between two long
        # finished words. What was fixed behind it stays fixed - it only moves by the
        # change in length.
        prev_fixed = self.o_fixed + delta if self.o_fixed >= edit.o_b else self.o_fixed
        self.o_comma = self._shifted_comma(edit, delta)
        typed_upper = bool(self.O[edit.o_a:edit.o_a + 1]) and self.O[edit.o_a].isupper()
        self.O[edit.o_a:edit.o_b] = list(edit.text)
        # If the edit comes from the best hypothesis, its tokens in the region are
        # repositioned. Otherwise (a user shorthand) the region becomes a single token
        # with the inserted text.
        own = self._region_render(best_hyp, edit.o_a, edit.o_b, edit.comma) == edit.text
        if not own and self._splice_comma(edit):
            # A rule comma at a word boundary: spliced in instead of re-decoded (see
            # `_splice_comma`).
            self.o_fixed = max(self.o_fixed, edit.o_a + len(edit.text), prev_fixed)
            del self.history[edit.o_a + 1:]
            self._snapshot()
            self.current = None
            return
        if not own:
            # Native spelling and grammar can introduce a path absent from the beam,
            # including a zero-width comma or several split words. Replay only the changed
            # tail so punctuation remains real tokens.
            #
            # For a WORD REPLACEMENT this stays, and that is measured. The loop below could
            # splice the replacement in as one token (`placed_foreign`) - three cases of the
            # benchmark would cost 0.07 instead of 8 to 48 ms. The price is accuracy:
            # `survivors` then collapses to ONE state, and with the other readings of the
            # text behind it, evidence disappears that the replay keeps. Measured:
            # benchmark 95.4 -> 95.0 % (correction de 90.3 -> 89.4, en 94.5 -> 92.7, one
            # more damage each), real pairs wrongly changed 0.267 -> 0.300 %. Three
            # keystrokes in 5,817 are not worth that.
            #
            # The COMMA is different, which is why `_splice_comma` comes first: nothing
            # about the reading of the text behind it changes, nothing collapses, and the
            # benchmark stays identical number for number.
            tail = "".join(self.O[edit.o_a:])
            self.O = self.O[:edit.o_a]
            self.restore(edit.o_a)
            self.o_fixed = min(self.o_fixed, edit.o_a)
            self.refeed(tail)
            self.o_fixed = max(self.o_fixed, edit.o_a + len(edit.text), prev_fixed)
            self.current = None
            return
        chain = best_hyp.chain(0)
        root = best_hyp
        while root.parent is not None:
            root = root.parent
        rebuilt = root
        pos = edit.o_a
        placed_foreign = False
        for h in chain:
            if h.o_end <= edit.o_a and not (h.o_start == h.o_end == edit.o_a and h.token == COMMA and edit.comma):
                rebuilt = Hyp(rebuilt, h.token, h.o_start, h.o_end, h.logp, h.first, h.typed_upper)
            elif h.o_start >= edit.o_b and not (h.o_start == h.o_end == edit.o_b and h.token == COMMA and edit.comma):
                rebuilt = Hyp(rebuilt, h.token, h.o_start + delta, h.o_end + delta, h.logp, h.first,
                              h.typed_upper)
            elif not own:
                if not placed_foreign:
                    rebuilt = Hyp(rebuilt, edit.text, edit.o_a, edit.o_a + len(edit.text), h.logp,
                                  h.first, typed_upper)
                    placed_foreign = True
            else:
                if h.token == COMMA:
                    rebuilt = Hyp(rebuilt, COMMA, pos, pos + 1, h.logp, False)
                    pos += 1
                else:
                    if pos < len(self.O) and self.O[pos] == " ":
                        pos += 1
                    tok = render([h], self.start_certain).strip()
                    rebuilt = Hyp(rebuilt, tok, pos, pos + len(tok), h.logp, h.first, h.typed_upper)
                    pos += len(tok)
        survivors = []
        if own:
            for st in self.beam:
                if self._region_render(st[1], edit.o_a, edit.o_b, edit.comma) == edit.text:
                    score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
                    is_own = rebuilt
                    # A comma right behind the edit belongs to this reading and stays with it
                    # ("weiss nciht ob er kommt" -> "weiss nicht, ob er kommt"). The comma is
                    # created when a word is closed at the space (`_close`); but all survivors used
                    # to get the chain of the BEST reading here - without a comma. Behind every
                    # corrected word no comma was possible any more.
                    if (_COMMA_SURVIVES and not edit.comma and hyp.token == COMMA and hyp.parent is not None
                            and hyp.o_start == hyp.o_end == edit.o_b
                            and not (rebuilt.token == COMMA and rebuilt.o_start == edit.o_b + delta)):
                        is_own = Hyp(rebuilt, COMMA, edit.o_b + delta, edit.o_b + delta,
                                    rebuilt.logp + (hyp.logp - hyp.parent.logp), False)
                    survivors.append((score, is_own, node, o_start + delta, -2, 0.0, logp, cm, acc))
        if not survivors:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = best
            if o_start >= edit.o_b:
                survivors = [(score, rebuilt, node, o_start + delta, -2, 0.0, logp, cm, acc)]
            else:
                survivors = self._seeds(rebuilt, edit.o_a + len(edit.text))
        self.beam = survivors
        self.o_fixed = max(edit.o_a + len(edit.text), prev_fixed)
        del self.history[edit.o_a + 1:]
        self._snapshot()
        self.current = None

    def fix_all(self) -> None:
        """Commit all completed spans (sentence end, undo)."""
        best = self.best_state()
        last = best[1]
        if last.token is not None:
            self._fix_upto(last.o_end, best)

    # ----------------------------------------------------------- Suggestion

    def _mixed_lp(self, prev: str, form: str, prev2: Optional[str] = None) -> float:
        """log P(form | prev), mixed with the model "the words of this text"
        (recent.py). The corpus knows how frequent a word is in the language; the
        current text knows what it is about right now.
        """
        lp = self.lm.logp_next(prev, form, prev2)
        if self.recent is None:
            return lp
        pl = self.recent.p_local(form)
        if pl <= 0.0:
            return lp
        lam = self.recent.lam
        return _lse(lp + math.log(1.0 - lam), math.log(lam * pl))

    def suggest(self, min_prefix: int = 3) -> Optional[Suggestion]:
        self.last_scored: dict[str, tuple[float, float]] = {}
        text = self.context_prefix + self.text
        cur = self.cur
        beam = sorted(self.beam, key=lambda s: -s[0])[:8]
        cands: dict[str, float] = {}
        finished: Optional[float] = None
        typed_by_form: dict[str, str] = {}
        ctx: Optional[tuple[str, str]] = None     # (prev, prev2) of the best hypothesis
        for st in beam:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            typed = "".join(self.O[o_start:cur])
            # A hypothesis can read a deliberately typed space as a compound written
            # apart. That is useful for correction but not a usable word suggestion:
            # otherwise "Morgenzum" would appear for "morgen z..." after the first letter
            # of the new word. Only correction at a word boundary may decide such merges.
            if not typed or " " in typed or not (typed[-1].isalpha()
                                                  or typed[-1] in APOSTROPHES):
                continue
            if node == OOV:
                finished = _lse_open(finished, score)
                # The "unknown word" path also gets a suggestion if the current text provides
                # one - that is the case only Notepad++ solves: a project or proper name that
                # no word list knows.
                if self.recent is not None:
                    prev, prev2 = hyp.lm_prev(), hyp.lm_prev2()
                    typed_upper = typed[:1].isupper()
                    uncertain = self._sentence_start(hyp) and not self.start_certain
                    base = hyp.logp + logp
                    for f in self.recent.forms_with_prefix(typed.lower()):
                        s = (base + self._mixed_lp(prev, f, prev2)
                             + self.ch.log_case(f[:1].isupper(), typed_upper, uncertain))
                        cands[f] = _lse_open(cands.get(f), s)
                        typed_by_form.setdefault(f, typed)
                continue
            base = hyp.logp + logp
            forms = self.lex.node_forms(node)
            if acc is not None:
                # compound word: completion of the last part
                if forms:
                    finished = _lse_open(finished, score)
                if node < SUFFIX_BASE:
                    for _, form in self.lex.node_best(node):
                        full = acc + form.lower()
                        if not self.lex.is_known(full):
                            continue
                        if len(full) <= len(typed.replace(" ", "")):
                            continue
                        s = base + self.lm.log_join_end + self.lm.logp_part(form, head=False)
                        cands[full] = _lse_open(cands.get(full), s)
                        typed_by_form.setdefault(full, typed)
                continue
            prev, prev2 = hyp.lm_prev(), hyp.lm_prev2()
            if ctx is None:
                ctx = (prev, prev2)
            typed_upper = typed[:1].isupper()
            first = self._sentence_start(hyp)
            uncertain_first = first and not self.start_certain
            if forms:
                for form, _ in forms:
                    finished = _lse_open(finished, base + self._mixed_lp(prev, form, prev2)
                                          + self.ch.log_case(form[:1].isupper(), typed_upper, uncertain_first))
            # Candidates: the best words in the subtree (unigram) and the followers of the
            # previous word with this prefix (bigram) - "vielen da" finds "Dank" only
            # through the context.
            cand_forms = [f for _, f in self.lex.node_top(node, self.suggest_width)]
            typed_low = typed.lower()
            if self.grammar is not None:
                # Limited: since the built paradigms, grammar knows dozens of forms for every
                # prefix. More than the most frequent ones bring no better first suggestion,
                # but each candidate costs a grammar and a lexicon query.
                for f in self.grammar.completions(text[:-len(typed)], typed_low)[:GRAMMAR_LIMIT]:
                    if f not in cand_forms:
                        cand_forms.append(f)
            if self.recent is not None:
                # Notepad++ completes from the open document. Otherwise a word the word list
                # does not know has no chance.
                for f in self.recent.forms_with_prefix(typed_low):
                    if f not in cand_forms:
                        cand_forms.append(f)
            # Real followers from the sentence corpus (one and two words of context): this
            # brings a word into the list that fits the sentence even if it is not among
            # the three most frequent for the prefix.
            for f in list(self.lm.followers(prev)) + list(self.lm.next_words(prev, prev2)):
                if f.lower().startswith(typed_low) and f not in cand_forms:
                    cand_forms.append(f)
                    # The casing in the corpus is not the decision: after "freundlichen" it has
                    # "grüßen", while the greeting is meant. Let both forms compete; the case model
                    # (log_case) decides.
                    variant = (f[:1].upper() + f[1:]) if f[:1].islower() else (f[:1].lower() + f[1:])
                    if variant != f and self.lex.is_known(variant) and variant not in cand_forms:
                        cand_forms.append(variant)
            for form in cand_forms:
                if len(form) <= len(typed) or not is_word_form(form):
                    continue
                word_lp = self._mixed_lp(prev, form, prev2)
                if self.grammar is not None:
                    word_lp = max(word_lp, self.grammar.generated_logp(form))
                    context = text[:-len(typed)]
                    kind, _ = self.grammar.expectation(context)
                    if kind in {"finite", "infinitive"} and self.grammar.factor(context, form) >= 1.0:
                        word_lp = max(word_lp, self.lex.logp_key(form) - math.log(2.0))
                s = (base + word_lp
                     + self.ch.log_case(form[:1].isupper(), typed_upper, uncertain_first))
                cands[form] = _lse_open(cands.get(form), s)
                typed_by_form.setdefault(form, typed)
        withdrawn: list[float] = []
        if self.grammar is not None:
            exact_verbs = {
                (text[:-len(typed_by_form[form])], typed_by_form[form].lower())
                for form in cands
                if form.startswith(typed_by_form[form].lower())
                and form in self.grammar.forms
                and self.grammar.expectation(text[:-len(typed_by_form[form])])[0] in {"finite", "infinitive"}
                and self.grammar.factor(text[:-len(typed_by_form[form])], form) >= 1.0}
            # Another form of the same paradigm gets the score of the existing one,
            # converted by the ratio of their unigrams.
            #
            # The ratio needs TWO real probabilities. `logp_key` returns the placeholder
            # LOG_ZERO (-60) for a word the word list does not have - exactly the built
            # verb forms (`build_paradigms.py`): "needled" is in the grammar but not in the
            # word list. A plain `logp_key(alt) - logp_key(form)` then turned the ratio
            # into an addition of 60:
            #
            #     'needled' -> 'needle':  -19.602 + (-11.599) - (-60.000) = +28.799
            #
            # A POSITIVE logarithm - no probability any more. The value became the whole
            # normalising mass (logZ = 29.5), so "needle" got p = 1.00 and every right word
            # p = 0.00: "I need" suggested "needle", "the door" -> "doors", "your" ->
            # "yourself", each with full confidence. In English that was almost half of all
            # wrong suggestions (33 of 74 with p >= 0.90).
            #
            # The fix: if the word list lacks one of the two forms, its unigram is replaced
            # by the probability the model really gives unknown words (`lm.logp_oov`, i.e.
            # the character model) - not by the placeholder for "does not exist".
            #
            # A second bound "no candidate above `_mass()`" seems obvious but is wrong:
            # score and beam mass are not on the same scale. A finished reading uses
            # `_mixed_lp` (probability in sentence context), the mass uses the subtree mass
            # of the prefix; `finished` for "need" was -12.87 and `_mass()` -13.40, so the
            # good reading was ABOVE the mass. With the cap, right suggestions disappeared
            # ("die Fra" -> Frage, "er mach" -> macht). The replacement value alone is
            # enough.
            def _unigram(word: str) -> float:
                """The number this word was SCORED with above.

                The denominator of the ratio must be the same quantity as the numerator in
                `score`, otherwise the difference is no conversion but a gift. Above,

                    word_lp = max(_mixed_lp, grammar.generated_logp(form))

                and for a built form unknown to the word list that is `generated_logp`
                (lemma minus 1.1) - NOT `logp_oov`. With `logp_oov` in the denominator:

                    'frenzying' scored with -13.833 (generated_logp),
                                denominator -26.066 (logp_oov)
                    -> 'frenzied' = score + 12.07, i.e. a factor of 175,000

                "that is fre|" then offered **frenzied** (877 occurrences) over "free"
                (258,969 occurrences) with p = 0.73 against p = 0.002. The same class hit "is
                sti" -> sticking, "the fil" -> film, "the fol" -> following. English is hit
                harder than German: `build_paradigms.py` builds four forms for every English
                lemma, and the short everyday words stand next to them as lemmas with high
                counts.
                """
                lp = self.lex.logp_key(word)
                if lp > LOG_ZERO:
                    return lp
                if self.grammar is not None:
                    gen = self.grammar.generated_logp(word)
                    if gen > LOG_ZERO:
                        return gen
                return self.lm.logp_oov(word)

            for form, score in list(cands.items()):
                typed = typed_by_form[form]
                before = text[:-len(typed)]
                for alt in self.grammar.alternatives(before, form):
                    if len(alt) > len(typed) and alt.lower().startswith(typed.lower()):
                        alt_score = score + _unigram(alt) - _unigram(form)
                        if self.lex.is_known(alt) and alt_score > cands.get(alt, float("-inf")):
                            cands[alt] = alt_score
                            typed_by_form[alt] = typed
            # Once instead of per candidate: with 8,000 built verb paradigms this check ran
            # millions of times (p99 27 ms per key).
            has_capital_form = any(f[:1].isupper() for f in cands)
            # Agreement in the noun phrase ("einen großen Fortschritt", not
            # "Fortschritte"). What is taken from a form also leaves the denominator: the
            # mass belonged to the same prefix, and otherwise the fitting form would stay
            # below the display threshold.
            fits = getattr(self.grammar, "nominal_fit", None)
            for form in cands:
                typed = typed_by_form[form]
                cands[form] += math.log(self.grammar.factor(text[:-len(typed)], form))
                if fits is not None:
                    fit = fits(text[:-len(typed)], form)
                    if fit < 1.0:
                        withdrawn.append(cands[form] + math.log(1.0 - fit))
                        cands[form] += math.log(fit)
                if ((text[:-len(typed)], typed.lower()) in exact_verbs
                        and (not form.startswith(typed.lower()) or form not in self.grammar.forms)):
                    cands[form] += math.log(0.03)
                # Inside a sentence, an explicitly capitalised prefix is
                # evidence for a noun/name. Cooccurrence data must not turn
                # "morgen Zei..." into a lowercase verb such as "zeigen".
                if (typed[:1].isupper() and form[:1].islower()
                        and text[:-len(typed)].strip()
                        and has_capital_form):
                    # The capitalised alternative used to have to start with the typed text. For
                    # "mit freundlichen Grüsse|" it only exists through the bigram ("Grüßen"), and
                    # the sentence ended in "grüßen".
                    cands[form] += math.log(0.03)
        if not cands:
            self.current = None
            return None
        # The normalisation must include the mass of the thousands of continuations
        # that are not listed individually. `node_best` deliberately returns only three
        # candidates; normalising over those three alone made an arbitrary leader for
        # prefixes like "sch" look like a suggestion with probability 1. The beam mass
        # contains the full subtree mass of every open prefix.
        explicit = finished
        for v in cands.values():
            explicit = _lse_open(explicit, v)
        # Denominator: the full beam mass. Using only the subtree of the typed prefix
        # raised the number of suggestions but made some overconfident (p = 1.00 for
        # "Zeit" -> "Zeiten") and cost 3 points of accuracy (benchmark h: 64.5 % ->
        # 61.6 %). More suggestions come instead from the display threshold, whose
        # meaning is clear (show_cost).
        logZ = max(self._mass(), explicit)
        if withdrawn:
            rest = 1.0 - sum(math.exp(v - logZ) for v in withdrawn)
            logZ = max(explicit, logZ + math.log(max(rest, 1e-9)))
        if ctx is not None and getattr(self.lm, "has_ngrams", False):
            # The beam mass knows no sentence context, the candidates do. Continuations not
            # listed individually therefore get the same back-off factor in the denominator
            # as an unseen word in the numerator (lm.backoff_weight); the listed ones are in
            # it with their context value.
            lam = self.lm.backoff_weight(*ctx)
            if lam < 1.0:
                logZ = max(explicit, _lse(explicit, math.log(max(lam, 1e-9)) + logZ))
        if self.grammar is not None and cands:
            sample_typed = next(iter(typed_by_form.values()))
            kind, _ = self.grammar.expectation(text[:-len(sample_typed)])
            if kind in {"finite", "infinitive"}:
                # The unconditional trie mass includes incompatible persons
                # and nominal forms; retain a residual for unknown analyses.
                logZ = max(explicit, logZ + math.log(0.05))
        best_form, best_val, best_p = None, -1.0, -1.0
        scored: dict[str, tuple[float, float]] = {}
        # Two casings of the same word are not two bets but one. Which one is meant is
        # decided by probability - not by the number of saved keystrokes.
        #
        # Reproduced on "i think unfortu": `unfortunately` had p = 0.65,
        # `Unfortunately` p = 0.05 - and still the capitalised form was offered. The
        # reason is the saving one line below: replacing the typed text as well earns
        # two extra keystrokes (Backspace and retyping). At the end of the word the
        # saving of the MATCHING form drops to zero while the differing one keeps two -
        # and because the display threshold `p * r >= show_cost` comes before the rank
        # comparison, it effectively made the choice. Exactly what the comment below
        # says it must not do.
        #
        # The threshold stays; it has its purpose. But casings of the same word no
        # longer compete: per word form the most probable one enters. At sentence start
        # that is still the capitalised one ("unfortunate" alone: p 0.51 against 0.27).
        best_casing: dict[str, tuple[float, str]] = {}
        for form, points in cands.items():
            if len(typed_by_form[form]) < min_prefix:
                continue
            key = form.lower()
            present = best_casing.get(key)
            if present is None or points > present[0]:
                best_casing[key] = (points, form)
        # The order is the insertion order of `cands`, on purpose: the comparison below
        # is `p > best_p`, so with EQUAL probability the candidate seen first wins - and
        # insertion follows `node_top`, i.e. descending probability, then grammar and
        # corpus followers.
        #
        # Breaking ties by length instead ("Sidebar" before "Sidebars", the shorter
        # word being the cheaper bet) costs **a whole point** (first suggestion correct
        # de 67.93 -> 66.92) because it replaces a content-based order by a formal one.
        # The case that raised the suspicion ("die sideb" -> Sidebars) was not a tie
        # but the display threshold: Sidebar reached 0.4985 and Sidebars 0.66.
        for form, s in cands.items():
            typed = typed_by_form[form]
            if len(typed) < min_prefix:
                continue
            p = math.exp(s - logZ)
            # Expected saving in keystrokes: the missing characters minus the Tab key
            # itself; if the suggestion also replaces the typed text (different casing), it
            # additionally saves Backspace and retyping.
            r = len(form) - len(typed) - 1 + (2 if form[:len(typed)] != typed else 0)
            if self.grammar is not None and self.grammar.factor(text[:-len(typed)], form) < 0.01:
                continue
            scored[form] = (p, p * r)
            # Rank by likelihood, using saved keystrokes only as the display
            # threshold. Otherwise long nouns win merely because they are long.
            if best_casing.get(form.lower(), (0.0, form))[1] != form:
                continue      # the losing casing of the same word
            if p * r >= self.show_cost and p >= self.min_p and p > best_p:
                best_form, best_val, best_p = form, p * r, p
        # Prefix memory (VS Code `recentlyUsedByPrefix`): the word last confirmed for
        # exactly this prefix is preselected again - but only if it lies in the best
        # score group. Whoever wrote "krank" once does not get "Krankenhaus" again for
        # "kra".
        if self.recent is not None and best_form is not None:
            sample = next(iter(typed_by_form.values()), "")
            remembered = self.recent.pick(sample) if sample else None
            if remembered is not None and remembered in scored and remembered != best_form:
                p_rem, v_rem = scored[remembered]
                if (p_rem >= best_p * MEMORY_TOLERANCE and v_rem >= self.show_cost
                        and p_rem >= self.min_p):
                    best_form, best_val, best_p = remembered, v_rem, p_rem
        # A standing suggestion stays as long as the typed text still matches it:
        # keeping it costs no attention, switching does.
        #
        # That also holds when the saving has dropped to zero. At the second-to-last
        # letter that is the normal case: "erfolgreic" -> "erfolgreich" saves nothing
        # after the Tab key (one character minus Tab = 0), but with p = 0.48 it is
        # exactly the word being typed. "er mach" -> "macht" has p = 0.98 and also a
        # saving of 0. If the suggestion vanished there, it would always flicker away
        # at the end of the word.
        #
        # What it must NOT do is hold out against a more probable candidate. Keeping it
        # whenever `p_cur >= best_p * 0.8`, without checking whether it is still the
        # best reading, offered **Notepad** (p = 0.054) for "Die notc" while **Notch**
        # had p = 0.090 - Notepad had been the suggestion for "Die not" and stayed only
        # because of that.
        #
        # So the bound is not the saving but the rank: the standing suggestion stays as
        # long as it is the most probable reading.
        cur_form = self.current.form if self.current is not None else None
        if cur_form is not None and cur_form in scored and scored[cur_form][0] >= self.min_p:
            p_cur, v_cur = scored[cur_form]
            if best_form is not None:
                if p_cur >= best_p * 0.8:
                    best_form, best_val = cur_form, max(v_cur, self.show_cost)
            elif p_cur >= max(p for p, _ in scored.values()):
                best_form, best_val = cur_form, self.show_cost
        # Measurement hook: the complete scored candidate list of this moment. Only for
        # eval/ - the engine does not read it.
        self.last_scored = scored
        if best_form is None or best_val < self.show_cost:
            self.current = None
            return None
        chosen = best_form
        typed = typed_by_form[chosen]
        p_used = scored[chosen][0]
        if self.safe_prefix and best_p < SAFE_FULL_P:
            group = [f for f, (p, _) in scored.items()
                     if p >= best_p * SAFE_GROUP and f.lower().startswith(typed.lower())]
            if len(group) > 1:
                low = min(len(f) for f in group)
                n = len(typed)
                while n < low and len({f[n].lower() for f in group}) == 1:
                    n += 1
                if n <= len(typed):
                    self.current = None
                    return None
                if n < len(chosen):
                    chosen = chosen[:n]
                    # The common prefix applies to the whole group: its probability is their sum.
                    p_used = min(1.0, sum(scored[f][0] for f in group))
        form = chosen
        best_hyp = beam[0][1]
        if self._sentence_start(best_hyp) and self.start_certain and form[:1].islower():
            form = form[:1].upper() + form[1:]
        replaces = form[:len(typed)] != typed
        sug = Suggestion(form, typed, form[len(typed):], replaces, p_used)
        self.current = sug
        return sug

    def suggest_next(self) -> Optional[Suggestion]:
        """After a word end: the next word, if the previous one almost determines it
        ("zur" -> "Verfügung", "herzlichen" -> "Dank"). The same computation as for
        completions, without a typed prefix: the expected saving P(w | previous word)
        times (length minus Tab) must clearly exceed the cost, because without a
        prefix the distraction is larger.
        """
        self.current = None
        # Without real adjacency counts the system rather stays silent than guesses
        # (33 % hits with co-occurrence data).
        ngramme = getattr(self.lm, "has_ngrams", False)
        if getattr(self.lm, "bigram_kind", "cooccurrence") != "adjacency" and not ngramme:
            return None
        best = self.best_state()
        hyp: Hyp = best[1]
        if hyp.token is None or not self._is_word(hyp) or best[3] < self.cur:
            return None
        if ngramme:
            followers = self.lm.next_words(hyp.lm_prev(), hyp.lm_prev2())
        else:
            followers = self.lm.followers(hyp.token)
        if len(followers) < NEXT_WORD_MIN_FOLLOWERS:
            return None
        stored = sum(followers.values())
        compatible = {form: p for form, p in followers.items()
                      if self.grammar is None or self.grammar.factor(self.context_prefix + self.text, form) >= 0.01}
        if not compatible:
            return None
        form, p = max(compatible.items(), key=lambda kv: kv[1])
        share = p / stored if stored > 0 else 0.0
        value = p * (len(form) - 1)
        if not is_word_form(form) or value < NEXT_WORD_VALUE or share < NEXT_WORD_SHARE:
            return None
        sug = Suggestion(form, "", form, False, p)
        self.current = sug
        return sug

    def take_observations(self) -> list[tuple[str, float]]:
        out = self.observed
        self.observed = []
        return out

    # ------------------------------------------------------------- Diagnose

    def dump(self, top: int = 12) -> str:
        """The best states with sentence hypothesis, channel score and total."""
        logZ = self._mass()
        lines = [f"O={self.text!r} fixed={self.o_fixed}"]
        for st in sorted(self.beam, key=lambda s: -s[0])[:top]:
            score, hyp, node, o_start, pnode, plogp, logp, cm, acc = st
            chain = render(hyp.chain(0), self.start_certain, self.O)
            partial = "".join(self.O[o_start:])
            where = "OOV" if node == OOV else ("P" if node >= PERSONAL_BASE else
                                              ("S" if node >= SUFFIX_BASE else str(node)))
            lines.append(f"  {math.exp(score - logZ):6.3f} score={score:8.2f} hyp={hyp.logp:8.2f} "
                         f"chan={logp:6.2f} cm={cm:6.2f} node={where:>6} acc={acc!r:12} | {chain!r} + {partial!r}")
        return "\n".join(lines)


def _inner_case_only(typed: str, target: str) -> bool:
    """Do the texts differ only in the casing inside a word (iPhone)?"""
    if typed.lower() != target.lower():
        return False
    for a, b in zip(typed.split(" "), target.split(" ")):
        if a[:1] != b[:1]:
            return False
    return True


def _brand_form_of(lex, word: str) -> Optional[str]:
    """The casing of a name from the word list, else None.

    The same condition as `core._brand_form`: the most frequent casing changes
    from lower to upper inside the word. The word list also contains Caps Lock
    noise ("FIrst"), so not every inner capital counts, only that of the MOST
    FREQUENT form.
    """
    if len(word) < 4:
        return None
    forms = lex.forms_of(word)
    if not forms:
        return None
    form = max(forms, key=lambda f: f[1])[0]
    return form if has_inner_capital(form) else None


def _abbreviation_form_of(lex, word: str) -> Optional[str]:
    """The abbreviation the word list has for this word - else None.

    "cpu" used to become "cup". That was a data error, not a logic error - the
    corpus (news, subtitles) has technical abbreviations in **lowercase**:

        cpu 1424, CPU missing   ->  "die cpu ist heiss" became "die Cup ist heiss"
        gpu 1933, GPU missing   ->  stays lowercase
        pdf 1221, PDF missing   ->  stays lowercase
        WLAN 4429, wlan missing ->  "mein wlan" became "mein plan"

    Where both casings are listed and the capitalised one dominates, it always
    worked (url 407 / URL 2000, api 814 / API 2000).

    The same rule as `_brand_form_of`, only for the other kind of word whose
    casing lives in the word - and with its own length bound: a brand name under
    four characters is unlikely, an abbreviation under four characters is the
    norm ("KI", "UI", "CPU").

    Decided on the MOST FREQUENT form, exactly like brand names: if the list has
    the word mostly in lowercase, it stays lowercase.
    """
    if len(word) < 2:
        return None
    forms = lex.forms_of(word)
    if not forms:
        return None
    form = max(forms, key=lambda f: f[1])[0]
    return form if is_abbreviation(form) else None


def has_inner_capital(word: str) -> bool:
    """Does the word change from lower to upper case inside ("ChatGPT", "OpenAI",
    "macOS")?

    Then the casing is the identity of the word and not a consequence of its
    position in the sentence. The same condition as in `core._brand_form`.
    """
    return any(a.islower() and b.isupper() for a, b in zip(word, word[1:]))


def is_abbreviation(word: str) -> bool:
    """A word written entirely in capitals ("KI", "API", "URL").

    Here too the casing lives in the word, not in its position in the sentence -
    just without the change that `has_inner_capital` looks for.

    How narrow this is has been counted: `dict_de.tsv` has exactly six such words
    (KI, WLAN, API, URL, GIF, NPC), `dict_en.tsv` none. So these are
    abbreviations and nothing else.
    """
    return len(word) > 1 and word.isalpha() and word.isupper()


def has_own_casing(word: str) -> bool:
    """Does the casing belong to the WORD - or to its position in the sentence?

    "ich nutze ki" used to become **"ich nutze kI"**, "die api ist offen" a "die
    aPI": the engine correctly chose "KI" but then reset the first letter to the
    user's casing - a rule that is right for "haus" -> "Haus" and nonsense for an
    abbreviation. After "die ki" it went unnoticed because a capital is expected
    there anyway.

    Both cases say the same: if the casing lives in the word, it stays untouched.
    """
    return has_inner_capital(word) or is_abbreviation(word)


def _apply_case_of(typed: str, target: str) -> str:
    """Transfer the capitalisation of the word starts from `typed` to `target`.

    A word that carries its own casing is left untouched. Without this exception
    "chatgpt" became the hybrid "chatGPT" - neither what was typed nor a known
    spelling. The first letter of a brand name belongs to the name, not to the
    sentence position.

    The same exception applies to abbreviations: they have no lower-to-upper
    change that `has_inner_capital` could find, and so slipped through ("ich
    nutze kI", "die aPI"). See `has_own_casing`.
    """
    t_words = typed.split(" ")
    out = []
    for i, w in enumerate(target.split(" ")):
        source = t_words[i] if i < len(t_words) else t_words[-1]
        if has_own_casing(w):
            out.append(w)
            continue
        if source[:1].isupper() and w[:1].islower():
            w = w[:1].upper() + w[1:]
        elif source[:1].islower() and w[:1].isupper():
            w = w[:1].lower() + w[1:]
        out.append(w)
    return " ".join(out)


def _lse(a: float, b: float) -> float:
    if a < b:
        a, b = b, a
    if b <= LOG_ZERO:
        return a
    return a + math.log1p(math.exp(b - a))


def _lse_open(a: Optional[float], b: float) -> float:
    """Like `_lse`, but without the bound at LOG_ZERO. `None` = nothing yet.

    `_lse` treats everything below -60 as "impossible" and drops it. As a
    sentinel for "this word does not exist" that is right. For an accumulated
    SENTENCE probability it is wrong: it falls with every word, and after ten
    words every reading is below -60.

    Measured on a sentence of 43 characters ("Mora is the name of the app and I
    like Mora|"):

        cands {'moral': -60.0, 'morale': -60.0, 'morality': -60.0}
        logZ -60.0    ->   p = 1.00 for all three, sum 3.00

    The true scores were -63.5 and below; `_lse` lifted them all to the sentinel
    and erased every difference. The suggestion in a longer sentence was then
    arbitrary - and labelled with confidence 1.00. That was the source of the
    p = 1.00 in the wrong suggestions of the benchmark ('des' -> despite, 'fil' ->
    films, 'cop' -> company, 'pri' -> price, 'your' -> yourself: eight of twenty).

    `_mass()` works on the same absolute scale and was never clamped - so
    numerator and denominator were not on the same scale either.
    """
    if a is None:
        return b
    if a < b:
        a, b = b, a
    return a + math.log1p(math.exp(b - a))
