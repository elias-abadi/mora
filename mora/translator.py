"""Translation of explicitly selected text through replaceable providers.

The default ``auto`` mode never calls an arbitrary public service. It chooses
an explicitly configured LibreTranslate endpoint, an installed Argos language
pair, or the existing AI connection. Local translation can thus
be unlimited without making a public community server part of the product.
"""
from __future__ import annotations

from concurrent.futures import Future
import importlib
import json
import os
import socket
import threading
import urllib.error
import urllib.request

from mora.ai_improver import AiError, MAX_INPUT_CHARS, keep_frame, keep_separator


LANGUAGE_NAMES = {"de": "German", "en": "English"}
LOCAL_LIBRETRANSLATE_URL = "http://127.0.0.1:5000/translate"


class TranslationError(RuntimeError):
    """A user-facing error that never contains selected text or secrets."""


class Translator:
    """Small provider router for German/English selection translation."""

    def __init__(self, *, ai=None, opener=None, environ=None, argos_loader=None):
        self.ai = ai
        self.opener = opener or urllib.request.urlopen
        self.environ = os.environ if environ is None else environ
        self.argos_loader = argos_loader or (
            lambda: importlib.import_module("argostranslate.translate"))
        self._argos = None
        self._argos_checked = False

    @property
    def provider(self) -> str:
        value = str(self.environ.get("MORA_TRANSLATE_PROVIDER") or "auto").strip().lower()
        return value if value in {"auto", "argos", "libretranslate", "ai"} else "auto"

    @property
    def endpoint(self) -> str:
        configured = str(self.environ.get("MORA_TRANSLATE_URL") or "").strip()
        if configured:
            return configured
        return LOCAL_LIBRETRANSLATE_URL if self.provider == "libretranslate" else ""

    @staticmethod
    def source_for(target_language: str) -> str:
        # Type currently supports exactly these two writing languages. API
        # providers can auto-detect; Argos needs the other side of the pair.
        return "en" if target_language == "de" else "de"

    def _load_argos(self):
        if not self._argos_checked:
            self._argos_checked = True
            try:
                self._argos = self.argos_loader()
            # Optional native dependencies may fail for reasons other than a
            # plain ImportError (missing DLL, incompatible model runtime).
            except Exception:
                self._argos = None
        return self._argos

    def _argos_translation(self, target_language: str):
        module = self._load_argos()
        if module is None:
            return None
        source = self.source_for(target_language)
        try:
            languages = {lang.code: lang for lang in module.get_installed_languages()}
            return languages[source].get_translation(languages[target_language])
        except Exception:
            return None

    def chosen_provider(self, target_language: str) -> str | None:
        requested = self.provider
        if requested == "libretranslate":
            return "libretranslate"
        if requested == "argos":
            return "argos" if self._argos_translation(target_language) is not None else None
        if requested == "ai":
            return "ai" if self.ai is not None and self.ai.configured() else None
        # Only the AI path accepts free-form translation instructions. In
        # automatic mode a custom prompt must never be silently ignored by an
        # otherwise preferred local provider.
        if (self.ai is not None
                and getattr(self.ai, "translation_prompt_mode", "standard") == "custom"):
            return "ai" if self.ai.configured() else None
        # An endpoint is always an explicit opt-in and therefore wins. Without
        # one, private offline translation wins over the existing AI account.
        if self.endpoint:
            return "libretranslate"
        if self._argos_translation(target_language) is not None:
            return "argos"
        if self.ai is not None and self.ai.configured():
            return "ai"
        return None

    def configured(self, target_language: str = "en") -> bool:
        return self.chosen_provider(target_language) is not None

    def provider_name(self, target_language: str = "en") -> str:
        return {"argos": "Argos · local", "libretranslate": "LibreTranslate",
                "ai": "AI"}.get(self.chosen_provider(target_language), "Not connected")

    def submit(self, text: str, target_language: str):
        future = Future()

        def run():
            if not future.set_running_or_notify_cancel():
                return
            try:
                future.set_result(self.translate(text, target_language))
            except BaseException as exc:  # Future must receive worker failures.
                future.set_exception(exc)

        threading.Thread(target=run, daemon=True, name="type-translate").start()
        return future

    def translate(self, text: str, target_language: str) -> str:
        original = str(text or "")
        target = str(target_language or "").lower()
        if not original.strip():
            raise TranslationError("Select some text first.")
        if len(original) > MAX_INPUT_CHARS:
            raise TranslationError(
                f"Selection is too long (maximum {MAX_INPUT_CHARS} characters).")
        if target not in LANGUAGE_NAMES:
            raise TranslationError("This target language is not supported yet.")
        provider = self.chosen_provider(target)
        if provider is None:
            raise TranslationError("No translation service is connected.")
        if provider == "argos":
            translation = self._argos_translation(target)
            if translation is None:
                raise TranslationError("The required local Argos language model is missing.")
            try:
                revised = translation.translate(original)
            except Exception:
                raise TranslationError("Local translation failed.") from None
        elif provider == "libretranslate":
            revised = self._translate_libre(original, target)
        else:
            try:
                revised = self.ai.translate(original, target)
            except AiError as exc:
                raise TranslationError(str(exc)) from None
        if not isinstance(revised, str) or not revised.strip():
            raise TranslationError("The translator returned no text.")
        if len(revised) > max(len(original) * 4, len(original) + 1000):
            raise TranslationError("The translation changed too much. Nothing was replaced.")
        # Edges and line-break style of the selection apply to every provider, not
        # only to the AI (ai_improver.keep_frame).
        return keep_frame(original, keep_separator(original, revised))

    def _translate_libre(self, original: str, target: str) -> str:
        endpoint = self.endpoint
        if not endpoint:
            raise TranslationError("No LibreTranslate address configured.")
        payload = {"q": original, "source": "auto", "target": target, "format": "text"}
        api_key = str(self.environ.get("MORA_TRANSLATE_API_KEY") or "").strip()
        if api_key:
            payload["api_key"] = api_key
        request = urllib.request.Request(
            endpoint,
            data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "User-Agent": "mora/0.1-alpha (Windows; text-assistant)"},
            method="POST",
        )
        try:
            with self.opener(request, timeout=30) as response:
                result = json.loads(response.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            if exc.code in (401, 403):
                raise TranslationError("The translation API key was rejected.") from None
            if exc.code == 429:
                raise TranslationError("Translation rate limit reached.") from None
            raise TranslationError(f"Translation service error {exc.code}.") from None
        except (urllib.error.URLError, socket.timeout, TimeoutError):
            raise TranslationError("The translation service is unavailable.") from None
        except (UnicodeError, json.JSONDecodeError):
            raise TranslationError("The translation service returned an unreadable response.") from None
        try:
            return result["translatedText"]
        except (KeyError, TypeError):
            raise TranslationError("The response contains no translation.") from None
