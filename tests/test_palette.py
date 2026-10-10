'Search and command parsing without a window.'
import tempfile
import unittest
from pathlib import Path

from mora.ui import palette
from mora.snippets import SnippetStore


class PaletteCase(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = SnippetStore(Path(folder.name) / "snippets.json")
        self.store.add("Grußformel", "gruss", "Viele Grüße\nElisabeth")
        self.store.add("Anschrift", "adr", "Musterweg 3\n10115 Berlin", favorite=True)

    def kinds(self, query):
        return [item.kind for item in palette.evaluate(query, self.store).items]

    def titles(self, query):
        return [item.title for item in palette.evaluate(query, self.store).items]


class TestCommands(PaletteCase):
    def test_help_shows_all_commands(self):
        result = palette.evaluate("/hilfe", self.store)
        titles = " ".join(item.title for item in result.items)
        for command in ("/calc", "/snippet", "/help"):
            self.assertIn(command, titles)
        self.assertTrue(all(item.text is None for item in result.items))

    def test_unknown_command_shows_help(self):
        result = palette.evaluate("/quatschbefehl", self.store)
        self.assertIn("not a command", result.error)
        self.assertTrue(result.items)

    def test_partial_command_is_suggested(self):
        result = palette.evaluate("/ba", self.store)
        self.assertEqual([item.action for item in result.items], ["complete:/snippet "])

    def test_calc_shows_result_preview(self):
        result = palette.evaluate("/calc 12,5 * 4", self.store)
        self.assertEqual(len(result.items), 1)
        item = result.items[0]
        self.assertEqual(item.kind, "calc")
        self.assertEqual(item.title, "50")
        self.assertEqual(item.text, "50")          # passed on only when selected
        self.assertIn("12,5 * 4", item.subtitle)

    def test_calc_reports_errors_clearly(self):
        self.assertIn("divide by zero", palette.evaluate("/calc 10/0", self.store).error.lower())
        self.assertIn("parenthesis", palette.evaluate("/calc (1+2", self.store).error)
        self.assertFalse(palette.evaluate("/calc 10/0", self.store).items)

    def test_calc_without_argument_shows_example(self):
        result = palette.evaluate("/calc", self.store)
        self.assertEqual(result.items[0].kind, "hint")
        self.assertIsNone(result.items[0].text)

    def test_snippet_finds_personal_snippets(self):
        result = palette.evaluate("/baustein Gruß", self.store)
        self.assertEqual(result.items[0].kind, "snippet")
        self.assertEqual(result.items[0].text, "Viele Grüße\nElisabeth")
        self.assertEqual(result.items[-1].action, "new")

    def test_snippet_without_argument_shows_all(self):
        result = palette.evaluate("/snippet", self.store)
        self.assertEqual(len([i for i in result.items if i.kind == "snippet"]), 2)

    def test_shorthands(self):
        self.assertEqual(palette.evaluate("/rechne 2+2", self.store).items[0].text, "4")
        self.assertEqual(palette.evaluate("/b gruss", self.store).items[0].kind, "snippet")


class TestSearch(PaletteCase):
    def test_search_without_slash_finds_snippets(self):
        result = palette.evaluate("berlin", self.store)
        self.assertEqual(result.items[0].kind, "snippet")
        self.assertEqual(result.items[0].snippet_id, self.store.by_abbr("adr").id)

    def test_search_detects_an_expression(self):
        result = palette.evaluate("12,5*4", self.store)
        self.assertEqual(result.items[0].kind, "calc")
        self.assertEqual(result.items[0].text, "50")

    def test_empty_input_shows_favorites_first(self):
        titles = self.titles("")
        self.assertEqual(len(titles), 2)
        self.assertTrue(titles[0].startswith("★"))

    def test_no_hits_shows_a_message(self):
        result = palette.evaluate("zzzunbekannt", self.store)
        self.assertFalse(result.items)
        self.assertIn("No matches", result.error)

    def test_input_too_long(self):
        result = palette.evaluate("x" * (palette.MAX_QUERY + 1), self.store)
        self.assertIn("too long", result.error)
        self.assertFalse(result.items)

    def test_calculator_works_without_store(self):
        result = palette.evaluate("/calc 2+2", None)
        self.assertEqual(result.items[0].text, "4")
        self.assertIn("unavailable", palette.evaluate("/snippet", None).error)

    def test_empty_store_offers_creating(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        empty = SnippetStore(Path(folder.name) / "s.json")
        result = palette.evaluate("", empty)
        self.assertEqual(result.items[0].action, "new")


if __name__ == "__main__":
    unittest.main()
