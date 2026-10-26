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

import http.client
import json
import logging
import math
import os
import re
import socket
import subprocess
import threading
import time
import urllib.error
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
# A completion computed for a shorter start answers longer ones at once, normalised over
# the mass that still fits the typed letters (completion_near). MORA_NEAR_MASS=0: old way.
NEAR_MASS = os.environ.get("MORA_NEAR_MASS", "1") != "0"
# The user's own words in the exact completion (completion_near). MORA_OWN_BOOST=0: off.
OWN_BOOST = float(os.environ.get("MORA_OWN_BOOST", "1.0"))
OWN_HALF = 3.0
# ... and the words they wrote after the same context (MORA_PHRASE_BOOST=0: off).
PHRASE_BOOST = float(os.environ.get("MORA_PHRASE_BOOST", "3.0"))
# The exact completion publishes what it has after every round of its search (the card
# can come before the search is done). MORA_PARTIAL=0: only the finished answer.
PARTIAL = os.environ.get("MORA_PARTIAL", "1") != "0"
# Worker lanes: 2 = corrections/sentence checks/second looks beside the autofill jobs
# (MORA_AI_LANES=1: one worker for everything, as before).
LANES = int(os.environ.get("MORA_AI_LANES", "2"))
# Speculative distribution after a sure card's word (MORA_SPECULATE=0: off).
SPECULATE = os.environ.get("MORA_SPECULATE", "1") != "0"
# Context per slot: 600 characters of text are ~160 tokens plus one word. 2048
# per slot reserved ~330 MB of KV cache for nothing (765 -> ~470 MB working set).
CTX_PER_SLOT = 512
# llama-server keeps up to 8 GB of old prompt states in RAM by default (--cache-ram):
# the German model grew to 2.3 GB private memory in a day of typing (26 October).
# The slots' own KV cache already reuses the growing context. Set through the
# environment, which older servers without the option ignore. MORA_AI_CACHE_RAM_MB.
CACHE_RAM_MB = os.environ.get("MORA_AI_CACHE_RAM_MB", "64")
# Exact word scores include the probability that the word ends there. Default: German
# (64.7 -> 67.3 % fixed, eval/local_ai_bench.py --lang de); MORA_WORD_END=1/0 forces it.
WORD_END = {"1": True, "0": False}.get(os.environ.get("MORA_WORD_END", ""))
END_PIECES = 30
# Correction candidates from the model's completions of the first letters (MORA_MODEL_CANDS=0: off).
# German only: 68 -> 72 % fixed there; English stays at 85.6 % and only got slower.
MODEL_CANDIDATES = os.environ.get("MORA_MODEL_CANDS", "1") == "1"
DEFAULT_MODEL = "mora-360m-q8_0.gguf"   # own model: SmolLM2-360M trained on typing text (see lokal-ki/FORSCHUNG)
_BELOW_NORMAL = 0x00004000
# MORA_AI_PRIORITY=normal: measurements on a busy machine (eval/autofill_e2e.py); the
# app always runs the model below normal.
_PRIORITY = 0 if os.environ.get("MORA_AI_PRIORITY") == "normal" else _BELOW_NORMAL
_NO_WINDOW = 0x08000000


