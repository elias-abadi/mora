"""Conservative English rules implementing SPRACHSCHNITTSTELLE.md.

No nominal capitalization, no German clause commas. Ambiguous noun/verb
readings and restrictive relatives remain untouched. Contextual real-word
corrections need a core word-edit hook; comma_edit only proposes commas.
"""
from __future__ import annotations

import re
from functools import lru_cache
from pathlib import Path

from mora.app_paths import data_dir
from mora.engine.writing_patterns import enumeration_positions, revision_limit as list_revision_limit

WORDS = re.compile(r"[A-Za-z]+(?:['’][A-Za-z]+)?")
ALL = frozenset(range(6))
OTHER = frozenset({0, 1, 3, 4, 5})

# Closed, unambiguous contractions. Keep legitimate words (lets, its, cant,
# wont, well, were, shed, shell, hell, wed) out of unconditional repairs.
CONTRACTIONS = dict(pair.split(":") for pair in (
    "dont:don't doesnt:doesn't didnt:didn't isnt:isn't arent:aren't "
    "wasnt:wasn't werent:weren't havent:haven't hasnt:hasn't hadnt:hadn't "
    "couldnt:couldn't wouldnt:wouldn't shouldnt:shouldn't mustnt:mustn't "
    "youre:you're theyre:they're ive:I've youve:you've weve:we've "
    "theyve:they've youll:you'll theyll:they'll mustve:must've "
    # "thats" was missing, which showed because the GERMAN word list turned it
    # into "chats" while language detection had not yet switched - the English
    # word was not protected because it was neither corrected nor evidence.
    # Only forms that are no word in either language are included (checked
    # against `dict_de.tsv` and `dict_en.tsv`): "im" is therefore missing (German
    # 5,916,307 per billion), as are "id" (21,271), "wed" (3,277), "lets"
    # (20,494), "its", "well", "were", "ill", "shed", "shell" and "hell" - they
    # are ordinary words themselves.
    "thats:that's whats:what's theres:there's youd:you'd hed:he'd "
    "theyd:they'd shouldve:should've couldve:could've wouldve:would've "
    # "shes" is in NEITHER word list and therefore no ordinary word - it used to
    # be left out only because the spell checker also suggests "shoes", "sheds"
    # and "shed". That is the typo question, and it arises for every contraction:
    # "done", "font" and "dot" are just as close to "dont". The missing apostrophe
    # is a HABIT, the missing letter a slip.
    #
    # "hes" stays out, and that is the difference: "has", "his" and "hers"
    # compete there - three of the most frequent words of the language, each one
    # keystroke away. For "shes" the checker's first suggestion is "she's", for
    # "hes" it is "has".
    "shes:she's"
).split())


# Contracting and expanding, both directions from one table. Only pairs that
# resolve unambiguously are included. "he's" is missing (he is / he has),
# "I'd" is missing (I had / I would), "let's" is missing ("let us know" is no
# "let's know"), and "'ve" only where a participle follows - "I have a car"
# does not become "I've a car".
CONTRACTIBLE: dict[tuple[str, str], str] = {}
for _pair in (
        "i am:i'm", "you are:you're", "we are:we're", "they are:they're",
        "i will:i'll", "you will:you'll", "he will:he'll", "she will:she'll",
        "it will:it'll", "we will:we'll", "they will:they'll", "that will:that'll",
        "do not:don't", "does not:doesn't", "did not:didn't",
        "is not:isn't", "are not:aren't", "was not:wasn't", "were not:weren't",
        "have not:haven't", "has not:hasn't", "had not:hadn't",
        "will not:won't", "would not:wouldn't", "could not:couldn't",
        "should not:shouldn't", "can not:can't", "must not:mustn't"):
    _lang, _short = _pair.split(":")
    CONTRACTIBLE[tuple(_lang.split())] = _short
# One direction only: contract yes, expand no. "cannot" already is the
# formal spelling, and "he's" cannot be expanded unambiguously (he is / he
# has) - while "he is" can very well be contracted.
CONTRACT_ONLY = {
    ("cannot",): "can't",
    ("he", "is"): "he's", ("she", "is"): "she's", ("it", "is"): "it's",
    ("that", "is"): "that's", ("there", "is"): "there's",
    ("what", "is"): "what's", ("who", "is"): "who's",
}
# Perfect: "I have seen" -> "I've seen". The participle is what separates it
# from the full verb "have".
PERFECT = {"i": "i've", "you": "you've", "we": "we've", "they": "they've"}
EXPANDABLE = {short: " ".join(lang) for lang, short in CONTRACTIBLE.items()}
EXPANDABLE.update({"i've": "i have", "you've": "you have",
                   "we've": "we have", "they've": "they have",
                   # Formally "cannot" is one word, not "can not".
                   "can't": "cannot"})


