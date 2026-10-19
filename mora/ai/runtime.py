"""The local model as a background service.

A llama.cpp server (CPU build) runs as a child process with below-normal
priority and two threads. mora never waits for it: the engine posts jobs, a
worker thread answers them, and results come back through `on_result` - in
the app straight into the hook's worker queue, where they are checked against
the text as it is THEN (the user may have typed on).

Jobs:
  correct  the word just finished: noisy channel over the model's next-word
           distribution plus lexicon candidates (scorer.Scorer.correct)
  dist     the next-word distribution for a context, for autofill. Latest wins:
           only the newest context is computed, older requests are dropped.

Nothing here touches the keyboard or Windows text APIs. If the server cannot be
started, `ready` stays False and mora works exactly as without it.
"""
from __future__ import annotations

import json
import logging
import math
import os
import re
import socket
import subprocess
import threading
import time
import urllib.request
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Callable, Optional

from mora.ai.scorer import LET, Lex, Scorer

log = logging.getLogger(__name__)

TOP_K = 400
CONTEXT_CHARS = 600
CACHE = 48
MAX_PENDING_CORRECTIONS = 4
OOV = 14.0
N_EXACT = 3
# Whole phrases: words are appended while their joint probability stays above
# this, at most PHRASE_WORDS of them.
PHRASE_MIN = 0.40 if os.environ.get("MORA_TAB_WORDS") == "0" else 0.20   # Tab takes a phrase word by word: a shorter sure start is enough (eval/predict_sim.py)
PHRASE_WORDS = 4
# Parallel server slots: the exact scores of one correction are decoded as one batch.
SLOTS = 4
# Context per slot: 600 characters of text are ~160 tokens plus one word. 2048
# per slot reserved ~330 MB of KV cache for nothing (765 -> ~470 MB working set).
CTX_PER_SLOT = 512
DEFAULT_MODEL = "mora-360m-q8_0.gguf"   # own model: SmolLM2-360M trained on typing text (see lokal-ki/FORSCHUNG)
_BELOW_NORMAL = 0x00004000
_NO_WINDOW = 0x08000000


def default_runtime_dir() -> Optional[Path]:
    """Where llama-server.exe and the model live: MORA_LOCAL_AI_DIR, the folder
    `local_ai` next to the package, or the research setup."""
    for cand in (os.environ.get("MORA_LOCAL_AI_DIR"),
                 str(Path(__file__).resolve().parents[2] / "local_ai"),
                 "C:/idee/lokal-ki"):
        if cand and (Path(cand) / "bin" / "llama-server.exe").exists():
            return Path(cand)
    return None


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


