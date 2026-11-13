"""German commas that only the finished clause shows (mora/engine/german_commas.py),
and the defects found while measuring them (13 November 2026). The numbers come from
eval/comma_bench.py; here every class has its example and its counter-example."""
from __future__ import annotations

import unittest
from pathlib import Path

from mora.engine.core import DEFAULTS, Engine

BASE = Path(__file__).resolve().parents[1] / "mora" / "data"
_engine = None


def typed(text: str) -> str:
    """What stands in the document after typing `text` key by key."""
    global _engine
    if _engine is None:
        values = dict(DEFAULTS)
        values["language"] = "de"
        _engine = Engine(BASE, language="de", get_setting=values.get, load_personal=False)
    engine = _engine
    engine.recent.reset()
    engine.reset(start_certain=False)
    doc = ""
    for ch in text:
        for act in engine.key(ch):
            if act[0] == "edit":
                _, back, new = act
                doc = (doc[:-back] if back else doc) + new
        doc += ch
    return doc


class Commas(unittest.TestCase):
    def same(self, text: str) -> None:
        self.assertEqual(typed(text), text)

    def becomes(self, text: str, expected: str) -> None:
        self.assertEqual(typed(text), expected)

    def test_infinitive_group(self):
        self.becomes("Ich gehe früher um den Bus zu erwischen.", "Ich gehe früher, um den Bus zu erwischen.")
        self.becomes("Er ist gegangen ohne sich zu verabschieden.", "Er ist gegangen, ohne sich zu verabschieden.")
        self.becomes("Ich brauche noch Zeit um alles durchzugehen.", "Ich brauche noch Zeit, um alles durchzugehen.")
        self.becomes("Um pünktlich zu sein bin ich früher losgefahren.",
                     "Um pünktlich zu sein, bin ich früher losgefahren.")
        self.same("Ich bin um acht zu Hause.")
        self.same("Wir treffen uns um zehn vor dem Kino.")
        self.same("Ohne dich wäre das nicht gegangen.")

    def test_relative_clause(self):
        self.becomes("Sie hat einen Hund der ständig bellt.", "Sie hat einen Hund, der ständig bellt.")
        self.becomes("Kennst du jemanden der sich damit auskennt?", "Kennst du jemanden, der sich damit auskennt?")
        self.becomes("Das ist die Stadt in der ich aufgewachsen bin.", "Das ist die Stadt, in der ich aufgewachsen bin.")
        self.becomes("Das ist genau das was ich gesucht habe.", "Das ist genau das, was ich gesucht habe.")
        # an article is no relative pronoun
        self.same("Ich habe dem Kollegen die Datei geschickt.")
        self.same("Morgen besucht der Mann die Frau.")
        self.same("Er gibt der Frau die Hand.")
        # after an auxiliary the last word is the participle, not "er bestellt"
        self.same("Ich habe dem Kunden die Ware bestellt.")

    def test_inserted_clause_gets_both_commas(self):
        self.becomes("Das Buch das du mir geliehen hast ist richtig gut.",
                     "Das Buch, das du mir geliehen hast, ist richtig gut.")
        self.becomes("Der Kollege der neu im Team ist kommt aus Hamburg.",
                     "Der Kollege, der neu im Team ist, kommt aus Hamburg.")
        self.becomes("Alles was du sagst stimmt.", "Alles, was du sagst, stimmt.")

    def test_ambiguous_openers(self):
        self.becomes("Wir warten bis alle da sind.", "Wir warten, bis alle da sind.")
        self.becomes("Er hat nichts mehr gesagt seit wir uns gestritten haben.",
                     "Er hat nichts mehr gesagt, seit wir uns gestritten haben.")
        self.becomes("Als ich ankam war niemand mehr da.", "Als ich ankam, war niemand mehr da.")
        self.same("Bis morgen habe ich das fertig.")
        self.same("Während der Pause haben wir kurz gesprochen.")
        self.same("Seit gestern funktioniert das Internet nicht.")
        self.same("Er ist größer als ich.")
        self.same("Er arbeitet als Lehrer an einer Schule.")

    def test_comparisons_get_no_comma(self):
        self.same("Das ist genauso gut wie das andere.")
        self.same("Das Paket ist schneller angekommen als erwartet.")
        self.same("Komm bitte so schnell wie möglich.")

    def test_imperative_is_a_main_clause(self):
        self.becomes("Ruf mich an falls du Hilfe brauchst.", "Ruf mich an, falls du Hilfe brauchst.")
        self.becomes("Schick mir die Datei damit ich sie prüfen kann.", "Schick mir die Datei, damit ich sie prüfen kann.")
        self.becomes("Mach dir keine Sorgen wir schaffen das.", "Mach dir keine Sorgen, wir schaffen das.")

    def test_sentence_opening(self):
        self.becomes("Ja das passt mir gut.", "Ja, das passt mir gut.")
        self.becomes("Danke das ist sehr nett von dir.", "Danke, das ist sehr nett von dir.")
        self.becomes("Schön dass du da bist.", "Schön, dass du da bist.")
        self.becomes("Hallo Herr Schmidt vielen Dank für Ihre Nachricht.",
                     "Hallo Herr Schmidt, vielen Dank für Ihre Nachricht.")
        self.same("Ja klar.")
        self.same("Danke für deine Hilfe.")
        self.same("Hallo Anna und Tom.")

    def test_contrast_and_enumeration(self):
        self.becomes("Das Hotel war teuer aber sehr schön.", "Das Hotel war teuer, aber sehr schön.")
        self.same("Das ist aber schön.")
        self.same("Das ist jetzt aber blöd.")
        self.becomes("Bring bitte Teller Gläser und Besteck mit.", "Bring bitte Teller, Gläser und Besteck mit.")
        self.same("Ich bin heute und morgen im Büro.")

    def test_konjunktiv_counts_as_the_main_verb(self):
        self.becomes("Es wäre toll wenn du das übernehmen könntest.", "Es wäre toll, wenn du das übernehmen könntest.")

    def test_comma_goes_after_the_verb_not_after_a_noun_or_adverb(self):
        self.becomes("Falls du Fragen hast schreib mir einfach.", "Falls du Fragen hast, schreib mir einfach.")
        self.becomes("Ich bin müde obwohl ich lange geschlafen habe.", "Ich bin müde, obwohl ich lange geschlafen habe.")
        self.becomes("Dass das so lange dauert hätte ich nicht gedacht.",
                     "Dass das so lange dauert, hätte ich nicht gedacht.")


class VerbStaysAsTyped(unittest.TestCase):
    """Correct verbs the agreement rule changed."""

    def test_main_clause_verb_after_a_plural_subordinate_clause(self):
        # "gehen" is the finite verb of "wir"; "muss" belongs to "ich" (was "müssen ich")
        self.assertEqual(typed("Bevor wir gehen muss ich noch etwas sagen."),
                         "Bevor wir gehen, muss ich noch etwas sagen.")
        self.assertEqual(typed("Bevor wir anfangen möchte ich etwas sagen."),
                         "Bevor wir anfangen, möchte ich etwas sagen.")

    def test_infinitive_before_its_modal_in_an_indirect_question(self):
        # was "was ich koche soll"
        self.assertEqual(typed("Ich überlege gerade was ich kochen soll."),
                         "Ich überlege gerade, was ich kochen soll.")

    def test_real_agreement_errors_are_still_repaired(self):
        self.assertEqual(typed("weil du heute komme. "), "weil du heute kommst. ")
        self.assertEqual(typed("obwohl es regnete gingen wir raus. "), "obwohl es regnete, gingen wir raus. ")


if __name__ == "__main__":
    unittest.main()
