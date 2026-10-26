"""The local editing model for the shortcut revision (grammar, punctuation, phrasing).

A second llama.cpp server with a small instruct model, started on the first
revision and stopped again after `IDLE_S` without use, so it costs memory only
while someone actually revises text. It speaks the OpenAI chat API, so
`ai_improver` sends it the same guarded prompt and checks the answer with the
same fidelity rules as any provider.

Nothing here is on the typing path.
"""
from __future__ import annotations

import json
import re
import logging
import os
import socket
import subprocess
import threading
import time
import urllib.request
from pathlib import Path
from typing import Optional

from mora.ai.runtime import _BELOW_NORMAL, _NO_WINDOW, default_runtime_dir

log = logging.getLogger(__name__)

# Own model mora-v2 (Qwen3-0.6B trained on repairs, de + en): checkpoint at step 300 of
# 1526 - already close to Qwen3.5-4B (en 13 vs 11, de 24 vs 23 errors left) at a
# quarter of the size and ~5x faster (eval/local_editor_bench.py).
DEFAULT_EDITOR = "mora-v3-q8_0.gguf"   # mora-v2 + real typed English (teacher pairs): repairs only
# The shortcut revision: an instruct model that may also restructure sentences
# (Qwen3-4B-Instruct-2507, Apache-2.0, Q4_K_M 2.5 GB; loaded on first use only).
REWRITE_MODEL = os.environ.get("MORA_REWRITE_MODEL") or "Qwen3-4B-Instruct-2507-Q4_K_M.gguf"
IDLE_S = 300.0
# mora's own model was trained on "<fix> corrupted <to> clean": no chat template,
# and the answer mostly copies the input - drafted by n-gram lookup (fast on CPU).
FIX, TO = "<fix> ", " <to> "
REFINE = "<refine> "


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


_DE_WORDS = frozenset("der die das und ist nicht ich du wir sie er es ein eine als auch mit von zu den dem "
                      "im auf für bitte danke heute morgen".split())
_EN_WORDS = frozenset("the and is not you we they he she it a an as also with of to in on for please "
                      "thanks today tomorrow".split())


def _replay(eng, text: str) -> str:
    """The text as mora's engine leaves it after typing it, line by line."""
    lines = text.split("\n")
    out = []
    for line in lines:
        if not line.strip():
            out.append(line)
            continue
        eng.recent.reset()
        eng.reset(start_certain=True, clean_start=True)
        buf: list[str] = []

        def apply(actions):
            for a in actions:
                if a[0] == "edit":
                    _, back, new = a
                    if back:
                        del buf[len(buf) - back:]
                    buf.extend(new)

        for ch in line + " ":
            apply(eng.key(ch))
            buf.append(ch)
        apply(eng.finish_line())
        out.append("".join(buf)[:-1] if "".join(buf).endswith(" ") else "".join(buf))
    return "\n".join(out)


