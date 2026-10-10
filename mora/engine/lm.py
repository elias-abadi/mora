"""The language model: P(next token | previous tokens), where tokens are word
forms (with their casing) and punctuation.

Layers:
  1. Word bigrams from bigrams_<lang>.tsv (Leipzig co-occurrence pairs),
     interpolated with the lexicon's unigrams. The interpolation weight is
     estimated on historical development text by build_lm.py and stored in lm_<lang>.json;
     only the fallback value lives here.
  2. Adjacency bigrams and trigrams from one million corpus sentences
     (ngram2/ngram3_<lang>.tsv), Witten-Bell smoothed over layer 1.
  3. Character model for unknown words (charmodel.py) times the OOV mass.
  4. Personal unigrams (soft counts, personal.py) with Witten-Bell weight.

Commas: the co-occurrence bigrams contain no punctuation. COMMA_PRIOR
therefore carries what a corpus would provide: after which words a comma
stands, which words practically only follow a comma, and after which words
no comma belongs. No Windows code.
"""
from __future__ import annotations

import json
import logging
from heapq import nlargest
import math
import os
from pathlib import Path
from typing import Optional

from mora.engine.charmodel import CharModel
from mora.engine.lexicon import LOG_ZERO, Lexicon

log = logging.getLogger(__name__)

BOS = "<s>"
COMMA = ","

# Words that open a subordinate clause and inside a sentence almost only
# follow a comma. Value: P(word follows an ordinary word WITHOUT comma)
# relative to its unigram - practically zero in the corpus, 0.02 as prior.
_SUBORDINATORS = {
    "dass": 0.01, "weil": 0.01, "obwohl": 0.01, "sodass": 0.01, "falls": 0.02,
    "sobald": 0.01, "bevor": 0.02, "nachdem": 0.01, "seitdem": 0.03, "solange": 0.03,
    "sofern": 0.02, "zumal": 0.02, "indem": 0.02, "sondern": 0.02, "wenn": 0.02,
    "ob": 0.02, "damit": 0.08, "während": 0.02,
    # Indirect question words and relative words. Less unambiguous than
    # conjunctions, but after a sentence has started they carry a strong comma
    # signal ("sagen, wann", "wissen, warum", "das, was").
    "wann": 0.002, "warum": 0.002, "wieso": 0.002, "weshalb": 0.002,
    "weswegen": 0.002, "wie": 0.002, "was": 0.002, "wer": 0.002,
    "wo": 0.002, "wohin": 0.002, "woher": 0.002, "welche": 0.002,
    "welcher": 0.002, "welches": 0.002, "welchen": 0.002, "welchem": 0.002,
    "als": 0.002, "bis": 0.08,
}
# No blanket block after words such as "nicht" or "erst": it suppressed
# correct commas in "glaube nicht, dass" and similar sentences. Only real
# coordination and fixed pairs are exceptions.
_NO_COMMA_AFTER = frozenset({"und", "oder", "sowie", "beziehungsweise", "bzw"})
_NO_COMMA_PAIRS = frozenset({
    ("so", "dass"), ("ohne", "dass"), ("statt", "dass"), ("anstatt", "dass"),
    ("auch", "wenn"), ("selbst", "wenn"), ("nur", "wenn"), ("erst", "wenn"),
    ("immer", "wenn"), ("gerade", "wenn"), ("kaum", "wenn"), ("als", "ob"),
    ("so", "wie"), ("ebenso", "wie"), ("genauso", "wie"), ("anders", "als"),
    ("mehr", "als"), ("weniger", "als"), ("besser", "als"), ("schlechter", "als"),
    ("auf", "dass"),
})
# P(word | comma) for frequent continuations after a comma; the rest via unigram.
_AFTER_COMMA = {
    "dass": 0.07, "weil": 0.03, "wenn": 0.03, "ob": 0.015, "obwohl": 0.008, "damit": 0.01,
    "die": 0.04, "der": 0.03, "das": 0.025, "den": 0.01, "dem": 0.008, "aber": 0.04,
    "und": 0.03, "sondern": 0.01, "was": 0.01, "wie": 0.015, "um": 0.02, "wo": 0.005,
    "bevor": 0.005, "nachdem": 0.005, "sobald": 0.004, "falls": 0.004, "sodass": 0.004,
    "sofern": 0.002, "solange": 0.002, "indem": 0.003, "denn": 0.01, "doch": 0.01,
    "wann": 0.006, "warum": 0.006, "wieso": 0.003, "weshalb": 0.003,
    "wie": 0.012, "wer": 0.004, "welche": 0.004, "welcher": 0.003,
    "welches": 0.003, "als": 0.008, "bis": 0.005,
}
_AFTER_COMMA_REST = 1.0 - sum(_AFTER_COMMA.values())
# P(comma | previous word): base rate per word boundary. Measured in the
# corpus it is 0.046 (de) and 0.048 (en), i.e. one comma about every 21
# words; this prior is higher on purpose and acts together with the
# subordinator penalties above.
_COMMA_BASE = 0.08
# Smoothing of the casing context signal: this much "average" rate mass is
# added to every predecessor. It is negligible for predecessors with millions
# of occurrences and decisive for rare ones.
CASE_PRIOR = 20_000.0
# How many followers of a context enter the base mass of `_tail_factor`.
# Measured on 20 frequent contexts with the wide tables: 150 costs 0.33 ms per
# cold context, 50 only 0.10 ms, and the tail factor moves by at most 7 %
# ("und" 0.650 -> 0.604, "zu" 0.224 -> 0.217) - always towards the cautious
# side, because a smaller base mass lowers the factor.
TAIL_TOP = 50
# The signal is used in full: it is measured, not estimated. Only that allows
# the forgotten-Shift rate (channel.py, case_omit) to be set as high as it
# really is - the context separates "der grafikfehler" from "ich wollte dich
# fragen".
CASE_WEIGHT = 1.0


