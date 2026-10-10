import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock

from mora.translator import TranslationError, Translator
from mora.settings import Settings


class Response:
    def __init__(self, payload):
        self.payload = payload

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return False

    def read(self):
        return json.dumps(self.payload).encode("utf-8")


class FakeAi:
    def __init__(self, configured=True, translation_prompt_mode="standard"):
        self.ready = configured
        self.translation_prompt_mode = translation_prompt_mode
        self.calls = []

    def configured(self):
        return self.ready

    def translate(self, text, target):
        self.calls.append((text, target))
        return "Hello world"


class TranslationProviderTests(unittest.TestCase):
    def test_auto_never_uses_an_unconfigured_public_endpoint(self):
        client = Translator(ai=FakeAi(False), environ={},
                            argos_loader=lambda: (_ for _ in ()).throw(ImportError()))
        self.assertEqual(client.endpoint, "")
        self.assertFalse(client.configured("en"))
        with self.assertRaisesRegex(TranslationError, "No translation service"):
            client.translate("Hallo", "en")

    def test_existing_ai_connection_is_the_zero_setup_fallback(self):
        ai = FakeAi()
        client = Translator(ai=ai, environ={},
                            argos_loader=lambda: (_ for _ in ()).throw(ImportError()))
        self.assertEqual(client.provider_name("en"), "AI")
        self.assertEqual(client.translate("Hallo Welt", "en"), "Hello world")
        self.assertEqual(ai.calls, [("Hallo Welt", "en")])

    def test_explicit_libretranslate_endpoint_wins_and_uses_auto_detection(self):
        seen = []

        def open_(request, timeout):
            seen.append((request, timeout))
            return Response({"translatedText": "Hello"})

        client = Translator(ai=FakeAi(), opener=open_, environ={
            "MORA_TRANSLATE_URL": "https://translate.example.test/translate",
            "MORA_TRANSLATE_API_KEY": "local-secret",
        }, argos_loader=lambda: (_ for _ in ()).throw(ImportError()))
        self.assertEqual(client.translate("Hallo", "en"), "Hello")
        request, timeout = seen[0]
        body = json.loads(request.data)
        self.assertEqual(request.full_url, "https://translate.example.test/translate")
        self.assertEqual(body, {"q": "Hallo", "source": "auto", "target": "en",
                                "format": "text", "api_key": "local-secret"})
        self.assertEqual(timeout, 30)

    def test_libretranslate_mode_defaults_only_to_localhost(self):
        client = Translator(environ={"MORA_TRANSLATE_PROVIDER": "libretranslate"},
                            opener=lambda *_a, **_k: Response({"translatedText": "Hallo"}))
        self.assertTrue(client.endpoint.startswith("http://127.0.0.1:"))
        self.assertEqual(client.translate("Hello", "de"), "Hallo")

    def test_installed_argos_pair_is_preferred_to_ai(self):
        translated = Mock()
        translated.translate.return_value = "Hello"
        de, en = Mock(code="de"), Mock(code="en")
        de.get_translation.return_value = translated
        module = Mock()
        module.get_installed_languages.return_value = [de, en]
        ai = FakeAi()
        client = Translator(ai=ai, environ={}, argos_loader=lambda: module)
        self.assertEqual(client.provider_name("en"), "Argos · local")
        self.assertEqual(client.translate("Hallo", "en"), "Hello")
        translated.translate.assert_called_once_with("Hallo")
        self.assertEqual(ai.calls, [])

    def test_custom_prompt_uses_ai_instead_of_silently_ignoring_it(self):
        translated = Mock()
        de, en = Mock(code="de"), Mock(code="en")
        de.get_translation.return_value = translated
        module = Mock()
        module.get_installed_languages.return_value = [de, en]
        ai = FakeAi(translation_prompt_mode="custom")
        client = Translator(ai=ai, environ={}, argos_loader=lambda: module)
        self.assertEqual(client.chosen_provider("en"), "ai")
        self.assertEqual(client.translate("Hallo", "en"), "Hello world")
        self.assertEqual(ai.calls, [("Hallo", "en")])

    def test_bad_target_is_rejected_before_any_provider(self):
        client = Translator(ai=FakeAi())
        with self.assertRaisesRegex(TranslationError, "target language"):
            client.translate("Hallo", "fr")


class TranslationSettingTests(unittest.TestCase):
    def test_prompt_modes_default_to_standard_and_invalid_values_are_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            settings = Settings(path)
            self.assertEqual(settings.get("ai_prompt_mode"), "standard")
            self.assertEqual(settings.get("translation_prompt_mode"), "standard")
            path.write_text(json.dumps({
                "ai_prompt_mode": "invalid",
                "translation_prompt_mode": "invalid",
            }), encoding="utf-8")
            settings = Settings(path)
            self.assertEqual(settings.get("ai_prompt_mode"), "standard")
            self.assertEqual(settings.get("translation_prompt_mode"), "standard")

    def test_existing_ai_prompt_is_migrated_to_custom(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            path.write_text(json.dumps({"ai_prompt": "Kurze Sätze."}), encoding="utf-8")
            settings = Settings(path)
            self.assertEqual(settings.get("ai_prompt_mode"), "custom")
            self.assertEqual(settings.get("ai_prompt"), "Kurze Sätze.")

    def test_target_defaults_to_english_and_invalid_storage_is_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            settings = Settings(path)
            self.assertEqual(settings.get("translation_target"), "en")
            path.write_text('{"translation_target": "xx"}', encoding="utf-8")
            settings = Settings(path)
            self.assertEqual(settings.get("translation_target"), "en")

    def test_non_textual_shortcuts_default_and_invalid_storage_is_repaired(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            settings = Settings(path)
            self.assertEqual(settings.get("tools_hotkey"), "ctrl_shift_f8")
            self.assertEqual(settings.get("ai_hotkey"), "ctrl_shift_f9")
            self.assertEqual(settings.get("translation_hotkey"), "ctrl_shift_f10")
            self.assertEqual(settings.get("toggle_hotkey"), "ctrl_shift_f11")
            path.write_text('{"translation_hotkey": "not-a-shortcut"}', encoding="utf-8")
            settings = Settings(path)
            self.assertEqual(settings.get("translation_hotkey"), "ctrl_shift_f10")

    def test_recorded_shortcuts_roundtrip_and_plain_typing_is_rejected(self):
        from mora import shortcuts
        value = shortcuts.capture(0x54, ctrl=True, alt=True)
        self.assertEqual(value, "custom:54:3")
        self.assertEqual(shortcuts.resolve("translation_hotkey", value),
                         shortcuts.Shortcut(0x54, ctrl=True, alt=True))
        self.assertEqual(shortcuts.label("translation_hotkey", value), "Ctrl+Alt+T")
        with self.assertRaises(ValueError):
            shortcuts.capture(0x54)

    def test_recorded_shortcut_survives_settings_reload(self):
        from mora import shortcuts
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "settings.json"
            value = shortcuts.capture(0x4B, ctrl=True, shift=True)
            path.write_text('{"ai_hotkey": "' + value + '"}', encoding="utf-8")
            settings = Settings(path)
            self.assertEqual(settings.get("ai_hotkey"), value)


if __name__ == "__main__":
    unittest.main()