def default_runtime_dir() -> Optional[Path]:
    """Where llama-server.exe (or llama.dll) and the model live: MORA_LOCAL_AI_DIR, the folder
    `local_ai` next to the package, or the research setup."""
    import sys
    for cand in (os.environ.get("MORA_LOCAL_AI_DIR"),
                 str(Path(__file__).resolve().parents[2] / "local_ai"),
                 # packaged app: next to mora.exe, not inside _internal
                 str(Path(sys.executable).resolve().parent / "local_ai") if getattr(sys, "frozen", False) else None,
                 "C:/idee/lokal-ki"):
        if cand and any((Path(cand) / "bin" / exe).exists() for exe in ("llama-server.exe", "llama.dll")):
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
        # Speculative: the distribution after the word the card is sure of, computed
        # while nothing else waits - at the space the next card is there at once.
        self._want_spec: Optional[str] = None
        # Exact completion (mora/ai/complete.py): the model spells the word being typed.
        self._want_complete: Optional[tuple[str, str]] = None
        self._completions: "OrderedDict[tuple[str, str], list]" = OrderedDict()
        self.completer = None
        # The model's casing of completed words: (ctx key, word) -> (log P upper, log P lower)
        self._cases: "OrderedDict[tuple[str, str], tuple]" = OrderedDict()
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
        self._pool_front = ThreadPoolExecutor(SLOTS, thread_name_prefix="mora-local-ai-exact")
        self._pool_back = ThreadPoolExecutor(SLOTS, thread_name_prefix="mora-local-ai-back-exact") if LANES > 1 else None
        self._back: Optional[threading.Thread] = None
        self._completer_back = None
        self._computing: Optional[tuple[str, str]] = None
        self._local = threading.local()
        self.stats = {"corrections": 0, "changed": 0, "dists": 0, "ms_correct": 0.0, "ms_dist": 0.0,
                      "exact_calls": 0}
        self._own: dict[str, float] = {}
        self._own_low: dict[str, float] = {}

    @property
    def _pool(self) -> ThreadPoolExecutor:
        """The parallel requests of the lane this thread works for."""
        if self._pool_back is not None and threading.current_thread() is self._back:
            return self._pool_back
        return self._pool_front

    def _lane_completer(self):
        from mora.ai.complete import Completer
        if self._pool_back is not None and threading.current_thread() is self._back:
            if self._completer_back is None:
                self._completer_back = Completer(self)
            return self._completer_back
        if self.completer is None:
            self.completer = Completer(self)
        return self.completer

    def update_personal(self, words: dict[str, float]) -> None:
        """The user's own words (mora's personal model, learned from typing and the
        personal dictionary): candidates, a small bonus, and never corrected away."""
        self._own = dict(words)
        low: dict[str, float] = {}
        for w, c in words.items():
            low[w.lower()] = max(low.get(w.lower(), 0.0), c)
        self._own_low = low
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
        err = subprocess.DEVNULL
        if os.environ.get("MORA_AI_SERVER_LOG"):          # diagnosis: the server's own log
            err = open(os.environ["MORA_AI_SERVER_LOG"], "ab")
        backend = os.environ.get("MORA_AI_BACKEND", "")   # "dll" = mora/ai/llama_dll.py, "server" = only the exe
        env = None
        server_env = dict(os.environ, LLAMA_ARG_CACHE_RAM=CACHE_RAM_MB)
        if backend == "dll":
            args, env = self._dll_args(model, port)
        try:
            self._proc = subprocess.Popen(args, stdout=err, stderr=err, env=env or server_env,
                                          stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW | _PRIORITY)
        except OSError:
            # Smart App Control blocks llama-server.exe on some machines (WinError 4551)
            # while llama.dll loads: the same API from a Python child over the DLL.
            if backend:
                raise
            log.warning("local AI: llama-server could not start, using llama.dll in-process")
            args, env = self._dll_args(model, port)
            self._proc = subprocess.Popen(args, stdout=err, stderr=err, env=env,
                                          stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW | _PRIORITY)
        self.backend = "dll" if env is not None else "server"
        from mora.ai.procs import adopt
        adopt(self._proc)
        self._base = f"http://127.0.0.1:{port}"
        deadline = time.monotonic() + 60
        while time.monotonic() < deadline and not self._stop:
            if self._proc.poll() is not None:
                log.warning("local AI: server exited with %s", self._proc.returncode)
                # the exe may start and then die on its blocked llama-server-impl.dll
                # (0xC0E90002, Smart App Control): the DLL route once more
                if env is None and not backend:
                    log.warning("local AI: using llama.dll in-process instead")
                    args, env = self._dll_args(model, port)
                    self._proc = subprocess.Popen(args, stdout=err, stderr=err, env=env,
                                                  stdin=subprocess.DEVNULL, creationflags=_NO_WINDOW | _PRIORITY)
                    adopt(self._proc)
                    self.backend = "dll"
                    deadline = time.monotonic() + 60
                    continue
                return False
            try:
                with urllib.request.urlopen(self._base + "/health", timeout=1) as r:
                    if r.status == 200:
                        return True
            except Exception:
                time.sleep(0.25)
        return False

    def _dll_args(self, model: Path, port: int) -> tuple[list[str], dict]:
        from mora.ai.llama_dll import child_command
        cmd, env = child_command()
        args = cmd + ["-m", str(model), "--bin", str(self.runtime_dir / "bin"),
                      "--host", "127.0.0.1", "--port", str(port), "-t", str(self.threads),
                      "-np", str(SLOTS * max(1, LANES)), "-c", str(CTX_PER_SLOT * SLOTS)]
        return args, env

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
            for i in range(0, len(todo), SLOTS):
                if self._want_dist is not None:
                    return          # a new word started: its distribution first, this is stale
                part = todo[i:i + SLOTS]
                for w, lp in zip(part, self._pool.map(lambda x: self.word_logp(ctx, spell(x)), part)):
                    sc.exact[w] = lp
                self.stats["exact_words"] = self.stats.get("exact_words", 0) + len(part)
            firsts = [f for f in firsts if f not in words]
        for item in firsts:
            if self._want_dist is not None:
                return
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

    def completion_for(self, ctx: str, typed: str) -> Optional[list]:
        """The exact completions of `typed` after `ctx`: [(word, p), ...] ([] = none),
        or None while not computed."""
        got, exact = self.completion_near(ctx, typed)
        return got if exact else None

    def completion_near(self, ctx: str, typed: str,
                        habit: Optional[dict] = None) -> tuple[Optional[list], bool]:
        """The completions of `typed`, and whether they were computed for exactly these
        letters. Otherwise from the longest shorter start already computed, cut to the
        words that still fit: one completion takes ~100-200 ms and a key comes every
        ~150 ms, so the answer for exactly the letters on screen was never there - the
        card always ran one key behind and was never shown (eval/autofill_e2e.py)."""
        from mora.ai.complete import ranked
        k, p = _key(ctx), typed.lower()
        with self._cv:
            for n in range(len(p), -1, -1):        # down to "" (computed at the word start)
                hit = self._completions.get((k, p[:n]))
                if hit is not None:
                    break
            else:
                return None, False
        found, pruned = hit[0], hit[1]
        final = len(hit) < 3 or hit[2]
        if n < len(p):
            found = {w: v for w, v in found.items() if w.startswith(p)}
            if NEAR_MASS and found:
                # The pruned mass of the shorter start is mostly words that no longer
                # fit: P(word | the typed letters) = P(word) / P(text goes on with them),
                # the denominator from the first pieces (consistent ones counted whole).
                # Without this a near answer always looked unsure and the card waited
                # for the exact search, one or two keys late.
                mass = self._consistent_mass(k, p)
                if mass is not None:
                    have = math.log(sum(math.exp(v) for v in found.values()))
                    rest = math.log(max(math.exp(mass) - math.exp(have), 1e-12)) if mass > have else -30.0
                    pruned = rest
        own = getattr(self, "_own_low", None)
        if OWN_BOOST > 0 and own and found:
            # The user's own words weigh more than words they never write (a cache
            # model): up to 1 + OWN_BOOST times, half of that from OWN_HALF uses on.
            found = {w: v + math.log1p(OWN_BOOST * own[w] / (own[w] + OWN_HALF)) if w in own else v
                     for w, v in found.items()}
        if habit and found and PHRASE_BOOST > 0:
            # What the user wrote after exactly this context before (phrase_memory
            # .candidates): up to 1 + PHRASE_BOOST times - their style, not only their words.
            found = {w: v + math.log1p(PHRASE_BOOST * habit[w]) if w in habit else v
                     for w, v in found.items()}
        return ranked(found, pruned, typed, n=3), n == len(p) and final

    def _consistent_mass(self, key: str, p: str) -> Optional[float]:
        """log P(the next word starts with p | ctx) from the first-piece list."""
        with self._cv:
            sc = self._cache.get(key)
        if sc is None or not sc.raw:
            return None
        tot = 0.0
        for t, lp in sc.raw:
            if not t.startswith(" ") or len(t) < 2:
                continue
            w = t[1:].lower()
            if w.startswith(p) or (p.startswith(w) and w.isalpha()):
                tot += math.exp(lp)
        return math.log(tot) if tot > 0 else None

    def request_complete(self, ctx: str, typed: str) -> None:
        if not self.ready:
            return
        with self._cv:
            key = (_key(ctx), typed.lower())
            hit = self._completions.get(key)
            if (hit is not None and (len(hit) < 3 or hit[2])) or key == self._computing:
                return              # done, or being computed right now (its partial answer asked again)
            self._want_complete = (ctx, typed)
            self._cv.notify()

    def _complete(self, ctx: str, typed: str) -> list:
        from mora.ai.complete import Completer, ranked
        if self.completer is None:
            self.completer = Completer(self)
        sc = self._dist(ctx)
        t = time.perf_counter()
        cased: dict = {}
        key = (_key(ctx), typed.lower())

        def publish(found, pruned):
            # an intermediate answer: the open hypotheses count as "something else";
            # dropped as soon as a newer key is waiting (its own answer comes next)
            with self._cv:
                if self._want_complete is not None or self._want_dist is not None:
                    return False
                if not found:
                    return True
                old = self._completions.get(key)
                if old is not None and (len(old) < 3 or old[2]):
                    return False
                self._completions[key] = (dict(found), pruned, False)
            self._emit(("ready", ctx))
            return True

        with self._cv:
            self._computing = key
        try:
            found, pruned = self.completer.complete(ctx, typed, first=sc.raw, cased=cased,
                                                    publish=publish if PARTIAL else None)
        finally:
            with self._cv:
                self._computing = None
        self._note_cases(ctx, cased)
        done = not getattr(self.completer, "aborted", False)
        out = ranked(found, pruned, typed, n=3)
        self.stats["completions"] = self.stats.get("completions", 0) + 1
        self.stats["aborted"] = self.stats.get("aborted", 0) + (not done)
        self.stats["ms_complete"] = self.stats.get("ms_complete", 0.0) + 1000 * (time.perf_counter() - t)
        with self._cv:
            # kept whole: a longer typed start is answered from it at once (completion_near)
            old = self._completions.get(key)
            if not done and old is not None and (len(old) < 3 or old[2]):
                return out
            self._completions[key] = (found, pruned, done)
            self._completions.move_to_end(key)
            while len(self._completions) > 4 * CACHE:
                self._completions.popitem(last=False)
        return out

    def _note_cases(self, ctx: str, cased: dict) -> None:
        """Keep the model's casing split of each completed word (Completer.complete)."""
        k = _key(ctx)
        with self._cv:
            for wl, forms in cased.items():
                up = [v for f, v in forms.items() if f[:1].isupper() and f[1:] == wl[1:]]
                low = [v for f, v in forms.items() if f == wl]
                if not up and not low:
                    continue
                lse = lambda xs: (max(xs) + math.log(sum(math.exp(x - max(xs)) for x in xs))) if xs else None
                self._cases[(k, wl)] = (lse(up), lse(low))
                self._cases.move_to_end((k, wl))
            while len(self._cases) > 8 * CACHE:
                self._cases.popitem(last=False)

    def case_of(self, ctx: str, word: str) -> Optional[float]:
        """How much likelier the model writes `word` capitalised after `ctx`: log P(Word)
        - log P(word), +-inf if it only wrote one of them, None if not computed."""
        with self._cv:
            got = self._cases.get((_key(ctx), word.lower()))
        if got is None:
            return None
        up, low = got
        if up is None:
            return -math.inf
        if low is None:
            return math.inf
        return up - low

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

    def request_spec(self, ctx: str, complete: bool = False) -> None:
        """Compute the distribution for `ctx` when the worker has nothing else to do,
        and with `complete` the next word spelled out (the exact completion of "")."""
        if not self.ready or not SPECULATE:
            return
        with self._cv:
            hit = self._completions.get((_key(ctx), ""))
            if _key(ctx) in self._cache and (not complete or (hit is not None and (len(hit) < 3 or hit[2]))):
                return
            self._want_spec = (ctx, complete)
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
        if LANES > 1:
            # corrections, sentence checks and second looks in a lane of their own: a
            # correction (~100-400 ms) no longer holds up the card for the next word's
            # first letters - both lanes' requests are decoded in the same batches
            self._back = threading.Thread(target=self._loop, args=("back",), name="mora-local-ai-back", daemon=True)
            self._back.start()
            self._loop("front")
        else:
            self._loop("all")

    def _loop(self, lane: str) -> None:
        front, back = lane != "back", lane != "front"
        while True:
            with self._cv:
                while not self._stop and not (
                        (front and (self._want_dist is not None or self._want_sub is not None
                                    or self._want_complete is not None or self._want_phrase is not None
                                    or self._want_spec is not None))
                        or (back and (self._corrections or self._sentences or self._looks))):
                    self._cv.wait()
                if self._stop:
                    return
                # The next-word distribution goes first (8 ms): the suggestion is what the
                # eye waits for. Then a finished word's correction: it must land within
                # AI_TRAIL_MAX letters or it is dropped, and behind the completions of the
                # next word's first letters it came too late (eval/autofill_e2e.py --rate).
                want = self._want_dist if front else None
                job = (self._corrections.popleft() if back and want is None and self._corrections else None)
                busy = want is not None or job is not None
                comp = None if busy or not front else self._want_complete
                if comp is not None:
                    self._want_complete = None
                busy = busy or comp is not None
                sub = None if busy or not front else self._want_sub
                if sub is not None:
                    self._want_sub = None
                busy = busy or sub is not None
                # One job per round; whatever is not taken now stays queued (a sentence
                # or phrase taken here while an ending ran used to be dropped).
                sentence = self._sentences.popleft() if back and not busy and self._sentences else None
                busy = busy or sentence is not None
                phrase = None if busy or not front else self._want_phrase
                busy = busy or phrase is not None
                look = self._looks.popleft() if back and not busy and self._looks else None
                busy = busy or look is not None
                spec = None if busy or not front else self._want_spec
                if spec is not None:
                    self._want_spec = None
                if want is not None:
                    self._want_dist = None
                if phrase is not None:
                    self._want_phrase = None
            try:
                if comp is not None:
                    self._complete(*comp)
                    self._emit(("ready", comp[0]))
                elif sub is not None:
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
                elif spec is not None:
                    self._dist(spec[0])
                    self.stats["spec"] = self.stats.get("spec", 0) + 1
                    with self._cv:
                        idle = (self._want_dist is None and self._want_complete is None
                                and self._want_sub is None and self._want_phrase is None)
                    if spec[1] and idle:
                        self._complete(spec[0], "")
                        self.stats["spec_complete"] = self.stats.get("spec_complete", 0) + 1
            except Exception:
                log.debug("local AI job failed", exc_info=True)
                if self._proc is not None and self._proc.poll() is not None:
                    log.warning("local AI server died - off until restart")
                    self.ready = False
                    with self._cv:
                        self._stop = True
                        self._cv.notify_all()
                    return

    def _emit(self, item: tuple) -> None:
        cb = self.on_result
        if cb is not None:
            try:
                cb(item)
            except Exception:
                log.debug("local AI result could not be delivered", exc_info=True)

    def _post(self, path: str, body: dict) -> dict:
        # One kept-alive connection per thread: a new TCP connection per call left
        # thousands of sockets in TIME_WAIT once the exact completion asked the model
        # ~5 times per key - Windows ran out of them (WinError 10055).
        data = json.dumps(body).encode()
        for attempt in (0, 1):
            conn = getattr(self._local, "conn", None)
            if conn is None:
                host, port = self._base.rsplit("//", 1)[1].split(":")
                conn = http.client.HTTPConnection(host, int(port), timeout=10)
                self._local.conn = conn
            try:
                conn.request("POST", path, body=data, headers={"Content-Type": "application/json"})
                r = conn.getresponse()
                raw = r.read()
                if r.status >= 400:
                    raise urllib.error.HTTPError(self._base + path, r.status, r.reason, r.headers, None)
                return json.loads(raw)
            except (http.client.HTTPException, ConnectionError, OSError):
                conn.close()
                self._local.conn = None
                if attempt:
                    raise
        raise RuntimeError("unreachable")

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
                                       "temperature": 0, "cache_prompt": True, "n_probs": 1,
                                       # read by mora/ai/llama_dll.py only: stop where the cut is
                                       "mora_stop_below": math.log(PHRASE_MIN), "mora_stop_chars": ".,;:!?\n\t()\""})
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
        end = WORD_END if WORD_END is not None else self.lang == "de"
        r = self._post("/completion", {
            "prompt": _prompt(ctx), "n_predict": len(ids) + (1 if end else 0), "temperature": -1,
            "cache_prompt": True, "n_probs": END_PIECES if end else 1,
            "logit_bias": [[i, 100] for i in set(ids)], "return_tokens": True})
        if (r.get("tokens") or [])[:len(ids)] == ids:
            probs = r["completion_probabilities"]
            lp = sum(p["logprob"] for p in probs[:len(ids)])
            if end and len(probs) > len(ids):
                # ...and the word ENDS here: "werkstat" is no likelier than the start
                # of "werkstatt" without it (raw softmax, the bias only steers)
                mass = sum(math.exp(x["logprob"]) for x in probs[len(ids)].get("top_logprobs", [])
                           if x["token"][:1].isspace() or (x["token"][:1] and not x["token"][:1].isalnum()
                                                            and x["token"][:1] != "'"))
                lp += math.log(max(mass, 1e-4))
            return lp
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

    def _word_lp(self, ctx: str, w: str, typed: str) -> float:
        """Exact log P of a candidate in its likelier spelling: a German word that is
        verb and noun ("quietschen" / "das Quietschen", "essen" / "das Essen") is scored
        both ways - in the noun's spelling alone, "die Bremsen quietschen" lost
        against "quetschen" (-21.7 against -12.3)."""
        first = self._spelled(w, typed)
        lp = self.word_logp(ctx, first)
        if self.lang == "de" and first != w and not typed[:1].isupper():
            lp = max(lp, self.word_logp(ctx, w))
        return lp

    def _spelled(self, w: str, typed: str) -> str:
        """A candidate as the model should see it: capitalised like the typed word,
        else in its usual spelling (German nouns: "im büro" -11.9, "im Büro" -2.7)."""
        if typed[:1].isupper():
            return w[:1].upper() + w[1:]
        if self.lang == "de" and self.lex is not None:
            return self.lex.case.get(w, w)
        return w

    def decide(self, ctx: str, typed: str) -> tuple[str, float]:
        """The correction for one finished word (lower case), blocking."""
        word = typed.lower()
        sc = self._dist(ctx)
        wanted = sc.exact_wanted(word, self.channel, N_EXACT)
        exact = dict(zip(wanted, self._pool.map(lambda w: self._word_lp(ctx, w, typed), wanted)))
        # only for a word the lexicon does not know: a known word is nearly always meant,
        # and the extra searches made each correction ~100 ms slower while letters waited
        if MODEL_CANDIDATES and self.lang == "de" and not (self.lex is not None and self.lex.known(word)):
            # The model's own words for the first letters (the autofill computed most of
            # them while the word was typed): "kolaegne" -> "kollegen", "vorberditeh" ->
            # "vorbereiten" are more than two edits from the typed word, beyond the
            # lexicon's reach. Scores are whole-word probabilities (end included).
            from mora.ai.complete import Completer
            comp = self._lane_completer()
            for k in (2, 3):
                if len(word) < k + 2 or not LET.fullmatch(word[:k]):
                    continue
                found, _ = comp.complete(ctx, typed[:k], first=sc.raw)
                best = sorted(((w, v) for w, v in found.items() if w != word and abs(len(w) - len(word)) <= 3
                               and self.lex is not None and self.lex.known(w)), key=lambda x: -x[1])[:6]
                for w, v in best:
                    exact.setdefault(w, v)
        self.stats["exact_calls"] += len(wanted)
        if (word not in sc.tok and word not in exact and self.lex is not None
                and not self.lex.known(word)):
            # An unknown word is judged by the model itself, not by the flat penalty:
            # "die Bremsen quietschen" (not in the lexicon) became "quetschen" once the
            # candidates were no longer capped at the floor (Scorer.correct)
            exact[word] = self._word_lp(ctx, word, typed)
            self.stats["exact_calls"] += 1
        typed_lp = exact.get(word) if word not in sc.tok else None
        best, margin = sc.correct(word, self.channel, OOV, typed_lp, exact=exact, n_exact=N_EXACT)
        return self._keep_negation(word, best), margin

    def _keep_negation(self, word: str, best: str) -> str:
        """A typed "k" in front of an "ein" form is the negation: "kienem" may become
        "keinem", never "einem" - the meaning flips (eval/autofill_e2e.py --rate)."""
        if (self.lang == "de" and best != word and word.startswith("k") and best.startswith("ein")
                and self.lex is not None and self.lex.known("k" + best)):
            return "k" + best
        return best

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
        elif self.lang == "de" and self.lex is not None:
            best = self.lex.case.get(best, best)      # "kolaegne" -> "Kollegen" (a noun)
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
