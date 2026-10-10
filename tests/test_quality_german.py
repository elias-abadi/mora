"""German quality cases, one by one: wrong conjugation, missing commas, too
small a vocabulary, wrong splits, unintelligent completion - and for English
no commas and no capital "I" at all.

Every test here is one of these cases. The broad measurement is in
`eval/benchmark.py` (correction, protection, completion per language); this
file pins down the single cases the rules are based on.
"""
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


class TestGerman(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="de")
        cls.engine = Engine(BASE, language="de", get_setting=values.get,
                            load_personal=False)

    def check(self, cases):
        for typed, wanted in cases:
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_agreement_is_fixed(self):
        self.check([
            ("ich bist da.", "ich bin da."),
            ("du gehen nach Hause.", "du gehst nach Hause."),
            ("ihr gehen morgen.", "ihr geht morgen."),
            ("wir geht heute.", "wir gehen heute."),
            ("du war gestern hier.", "du warst gestern hier."),
        ])

    def test_correct_conjugation_is_kept(self):
        # "Sie" at sentence start is the polite form OR the capitalised "sie". Both
        # readings are valid, so nothing changes.
        self.check([
            ("Sie geht heute ins Büro.", "Sie geht heute ins Büro."),
            ("Sie gehen heute ins Büro.", "Sie gehen heute ins Büro."),
            ("Sie arbeitet mehr als er.", "Sie arbeitet mehr als er."),
            # Konjunktiv I of indirect speech.
            ("Er sagte, er komme später nach.", "Er sagte, er komme später nach."),
        ])

    def test_comma_after_leading_subclause(self):
        self.check([
            ("wenn du willst können wir gehen.", "wenn du willst, können wir gehen."),
            ("obwohl es regnet gehen wir raus.", "obwohl es regnet, gehen wir raus."),
            ("falls es regnet bleiben wir hier.", "falls es regnet, bleiben wir hier."),
            ("solange du hier bist ist alles gut.", "solange du hier bist, ist alles gut."),
        ])

    def test_comma_before_conjunction_and_question_word(self):
        self.check([
            ("ich bin müde aber ich arbeite weiter.",
             "ich bin müde, aber ich arbeite weiter."),
            ("ich denke also bin ich.", "ich denke, also bin ich."),
            ("du kannst kommen wann du willst.", "du kannst kommen, wann du willst."),
            ("sie hat gefragt wo das Buch ist.", "sie hat gefragt, wo das Buch ist."),
            ("du weißt ja wie das ist.", "du weißt ja, wie das ist."),
        ])

    def test_no_comma_where_none_belongs(self):
        self.check([
            ("Er ist größer als ich.", "Er ist größer als ich."),
            ("Das ist so wie du sagst.", "Das ist so wie du sagst."),
            ("Wir machen es so wie immer.", "Wir machen es so wie immer."),
            ("Das ist aber schön.", "Das ist aber schön."),
            ("wir gehen trotzdem raus.", "wir gehen trotzdem raus."),
        ])

    def test_das_und_dass(self):
        self.check([
            ("ich hoffe das es klappt.", "ich hoffe, dass es klappt."),
            ("ich sehe das du müde bist.", "ich sehe, dass du müde bist."),
            ("er hat dass gemacht.", "er hat das gemacht."),
            # Correct input stays correct.
            ("Ich glaube, das ist gut so.", "Ich glaube, das ist gut so."),
            ("Ich habe das Gefühl, dass hier etwas nicht stimmt.",
             "Ich habe das Gefühl, dass hier etwas nicht stimmt."),
        ])

    def test_seit_and_seid(self):
        self.check([
            ("wir sind seid gestern hier.", "wir sind seit gestern hier."),
            ("seid wann bist du hier?", "seit wann bist du hier?"),
            ("Ihr seid schon da.", "Ihr seid schon da."),
            ("Seid bitte pünktlich.", "Seid bitte pünktlich."),
        ])

    def test_nouns_are_capitalized(self):
        self.check([
            ("ich habe eine frage.", "ich habe eine Frage."),
            ("das ist ein haus.", "das ist ein Haus."),
            ("wir haben ein problem.", "wir haben ein Problem."),
            ("vielen dank für deine hilfe.", "vielen Dank für deine Hilfe."),
            ("wir brauchen mehr zeit.", "wir brauchen mehr Zeit."),
        ])

    def test_no_wrong_capital(self):
        self.check([
            ("Das rote große Auto steht dort.", "Das rote große Auto steht dort."),
            ("Dem stimme ich zu.", "Dem stimme ich zu."),
            ("wir können das machen.", "wir können das machen."),
            ("Vielen Dank für deine schnelle Antwort.",
             "Vielen Dank für deine schnelle Antwort."),
            ("So testen wir das Ganze mal in der Praxis.",
             "So testen wir das Ganze mal in der Praxis."),
            ("sein Englisch ist wirklich gut.", "sein Englisch ist wirklich gut."),
            # In a verb-final subordinate clause the modal verb comes AFTER the
            # infinitive - it is not a nominalised verb.
            ("Da musst du schauen, wie du diese lösen kannst.",
             "Da musst du schauen, wie du diese lösen kannst."),
            ("Zudem könnte man, wenn er Aufzählungen erkennt, diese trennen.",
             "Zudem könnte man, wenn er Aufzählungen erkennt, diese trennen."),
            # The other direction stays: here it IS a noun.
            ("Das Lösen der Aufgabe war schwer.", "Das Lösen der Aufgabe war schwer."),
            ("Er hat das Schreiben erhalten.", "Er hat das Schreiben erhalten."),
        ])

    def test_short_words(self):
        # "sum" is in dict_de.tsv (from English passages of the news corpus); the
        # spell checker rejects it. Without the checker in the test run it stays -
        # this only checks that correct short words are not touched.
        self.check([
            ("Das ist ein Bug.", "Das ist ein Bug."),
            ("Ich habe die App getestet.", "Ich habe die App getestet."),
            ("Der Bus kommt gleich.", "Der Bus kommt gleich."),
            ("Frau Mrs Smith ruft an.", "Frau Mrs Smith ruft an."),
        ])

    def test_technical_terms_are_kept(self):
        # From vocabulary_de.tsv. The Windows spell checker does not know them and
        # suggests something for each.
        self.check([
            ("Der Build ist durchgelaufen.", "Der Build ist durchgelaufen."),
            ("Der Merge hat Konflikte.", "Der Merge hat Konflikte."),
            ("Das Refactoring ist fertig.", "Das Refactoring ist fertig."),
            ("Ich schaue in die Codebase.", "Ich schaue in die Codebase."),
        ])

    def test_enumeration_gets_commas(self):
        self.check([
            ("ich kaufe Brot Milch und Butter.", "ich kaufe Brot, Milch und Butter."),
            ("wir treffen uns Montag Dienstag und Mittwoch.",
             "wir treffen uns Montag, Dienstag und Mittwoch."),
        ])


