'Verb and comma regressions from 9 September 2026, with individual cases identifying the failed rule.'
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "mora" / "data"


def _type_text(engine: Engine, text: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in text:
        for action in engine.key(ch):
            if action[0] == "edit":
                back, replacement = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += replacement
        doc += ch
    return doc


class _Language(unittest.TestCase):
    language = "de"

    @classmethod
    def setUpClass(cls):
        if cls is _Language:
            raise unittest.SkipTest("Oberklasse")
        values = dict(DEFAULTS, language=cls.language)
        cls.engine = Engine(BASE, language=cls.language, get_setting=values.get,
                            load_personal=False)

    def check(self, cases):
        for typed, wanted in cases:
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)


class TestCommaAfterEdit(_Language):
    'A word correction must not consume a pending comma in the same sentence.'
    language = "de"

    def test_corrected_conjunction_gets_its_comma(self):
        # Regression from 8 September: spelling was corrected but the comma disappeared.
        self.check([
            ("ich komme wiel es wichtig ist", "ich komme, weil es wichtig ist"),
            ("ich weiss nciht ob es klappt", "ich weiß nicht, ob es klappt"),
        ])

    def test_unchanged_without_typo(self):
        self.check([
            ("ich komme weil es wichtig ist", "ich komme, weil es wichtig ist"),
        ])


class TestEnglishCommaAndI(_Language):
    'Combine an English pronoun capital and comma in the same sentence.'
    language = "en"

    def test_leading_subordinate_clause(self):
        self.check([
            ("if you want i can help", "if you want, I can help"),
            ("when he arrives i will tell him", "when he arrives, I will tell him"),
            ("while you were away i finished the report",
             "while you were away, I finished the report"),
            ("since you asked i will explain", "since you asked, I will explain"),
        ])

    def test_coordinating_conjunction(self):
        self.check([
            ("i was late so i missed it", "I was late, so I missed it"),
            ("i am tired but i keep working", "I am tired, but I keep working"),
        ])

    def test_salutation_and_pronoun(self):
        self.check([
            ("yes i can do that.", "yes, I can do that."),
            ("when i arrive i will call.", "when I arrive, I will call."),
        ])


class TestPreterite(_Language):
    'Preterite forms count as finite verbs.'
    language = "de"

    def test_forms_count_as_finite_verb(self):
        g = self.engine.decoder.grammar
        for form in ("ging", "gingen", "kam", "kamen", "stand", "standen",
                     "sagte", "sagten", "arbeitete", "gab", "gaben", "nahm",
                     "fuhr", "lief", "schrieb", "blieb", "fand", "sprach",
                     "aß", "saß", "hielt", "hielten", "zog", "tat", "las",
                     "brachte", "dachte", "wusste", "konnte", "konnten",
                     "regnete", "war", "waren", "hatte", "hatten"):
            with self.subTest(form=form):
                self.assertTrue(g._finite(form), f"{form} ist keine Personalform")

    def test_comma_after_leading_subclause(self):
        self.check([
            ("nachdem wir gegessen hatten gingen wir nach Hause.",
             "nachdem wir gegessen hatten, gingen wir nach Hause."),
            ("weil er müde war ging er ins Bett.",
             "weil er müde war, ging er ins Bett."),
        ])

    def test_preterite_is_not_reinflected(self):
        # The main clause has its own subject. Enforcing one finite verb per clause prevents
        # "gingen wir" from agreeing with the subordinate clause's "es".
        self.check([
            ("obwohl es regnete gingen wir raus.",
             "obwohl es regnete, gingen wir raus."),
        ])

    def test_table_without_wrong_entries(self):
        # Earlier false stems: "haben" to "hob" belongs to heben; "bedenken" to "bedank" belongs
        # to bedanken.
        path = BASE / "preterite_de.tsv"
        self.assertTrue(path.exists())
        table = {}
        for line in path.read_text(encoding="utf-8").splitlines():
            if line.startswith("#") or not line.strip():
                continue
            lemma, *forms = line.split("\t")
            self.assertEqual(len(forms), 6, line)
            table[lemma] = forms
        for lemma in ("haben", "sein", "werden", "gehen", "stehen",
                      "bringen", "denken", "genesen", "tun", "wissen"):
            self.assertNotIn(lemma, table,
                             f"{lemma} is irregular and hand-reviewed in german.py")
        self.assertEqual(table["kommen"][0], "kam")
        self.assertEqual(table["essen"][0], "aß")
        self.assertEqual(table["halten"][:3], ["hielt", "hieltest", "hielt"])
        self.assertEqual(table["lesen"][:3], ["las", "lasest", "las"])