class LocalEditor:
    def __init__(self, runtime_dir: Optional[Path] = None, model: Optional[str] = None,
                 threads: int = 0) -> None:
        self.runtime_dir = runtime_dir or default_runtime_dir()
        self.model = model or os.environ.get("MORA_LOCAL_EDITOR_MODEL") or DEFAULT_EDITOR
        # at most 4: 397 vs 339 ms per sentence against 8 threads, same output (2026-10-18);
        # the check waits for a typing pause anyway
        self.threads = threads or max(2, min(4, (os.cpu_count() or 4) // 2))
        self._proc: Optional[subprocess.Popen] = None
        self._url = ""
        self._used = 0.0
        self._lock = threading.Lock()
        self._watch: Optional[threading.Thread] = None
        self.raw = self.model.startswith("mora-")
        # mora-r* (the shortcut revision, distilled from the refine teacher) was trained
        # with the task word "<refine> "; the repair models with "<fix> "
        self.task = REFINE if self.model.startswith("mora-r") else FIX
        # mora's own rule engines for the selection, per language, loaded on the first
        # revision in that language and freed with the model (see `prepare`).
        self._engines: dict = {}
        self.data_dir = Path(__file__).resolve().parents[1] / "data"

    def available(self) -> bool:
        return (self.runtime_dir is not None
                and (self.runtime_dir / "models" / self.model).exists()
                and ((self.runtime_dir / "bin" / "llama-server.exe").exists()
                     or (self.runtime_dir / "bin" / "llama.dll").exists()))

    def _dll_args(self, port: int) -> tuple[list[str], dict]:
        """The same API from a Python child over llama.dll (mora/ai/llama_dll.py): Smart
        App Control blocks llama-server on some machines (runtime.LocalAI._dll_args)."""
        from mora.ai.llama_dll import child_command
        cmd, env = child_command()
        args = cmd + ["-m", str(self.runtime_dir / "models" / self.model),
                      "--bin", str(self.runtime_dir / "bin"), "--host", "127.0.0.1", "--port", str(port),
                      "-t", str(self.threads), "-np", "1", "-c", "8192"]
        return args, env

    def _spawn(self, args: list[str], env: Optional[dict] = None) -> subprocess.Popen:
        if env is None:
            from mora.ai.runtime import CACHE_RAM_MB      # no gigabytes of old prompts in RAM
            env = dict(os.environ, LLAMA_ARG_CACHE_RAM=CACHE_RAM_MB)
        proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, env=env,
                                stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW | _BELOW_NORMAL)
        from mora.ai.procs import adopt
        adopt(proc)
        return proc

    def endpoint(self, timeout: float = 90.0) -> str:
        """The chat endpoint; starts the server if needed (blocking, a few seconds)."""
        with self._lock:
            self._used = time.monotonic()
            if self._proc is not None and self._proc.poll() is None:
                return self._url
            if not self.available():
                raise RuntimeError("The local editing model is not installed.")
            port = _free_port()
            args = [str(self.runtime_dir / "bin" / "llama-server.exe"),
                    "-m", str(self.runtime_dir / "models" / self.model),
                    "--host", "127.0.0.1", "--port", str(port), "-t", str(self.threads),
                    "-tb", str(self.threads), "-c", "8192", "-np", "1", "--no-webui"]
            if self.raw:
                args += ["--spec-type", "ngram-simple", "--spec-ngram-simple-size-n", "3",
                         "--spec-ngram-simple-size-m", "16"]
            else:
                args += ["--jinja"]
            backend = os.environ.get("MORA_AI_BACKEND", "")
            dll = backend == "dll" or not (self.runtime_dir / "bin" / "llama-server.exe").exists()
            try:
                self._proc = self._spawn(*self._dll_args(port)) if dll else self._spawn(args)
            except OSError:
                if backend:
                    raise RuntimeError("The local editing model could not start.") from None
                log.warning("local editor: llama-server could not start, using llama.dll")
                self._proc, dll = self._spawn(*self._dll_args(port)), True
            base = f"http://127.0.0.1:{port}"
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline:
                if self._proc.poll() is not None:
                    # the exe may start and then die on its blocked llama-server-impl.dll
                    if not dll and not backend:
                        log.warning("local editor: server exited, using llama.dll instead")
                        self._proc, dll = self._spawn(*self._dll_args(port)), True
                        continue
                    raise RuntimeError("The local editing model could not start.")
                try:
                    with urllib.request.urlopen(base + "/health", timeout=1) as r:
                        if r.status == 200:
                            break
                except Exception:
                    time.sleep(0.25)
            else:
                self.stop()
                raise RuntimeError("The local editing model did not start in time.")
            self._url = base + ("/completion" if self.raw else "/v1/chat/completions")
            log.info("local editor ready (%s)", self.model)
            if self._watch is None or not self._watch.is_alive():
                self._watch = threading.Thread(target=self._idle_watch, daemon=True, name="mora-local-editor")
                self._watch.start()
            return self._url

    def revise(self, text: str) -> str:
        """Own model only: the repaired text (blocking). Checks happen in ai_improver."""
        url = self.endpoint()
        body = {"prompt": self.task + text + TO, "n_predict": int(len(text) / 2) + 64, "temperature": 0,
                "cache_prompt": False, "stop": ["<fix>", "<refine>"],
                "mora_draft": True}      # llama_dll: drafts looked up in the text itself
        req = urllib.request.Request(url, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                out = json.loads(r.read())
        finally:
            self.touch()
        return out.get("content", "").strip()

    def language_of(self, text: str, fallback: str = "en") -> str:
        from mora.engine.language_guess import LanguageGuess
        guess = LanguageGuess(window=40)
        guess.note_text(text)
        found = guess.guess()
        if found:
            return found
        # Too few function words for the guess: umlauts and common words decide.
        words = re.findall(r"[a-zäöüß]+", text.lower())
        de = sum(c in text for c in "äöüßÄÖÜ") + sum(w in _DE_WORDS for w in words)
        en = sum(w in _EN_WORDS for w in words)
        if de != en:
            return "de" if de > en else "en"
        return fallback

    def prepare(self, text: str, fallback: str = "en") -> str:
        """Type the text once through mora's own engine first: spelling, commas and
        capitalisation by its rules. Measured on the revision bench: German errors
        left 19 -> 10, invented words 10 -> 4; English 7 -> 5."""
        lang = self.language_of(text, fallback)
        with self._lock:
            eng = self._engines.get(lang)
            if eng is None:
                from mora.engine.core import Engine
                from mora.settings import DEFAULTS
                cfg = dict(DEFAULTS, language=lang, auto_language=False)
                eng = Engine(self.data_dir, language=lang, get_setting=cfg.get, load_personal=False)
                self._engines[lang] = eng
        return _replay(eng, text)

    def touch(self) -> None:
        self._used = time.monotonic()

    def _idle_watch(self) -> None:
        while True:
            time.sleep(15)
            with self._lock:
                if self._proc is None or self._proc.poll() is not None:
                    return
                if time.monotonic() - self._used > IDLE_S:
                    log.info("local editor idle - stopped to free memory")
                    self._stop_locked()
                    return

    def _stop_locked(self) -> None:
        self._engines.clear()
        if self._proc is not None:
            try:
                self._proc.kill()
            except OSError:
                pass
        self._proc = None

    def stop(self) -> None:
        with self._lock:
            self._stop_locked()