class TestEnglish(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        values = dict(DEFAULTS, language="en")
        cls.engine = Engine(BASE, language="en", get_setting=values.get,
                            load_personal=False)

    def check(self, cases):
        for typed, wanted in cases:
            with self.subTest(typed=typed):
                self.assertEqual(_type_text(self.engine, typed), wanted)

    def test_agreement(self):
        self.check([
            ("she go to work.", "she goes to work."),
            ("he have a car.", "he has a car."),
            ("they was here.", "they were here."),
            ("I is ready.", "I am ready."),
            ("we is late.", "we are late."),
            ("it were broken.", "it was broken."),
        ])

    def test_correct_forms_are_kept(self):
        self.check([
            ("If I were you I would wait.", "If I were you, I would wait."),
            ("We let it run overnight.", "We let it run overnight."),
            ("it still doesn't work.", "it still doesn't work."),
            ("He can go tomorrow.", "He can go tomorrow."),
            ("They do not know yet.", "They do not know yet."),
        ])

    def test_no_comma_with_shared_object(self):
        # Almost every English noun is also a verb base form. Without this
        # distinction every object phrase became a clause.
        self.check([
            ("I have a blue car and a red bicycle.",
             "I have a blue car and a red bicycle."),
            ("we went to the shop and the park.",
             "we went to the shop and the park."),
        ])


class TestSprachwechsel(unittest.TestCase):
    """The reported case: English text with German selected."""

    def test_engine_reports_the_other_language(self):
        values = dict(DEFAULTS, language="de")
        engine = Engine(BASE, language="de", get_setting=values.get,
                        load_personal=False)
        _type_text(engine, "ich habe heute keine Zeit und melde mich morgen. ")
        self.assertIsNone(engine.suggested_language())
        _type_text(engine, "please let me know what you think about the plan. ")
        self.assertEqual(engine.suggested_language(), "en")

    def test_german_technical_language_does_not_switch(self):
        values = dict(DEFAULTS, language="de")
        engine = Engine(BASE, language="de", get_setting=values.get,
                        load_personal=False)
        _type_text(engine, "das Deployment ist durchgelaufen und der Build ist grün. ")
        self.assertIsNone(engine.suggested_language())

    def test_can_be_disabled(self):
        values = dict(DEFAULTS, language="de", auto_language=False)
        engine = Engine(BASE, language="de", get_setting=values.get,
                        load_personal=False)
        _type_text(engine, "please let me know what you think about the plan. ")
        self.assertIsNone(engine.suggested_language())


if __name__ == "__main__":
    unittest.main(verbosity=2)


class TestParadigmen(unittest.TestCase):
    'paradigms_de.tsv contains verbs - and nothing else.\n\n    `build_paradigms.py` takes every word ending in "-en" for a base form. That\n    produced entries like "laufenden", "schönen" and "sicherzustellen", whose\n    invented forms competed as word suggestions ("zeitreisendest" instead of\n    "Zeit"). `clean_paradigms.py` removes them.\n    '

    def test_no_obvious_non_verbs(self):
        from tools.data.clean_paradigms import explanation
        from mora.engine.lexicon import Lexicon
        lex = Lexicon.from_tsv(BASE / "dict_de.tsv",
                               bigram_path=BASE / "bigrams_de.tsv")
        lines = [z for z in (BASE / "paradigms_de.tsv").read_text(encoding="utf-8").splitlines()
                  if z and not z.startswith("#")]
        lemmas = {z.split("\t")[0] for z in lines}
        remaining = []
        for z in lines:
            parts = z.split("\t")
            if len(parts) != 7:
                continue
            lemma, du, er = parts[0], parts[2], parts[3]
            if lex.is_known(du) or lex.is_known(er):
                continue
            if explanation(lemma, lemmas, lex):
                remaining.append(lemma)
        self.assertEqual(remaining, [], "clean_paradigms.py laufen lassen")