class TestImperativ(_Language):
    'An imperative is a main clause.'
    language = "de"

    def test_comma_before_imperative(self):
        self.check([
            ("bevor du gehst ruf mich an.", "bevor du gehst, ruf mich an."),
            ("wenn du fertig bist sag Bescheid.", "wenn du fertig bist, sag Bescheid."),
            ("wenn du willst komm einfach vorbei.", "wenn du willst, komm einfach vorbei."),
            ("falls du Zeit hast schreib mir.", "falls du Zeit hast, schreib mir."),
        ])


class TestNoWrongInflection(_Language):
    'A preceding auxiliary requires an infinitive or participle rather than a finite form.'
    language = "de"

    def test_word_before_auxiliary_is_kept(self):
        self.check([
            ("du recht hast.", "du recht hast."),
            ("ob du recht hast.", "ob du recht hast."),
            ("ich denke dass du recht hast.", "ich denke, dass du recht hast."),
            ("er weiß dass du recht hast.", "er weiß, dass du recht hast."),
        ])

    def test_real_inflection_errors_still_fixed(self):
        self.check([
            ("du gehe heute nach Hause.", "du gehst heute nach Hause."),
            ("er gehen heute.", "er geht heute."),
            ("wir geht nach Hause.", "wir gehen nach Hause."),
            ("ihr gehst heute.", "ihr geht heute."),
        ])


class TestDassAtSentenceStart(_Language):
    'A German clause introduced by dass has verb-final order.'
    language = "de"

    def test_dass_before_finite_verb_is_das(self):
        self.check([
            ("dass ist das Problem.", "das ist das Problem."),
            ("dass war nicht gut.", "das war nicht gut."),
            ("dass hat er gesagt.", "das hat er gesagt."),
        ])

    def test_real_subclause_is_kept(self):
        self.check([
            ("ich hoffe dass es klappt.", "ich hoffe, dass es klappt."),
            ("er sagte dass er kommt.", "er sagte, dass er kommt."),
            ("ich weiß dass das stimmt.", "ich weiß, dass das stimmt."),
            # "machen" is also an infinitive: the subordinate clause could already be correct, so
            # leave it alone.
            ("er meint dass machen wir morgen.", "er meint, dass machen wir morgen."),
        ])


class TestEnglishVocabulary(unittest.TestCase):
    'English vocabulary includes terms used in software work.'

    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="en")
        cls.engine = Engine(BASE, language="en", get_setting=values.get,
                            load_personal=False)

    def test_technical_terms_are_known(self):
        lex = self.engine.decoder.lex
        for word in ("refactor", "middleware", "namespace", "changelog",
                     "rollback", "webhook", "schema", "frontend", "config",
                     "allowlist", "idempotent", "filename", "JSON", "YAML",
                     "standups", "kanban", "writeup", "autofill"):
            with self.subTest(word=word):
                self.assertTrue(lex.is_known(word), f"{word} fehlt")

    def test_abbreviations_stay_capitalized(self):
        # Lowercase acronym entries damaged README and YAML casing. Keep acronyms capitalized in
        # the list.
        for text in ("See README.md for details",
                     "I use JSON and YAML daily",
                     "Run the SQL query first"):
            with self.subTest(text=text):
                self.assertEqual(_type_text(self.engine, text), text)

    def test_count_as_reviewed(self):
        verified = self.engine.decoder.lex.reviewed
        for word in ("refactor", "middleware", "webhook", "anthropic"):
            with self.subTest(word=word):
                self.assertIn(word, verified)


if __name__ == "__main__":
    unittest.main()