class LanguageModel:
    def __init__(self, lexicon: Lexicon, charmodel: CharModel, bigram_path: Optional[Path] = None,
                 params_path: Optional[Path] = None, tables: Optional[dict] = None) -> None:
        self.lex = lexicon
        self.cm = charmodel
        self.bigram_weight = 0.5          # fallback; build_lm.py estimates it
        self.oov_char_scale = 1.0
        self.p_compound = 0.5             # share of compounds among unknown words
        self.p_inflection = 0.06          # share of inflections of known words
        self.p_more = 0.18                # compound has a further part
        self.p_oov_upper = 0.5            # share of capitalised unknown words
        self.transcriptions: dict[str, str] = {}
        # "adjacency": real counts "word immediately follows word" from a sentence
        # corpus. "cooccurrence": Leipzig's significant neighbourhood pairs - they say
        # which words belong together, not which one follows immediately. That is not
        # enough to predict the next word without a prefix (33 % hits), but it is
        # enough to reorder a few candidates sharing a prefix.
        self.bigram_kind = "cooccurrence"
        self._bi: dict[str, tuple[float, dict[str, float]]] = {}
        # The same followers by lowercase key; see `_bi_lower`.
        self._bi_low: dict[str, dict[str, float]] = {}
        # Per predecessor: (mass of capitalised followers, total mass). Gives
        # P(next word capitalised | previous word) - in German the measured form of
        # the rule "a noun follows an article": after "die" 0.66, after "kein" 0.81,
        # after "ich" 0.00 (bigrams_de.tsv).
        self._case_after: dict[str, tuple[float, float]] = {}
        self.p_upper_base = 0.3
        self._case_cache: dict[tuple[str, bool], float] = {}
        self._heads: dict[str, float] = {}
        self._tails: dict[str, float] = {}
        self._heads_total = self._tails_total = 0.0
        # Real followers from a sentence corpus (build_ngrams.py): one and two words
        # of context, Witten-Bell smoothed over the model above. `ngram_beta` > 1
        # trusts the counts less; `ngram_correction` switches them off for correction
        # (the lattice) and keeps them for suggestions only.
        self.ngram_beta = 1.0
        # Lower bound of the back-off share: after an article it is tiny without it
        # ("the" 0.007, "die" 0.023), and then the news statistics alone pick the noun
        # ("die Unter" -> "Unternehmen"). Measured (eval/probe_context.py, 400
        # sentences): 0.3 is as good as 0 or slightly better for suggestions; 0.5
        # shows fewer and worse suggestions.
        self.ngram_floor = 0.3
        # Use the n-grams for correction too. They used to hurt: protection of
        # correct sentences dropped to about 97 % because an unseen word pair got only
        # the back-off share while the path through an inserted comma did not - so the
        # comma won. That came from three asymmetries, all fixed: comma paths without
        # corpus counts, "not listed" treated as "never seen", and the comma signal in
        # the base. Measured with them on: benchmark total 95.4 -> 96.5 %, protection
        # 100 % in both languages, autofill de 83.3 -> 90.0 %, en 75.0 -> 89.3 %.
        self.ngram_correction = True
        # The tables are pruned (build_ngrams.py: a limited number of followers per
        # context). "Not in the list" therefore does NOT mean "never seen in the
        # corpus": after "zu" 25 % of the mass is missing, after "und" 51 %. Without
        # this correction every word from the tail gets the full back-off share - a
        # factor of 0.09 on "zu beheben", which stopped "behebn" from being corrected.
        # With it, protection is back at 100 % in both languages.
        self.ngram_pruned_tail = True
        # The comma signal from _SUBORDINATORS lives in the base - and the n-gram
        # mixture washed it out as soon as the corpus had seen a pair even rarely
        # WITHOUT a comma: "wissen warum" scores -14.445 with the penalty, -8.742
        # mixed; of 6.2 nat of signal 0.5 remained. With this switch the penalty is
        # taken out before mixing and applied again afterwards: the corpus decides how
        # frequent the pair is, the comma rule stays untouched. Measured: harness i
        # 69.6 -> 73.2 %, no wrong commas.
        self.ngram_subordinators = True
        # From which count on a follower counts as seen at all. 1 means "every listed
        # follower counts".
        #
        # Needed because the tables can be built wider (--top2 3000 instead of 400).
        # Rare followers are then added exactly where the context is richest: after a
        # comma (N = 721184). For a token with a tiny base probability a count of 13
        # then claims 1.8e-5 - that raised a Windows path after "Der Pfad ist" by 21.7
        # nat and made the comma the cheap way into the well-covered context behind it.
        # A count below this bound falls into the tail (_tail_factor) instead of
        # counting as evidence.
        self.ngram_min_count = 20
        # Per order a list of (weight, name, table): one entry per corpus source.
        # Without ngrams_<lang>.json there is exactly one, and _ngram works with its
        # integer counts unchanged.
        # The comma tables. The defaults are the literals above - they are German and
        # used to apply to every language (their intersection with
        # "that/because/if/when/but/and" is empty, so English had no comma signal in
        # the lattice at all). If `commas_<lang>.json` exists, its MEASURED numbers
        # take their place (build_commas.py).
        self.comma_base = _COMMA_BASE
        self.subordinators = _SUBORDINATORS
        self.after_comma = _AFTER_COMMA
        self.after_comma_rest = _AFTER_COMMA_REST
        self._ng: dict[int, list[tuple[float, str, dict[str, object]]]] = {2: [], 3: []}
        self._ng_tail: dict[tuple[int, str], float] = {}
        self._ctx_cache: dict[tuple, tuple] = {}
        # The decoder requests the same next-word list several times while it
        # explores spellings and renders one input position.  A deliberately
        # tiny working set captures those adjacent repeats without becoming a
        # second long-lived language model.
        self._next_cache: dict[tuple[str, Optional[str], int], dict[str, float]] = {}
        self._ng_parsed: dict[tuple[int, str], Optional[tuple[float, float, dict[str, float]]]] = {}
        if params_path and params_path.exists():
            self._load_params(params_path)
        self._env_overrides()
        # `tables` are the same tables, already parsed (snapshot.py). The tuning
        # parameters above are NOT taken from them: they keep coming from
        # lm_<lang>.json and the environment, so that a stored snapshot never carries
        # an old setting.
        if tables is not None:
            self._load_tables(tables)
        else:
            if bigram_path and bigram_path.exists():
                self._load_bigrams(bigram_path)
                comp = bigram_path.with_name(bigram_path.name.replace("bigrams_", "compound_"))
                if comp.exists():
                    self._load_compounds(comp)
            if bigram_path is not None:
                self._load_ngram_sources(bigram_path)
        if bigram_path is not None:
            self._load_commas(bigram_path)
        self.has_ngrams = bool(self._ng[2])
        self._log_bw = math.log(self.bigram_weight)
        self._log_uw = math.log(1.0 - self.bigram_weight)
        # Transitions for unknown words built from known parts: together with the
        # character model they share the OOV mass.
        self.log_join_first = self._log_uw + self.lex.log_oov + math.log(self.p_compound)
        self.log_join_more = math.log(self.p_more)
        self.log_join_end = math.log(1.0 - self.p_more)
        self.log_inflect = self._log_uw + self.lex.log_oov + math.log(self.p_inflection)
        # The rest of the OOV mass belongs to the character model.
        self._log_oov_rest = math.log(max(1e-6, 1.0 - self.p_compound - self.p_inflection))
        self.personal_logp = None         # set by Engine (personal.py)
        self.personal_weight = 0.0
        self._cache: dict[tuple[str, str], float] = {}
        self._oov_cache: dict[str, float] = {}
        # `_compute` depends only on (prev, form), but `logp_next` also on prev2 and on
        # whether it is called for correction or suggestion. The same computation used
        # to run up to four times: 967,824 calls for 296,136 distinct pairs in one
        # benchmark run.
        self._compute_cache: dict[tuple[str, str], float] = {}

    # ------------------------------------------------------------- Snapshot

    def dump_tables(self) -> dict:
        """The loaded tables as plain built-in types.

        Data only, no tuning parameters. `_ng_tail`, `_ctx_cache`, `_ng_parsed`,
        `_cache` and `_oov_cache` are not part of it: they are query caches that
        fill themselves at runtime. The n-gram tables may already contain lazily
        parsed values; those are plain built-in types as well and can be stored just
        like their raw lines.

        The endings live in the lexicon (`lex.suffixes`) but belong here: they are
        filled from compound_<lang>.tsv, i.e. while loading the language model.
        """
        suffixes = [(form, lp) for form, lp in self.lex.suffixes.forms_all()]
        return {
            "bi": self._bi,
            "case_after": self._case_after,
            "p_upper_base": self.p_upper_base,
            "heads": self._heads,
            "tails": self._tails,
            "heads_total": self._heads_total,
            "tails_total": self._tails_total,
            "suffixes": suffixes,
            "ng": {level: [(g, name, tab) for g, name, tab in entries]
                   for level, entries in self._ng.items()},
        }

    def _load_tables(self, tables: dict) -> None:
        """Take over tables from `dump_tables`. Raises if anything is missing."""
        self._bi = tables["bi"]
        self._case_after = tables["case_after"]
        self.p_upper_base = float(tables["p_upper_base"])
        self._heads = tables["heads"]
        self._tails = tables["tails"]
        self._heads_total = float(tables["heads_total"])
        self._tails_total = float(tables["tails_total"])
        for form, lp in tables["suffixes"]:
            self.lex.suffixes.add(form, lp)
        self._ng = {int(level): [(float(g), name, tab) for g, name, tab in entries]
                    for level, entries in tables["ng"].items()}
        self._ng.setdefault(2, [])
        self._ng.setdefault(3, [])

    def _load_params(self, path: Path) -> None:
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        self.bigram_weight = float(data.get("bigram_weight", self.bigram_weight))
        self.oov_char_scale = float(data.get("oov_char_scale", self.oov_char_scale))
        self.p_compound = float(data.get("p_compound", self.p_compound))
        self.p_inflection = float(data.get("p_inflection", self.p_inflection))
        self.p_more = float(data.get("p_more", self.p_more))
        self.p_oov_upper = float(data.get("p_oov_upper", self.p_oov_upper))
        self.bigram_kind = str(data.get("bigram_kind", self.bigram_kind))
        self.ngram_beta = float(data.get("ngram_beta", self.ngram_beta))
        self.ngram_floor = float(data.get("ngram_floor", self.ngram_floor))
        self.ngram_correction = bool(data.get("ngram_correction", self.ngram_correction))
        self.ngram_pruned_tail = bool(data.get("ngram_pruned_tail", self.ngram_pruned_tail))
        self.ngram_subordinators = bool(data.get("ngram_subordinators", self.ngram_subordinators))
        self.ngram_min_count = int(data.get("ngram_min_count", self.ngram_min_count))
        tr = data.get("transcriptions")
        if isinstance(tr, dict):
            self.transcriptions = {str(k): str(v) for k, v in tr.items() if len(str(v)) == 2}

    def _env_overrides(self) -> None:
        """Switches for experiments, so that a measurement never has to edit a file:
        MORA_NGRAM_CORRECTION, MORA_NGRAM_PRUNED, MORA_NGRAM_SUB (1/0 each),
        MORA_NGRAM_FLOOR, MORA_NGRAM_BETA.
        They apply after the parameter files, i.e. also against lm_<lang>.json.
        """
        for name, attr in (("MORA_NGRAM_CORRECTION", "ngram_correction"),
                           ("MORA_NGRAM_PRUNED", "ngram_pruned_tail"),
                           ("MORA_NGRAM_SUB", "ngram_subordinators")):
            v = os.environ.get(name)
            if v is not None and v.strip() != "":
                setattr(self, attr, v.strip().lower() not in ("0", "aus", "off", "false", "nein"))
        v = os.environ.get("MORA_NGRAM_MIN_COUNT")
        if v:
            try:
                self.ngram_min_count = int(v)
            except ValueError:
                pass
        for name, attr in (("MORA_NGRAM_FLOOR", "ngram_floor"),
                           ("MORA_NGRAM_BETA", "ngram_beta")):
            v = os.environ.get(name)
            if v:
                try:
                    setattr(self, attr, float(v))
                except ValueError:
                    pass

    def log_case_after(self, prev: str, upper: bool) -> float:
        """How much more likely does the previous word make this casing? Ratio to the
        average, so that the casing is not counted twice: the unigram already
        contains it.
        """
        key = (prev, upper)
        v = self._case_cache.get(key)
        if v is not None:
            return v
        up, seen = self._case_after.get(prev.lower(), (0.0, 0.0))
        base = self.p_upper_base
        # Beta smoothing towards the average: rare predecessors say little.
        p = (up + CASE_PRIOR * base) / (seen + CASE_PRIOR)
        ratio = (p / base) if upper else ((1.0 - p) / (1.0 - base))
        v = CASE_WEIGHT * math.log(max(ratio, 1e-3))
        if len(self._case_cache) < 100_000:
            self._case_cache[key] = v
        return v

    def log_oov_case(self, upper: bool) -> float:
        """log P(spelling | unknown word)."""
        p = self.p_oov_upper if upper else 1.0 - self.p_oov_upper
        return math.log(max(p, 1e-3))

    def _load_compounds(self, path: Path) -> None:
        sfx: list[tuple[str, float]] = []
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                cells = line.rstrip("\n").split("\t")
                if len(cells) != 3:
                    continue
                try:
                    c = float(cells[2])
                except ValueError:
                    continue
                if cells[0] == "H":
                    self._heads[cells[1]] = c
                elif cells[0] == "T":
                    self._tails[cells[1]] = c
                elif cells[0] == "S":
                    sfx.append((cells[1], c))
        self._heads_total = sum(self._heads.values())
        self._tails_total = sum(self._tails.values())
        total = sum(c for _, c in sfx) or 1.0
        for s, c in sfx:
            self.lex.suffixes.add(s, math.log(c / total))

    def logp_part(self, form: str, head: bool) -> float:
        """log P(part | compound): count of the parts, smoothed with the unigram."""
        low = form.lower()
        table = self._heads if head else self._tails
        total = self._heads_total if head else self._tails_total
        # Fallback for unseen parts: the unigram distribution within nouns. Every
        # German noun can be part of a compound, even a name ("Passwortolaf"); a
        # function word like "wir" cannot. Smoothing uniformly over all words split
        # every unknown compound into two words (29 % split).
        alpha = 0.25
        p = (1.0 - alpha) * table.get(low, 0.0) / total if total else 0.0
        noun_lp = self.lex.noun_logp(low)
        if noun_lp is not None:
            p += alpha * math.exp(noun_lp) / self.lex.upper_mass
        else:
            p += alpha * 0.01 / max(1, len(self.lex))
        return math.log(p) if p > 0 else LOG_ZERO

    def _load_bigrams(self, path: Path) -> None:
        upper_mass = 0.0
        seen_mass = 0.0
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                cells = line.rstrip("\n").split("\t")
                if len(cells) < 4:
                    continue
                try:
                    total = float(cells[1])
                except ValueError:
                    continue
                if total <= 0:
                    continue
                followers: dict[str, float] = {}
                up = seen = 0.0
                for i in range(2, len(cells) - 1, 2):
                    try:
                        rate = float(cells[i + 1])
                    except ValueError:
                        continue
                    followers[cells[i]] = rate / total
                    if cells[i].isalpha():
                        seen += rate
                        if cells[i][:1].isupper():
                            up += rate
                if followers:
                    self._bi[cells[0]] = (total, followers)
                    self._case_after[cells[0]] = (up, seen)
                    upper_mass += up
                    seen_mass += seen
        self.p_upper_base = upper_mass / seen_mass if seen_mass else 0.3

    # ---------------------------------------------------------------- Unigramm

    def logp_unigram_form(self, form: str) -> float:
        """log P(word form) including the personal share; OOV via the character model."""
        lp = self.lex.logp_form(form)
        if lp is None:
            lp = self.logp_oov(form)
        if self.personal_logp is not None and self.personal_weight > 0:
            pl = self.personal_logp(form)
            if pl is not None:
                a = math.log(self.personal_weight) + pl
                b = math.log(1.0 - self.personal_weight) + lp
                m = max(a, b)
                return m + math.log(math.exp(a - m) + math.exp(b - m))
            lp += math.log(1.0 - self.personal_weight)
        return lp

    def logp_oov_prefix(self) -> float:
        """Marginal of an unknown word being typed, via the character model."""
        return self._log_uw + self.lex.log_oov + self._log_oov_rest

    def logp_oov(self, word: str) -> float:
        v = self._oov_cache.get(word)
        if v is None:
            v = self.lex.log_oov + self._log_oov_rest + self.oov_char_scale * self.cm.logp_word(word)
            if len(self._oov_cache) < 20_000:
                self._oov_cache[word] = v
        return v

    # ------------------------------------------------------------------ Bigramm

    def logp_next(self, prev: str, form: str, prev2: Optional[str] = None,
                  lattice: bool = False) -> float:
        """log P(form | prev2 prev). prev is a word form, BOS or COMMA; form is a word
        form or COMMA; prev2 the token before (or None).

        `lattice` separates the two uses. `ngram_min_count` only applies in the
        correction lattice: there a thinly attested follower decides whether
        written text is CHANGED, and a count of 13 in a million sentences does not
        carry that. For a suggestion it does - a wrong one costs nothing but a
        suggestion the user ignores. The same bound on both sides cost context
        suggestions de 32.18 -> 30.66 % and en next-word 39.95 -> 33.69 %.
        """
        key = (prev2, prev, form, lattice)
        v = self._cache.get(key)
        if v is not None:
            return v
        v = self._compute(prev, form)
        # The comma is a token of its own in the tables: there is the context "," and
        # the follower ",". It MUST be included, otherwise the path through an
        # inserted comma is the only one that escapes the back-off share of an unseen
        # word pair ("Es gibt, Brot und Butter"). Only after BOS does the old model
        # apply: ngram2 has no "<s>" row (with prev2 == BOS, ngram3 "<s> word" applies
        # anyway).
        if self.has_ngrams and prev != BOS and not (prev == COMMA and form == COMMA):
            sub = self._sub_log(prev, form) if self.ngram_subordinators else 0.0
            v = self._with_ngrams(prev, form, prev2, v - sub, lattice) + sub
        if len(self._cache) < 200_000:
            self._cache[key] = v
        return v

    def _sub_log(self, prev: str, form: str) -> float:
        """The part of `_compute` that is not frequency but rule: "a comma is missing
        before this word".

        Mirrors exactly the condition at the end of `_compute` - it only applies
        when predecessor and form are both words.
        """
        if prev == BOS or prev == COMMA or form == COMMA:
            return 0.0
        low, prev_low = form.lower(), prev.lower()
        sub = self.subordinators.get(low)
        if (sub is not None and prev_low not in _NO_COMMA_AFTER
                and (prev_low, low) not in _NO_COMMA_PAIRS):
            return math.log(sub)
        return 0.0

    def logp_lattice(self, prev: str, form: str, prev2: Optional[str] = None) -> float:
        """logp_next for the correction lattice - with or without n-grams (ngram_correction)."""
        if self.ngram_correction:
            return self.logp_next(prev, form, prev2, lattice=True)
        key = (None, prev, form, "gitter")
        v = self._cache.get(key)
        if v is None:
            v = self._compute(prev, form)
            if len(self._cache) < 200_000:
                self._cache[key] = v
        return v

    # ---------------------------------------------------------------- n-Gramme

    def _load_commas(self, bigram_path: Path) -> None:
        """The measured comma tables of this language, if they exist.

        `commas_<lang>.json` comes from `build_commas.py` and is based on the same
        n-gram tables `lm` loads anyway - the comma is a token there, so the numbers
        are already available.

        Measured against the hand-set values in the literals (German):

            dass     hand 0.010   measured 0.029
            sondern  hand 0.020   measured 0.001
            indem    hand 0.020   measured 0.033
            weil     hand 0.010   measured 0.123
            P(die | comma)   hand 0.040   measured 0.093

        Same order of magnitude, same ranking.

        **None of these files is shipped**, and that is the result of the
        measurement, not an omission:

            German, measured tables:  harness i 75.0 -> 71.4 %,
                                      benchmark correction 90.3 -> 89.4 %
            English, measured tables: no difference, number for number

        German commas are a rule, not a frequency - "weil" always takes a comma, and
        the measured 0.123 dilutes exactly what the hand value 0.01 correctly
        asserts. English commas are a matter of style, and the signal there lives in
        the rules (`english._comma_positions`), not in these tables.

        Whoever wants to tune this measures with `build_commas.py`, puts the file
        next to the data and needs no change here. If the file is missing or
        unreadable, the literals apply.
        """
        language = bigram_path.stem.replace("bigrams_", "")
        path = bigram_path.with_name(f"commas_{language}.json")
        if not path.exists():
            return
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            basis = float(data["basis"])
            without = {str(k): float(v) for k, v in data["ohne"].items()}
            follows = {str(k): float(v) for k, v in data["folgt"].items()}
        except Exception:
            log.debug("comma table %s is unreadable", path.name, exc_info=True)
            return
        if not (0.0 < basis < 0.5) or not without or not follows:
            return
        total_sum = sum(follows.values())
        if not (0.0 < total_sum < 1.0):
            return
        self.comma_base = basis
        self.subordinators = without
        self.after_comma = follows
        self.after_comma_rest = 1.0 - total_sum

    def _load_ngram_sources(self, bigram_path: Path) -> None:
        """Which corpus sources feed the sentence model.

        Without a description there is exactly one: the files ngram2_<lang>.tsv and
        ngram3_<lang>.tsv next to bigrams_<lang>.tsv. If ngrams_<lang>.json exists,
        it names the sources and their weights:

            {"sources": [{"name": "news", "weight": 1.0,
                          "file": "ngram{n}_de.tsv"},
                         {"name": "chat", "weight": 0.5}]}

        `file` is optional; `{n}` in it becomes 2 or 3. Without `file` the file is
        called ngram<n>_<lang>_<name>.tsv (as written by
        `build_ngrams.py --source <name>`). Missing files are skipped; a source with
        weight <= 0 stays out.

        Mixing happens at query time (`_ngram`), not at load time: the tables stay
        unparsed lines, and most contexts are never asked for in a session.
        """
        language = bigram_path.stem.replace("bigrams_", "")
        sources: list[tuple[float, str, Optional[str]]] = []
        description = bigram_path.with_name(f"ngrams_{language}.json")
        if description.exists():
            try:
                data = json.loads(description.read_text(encoding="utf-8"))
                for e in data.get("sources", []):
                    g = float(e.get("weight", 1.0))
                    if g > 0.0:
                        sources.append((g, str(e.get("name", "")), e.get("file")))
            except (OSError, ValueError, TypeError):
                sources = []
        if not sources:
            sources = [(1.0, "", None)]
        for level in (2, 3):
            for weight, name, file in sources:
                if file:
                    path = bigram_path.with_name(str(file).replace("{n}", str(level)))
                elif name:
                    path = bigram_path.with_name(f"ngram{level}_{language}_{name}.tsv")
                else:
                    path = bigram_path.with_name(f"ngram{level}_{language}.tsv")
                if not path.exists():
                    continue
                table: dict[str, object] = {}
                self._load_ngrams(path, table)
                if table:
                    self._ng[level].append((weight, name or path.stem, table))

    @staticmethod
    def _load_ngrams(path: Path, table: dict[str, str]) -> None:
        # Only context -> rest of the line; parsed on demand. That keeps load time and
        # memory small: most contexts are never asked for in a session.
        with path.open("r", encoding="utf-8") as f:
            for line in f:
                context, _, rest = line.rstrip("\n").partition("\t")
                if rest:
                    table[context] = rest

    @staticmethod
    def _parse_ngram(rest) -> Optional[tuple[float, float, dict[str, float]]]:
        if isinstance(rest, tuple) and len(rest) == 3 and isinstance(rest[2], dict):
            return rest
        v = None
        if isinstance(rest, str):
            cells = rest.split("\t")
            try:
                v = (int(cells[0]), int(cells[1]),
                     {cells[i]: int(cells[i + 1]) for i in range(2, len(cells) - 1, 2)})
            except ValueError:
                v = None
        return v

    def _source_ngram(self, table: dict[str, object], context: str):
        """Parse one source row once, replacing its raw string in-place.

        Previously `_ng_parsed` retained a second key and the parsed follower
        dictionary while the source table retained the raw tab-separated
        string.  A normal installation has exactly one source per n-gram
        level, so that duplicate cache reached tens of thousands of entries
        without adding information.  The table itself is already the lookup
        index; letting its value transition from raw to parsed keeps one key,
        frees the raw string and makes subsequent access a single lookup.
        """
        raw = table.get(context)
        parsed = self._parse_ngram(raw)
        if parsed is not None and raw is not parsed:
            table[context] = parsed
        return parsed

    def _ngram(self, n: int, context: str) -> Optional[tuple[float, float, dict[str, float]]]:
        """(N, T, followers) for this context, mixed over all corpus sources.

        With exactly one source of weight 1 these are its integer counts unchanged.
        With several, every source is first normalised by its own total and then
        mixed by weight - otherwise the corpus size alone would decide and the
        weight would have no effect. N is the largest participating total, so that
        the numbers stay in the range Witten-Bell smoothing expects; T is mixed by
        the same weights.
        """
        sources = self._ng[n]
        if len(sources) == 1 and sources[0][0] == 1.0:
            return self._source_ngram(sources[0][2], context)
        key = (n, context)
        if key in self._ng_parsed:
            return self._ng_parsed[key]
        hits = []
        for weight, _name, table in sources:
            e = self._source_ngram(table, context)
            if e is not None and e[0] > 0:
                hits.append((weight, e))
        if not hits:
            v = None
        elif len(hits) == 1 and hits[0][0] == 1.0:
            v = hits[0][1]
        else:
            total_sum = sum(g for g, _ in hits)
            n_ref = max(e[0] for _, e in hits)
            followers: dict[str, float] = {}
            t_eff = 0.0
            for weight, (n_i, t_i, f_i) in hits:
                share = weight / total_sum
                scale = share * n_ref / n_i
                t_eff += share * t_i
                for form, c in f_i.items():
                    followers[form] = followers.get(form, 0.0) + scale * c
            v = (float(n_ref), t_eff, followers)
        if len(self._ng_parsed) > 60_000:
            self._ng_parsed.clear()
        self._ng_parsed[key] = v
        return v

    def _context(self, prev: str, prev2: Optional[str]) -> tuple:
        """Everything that depends only on the context - once per context instead of
        once per form.

        The decoder asks for many forms in the same context: all nodes of a
        subtree, all endings, all casings. Rebuilding the trigram key for every
        single query (two .lower() and a concatenation) plus two lookups in
        `_ng_parsed` pushed the lattice from p99 7.3 to 13.4 ms, against a budget of
        8 ms.

        Returns per order (order, context key, entry, lambda).
        """
        key = (prev, prev2)
        v = self._ctx_cache.get(key)
        if v is not None:
            return v
        levels = []
        low = prev.lower()
        e2 = self._ngram(2, low)
        if e2 is not None:
            levels.append((2, low, e2, self._lam(e2[0], e2[1])))
        if prev2 is not None:
            k3 = prev2.lower() + " " + low
            e3 = self._ngram(3, k3)
            if e3 is not None:
                levels.append((3, k3, e3, self._lam(e3[0], e3[1])))
        v = tuple(levels)
        if len(self._ctx_cache) > 20_000:
            self._ctx_cache.clear()
        self._ctx_cache[key] = v
        return v

    def _lam(self, n: float, t: float) -> float:
        """Witten-Bell back-off share, bounded below by ngram_floor."""
        beta = self.ngram_beta
        return max(beta * t / (n + beta * t), self.ngram_floor)

    def _tail_factor(self, level: int, context: str, prev: str,
                     N: float, followers: dict[str, float]) -> float:
        """The share of its previous probability that a NOT listed follower keeps.

        The pruned mass R = N - sum(listed) belongs to the unlisted followers.
        Distributed by the previous model, one of them gets R/N divided by the base
        mass B of all unlisted ones, B = 1 - sum of the base probabilities of the
        listed ones.

        Capped at 1: missing from a pruned list must not make a word more likely.
        Otherwise a word that was really never seen in the corpus would get a bonus
        as well, and exactly this difference is what joins split compounds.
        """
        key = (level, context)
        v = self._ng_tail.get(key)
        if v is not None:
            return v
        # The base mass is summed over the TAIL_TOP most frequent followers only. The
        # list is sorted by count; what comes after it hardly contributes to the base
        # mass but costs a _compute call each. With the wide tables (3000 followers
        # per context instead of 400) latency rose from p50 1.84 to 2.72 ms and p99
        # 7.91 to 24.2 ms. The sum comes out slightly too small, B too large and the
        # tail factor too small - the error leans to the cautious side.
        S = float(sum(followers.values()))
        listed_mass = 0.0
        for i, f in enumerate(followers):
            if i >= TAIL_TOP:
                break
            listed_mass += math.exp(self._compute(prev, f))
        R = N - S
        B = 1.0 - listed_mass
        v = 1.0 if R <= 0 or B < 0.05 else min(1.0, (R / N) / B)
        if len(self._ng_tail) > 60_000:
            self._ng_tail.clear()
        self._ng_tail[key] = v
        return v

    def _with_ngrams(self, prev: str, form: str, prev2: Optional[str], base: float,
                    lattice: bool = False) -> float:
        """P = (1 - lambda) * c/N + lambda * P_shorter; pairs then triples (Witten-Bell)."""
        p = math.exp(base)
        for level, context, (n, t, followers), lam in self._context(prev, prev2):
            c = followers.get(form, 0)
            if lattice and c < self.ngram_min_count:
                c = 0            # too thinly attested to change text
            if c:
                p = (1.0 - lam) * c / n + lam * p
            elif self.ngram_pruned_tail:
                # Not listed is not unseen: the cut-off mass belongs to this word too.
                p *= (1.0 - lam) * self._tail_factor(level, context, prev, n, followers) + lam
            else:
                p = lam * p
        return math.log(p) if p > 0.0 else LOG_ZERO

    def backoff_weight(self, prev: str, prev2: Optional[str] = None) -> float:
        """The share of its previous probability that a word NEVER seen in this context
        keeps (product of the Witten-Bell weights).

        A suggestion is normalised against the mass of all open word starts, which
        knows no context. Without this factor in the denominator all suggestion
        probabilities dropped to about a tenth and fell below the display threshold
        ("die Unterl" -> Unterlagen 0.22 without n-grams, 0.02 with).
        """
        # After a comma too: logp_next includes the comma contexts, so the denominator
        # must know the same factor.
        if not self.has_ngrams or prev == BOS:
            return 1.0
        lam = 1.0
        for level, context, e, l in self._context(prev, prev2):
            if self.ngram_pruned_tail:
                # The same expression as _with_ngrams, otherwise numerator and denominator of
                # a suggestion drift apart again.
                l = (1.0 - l) * self._tail_factor(level, context, prev, e[0], e[2]) + l
            lam *= l
        return lam

    def next_words(self, prev: str, prev2: Optional[str] = None, top: int = 40) -> dict[str, float]:
        """The most frequent immediate followers with P(form | prev2 prev).
        Empty without n-gram tables and after sentence start or comma.
        """
        if not self.has_ngrams or prev in (BOS, COMMA):
            return {}
        cache_key = (prev, prev2, top)
        cached = self._next_cache.get(cache_key)
        if cached is not None:
            return cached
        count_: dict[str, int] = {}
        prev_low = prev.lower()
        e2 = self._ngram(2, prev_low)
        e3 = self._ngram(3, prev2.lower() + " " + prev_low) if prev2 is not None else None
        for e, weight in ((e2, 1), (e3, 1000)):
            if e is not None:
                for form, c in e[2].items():
                    if form != COMMA:
                        count_[form] = count_.get(form, 0) + weight * c
        if len(count_) <= top:
            best = sorted(count_, key=count_.get, reverse=True)
        else:
            best = nlargest(top, count_, key=count_.get)
        result = {f: math.exp(self.logp_next(prev, f, prev2)) for f in best}
        if len(self._next_cache) >= 256:
            self._next_cache.clear()
        self._next_cache[cache_key] = result
        return result

    def _compute(self, prev: str, form: str) -> float:
        """log P(form | prev) without n-grams - cached because pure.

        The caller `logp_next` caches its result under (prev2, prev, form,
        lattice); this computation knows neither prev2 nor `lattice` and used to run
        several times for the same word pair.
        """
        key = (prev, form)
        v = self._compute_cache.get(key)
        if v is None:
            v = self._compute_raw(prev, form)
            if len(self._compute_cache) < 200_000:
                self._compute_cache[key] = v
        return v

    def _compute_raw(self, prev: str, form: str) -> float:
        if form == COMMA:
            if prev == BOS or prev == COMMA:
                return LOG_ZERO
            return math.log(self.comma_base)
        low = form.lower()
        uni = self.logp_unigram_form(form)
        if prev == COMMA:
            p = self.after_comma.get(low)
            if p is not None:
                # distribute the share over the word's casings
                return math.log(p) + self._share_of_form(form)
            return math.log(self.after_comma_rest) + uni
        if prev == BOS:
            return uni
        prev_low = prev.lower()
        entry = self._bi.get(prev_low)
        p_bi = entry[1].get(form, 0.0) if entry else 0.0
        if p_bi <= 0.0 and entry:
            # Casing in the bigram differs from the lexicon: go through lowercase.
            #
            # This branch hits 55.6 % of all calls. A loop over ALL followers with an
            # `f2.lower()` per entry made it the largest single string-processing cost
            # (4.1 million comparisons in one benchmark run). The share `_share_of_form`
            # depends only on `form`, not on the follower; the maximum over the matching
            # followers is therefore simply the largest value for this lowercase key.
            p2 = self._bi_lower(prev_low, entry[1]).get(low, 0.0)
            if p2 > 0.0:
                p_bi = p2 * math.exp(self._share_of_form(form))
        if p_bi > 0.0:
            a = self._log_bw + math.log(p_bi)
            b = self._log_uw + uni
            m = max(a, b)
            lp = m + math.log(math.exp(a - m) + math.exp(b - m))
        else:
            lp = self._log_uw + uni
        # The Leipzig pairs are co-occurrences without punctuation. That "sagen ->
        # wann" occurs there is therefore no evidence AGAINST the comma. The comma
        # signal applies even if such a pair exists.
        sub = self.subordinators.get(low)
        if (sub is not None and prev_low not in _NO_COMMA_AFTER
                and (prev_low, low) not in _NO_COMMA_PAIRS):
            lp += math.log(sub)
        return lp

    def _bi_lower(self, prev_low: str, followers: dict[str, float]) -> dict[str, float]:
        """The followers of this predecessor by LOWERCASE key, with the largest value
        per key. Built on first use and cached afterwards.

        Not part of `invalidate`: the table depends only on `_bi`, which does not
        change at runtime. What does change - the personal model - lives in
        `_share_of_form`, which is still computed on every call.
        """
        idx = self._bi_low.get(prev_low)
        if idx is None:
            idx = {}
            for f2, p2 in followers.items():
                k = f2.lower()
                if p2 > idx.get(k, 0.0):
                    idx[k] = p2
            self._bi_low[prev_low] = idx
        return idx

    def _share_of_form(self, form: str) -> float:
        """log(share of this spelling among all spellings of the word)."""
        forms = self.lex.forms_of(form)
        if not forms:
            return 0.0
        lp = self.lex.logp_form(form)
        if lp is None:
            return 0.0
        m = max(l for _, l in forms)
        total = m + math.log(sum(math.exp(l - m) for _, l in forms))
        return lp - total

    def has_bigram(self, prev: str, form: str) -> bool:
        entry = self._bi.get(prev.lower())
        if entry and form in entry[1]:
            return True
        # Takes part in correction decisions in core._allow_edit - therefore only
        # when the n-grams are enabled for correction.
        if self.has_ngrams and self.ngram_correction:
            e = self._ngram(2, prev.lower())
            return e is not None and e[2].get(form, 0) > 0
        return False

    def followers(self, prev: str) -> dict[str, float]:
        entry = self._bi.get(prev.lower())
        return entry[1] if entry else {}

    def invalidate(self) -> None:
        self._cache.clear()
        self._compute_cache.clear()   # depends on the unigram model
        self._oov_cache.clear()
        self._ng_tail.clear()   # depends on the unigram model via _compute
        self._ctx_cache.clear()
        self._next_cache.clear()