class EnglishContext:
    subjects = {"i": {0}, "you": {1, 4}, "he": {2}, "she": {2},
                "it": {2}, "we": {3}, "they": {5}}
    # Indefinite pronouns. They are subjects like "he" or "we" but carry no
    # person - hence next to `subjects` rather than in it: agreement (`factor`)
    # should stay silent, clause detection should not.
    #
    # Without them "Unless something changes we meet at nine." got no comma:
    # `_starts_clause(["something", "changes"])` was false, so the subordinate
    # clause did not count as complete.
    indefinite_subjects = frozenset(
        "something someone somebody anything anyone anybody everything "
        "everyone everybody nothing nobody none".split())
    modals = frozenset("can could may might must shall should will would".split())
    abbreviations = frozenset("mr mrs ms dr prof st vs etc eg ie approx dept est fig no vol jan feb mar apr jun jul aug sep sept oct nov dec inc ltd jr sr".split())
    # Words whose capital letter is spelling, not statistics: weekdays and months
    # are always capitalised. The three ambiguous month names are left out on
    # purpose - "may" is a modal verb, "march" and "august" are ordinary words,
    # and a wrong capital would be worse than a missing one.
    always_capital = frozenset(
        "monday tuesday wednesday thursday friday saturday sunday "
        "january february april june july september october november "
        "december".split())
    adverbs = frozenset("not never always often sometimes usually really just already still also probably certainly".split())
    openers = frozenset("if when although before after once unless while because since".split())
    # Sentence adverbs that may stand BEFORE the subject: "so actually it's
    # fine", "but honestly I don't know". `adverbs` does not contain them because
    # it also holds "not" and "never" - those do not open a clause ("but never
    # again"). This list is only skipped when looking for a clause start, never
    # for verb agreement.
    sentence_adverbs = frozenset(
        "actually basically honestly obviously clearly apparently frankly "
        "personally generally normally currently recently finally eventually "
        "suddenly hopefully luckily sadly thankfully maybe perhaps "
        "surely indeed anyway anyhow again now today yesterday tomorrow "
        "usually sometimes often always really just already still also "
        "probably certainly".split())
    imperatives = frozenset(
        "please call send put close open check tell let bring save leave keep "
        # In office English the main clause after an introduction is often a request,
        # and the list used to know only twelve verbs: "If you need help, just ask."
        # failed on "ask".
        "ask reply confirm write read look take come go try use make give add "
        "remove start stop wait sign book share forward attach download upload "
        "ping remind review schedule cancel move copy delete pick".split())
    # Sentence adverbs followed by a comma at sentence start.
    #
    # Measured on the trigram table, context "<s> word", share of cases with a
    # comma after it (at least 300 occurrences):
    #
    #     furthermore 0.995 · additionally 0.993 · finally 0.992
    #     moreover 0.990 · however 0.962 · indeed 0.955 · meanwhile 0.931
    #     therefore 0.930 · unfortunately 0.818 · still 0.800 · instead 0.682
    #     also 0.561 · first 0.341 · now 0.298 · perhaps 0.064 · maybe 0.034
    #     just 0.002
    #
    # The cut lies between "instead" and "unfortunately"; everything below stays
    # out. `today` (0.703) and `currently` (0.746) are left out on purpose: in
    # news they introduce a report ("Today, the company announced"), in a message
    # to a colleague they do not ("Today we meet at nine").
    #
    # The second group is editorial, not measured: news text uses "actually" and
    # "honestly" too rarely at sentence start for a number. In chat and office
    # English they belong to the same class.
    fronted_adverbs = frozenset(
        "however therefore nevertheless meanwhile furthermore moreover "
        "unfortunately fortunately finally additionally indeed still "
        "actually honestly frankly personally obviously clearly apparently "
        "luckily sadly thankfully hopefully admittedly surprisingly "
        "consequently alternatively similarly otherwise overall ideally "
        "initially basically".split())
    negative_modals = frozenset("can't couldn't won't wouldn't shouldn't mustn't mightn't shan't".split())
    do_negatives = frozenset("don't doesn't didn't".split())
    perfect_auxiliaries = frozenset("have has had haven't hasn't hadn't".split())
    be_auxiliaries = frozenset("am is are was were been isn't aren't wasn't weren't".split())
    perfect_contractions = frozenset("i've you've we've they've".split())
    be_contractions = frozenset("i'm you're we're they're he's she's it's that's there's".split())
    future_contractions = frozenset("i'll you'll he'll she'll it'll we'll they'll".split())

    def __init__(self, lexicon):
        self.lex = lexicon
        self.forms = {}
        self.lemmas = {}
        self._parts = {}
        self._participles = set()
        self._progressives = set()
        self._form_lemmas = {}
        path = data_dir() / "paradigms_en.tsv"
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                if not line or line.startswith("#"):
                    continue
                lemma, third, past, participle, ing = line.split("\t")
                participles, progressives = tuple(participle.split("|")), tuple(ing.split("|"))
                self._parts[lemma] = (participles, progressives)
                self._participles.update(participles)
                self._progressives.update(progressives)
                for form in participles + progressives:
                    self._form_lemmas.setdefault(form, set()).add(lemma)
                present = (lemma, lemma, third, lemma, lemma, lemma)
                if lemma == "be":
                    present = ("am", "are", "is", "are", "are", "are")
                self.lemmas[lemma] = present
                for person, form in enumerate(present):
                    self._add(form, {person}, lemma)
                if lemma == "be":
                    self._add("was", {0, 2}, lemma)
                    self._add("were", {1, 3, 4, 5}, lemma)
                else:
                    for form in past.split("|"):
                        self._add(form, ALL, lemma)
        for form, (_, lemmas) in self.forms.items():
            self._form_lemmas.setdefault(form, set()).update(lemmas)
        self._prefix = {}
        for form in self._form_lemmas.keys() | self.lemmas.keys():
            for n in (1, 2, 3):
                if len(form) >= n:
                    self._prefix.setdefault(form[:n], []).append(form)
        # Every form is in up to three bundles; look up its frequency once instead of
        # three times (start-up: 72,000 -> 24,000 calls).
        rank_by_form = {f: -self.lex.logp_key(f) for f in self._form_lemmas.keys() | self.lemmas.keys()}
        for forms in self._prefix.values():
            forms.sort(key=lambda f: (rank_by_form[f], f))

    def _add(self, form, people, lemma):
        p, lemmas = self.forms.setdefault(form, (set(), set()))
        p.update(people)
        lemmas.add(lemma)

    @lru_cache(maxsize=2048)
    def expectation(self, before):
        kind, people = self._verb_context(before)
        # The public contract only defines finite/infinitive/nominal. Keep
        # participle expectations internal; a participle is not a finite verb.
        return (kind, people) if kind in {"finite", "infinitive"} else (None, frozenset())

    def _auxiliary_mode(self, word):
        if word in self.modals | self.negative_modals | self.do_negatives | self.future_contractions or word == "to":
            return "infinitive"
        if word in self.perfect_auxiliaries | self.perfect_contractions or word == "being":
            return "participle"
        if word in self.be_auxiliaries | self.be_contractions:
            return "be_complement"  # progressive OR passive; never pick the voice
        return None

    @lru_cache(maxsize=2048)
    def _verb_context(self, before):
        words = WORDS.findall(re.split(r"[,;.!?]", before)[-1].lower().replace("’", "'"))
        if not words:
            return None, frozenset()
        while words and words[-1] in self.adverbs:
            words.pop()
        if not words:
            return None, frozenset()
        mode = self._auxiliary_mode(words[-1])
        if mode:
            return mode, frozenset()
        # Inverted questions: "can she write", "has she written", "is she
        # writing". 'd could mean had OR would: do not resolve that ambiguity.
        inverted = (len(words) == 2 or
                    (len(words) == 3 and words[0] in {"why", "how", "when", "where", "what"}))
        if words[-1] in self.subjects and inverted and words[-2] != "to":
            mode = self._auxiliary_mode(words[-2])
            if words[-2] in {"do", "does", "did"}:
                mode = "infinitive"
            if mode:
                return mode, frozenset()
        # Only a directly adjacent explicit subject; do not infer through
        # objects, auxiliaries, or a whole unparsed subordinate clause.
        if words[-1] in self.subjects:
            return "finite", frozenset(self.subjects[words[-1]])
        return None, frozenset()

    def factor(self, before, form):
        kind, people = self._verb_context(before)
        low = form.lower()
        entry = self.forms.get(low)
        # English capitalization is not a part-of-speech signal. Even a
        # known verb can be a name (Will, May); never alter case through this.
        if kind == "finite" and entry:
            return 2.0 if people.intersection(entry[0]) else 0.001
        if kind == "infinitive" and entry:
            return 2.0 if low in self.lemmas else 0.001
        if kind in {"participle", "be_complement"}:
            # have/be also introduce nouns and adjectives ("has work",
            # "is ready"). Offer attested verb complements without banning
            # those readings or treating English case as part-of-speech evidence.
            return 2.0 if self._fits_complement(kind, low) else 1.0
        return 1.0

    def may_capitalise(self, before, form):
        return False

    def _fits_complement(self, kind, form):
        return form in self._participles or (kind == "be_complement" and form in self._progressives)

    def protects(self, before, typed):
        if typed.lower() in {"i", "a"}:
            return True  # valid English one-letter words, absent from the trie
        return typed.lower() in self.forms and self.factor(before, typed) >= 1.0

    def allows_edit(self, typed, target):
        # These valid one-letter words are missing from the trie. Protect
        # them inside multiword regions too ("I went" must not become "Went").
        old, new = WORDS.findall(typed.lower()), WORDS.findall(target.lower())
        return all(old.count(w) <= new.count(w) for w in {"i", "a"})

    def alternatives(self, before, form):
        lemmas = self._form_lemmas.get(form.lower())
        if not lemmas:
            return ()
        kind, people = self._verb_context(before)
        if kind == "infinitive":
            return tuple(sorted(lemmas))
        if kind == "finite":
            return tuple(sorted({self.lemmas[l][p] for l in lemmas for p in people}))
        if kind in {"participle", "be_complement"}:
            return tuple(sorted({f for lemma in lemmas
                                 for group in self._parts[lemma][:1 if kind == "participle" else 2]
                                 for f in group}))
        return ()

    # ------------------------------------------------------ noun phrase
    # Number after the determiner, for suggestions only (nominal_fit): "several
    # proj" -> "project", "every emp" -> "employees" first. "that" is missing
    # (also a conjunction: "I think that projects ..."), "lot" is missing ("a lot
    # of").
    _SG_DET = frozenset("a an each every another either neither one this".split())
    _PL_DET = frozenset("several many few various multiple numerous both these those "
                        "two three four five six seven eight nine ten twelve twenty "
                        "hundred thousand dozens".split())
    _NO_PLURAL = frozenset("news series species means physics mathematics politics "
                           "economics ethics always perhaps".split())
    _ADJ_SUFFIXES = ("ful", "ous", "ive", "al", "ic", "able", "ible", "less", "ent", "ant", "ary")
    _ADJ_COMMON = frozenset("big small large new old good great bad long short high low young "
                            "important different same other little huge major minor main whole "
                            "full free real first last next early late easy hard quick clear "
                            "simple nice fine strong weak open final recent current".split())
    NOMINAL_PENALTY = 0.02

    def nominal_fit(self, before, form):
        number_ = self._np_number(before)
        if number_ is None:
            return 1.0
        low = form.lower()
        if number_ == "sg":
            return self.NOMINAL_PENALTY if self._plural_base(low) else 1.0
        return self.NOMINAL_PENALTY if self._countable_singular(low) else 1.0

    @lru_cache(maxsize=4096)
    def _np_number(self, before):
        tokens = WORDS.findall(re.split(r"[,;:.!?\n()\"]", before)[-1])
        i = len(tokens) - 1
        skipped = 0
        while i >= 0 and skipped < 2 and self._adjective_like(tokens[i]):
            i -= 1
            skipped += 1
        if i < 0:
            return None
        word = tokens[i].lower()
        if word == "few" and i > 0 and tokens[i - 1].lower() == "a":
            return "pl"
        if word in self._SG_DET:
            return "sg"
        if word in self._PL_DET:
            return "pl"
        return None

    def _adjective_like(self, word):
        if not word.islower() or word in self._SG_DET or word in self._PL_DET:
            return False
        if word in self._ADJ_COMMON:
            return True
        return (len(word) > 5 and word.endswith(self._ADJ_SUFFIXES)
                and word not in self.forms and self.lex.logp_form(word) is not None)

    @lru_cache(maxsize=8192)
    def _plural_base(self, low):
        """Base form if `low` is a regular plural ("issues" -> "issue")."""
        if len(low) < 4 or low in self._NO_PLURAL or not low.isalpha():
            return None
        candidates = []
        if low.endswith("ies"):
            candidates.append(low[:-3] + "y")
        if low.endswith("es") and low[:-2].endswith(("s", "x", "z", "ch", "sh")):
            candidates.append(low[:-2])
        if low.endswith("s") and not low.endswith(("ss", "us", "is")):
            candidates.append(low[:-1])
        for base in candidates:
            if len(base) >= 3 and self.lex.logp_form(base) is not None:
                return base
        return None

    @lru_cache(maxsize=8192)
    def _countable_singular(self, low):
        """Singular with a similarly frequent plural ("project"/"projects").

        Without the frequency bound "great" would count as a noun because of
        "greats", and "many great ideas" would be penalised.
        """
        lp = self.lex.logp_form(low)
        if lp is None or len(low) < 3 or self._plural_base(low):
            return False
        for plural in (low + "s", low + "es", low[:-1] + "ies" if low.endswith("y") else None):
            if plural and self._plural_base(plural) == low:
                lp_pl = self.lex.logp_form(plural)
                if lp_pl is not None and lp_pl >= lp - 4.0:
                    return True
        return False

    def completions(self, before, prefix):
        kind, people = self._verb_context(before)
        if kind is None or not prefix:
            return ()
        return tuple(f for f in self._prefix.get(prefix[:3].lower(), ())
                     if f.startswith(prefix.lower()) and
                     ((kind == "infinitive" and f in self.lemmas) or
                      (kind == "finite" and f in self.forms and people.intersection(self.forms[f][0])) or
                      (kind in {"participle", "be_complement"} and self._fits_complement(kind, f))))

    @lru_cache(maxsize=8192)
    def generated_logp(self, form):
        lemmas = self._form_lemmas.get(form)
        if lemmas and not self.lex.is_known(form):
            return max(self.lex.logp_key(l) for l in lemmas) - 1.1
        return -60.0

    @staticmethod
    def _match_case(source, target):
        if source.isupper() and len(source) > 1:
            return target.upper()
        if source[:1].isupper():
            return target[:1].upper() + target[1:]
        return target

    def word_edit(self, text, fixed):
        """High-confidence completed-word correction: (start, end, text).

        Requires an explicit core call; this method does not mutate engine
        state. Contextual edits may change dictionary-valid words, so the
        caller must retain address/fixed-region guards without applying the
        blanket 'known word' veto. One correction per invocation.
        """
        matches = list(WORDS.finditer(text))
        for index, match in enumerate(matches):
            if match.start() < fixed or match.end() == len(text):
                continue
            # Never edit a fragment of an address, file, identifier or quote.
            start = max(text.rfind(" ", 0, match.start()), text.rfind("\n", 0, match.start())) + 1
            end = re.search(r"\s", text[match.end():])
            end = match.end() + end.start() if end else len(text)
            token = text[start:end]
            if any(c in token for c in "@/\\_`") or re.search(r"\w[.:]\w", token):
                continue
            word = match.group()
            # The pronoun keeps its capital in quotations and curly-apostrophe
            # contractions too. Identifier/address guards above still apply.
            if word == "i" or word.lower().replace("’", "'") in {"i'm", "i've", "i'll", "i'd"}:
                target = "I" + word[1:]
                if target != word:
                    return match.start(), match.end(), target
            if (match.start() > 0 and text[match.start()-1] in "'\"`") or text[match.end():match.end()+1] in {"'", '"', "`"}:
                continue
            word = match.group()
            low = word.lower()
            target = CONTRACTIONS.get(low)
            if low == "i":
                target = "I"
            right = matches[index+1] if index+1 < len(matches) else None
            clause = re.split(r"[,;.!?\n]", text[:match.start()])[-1]
            left = WORDS.findall(clause.lower())
            # 'im', 'cant' and 'wont' have their own positive condition (see below) and
            # therefore need neither a finished next word nor a word list. Tying them to
            # the conditions of the truly ambiguous words made them unpredictable: "im
            # ready" was corrected, "im tired" was not; "i cant go" was, "i cant really
            # go" was not.
            if low == "im" and self._is_contraction_im(matches, index, text):
                target = "I'm"
            elif low in {"cant", "wont"} and self._is_modal(matches, index, left, text):
                target = "can't" if low == "cant" else "won't"
            elif low == "ill" and self._is_i_will(matches, index, left, text):
                target = "I'll"
            # Ambiguous real words need a completed following word and no
            # intervening punctuation. 'Lets' alone is not enough evidence.
            if not target and right and right.end() < len(text) and text[match.end():right.start()] == " ":
                following = right.group().lower()
                if low == "lets" and (not left or left in (["so"], ["okay"], ["ok"], ["now"], ["please"])):
                    if following in self.lemmas or following == "not":
                        target = "let's"
                elif low == "its" and (not left or left[-1] in self._ITS_BEFORE):
                    if following in self._ITS_UNAMBIGUOUS:
                        target = "it's"
                    elif following in self._ITS_PREDICATIVE and self._its_rest_free(matches, index, text):
                        # "its fine", "its fine dont worry" - but not "its true meaning": a noun
                        # follows there.
                        target = "it's"
                elif low == "it's" and left and left[-1] in {"keeps", "changed", "changes", "lost", "loses", "remembers", "forgot"}:
                    if following in {"settings", "name", "owner", "size", "address", "label", "handle", "color", "colour", "contents", "schedule", "plan", "lid", "cover", "battery", "shape", "position"}:
                        target = "its"
            if target:
                target = self._match_case(word, target)
                if target != word:
                    return match.start(), match.end(), target
        repair = self._agreement_edit(text, fixed)
        if repair is not None:
            return repair
        return self._style_edit(text, fixed)

    # Personal pronoun as subject -> the only possible form of "be", "have" and
    # "do". Those are the three verbs whose agreement is visible in English at
    # all; everything else only marks the third person singular (-s).
    _BE = {"i": {"am"}, "you": {"are"}, "he": {"is"}, "she": {"is"}, "it": {"is"},
           "we": {"are"}, "they": {"are"}}
    _BE_PAST = {"i": {"was"}, "you": {"were"}, "he": {"was"}, "she": {"was"},
                "it": {"was"}, "we": {"were"}, "they": {"were"}}
    _SINGULAR = frozenset("he she it".split())
    _PLURAL = frozenset("i you we they".split())
    # Verbs after which a pronoun is the OBJECT and the bare infinitive follows
    # ("we let it run", "I heard it break").
    # Particles of phrasal verbs ("bring it back", "turn it off"). After "it"
    # they look like a base form without -s.
    _PARTICLES = frozenset("back up down out off away around over through "
                           "together apart aside forward home".split())

    _OBJECT_HEADS = frozenset(
        "let lets letting make makes made making have has had having help helps helped "
        "see sees saw seeing hear hears heard hearing watch watches watched watching "
        "feel feels felt feeling get gets got getting want wants wanted tell tells told "
        "ask asks asked show shows showed give gives gave send sends sent "
        "to for with about between".split())

    def _agreement_edit(self, text, fixed):
        """Bring subject and verb into agreement.

        Only after a personal pronoun, only for a verb the paradigm table lists,
        and only when the right form is unambiguous: "she go" -> "she goes", "he
        have" -> "he has", "they was" -> "they were", "I is" -> "I am". Nouns as
        subjects are left alone - "the data are" is a matter of debate, not an
        error.
        """
        matches = list(WORDS.finditer(text))
        for i in range(1, len(matches)):
            verb = matches[i]
            if verb.start() < fixed or verb.end() == len(text):
                continue
            if text[matches[i - 1].end():verb.start()] != " ":
                continue
            subject = matches[i - 1].group().lower()
            if subject not in self._BE or any(c in text for c in "@/\\_`\"'"):
                continue
            before_it = matches[i - 2].group().lower() if i >= 2 else ""
            if before_it in self._OBJECT_HEADS:
                # The pronoun is an object, not a subject: "we let it run", "I saw it
                # happen", "help me write". The infinitive after it has neither "to" nor an
                # ending.
                continue
            if before_it in {"and", "or", "nor"}:
                continue    # compound subject, number unclear
            if (before_it in self.modals or before_it in self.negative_modals
                    or before_it in {"do", "does", "did"} or before_it in self.do_negatives):
                # Question with inversion: "Can she write", "Why did he leave". The auxiliary
                # before carries the person, the main verb stays in its base form. Without
                # this it became "Can she writes".
                continue
            clause = [m.group().lower() for m in
                       WORDS.finditer(re.split(r"[,;.!?\n]", text[:verb.start()])[-1])]
            if verb.group().lower() == "were" and (
                    "if" in clause or "wish" in clause or "wished" in clause):
                # Konjunktiv: "If I were you", "I wish it were easier".
                continue
            word = verb.group()
            low = word.lower()
            goal = None
            if low in {"am", "is", "are"}:
                goal = self._BE[subject]
            elif low in {"was", "were"}:
                goal = self._BE_PAST[subject]
            elif low in self.lemmas and subject in self._SINGULAR:
                # Base form after he/she/it: the third person takes an -s. "I go" and "they
                # go" stay untouched.
                #
                # Not every word the table lists as a base form is the verb here: "it still
                # doesn't work" has "still" as an adverb, which once became "it stills
                # doesn't work". Adverbs are excluded, and so is everything followed by the
                # actual finite verb.
                following = matches[i + 1].group().lower() if i + 1 < len(matches) else ""
                if low in self.adverbs or self._inflected_finite(following):
                    continue
                # Also protect phrasal-verb particles after an object: bring it back and turn it
                # off. Previously bring it back tonight became bring it backs.
                if low in self._PARTICLES:
                    continue
                goal = {self.lemmas[low][2]}
            elif low == "have" and subject in self._SINGULAR:
                goal = {"has"}
            elif low == "has" and subject in self._PLURAL:
                goal = {"have"}
            elif (low.endswith("s") and low[:-1] in self.lemmas
                  and subject in self._PLURAL and low not in self.lemmas):
                goal = {low[:-1]}
            if not goal or len(goal) != 1:
                continue
            target = self._match_case(word, next(iter(goal)))
            if target != word:
                return verb.start(), verb.end(), target
        return None

    def _style_edit(self, text, fixed):
        """Writing style: contract or expand.

        `style` is "neutral" (do nothing), "informal" ("I am" -> "I'm", "we will"
        -> "we'll") or "formal" (the other direction). Both directions only use
        CONTRACTIBLE/EXPANDABLE - a closed list of unambiguous pairs. Ambiguous
        contractions ("he's", "I'd") are not in it and stay as they are.

        This is a user preference, not a correction: it applies only once both
        words are completely typed.
        """
        style_ = getattr(self, "style", "neutral")
        if style_ not in {"informal", "formal"}:
            return None
        matches = list(WORDS.finditer(text))
        for i, match in enumerate(matches):
            # `fixed` is the barrier before which no word is touched any more. The first
            # word of a contraction regularly lies before it without anything changing
            # there: typing "i am" first triggers "i" -> "I" (`core._pronoun_edit`), and
            # that edit moves the barrier behind the "I". "I am" then started before the
            # barrier and the contraction was dropped - exactly for the most frequent
            # cases ("I'm", "I'll", "I've"). A capital "I" typed by the user went through
            # because there was no edit.
            #
            # The barrier is not lifted - the edit is TRIMMED (`_behind_barrier`): the
            # fixed part stays character for character, only what lies behind it changes.
            if match.end() == len(text):
                continue
            word = match.group()
            low = word.lower().replace("’", "'")
            if style_ == "formal":
                lang = EXPANDABLE.get(low)
                if lang:
                    return self._behind_barrier(text, fixed, match.start(),
                                                 match.end(), self._match_case(word, lang))
                continue
            short = CONTRACT_ONLY.get((low,))
            if short:
                return self._behind_barrier(text, fixed, match.start(),
                                             match.end(), self._match_case(word, short))
            if i + 1 >= len(matches):
                continue
            right = matches[i + 1]
            if right.end() == len(text) or text[match.end():right.start()] != " ":
                continue
            follows = right.group().lower()
            # Negation binds more strongly: "it will not" becomes "it won't", not "it'll
            # not". So the word AFTER the pair decides; while it is still being typed,
            # everything stays.
            if i + 2 >= len(matches) or matches[i + 2].end() == len(text):
                continue
            if (follows, matches[i + 2].group().lower()) in CONTRACTIBLE:
                continue
            short = CONTRACTIBLE.get((low, follows)) or CONTRACT_ONLY.get((low, follows))
            if short is None and low in PERFECT and i + 2 < len(matches):
                # Perfect, not full verb: "I have seen" yes, "I have time" no.
                if matches[i + 2].group().lower() in self._participles:
                    short = PERFECT[low]
            if short:
                return self._behind_barrier(text, fixed, match.start(),
                                             right.end(), self._match_case(word, short))
        return None

    @staticmethod
    def _behind_barrier(text, fixed, start, end, replacement):
        """The same edit, but without touching the fixed part.

        If the replacement starts with exactly the characters that are already
        fixed, it changes nothing there - the edit may start behind the barrier.
        "I am" -> "I'm" thus becomes " am" -> "'m".

        If the barrier reaches further than the common start, the answer stays no:
        that would be a real change to fixed text.
        """
        shift = fixed - start
        if shift <= 0:
            return start, end, replacement
        shared = 0
        alt = text[start:end]
        while (shared < len(alt) and shared < len(replacement)
               and alt[shared] == replacement[shared]):
            shared += 1
        if shift > shared:
            return None
        return start + shift, end, replacement[shift:]

    def _is_contraction_im(self, matches, index, text):
        """Is this "I'm" - or the German preposition "im"?

        Decided on the next word, by two features that are easy to follow:

        * The German "im" is followed by a capitalised noun ("im Englischen", "auch
          im Chat", "im Büro"). "I'm" is never followed by a capitalised word.
        * The next word must be English. "im ganzen Haus" stays, "im at the office"
          does not.

        Nothing is decided until the next word is completely typed. This replaces a
        hand list ("ready", "sorry", "happy", ...) that made the correction
        unpredictable.
        """
        if index + 1 >= len(matches):
            return False
        right = matches[index + 1]
        if right.end() == len(text) or text[matches[index].end():right.start()] != " ":
            return False                # not finished yet
        follows = right.group()
        if follows[:1].isupper():
            return False                # "im Englischen", "im Chat"
        return self.lex.is_known(follows.lower())

    # Nouns before which "ill" is the adjective ("ill fortune", "ill omen"). Only
    # words that `self.lemmas` lists anyway and that the check in `_is_i_will`
    # would otherwise mistake for a verb are included - "health", "effects",
    # "will", "treatment" and "feeling" need no entry.
    _ILL_NOUN = frozenset(
        "fortune omen humor humour repute fame temper luck ease grace "
        "favour favor tidings wind winds".split())

    # "its" -> "it's" ("its fine dont worry about it").
    # Where "its" may stand: at sentence start or after these words.
    _ITS_BEFORE = frozenset(
        "think know hope guess because if but and yeah yes no ok okay oh well "
        "sorry so cause since".split())
    # The possessive "its" is never followed by an article, a possessive, "not"
    # or a progressive form - here it is "it's".
    _ITS_UNAMBIGUOUS = frozenset(
        "ready okay ok raining snowing been a an the not my your our their his "
        "going gonna getting just all also always never still really so too "
        "very pretty kinda literally totally definitely probably actually".split())
    # Predicative adjectives: "it's fine". Ambiguous ("its true meaning"), so only
    # when nothing nominal follows (_its_rest_free).
    _ITS_PREDICATIVE = frozenset(
        "fine good great true late early cool nice done over alright hard easy "
        "fun weird crazy funny cold hot possible impossible important clear "
        "free open closed right wrong enough ok bad worse better best sad "
        "amazing awesome perfect".split())
    # (Almost) never before a noun: decide immediately. Waiting would often mean
    # that another edit ("dont" -> "don't") fixes the word first.
    _ITS_NIE_ATTRIBUTIV = frozenset("fine alright done over ok okay".split())
    _ITS_AFTER_FREE = frozenset(
        "to that for and but with i you we dont don't if so now anyway though "
        "thanks thank lol haha".split())

    def _its_rest_free(self, matches, index, text):
        """Does the sentence end after "its <adjective>", or does a function word follow?"""
        adj = matches[index + 1]
        if adj.group().lower() in self._ITS_NIE_ATTRIBUTIV:
            return True
        rest = text[adj.end():]
        if rest.strip()[:1] in tuple(".,;:!?"):
            return True
        if index + 2 < len(matches):
            after = matches[index + 2]
            if after.end() < len(text) and text[adj.end():after.start()] == " ":
                return after.group().lower() in self._ITS_AFTER_FREE
        return False

    def _is_i_will(self, matches, index, left, text):
        """Is this "I'll" - or the adjective "ill"?

        "Ill call you" used to stay. "ill" is a real English word, so it must not
        become "I'll" blindly (`CONTRACTIONS` leaves it out for exactly that reason).
        The same kind of question as `_is_modal`: not the spelling decides - English
        capitalisation is no word-class feature - but the position.

        "I'll" opens a main clause and has a verb after it: "Ill call you", "Ill be
        there", "and Ill let you know". The adjective stands predicatively after a
        copula ("he is ill", "I feel ill") - then a word stands to its left - or
        attributively before a noun ("ill fortune"), which `_ILL_NOUN` covers.
        """
        if left and left[-1] not in {"and", "but", "so", "or", "then", "well", "ok", "okay"}:
            return False
        following = []
        for m in matches[index + 1:index + 4]:
            if m.end() == len(text):
                break                   # this word is still being typed
            following.append(m.group().lower())
        while following and following[0] in self.adverbs:
            following.pop(0)
        if not following or following[0] in self._ILL_NOUN:
            return False
        return following[0] in self.lemmas or following[0] == "be"

    def _is_modal(self, matches, index, left, text):
        """Is this the modal verb - or the rare noun?

        'cant' (hypocritical talk) and 'wont' (habit) are real English words, so
        they must not blindly become 'can't' and 'won't'. A modal is recognised
        positively by one of three things: a subject before it ("i cant"), a
        subject after it (question: "cant you see"), or an infinitive after it, also
        with adverbs in between ("cant really go", "wont be long").

        The noun has none of these: an article or possessive before it ("the cant
        of politicians", "his wont"), a preposition after it. This form of the
        question is more reliable than "subject before AND base form right after",
        which missed "i cant really go" and "cant do that".
        """
        if left and left[-1] in self.subjects:
            return True
        if left and left[-1] in {"the", "a", "an", "such",
                                 "my", "your", "his", "her", "our", "their", "its",
                                 "of", "no", "any"}:
            return False
        # "this" and "that" are not in this list: both are not only determiners of a
        # noun but subjects themselves, and which one applies is told by the word
        # AFTER them, not before. The check below does that already: "that cant
        # sounds hollow" stays because "sounds" is no base form, "that wont work" is
        # corrected because "work" is one.
        following = []
        for m in matches[index + 1:index + 4]:
            if m.end() == len(text):
                break                   # this word is still being typed
            following.append(m.group().lower())
        if not following:
            return False
        if following[0] in self.subjects:
            return True                 # inverted question
        while following and following[0] in self.adverbs:
            following.pop(0)
        return bool(following) and (following[0] in self.lemmas or following[0] == "be")

    def _finite(self, words):
        return any(w in self.forms or w in self.modals or
                   w.replace("’", "'") in self.be_contractions | self.perfect_contractions | self.future_contractions or
                   w.endswith(("n't", "’t")) for w in words)

    def _inflected_finite(self, word):
        """A finite verb that cannot be read as the head noun of the phrase.

        Almost every English noun is also a base-form verb ("a red bicycle",
        "the shop"), so `_finite` alone turned every object phrase into a
        clause and produced "I have a blue car, and a red bicycle". After a
        determiner and a noun, only an inflected form or a closed-class
        auxiliary is evidence of a second clause: "the train stops",
        "my sister has", "the build failed" - but not "a red bicycle".
        """
        w = word.replace("’", "'")
        if (w in self.modals | self.negative_modals | self.do_negatives
                | self.perfect_auxiliaries | self.be_auxiliaries
                or w.endswith(("n't", "’t"))):
            return True
        entry = self.forms.get(w)
        if entry is None:
            return False
        # The base form is also the noun; only an inflected form (third person
        # singular, past tense) proves a verb here.
        return w not in self.lemmas

    def _starts_clause(self, words):
        if not words:
            return False
        # A clause may begin with a sentence adverb. Without this step the adverb
        # hid the subject and the comma before the second main clause was missing:
        # "it works now so actually it's solid" got none, "it works now so it's
        # solid" did.
        while len(words) > 1 and words[0] in self.sentence_adverbs:
            words = words[1:]
        head = words[0].replace("’", "'")
        if head == "let's":
            return len(words) > 1 and words[1] in self.lemmas
        if head in {"this", "that", "these", "those"}:
            rest = list(words[1:])
            while rest and rest[0] in self.adverbs:
                rest.pop(0)
            if rest and self._finite(rest[:1]):
                return True
        if head in self.be_contractions | self.perfect_contractions | self.future_contractions:
            return len(words) > 1
        if head in self.indefinite_subjects:
            rest = list(words[1:])
            while rest and rest[0] in self.adverbs:
                rest.pop(0)
            return bool(rest) and self._finite(rest[:1])
        if (head in self.modals | self.negative_modals | self.be_auxiliaries
                | self.perfect_auxiliaries | {"do", "does", "did"}
                and len(words) >= 3 and words[1] in self.subjects):
            # Inverted statement, i.e. a question: "can you share the file", "did she
            # answer", "is it ready". It is a complete main clause and may follow an
            # introductory subordinate clause - "Before we start, can you share your
            # screen." Without this branch every sentence whose main part is a question
            # failed.
            return True
        if head not in self.subjects:
            # Simple determiner + noun subjects. Require the verb after
            # the noun, never mistake an object list for a full clause.
            if head in {"the", "a", "an", "my", "your", "his", "her", "our", "their", "this", "that", "these", "those"} and len(words) >= 3:
                rest = list(words[2:])
                while rest and rest[0] in self.adverbs:
                    rest.pop(0)
                return bool(rest) and self._inflected_finite(rest[0])
            return False
        rest = list(words[1:])
        while rest and rest[0] in self.adverbs:
            rest.pop(0)
        if rest and rest[0] in self._PARTICLES:
            # "if you bring it back": object and particle, not a new clause. Otherwise
            # the result was "if you bring, it back tonight".
            return False
        return bool(rest) and self._finite(rest[:1])

    # Multi-word introducers. `openers` only holds single words; these phrases
    # introduce a subordinate clause just the same ("As soon as I know more I
    # will write."). The value is the number of words the introducer occupies.
    _MULTIWORD_INTRO = {
        ("as", "soon", "as"): 3, ("as", "long", "as"): 3, ("as", "far", "as"): 3,
        ("even", "if"): 2, ("even", "though"): 2, ("in", "case"): 2,
        ("now", "that"): 2, ("given", "that"): 2, ("provided", "that"): 2,
        ("so", "that"): 2, ("only", "if"): 2, ("just", "in", "case"): 3,
        ("no", "matter"): 2, ("whether", "or", "not"): 3,
    }

    def _introducer(self, words):
        """How many words at the start of the sentence the introducer occupies (0 = none)."""
        for length in (3, 2):
            if len(words) > length and tuple(words[:length]) in self._MULTIWORD_INTRO:
                return length
        return 1 if words and words[0] in self.openers else 0

    def _main_clause(self, words):
        """A complete main clause - also as a request.

        `_starts_clause` requires a subject. A request has none ("just ask",
        "please call me") but is exactly what follows an introduction: "If you need
        help, just ask." had no comma without this path. Leading adverbs are
        skipped, as `_starts_clause` does too.
        """
        if self._starts_clause(words):
            return True
        rest = list(words)
        while len(rest) > 1 and rest[0] in self.sentence_adverbs | self.adverbs:
            rest.pop(0)
        return bool(rest) and rest[0] in self.imperatives

    def _independent_left(self, words):
        # An earlier coordinate boundary starts a fresh independent clause.
        # Keep embedded and/or alternatives conservative ("I know that you
        # work and she studies"). Resultative so ends the preceding thought,
        # even if it contains an embedded question ("I don't know if ... so").
        start = 0
        for j in range(1, len(words)):
            if words[j] in {"so", "but", "yet"} and self._starts_clause(words[j+1:]):
                start = j + 1
        return words[start:]

    def revision_limit(self, text, position):
        """Keep only a pending conjunction boundary open, for at most 4 words.

        Do not extend lexical revision for the entire sentence: that would expose
        already stable words to unrelated segmentation hypotheses.

        In informal mode a pair that can still be contracted ("I am", "it will")
        also stays open. Whether it is contracted is decided by the word after it -
        "it will not" becomes "it won't" and not "it'll not" - and until then the
        pair must not be fixed.
        """
        matches = list(WORDS.finditer(text))
        # A main-clause subject after an opener may be followed by adverbs
        # or a contraction repair before its finite verb becomes available.
        words = [m.group().lower() for m in matches]
        span = self._introducer(words)
        if span:
            for i in range(max(span + 2, len(matches) - 4), len(matches)):
                # The main clause need not start with a subject. It can be a question
                # ("Before we start, can you share your screen.") or a request ("If you need
                # help, just ask."). If the boundary does not recognise that, the region
                # closes before the rule can apply - the sentence is recognised correctly and
                # still gets no comma.
                if (self._starts_clause(words[span:i])
                        and (words[i] in self.subjects or self._main_clause(words[i:]))
                        and text[matches[i-1].end():matches[i].start()] == " "):
                    position = min(position, matches[i-1].end())
                    break
        elif len(matches) > 1 and words[0] in self.fronted_adverbs:
            # "Unfortunately, the server was down all morning." The comma goes after the
            # first word but is only decided at the verb of the main clause - until then
            # the position must stay open.
            if text[matches[0].end():matches[1].start()] == " ":
                position = min(position, matches[0].end())
        # An ambiguous word decided only by the verb after it: "ill" / "cant" /
        # "wont" / "im". With an adverb in between ("Ill never forget", "I cant really
        # go") the verb is not there yet when the position would otherwise be fixed -
        # the sentence was recognised correctly and still stayed uncorrected. At most
        # three words ahead, like the look-ahead in `_is_i_will` and `_is_modal`.
        for i in range(max(0, len(matches) - 4), len(matches)):
            if matches[i].group().lower() in {"ill", "cant", "wont", "im"}:
                position = min(position, matches[i].start())
                break
        for i in range(max(1, len(matches) - 4), len(matches)):
            if matches[i].group().lower() in {"and", "but", "or", "so", "yet", "then", "which"}:
                boundary = matches[i-1].end()
                if text[boundary:matches[i].start()] == " ":
                    position = min(position, boundary)
                    break
        if getattr(self, "style", "neutral") == "informal":
            for i in range(max(0, len(matches) - 4), len(matches) - 1):
                pair = (matches[i].group().lower(), matches[i + 1].group().lower())
                if (pair in CONTRACTIBLE or pair in CONTRACT_ONLY
                        or (pair[0] in PERFECT and pair[1] == "have")):
                    position = min(position, matches[i].start())
                    break
        return list_revision_limit("en", text, position)

    def _comma_positions(self, text):
        yield from enumeration_positions("en", text)
        # Rules operate on one plain-text sentence. Do not interpret words
        # inside identifiers, quotes, brackets or another line as clauses.
        if any(c in text for c in '\n\r`"()[]{}@/\\'):
            return
        matches = list(WORDS.finditer(text))
        if len(matches) < 3:
            return
        # A partial right-hand verb must never trigger an irreversible edit
        # (e.g. 'we work...' might still become 'we workers').
        matches = [m for m in matches if m.end() < len(text)]
        words = [m.group().lower() for m in matches]
        intro_seen = False
        for i in range(1, len(matches)):
            if matches[i].end() == len(text):
                continue  # wait for the following word to finish
            pos = matches[i-1].end()
            if text[pos:matches[i].start()] not in {" ", ", "}:
                continue
            # Sentential relatives comment on a completed proposition, e.g.
            # "It worked, which surprised me". Do not change ambiguous noun
            # relatives ("the file which ...") or embedded questions.
            if (words[i] == "which" and i + 1 < len(words)
                    and self._starts_clause(words[:i])
                    and not any(w in self.openers | {"whether", "which", "that"} for w in words[:i])
                    and (self._inflected_finite(words[i-1]) or words[i-1] in {"late", "early", "again", "well", "wrong"})
                    and (self._inflected_finite(words[i+1]) or words[i+1] in {"means", "is", "was"})):
                yield pos
            if i == 1 and words[0] in {"yes", "no"} and words[i] in self.subjects:
                yield pos
            elif (i == 1 and words[0] in self.fronted_adverbs
                    and self._starts_clause(words[i:])):
                yield pos
            elif i == 2 and words[0] in {"hi", "hello", "dear"} and words[i] in {"thanks", "thank", "please"}:
                yield pos
            elif (not intro_seen and self._introducer(words)
                    and i > self._introducer(words) + 1 and not any(
                    c in text[:pos] for c in ",;.!?")):
                span = self._introducer(words)
                # "When you can call ..." and "check the call log" are
                # still inside the introductory clause, not imperatives.
                previous = i - 1
                while previous >= 0 and words[previous] in self.adverbs:
                    previous -= 1
                if previous >= 0 and words[previous].replace("’", "'") in self.modals | self.negative_modals | self.do_negatives | self.future_contractions | {
                        "to", "the", "a", "an", "my", "your", "our", "their", "its",
                        "of", "for", "with", "without", "by", "and", "or"}:
                    continue
                # 'then' belongs to the main clause: insert before it,
                # waiting until its subject and finite verb are complete.
                if words[i] == "then" and self._starts_clause(words[i+1:]) and self._starts_clause(words[span:i]):
                    intro_seen = True
                    yield pos
                    continue
                if words[i-1] == "then":
                    continue
                if self._starts_clause(words[span:i]) and self._main_clause(words[i:]):
                    intro_seen = True
                    yield pos
            elif words[i] in {"and", "but", "or", "so", "yet"}:
                left = self._independent_left(words[:i])
                blockers = self.openers | {"that", "whether", "who", "which"}
                embedded_question = (words[i] == "so" and left
                                     and left[0] not in self.openers
                                     and (any(w in {"know", "wonder", "understand"} for w in left)
                                          or [w.replace("’", "'") for w in left[:2]] == ["let's", "see"]))
                independent_request = (words[i] in {"but", "so"} and i + 1 < len(words)
                                       and words[i+1].replace("’", "'") == "let's"
                                       and left and left[0] not in self.openers)
                if (self._starts_clause(words[i+1:]) and self._starts_clause(left)
                        and (not any(w in blockers for w in left) or embedded_question or independent_request)
                        and not any(c in text[:pos] for c in ";.!?")):
                    yield pos

    def comma_edit(self, text, fixed):
        for pos in self._comma_positions(text):
            if pos >= fixed and text[pos:pos+1] == " ":
                return pos
        return None

    def comma_allowed(self, text, position):
        # Insertions are limited to positively established boundaries.
        return position in self._comma_positions(text)
