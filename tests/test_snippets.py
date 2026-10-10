'Snippet persistence, uniqueness and recovery from damaged files.'
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from mora.snippets import MAX_TEXT, Snippet, SnippetError, SnippetStore


class StoreCase(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.path = Path(self.folder.name) / "snippets.json"
        self.addCleanup(self.folder.cleanup)

    def store(self):
        return SnippetStore(self.path)


class TestCreateAndChange(StoreCase):
    def test_create_saves_to_disk(self):
        store = self.store()
        snippet = store.add("Grußformel", "gruss", "Viele Grüße\nElisabeth")
        self.assertTrue(self.path.exists())
        again = self.store()
        self.assertEqual([s.name for s in again.all()], ["Grußformel"])
        self.assertEqual(again.get(snippet.id).text, "Viele Grüße\nElisabeth")

    def test_multiline_content_is_kept(self):
        store = self.store()
        store.add("Liste", "li", "- eins\r\n- zwei\r- drei")
        self.assertEqual(self.store().by_abbr("li").text, "- eins\n- zwei\n- drei")

    def test_abbreviation_is_unique(self):
        store = self.store()
        store.add("Erster", "abc", "eins")
        with self.assertRaises(SnippetError) as caught:
            store.add("Zweiter", "ABC", "zwei")
        self.assertIn("abc", str(caught.exception).casefold())
        self.assertEqual(len(store.all()), 1)

    def test_own_abbreviation_may_stay_when_editing(self):
        store = self.store()
        snippet = store.add("Erster", "abc", "eins")
        updated = store.update(snippet.id, abbr="abc", name="Neuer Name")
        self.assertEqual(updated.abbr, "abc")
        self.assertEqual(updated.name, "Neuer Name")
        self.assertEqual(updated.text, "eins")

    def test_required_fields_and_limits(self):
        store = self.store()
        # An empty abbreviation is valid: snippet abbreviations are optional.
        for name, abbr, text in (("", "a", "x"), ("  ", "a", "x"),
                                 ("N", "mit leer", "x"), ("N", "a", ""), ("N", "a", "   "),
                                 ("N" * 200, "a", "x"), ("N", "a" * 40, "x"),
                                 ("N", "a", "x" * (MAX_TEXT + 1))):
            with self.assertRaises(SnippetError, msg=f"{name!r} {abbr!r}"):
                store.add(name, abbr, text)
        self.assertEqual(store.all(), [])

    def test_without_abbreviation(self):
        store = self.store()
        a = store.add("Gruss", "", "Viele Grüße")
        b = store.add("Adresse", "", "Musterweg 1")
        self.assertEqual((a.abbr, b.abbr), ("", ""))
        self.assertIsNone(store.by_abbr(""))
        self.assertEqual(len(self.store().all()), 2, "reloads after saving")

    def test_delete_and_favorite(self):
        store = self.store()
        a = store.add("Alpha", "a", "eins")
        b = store.add("Beta", "b", "zwei")
        self.assertTrue(store.toggle_favorite(b.id).favorite)
        self.assertEqual([s.name for s in store.all()], ["Beta", "Alpha"])
        store.delete(a.id)
        self.assertEqual([s.name for s in self.store().all()], ["Beta"])
        with self.assertRaises(SnippetError):
            store.delete(a.id)

    def test_search_by_name_abbreviation_and_content(self):
        store = self.store()
        store.add("Grußformel", "gruss", "Viele Grüße")
        store.add("Anschrift", "adr", "Musterweg 3\nBerlin")
        self.assertEqual([s.abbr for s in store.find("gruß")], ["gruss"])
        self.assertEqual([s.abbr for s in store.find("berlin")], ["adr"])
        self.assertEqual([s.abbr for s in store.find("adr")], ["adr"])
        self.assertEqual(len(store.find("")), 2)
        self.assertEqual(store.find("nichts"), [])

    def test_exact_abbreviation_comes_first(self):
        store = self.store()
        store.add("Enthaelt abc im Text", "zzz", "abc kommt hier vor")
        store.add("Kurz", "abc", "hits")
        self.assertEqual(store.find("abc")[0].abbr, "abc")


class TestBrokenFile(StoreCase):
    def test_unreadable_file_is_not_silently_overwritten(self):
        self.path.write_text("{das ist kein json", encoding="utf-8")
        store = self.store()
        self.assertTrue(store.read_only)
        self.assertIn("damaged", store.load_error)
        with self.assertRaises(SnippetError):
            store.add("Neu", "n", "text")
        with self.assertRaises(SnippetError):
            store.save()
        self.assertEqual(self.path.read_text(encoding="utf-8"), "{das ist kein json")

    def test_unknown_format_is_left_alone(self):
        for content in ('{"snippets": "nein"}', '[1, 2, 3]', '{"snippets": [{"name": "ohne Kuerzel"}]}',
                        '{"snippets": [{"name":"A","abbr":"x","text":"1"},{"name":"B","abbr":"X","text":"2"}]}'):
            self.path.write_text(content, encoding="utf-8")
            store = self.store()
            self.assertTrue(store.read_only, content)
            self.assertEqual(self.path.read_text(encoding="utf-8"), content)

    def test_setting_aside_frees_the_store(self):
        self.path.write_text("kaputt", encoding="utf-8")
        store = self.store()
        backup = store.discard_broken_file()
        self.assertEqual(backup.read_text(encoding="utf-8"), "kaputt")
        self.assertFalse(store.read_only)
        store.add("Neu", "n", "text")
        self.assertEqual([s.abbr for s in self.store().all()], ["n"])

    def test_empty_file_is_not_an_error(self):
        self.path.write_text("", encoding="utf-8")
        store = self.store()
        self.assertFalse(store.read_only)
        self.assertEqual(store.all(), [])

    def test_missing_file_is_not_an_error(self):
        store = self.store()
        self.assertFalse(store.read_only)
        self.assertEqual(store.all(), [])

    def test_saved_json_is_readable(self):
        store = self.store()
        store.add("Grußformel", "gruss", "Zeile 1\nZeile 2", favorite=True)
        stored = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual(stored["version"], 1)
        self.assertEqual(stored["snippets"][0]["abbr"], "gruss")
        self.assertTrue(stored["snippets"][0]["favorite"])

    def test_failed_create_does_not_stay_only_in_memory(self):
        store = self.store()
        with patch("mora.snippets.atomic_write_text", side_effect=PermissionError("locked")):
            with self.assertRaises(SnippetError):
                store.add("Gruß", "gr", "Viele Grüße")
        self.assertEqual(store.all(), [])


class TestPreview(unittest.TestCase):
    def test_preview_shows_first_line_and_line_count(self):
        one = Snippet("1", "A", "a", "Nur eine Zeile")
        many = Snippet("2", "B", "b", "Erste\nZweite\nDritte")
        self.assertEqual(one.preview, "Nur eine Zeile")
        self.assertIn("3 lines", many.preview)
        self.assertTrue(many.preview.startswith("Erste"))


if __name__ == "__main__":
    unittest.main()