class LocalAI:
    def __init__(self, dict_path: Path, channel, runtime_dir: Optional[Path] = None,
                 model: Optional[str] = None, threads: int = 0) -> None:
        self.dict_path = Path(dict_path)
        self.channel = channel
        self.runtime_dir = runtime_dir or default_runtime_dir()
        self.model = model or os.environ.get("MORA_LOCAL_AI_MODEL") or DEFAULT_MODEL
        # Below-normal priority: Windows always prefers the user's programs, so the
        # model may use four cores (half of a typical CPU) without being felt.
        # 2 threads: 83 vs 81 ms per word against 4, same results (2026-10-18) - half the cores
        self.threads = threads or int(os.environ.get("MORA_LOCAL_AI_THREADS") or min(2, max(1, (os.cpu_count() or 2) // 2)))
        self.ready = False
        self.lang = "en"            # the language this model serves (main.py sets "de" for mora-v2)
        self.on_result: Optional[Callable[[tuple], None]] = None
        self.lex: Optional[Lex] = None
        self._proc: Optional[subprocess.Popen] = None
        self._base = ""
        self._cache: "OrderedDict[str, Scorer]" = OrderedDict()
        self._corrections: deque = deque()
        self._want_dist: Optional[str] = None
        self._want_sub: Optional[tuple[str, list[str]]] = None   # (ctx, first tokens): the ending in context
        self._want_phrase: Optional[str] = None
        # Sentence check (mora/ai/sentence.py): the repair model, loaded on the first
        # finished sentence. Set by main.py; None = no sentence check.
        self.editor = None
        self._sentences: deque = deque()
        self._phrases: "OrderedDict[str, str]" = OrderedDict()
        # Second look (mora/ai/suggest.second_look): the previous word, decided again
        # once the next one is there. Lowest priority; the result is applied by the
        # hook in a typing pause like the sentence check.
        self._looks: deque = deque()
        self._last_job: Optional[dict] = None
        self._cv = threading.Condition()
        self._stop = False
        self._thread: Optional[threading.Thread] = None
        self._pool = ThreadPoolExecutor(SLOTS, thread_name_prefix="mora-local-ai-exact")
        self.stats = {"corrections": 0, "changed": 0, "dists": 0, "ms_correct": 0.0, "ms_dist": 0.0,
                      "exact_calls": 0}
        self._own: dict[str, float] = {}

    def update_personal(self, words: dict[str, float]) -> None:
        """The user's own words (mora's personal model, learned from typing and the
        personal dictionary): candidates, a small bonus, and never corrected away."""
        self._own = dict(words)
        if self.lex is not None:
            self.lex.set_own(self._own)

    # ------------------------------------------------------------ lifecycle

    def start(self) -> None:
        """Start the server and the worker in the background; returns at once."""
        if self._thread is not None:
            return
        self._thread = threading.Thread(target=self._run, name="mora-local-ai", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        with self._cv:
            self._stop = True
            self._cv.notify_all()
        if self._proc is not None:
            try:
                self._proc.kill()
            except OSError:
                pass
        self.ready = False

    def _launch(self) -> bool:
        if self.runtime_dir is None:
            log.info("local AI: no runtime found")
            return False
        exe = self.runtime_dir / "bin" / "llama-server.exe"
        model = self.runtime_dir / "models" / self.model
        if not exe.exists() or not model.exists():
            log.info("local AI: missing %s or %s", exe.name, model.name)
            return False
        port = _free_port()
        args = [str(exe), "-m", str(model), "--host", "127.0.0.1", "--port", str(port),
                "-t", str(self.threads), "-tb", str(self.threads), "-c", str(CTX_PER_SLOT * SLOTS), "-np", str(SLOTS),
                "--no-webui"]
        self._proc = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW | _BELOW_NORMAL)
        from mora.ai.procs import adopt
        adopt(self._proc)
        self._base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not self._stop:
            if self._proc.poll() is not None:
                log.warning("local AI: server exited with %s", self._proc.returncode)
                return False
            try:
                with urllib.request.urlopen(self._base + "/health", timeout=1) as r:
                    if r.status == 200:
                        return True
            except Exception:
                time.sleep(0.25)
        return False

    # ------------------------------------------------------------ requests (any thread)

    def scorer(self, ctx: str) -> Optional[Scorer]:
        with self._cv:
            sc = self._cache.get(_key(ctx))
            if sc is not None:
                self._cache.move_to_end(_key(ctx))
            return sc

    def request_dist(self, ctx: str) -> None:
        if not self.ready:
            return
        with self._cv:
            if _key(ctx) in self._cache:
                return
            self._want_dist = ctx
            self._cv.notify()

    SUB_PIECES = 60

    def request_sub(self, ctx: str, firsts: list[str]) -> None:
        """Ask for the model's next piece after `ctx` + each first token (background)."""
        if not self.ready or not firsts:
            return
        with self._cv:
            self._want_sub = (ctx, list(firsts))
            self._cv.notify()

    def _subs(self, ctx: str, firsts: list) -> None:
        sc = self.scorer(ctx)
        if sc is None:
            return
        words = [w for w in firsts if isinstance(w, str) and w.startswith("=")]
        if words:
            # exact scores for whole candidate words, four at a time (SLOTS)
            todo = [w[1:] for w in words if w[1:] not in sc.exact]
            # in the usual spelling: "im Büro" -2.7 against "im büro" -11.9 (mora-v2)
            spell = (lambda x: self.lex.case.get(x, x)) if self.lex is not None else (lambda x: x)
            for w, lp in zip(todo, self._pool.map(lambda x: self.word_logp(ctx, spell(x)), todo)):
                sc.exact[w] = lp
            self.stats["exact_words"] = self.stats.get("exact_words", 0) + len(todo)
            firsts = [f for f in firsts if f not in words]
        for item in firsts:
            # (key, as written) - the model must see "Bü", not "bü"
            t, written = item if isinstance(item, tuple) else (item, sc.spelled.get(item, item))
            if t in sc.sub:
                continue
            r = self._post("/completion", {"prompt": _prompt(ctx) + " " + written, "n_predict": 1,
                                           "n_probs": self.SUB_PIECES, "temperature": 0,
                                           "cache_prompt": True, "post_sampling_probs": False})
            top = r["completion_probabilities"][0]["top_logprobs"]
            pieces: dict[str, float] = {}
            for x in top:
                piece = x["token"]
                if piece and not piece[0].isspace() and LET.fullmatch(piece.lower()):
                    k = piece.lower()
                    pieces[k] = max(pieces.get(k, -1e9), x["logprob"])
            sc.sub[t] = pieces
            self.stats["subs"] = self.stats.get("subs", 0) + 1

    def phrase_for(self, ctx: str) -> Optional[str]:
        """The cached continuation after `ctx` ("" = none worth showing), or None."""
        with self._cv:
            return self._phrases.get(_key(ctx))

    def request_phrase(self, ctx: str) -> None:
        if not self.ready:
            return
        with self._cv:
            if _key(ctx) in self._phrases:
                return
            self._want_phrase = ctx
            self._cv.notify()

    def request_sentence(self, job: dict) -> None:
        if not self.ready or self.editor is None:
            return
        with self._cv:
            self._sentences.append(job)
            while len(self._sentences) > 2:
                self._sentences.popleft()
            self._cv.notify()

    def request_correct(self, job: dict) -> None:
        if not self.ready:
            return
        with self._cv:
            self._corrections.append(job)
            while len(self._corrections) > MAX_PENDING_CORRECTIONS:
                self._corrections.popleft()
            self._cv.notify()

    # ------------------------------------------------------------ worker

    def _run(self) -> None:
        try:
            self.lex = Lex(self.dict_path)
            self.lex.set_own(self._own)
            if not self._launch():
                self.stop()
                return
            self._dist("Hello")        # warm up
            self.ready = True
            log.info("local AI ready (%s, %d threads)", self.model, self.threads)
        except Exception:
            log.exception("local AI could not start")
            self.stop()
            return
        while True:
            with self._cv:
                while (not self._stop and not self._corrections and self._want_dist is None
                       and self._want_sub is None
                       and self._want_phrase is None and not self._sentences and not self._looks):
                    self._cv.wait()
                if self._stop:
                    return
                # The next-word distribution goes first: the suggestion is what the eye
                # waits for; a correction lands a few ms later just the same.
                want = self._want_dist
                sub = self._want_sub if want is None else None
                if sub is not None:
                    self._want_sub = None
                job = (None if want is not None or sub is not None
                       else (self._corrections.popleft() if self._corrections else None))
                sentence = (self._sentences.popleft() if job is None and want is None and self._sentences
                            else None)
                phrase = (None if job is not None or want is not None or sentence is not None
                          else self._want_phrase)
                look = (self._looks.popleft() if job is None and want is None and sentence is None
                        and phrase is None and self._looks else None)
                if want is not None:
                    self._want_dist = None
                if phrase is not None:
                    self._want_phrase = None
            try:
                if sub is not None:
                    self._subs(*sub)
                    self._emit(("ready", sub[0]))
                elif job is not None:
                    self._correct(job)
                elif want is not None:
                    self._dist(want)
                    self._emit(("ready", want))
                elif sentence is not None:
                    self._check_sentence(sentence)
                elif phrase is not None:
                    self._phrase(phrase)
                    self._emit(("ready", phrase))
                elif look is not None:
                    self._second_look(look)
            except Exception:
                log.debug("local AI job failed", exc_info=True)
                if self._proc is not None and self._proc.poll() is not None:
                    log.warning("local AI server died - off until restart")
                    self.ready = False
                    return

    def _emit(self, item: tuple) -> None:
        cb = self.on_result
        if cb is not None:
            try:
                cb(item)
            except Exception:
                log.debug("local AI result could not be delivered", exc_info=True)

    def _post(self, path: str, body: dict) -> dict:
        req = urllib.request.Request(self._base + path, data=json.dumps(body).encode(),
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            return json.loads(r.read())

    def _dist(self, ctx: str) -> Scorer:
        sc = self.scorer(ctx)
        if sc is not None:
            return sc
        t = time.perf_counter()
        r = self._post("/completion", {"prompt": _prompt(ctx), "n_predict": 1, "n_probs": TOP_K,
                                       "temperature": 0, "cache_prompt": True,
                                       "post_sampling_probs": False})
        top = r["completion_probabilities"][0]["top_logprobs"]
        sc = Scorer(self.lex, [(x["token"], x["logprob"]) for x in top])
        self.stats["dists"] += 1
        self.stats["ms_dist"] += 1000 * (time.perf_counter() - t)
        with self._cv:
            self._cache[_key(ctx)] = sc
            while len(self._cache) > CACHE:
                self._cache.popitem(last=False)
        return sc

    def _check_sentence(self, job: dict) -> None:
        """Repair model on a finished sentence; only safe edits survive."""
        from mora.ai.sentence import safe_edits
        text = job["text"]
        try:
            fixed = safe_edits(text, self.editor.revise(text))
        except Exception:
            log.debug("sentence check failed", exc_info=True)
            return
        self.stats["sentences"] = self.stats.get("sentences", 0) + 1
        if fixed != text:
            self.stats["sentences_fixed"] = self.stats.get("sentences_fixed", 0) + 1
            self._emit(("sentence", job, fixed))

    def _phrase(self, ctx: str) -> str:
        """Greedy continuation after `ctx`, cut to the whole words whose joint
        probability stays >= PHRASE_MIN. Stops at punctuation and line breaks."""
        r = self._post("/completion", {"prompt": _prompt(ctx), "n_predict": 2 * PHRASE_WORDS,
                                       "temperature": 0, "cache_prompt": True, "n_probs": 1})
        text, logp, keep = "", 0.0, ""
        floor = math.log(PHRASE_MIN)
        for step in r.get("completion_probabilities", []):
            tok = step.get("token", "")
            if tok.startswith(" ") and text.strip():
                keep = text                  # the word before this token is complete
                if len(keep.split()) >= PHRASE_WORDS:
                    break
            if not tok or any(ch in tok for ch in ".,;:!?\n\t()\"") or not tok.strip(" ").replace("'", "").isalpha():
                if tok and tok[:1] in ".,;:!?" and text.strip():
                    keep = text              # punctuation ends the last word too
                break
            logp += step.get("logprob", -99.0)
            if logp < floor:
                break
            text += tok
        with self._cv:
            self._phrases[_key(ctx)] = keep
            while len(self._phrases) > CACHE:
                self._phrases.popitem(last=False)
        return keep

    def word_logp(self, ctx: str, word: str) -> float:
        """Exact log P(" word" | ctx) over the canonical tokens.

        With temperature < 0 llama-server reports the raw softmax; `logit_bias` only
        steers which token is taken. A grammar would do the same at three times the
        cost (it checks the whole vocabulary every step: 261 vs 79 ms for four tokens
        with Gemma). If the boosted pieces come out in another order - typical for a
        typo - the word is scored step by step instead; both give the grammar's value.
        """
        ids = self._post("/tokenize", {"content": " " + word, "add_special": False})["tokens"]
        r = self._post("/completion", {
            "prompt": _prompt(ctx), "n_predict": len(ids), "temperature": -1, "cache_prompt": True,
            "n_probs": 1, "logit_bias": [[i, 100] for i in set(ids)], "return_tokens": True})
        if r.get("tokens") == ids:
            return sum(p["logprob"] for p in r["completion_probabilities"])
        # A prompt that mixes text and token ids returns no probabilities (measured with
        # SmolLM2): rebuild it as text from the pieces forced so far.
        base = _prompt(ctx)
        total, prompt = 0.0, base
        for k, i in enumerate(ids):
            r = self._post("/completion", {"prompt": prompt, "n_predict": 1, "temperature": -1,
                                           "cache_prompt": True, "n_probs": 1, "logit_bias": [[i, 100]]})
            if "completion_probabilities" not in r:
                # A piece that is half a UTF-8 character ("ö" typed in English text) comes
                # back without probabilities: score the word by the grammar instead (rare).
                g = self._post("/completion", {
                    "prompt": base, "n_predict": len(ids), "temperature": 0, "cache_prompt": True,
                    "n_probs": 1, "grammar": "root ::= " + " ".join(f"<[{j}]>" for j in ids)})
                return sum(p["logprob"] for p in g["completion_probabilities"])
            total += r["completion_probabilities"][0]["logprob"]
            prompt = base + self._post("/detokenize", {"tokens": ids[:k + 1]})["content"]
        return total

    def decide(self, ctx: str, typed: str) -> tuple[str, float]:
        """The correction for one finished word (lower case), blocking."""
        word = typed.lower()
        sc = self._dist(ctx)
        wanted = sc.exact_wanted(word, self.channel, N_EXACT)
        exact = dict(zip(wanted, self._pool.map(lambda w: self.word_logp(ctx, w), wanted)))
        self.stats["exact_calls"] += len(wanted)
        typed_lp = exact.get(word) if word not in sc.tok else None
        return sc.correct(word, self.channel, OOV, typed_lp, exact=exact, n_exact=N_EXACT)

    def _correct(self, job: dict) -> None:
        t = time.perf_counter()
        ctx, typed = job["ctx"], job["typed"]
        word = typed.lower()
        best, margin = self.decide(ctx, typed)
        self._queue_look(job, best)
        self.stats["corrections"] += 1
        self.stats["ms_correct"] += 1000 * (time.perf_counter() - t)
        if best == word:
            return
        if typed[:1].isupper():
            best = best[:1].upper() + best[1:]
        self.stats["changed"] += 1
        self._emit(("correct", job, best, round(margin, 2)))

    SECOND_LOOK = os.environ.get("MORA_SECOND_LOOK", "1") != "0"
    _LAST_WORD = re.compile(r"([A-Za-z][A-Za-z']*)$")

    def _queue_look(self, job: dict, best: str) -> None:
        """Queue a second look at the word before `job`, now that `job`'s word is decided."""
        prev, self._last_job = self._last_job, {"job": job, "best": best}
        if not self.SECOND_LOOK or prev is None or "base" not in job:
            return
        pj = prev["job"]
        if pj.get("gen") != job.get("gen") or pj.get("cookie") != job.get("cookie"):
            return
        ctx = job["ctx"]
        m = self._LAST_WORD.search(ctx)
        if m is None or job["base"] + m.start() != pj["abs"]:
            return                     # the previous job is not the word right before this one
        on_screen = m.group(1)
        if on_screen.lower() not in (pj["typed"].lower(), prev["best"]):
            return
        from mora.ai.suggest import suspicious
        if not suspicious(self.lex, pj["typed"], on_screen.lower()):
            return
        with self._cv:
            self._looks.append({"gen": job["gen"], "abs": pj["abs"], "text": on_screen, "typed": pj["typed"],
                                "ctx": pj["ctx"], "next": best, "cookie": job.get("cookie")})
            while len(self._looks) > 2:
                self._looks.popleft()

    def _second_look(self, look: dict) -> None:
        from mora.ai.suggest import second_look
        t = time.perf_counter()
        on_screen = look["text"]
        best = second_look(self, look["ctx"], look["typed"], on_screen.lower(), look["next"])
        self.stats["looks"] = self.stats.get("looks", 0) + 1
        self.stats["ms_look"] = self.stats.get("ms_look", 0.0) + 1000 * (time.perf_counter() - t)
        if best == on_screen.lower():
            return
        if on_screen[:1].isupper():
            best = best[:1].upper() + best[1:]
        self.stats["looks_changed"] = self.stats.get("looks_changed", 0) + 1
        self._emit(("sentence", look, best))

    def fix(self, text: str) -> str:
        """Hotkey revision, English: a constrained word pass over the selection.

        Left to right, every word may only become a candidate the noisy channel finds
        plausible for it, given the already revised text before it. Nothing is
        reworded and nothing is invented; spacing, punctuation and line breaks stay
        as they are. Blocking - call it from a worker thread.
        """
        if not self.ready:
            raise RuntimeError("The local model is still starting.")
        out: list[str] = []
        pieces = _PIECES.findall(text)
        for k, piece in enumerate(pieces):
            done = "".join(out)
            before = done[-1:]
            after = pieces[k + 1][:1] if k + 1 < len(pieces) else ""
            if (not piece.isalpha() or len(piece) < 2 or (piece.isupper() and len(piece) > 1)
                    or (before and (before.isalnum() or before in "@/\\._-:'’#$%&"))
                    or after in ("@", "/", "\\", "'", "’", "_")
                    or (after == "." and k + 2 < len(pieces) and pieces[k + 2][:1].isalnum())):
                out.append(piece)          # punctuation, acronyms, addresses, contractions
                continue
            word = piece.lower()
            if piece[:1].isupper() and not self.lex.known(word) and done.rstrip()[-1:] not in ("", ".", "!", "?"):
                out.append(piece)          # a name
                continue
            ctx = done.rstrip()
            sc = self._dist(ctx)
            wanted = sc.exact_wanted(word, self.channel, N_EXACT)
            exact = dict(zip(wanted, self._pool.map(lambda w: self.word_logp(ctx, w), wanted)))
            best, _margin = sc.correct(word, self.channel, OOV, exact.get(word) if word not in sc.tok else None,
                                       exact=exact, n_exact=N_EXACT)
            if best == word:
                out.append(piece)
            else:
                out.append(best[:1].upper() + best[1:] if piece[:1].isupper() else best)
        return "".join(out)

    def trim(self) -> None:
        """Idle: give the server's memory back to Windows (see procs.trim)."""
        from mora.ai.procs import trim
        trim(self._proc)

    def snapshot(self) -> dict:
        s = dict(self.stats)
        n = max(1, s["corrections"])
        d = max(1, s["dists"])
        return {"ready": self.ready, "corrections": s["corrections"], "changed": s["changed"],
                "exact_per_word": round(s["exact_calls"] / n, 2),
                "ms_correct_avg": round(s["ms_correct"] / n, 1), "ms_dist_avg": round(s["ms_dist"] / d, 1)}


_PIECES = __import__("re").compile(r"[A-Za-z]+|[^A-Za-z]+")


def _key(ctx: str) -> str:
    return ctx[-CONTEXT_CHARS:]


def _prompt(ctx: str) -> str:
    ctx = ctx[-CONTEXT_CHARS:]
    # The model needs something before the first word of a field.
    return ctx if ctx.strip() else "\n"
