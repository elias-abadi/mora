"""llama.cpp in-process: the llama-server API mora uses, over llama.dll.

Smart App Control blocks llama-server.exe (and llama-server-impl.dll) on some
machines while llama.dll, ggml*.dll and the other llama tools load fine
(CodeIntegrity 3077, 2026-10-22). Without the server the local AI was simply
off. This module speaks the same small HTTP API (/health, /completion,
/tokenize, /detokenize) from a Python child process, so runtime.LocalAI works
unchanged: `python -m mora.ai.llama_dll -m model.gguf --port N -t 2 -np 4 -c 2048`.

What it does better than the server for mora's pattern of calls:
  - one unified KV cache: a slot takes the longest prefix any idle slot holds
    (llama_memory_seq_cp shares the cells, nothing is recomputed) - four beam
    hypotheses over the same context evaluate only their own last tokens
  - all requests in flight are decoded as ONE batch (like the server's slots)
  - n_probs over the full vocabulary costs one argpartition, no JSON of 400
    pieces built by a C++ server and parsed again

Semantics follow llama-server: probabilities are the raw softmax of the logits
(post_sampling_probs false, temperature 0 or -1), logit_bias only steers which
token is taken, generation stops at an end-of-generation token.
"""
from __future__ import annotations

import ctypes as C
import json
import math
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Optional

try:
    import numpy as np
except Exception:        # pragma: no cover - the slow path without numpy
    np = None


class _Blob(C.Structure):
    # llama_model_params / llama_context_params are returned and passed by value;
    # on Windows x64 both go through a pointer, so a larger buffer is safe. Only
    # the fields set below are touched (offsets from llama.h, build b11696).
    _fields_ = [("b", C.c_uint8 * 1024)]


class _Batch(C.Structure):
    _fields_ = [("n_tokens", C.c_int32), ("token", C.POINTER(C.c_int32)), ("embd", C.c_void_p),
                ("pos", C.POINTER(C.c_int32)), ("n_seq_id", C.POINTER(C.c_int32)),
                ("seq_id", C.POINTER(C.POINTER(C.c_int32))), ("logits", C.POINTER(C.c_int8))]


# llama_context_params offsets (checked against the defaults: n_ctx 512, n_batch 2048,
# type_k/type_v F16 at 104/108, offload_kqv..swa_full = 1 at 137..140)
_N_CTX, _N_BATCH, _N_UBATCH, _N_SEQ_MAX, _N_THREADS, _N_THREADS_BATCH = 0, 4, 8, 12, 28, 32
_KV_UNIFIED = 141


def _load(bin_dir: str):
    os.add_dll_directory(bin_dir)
    ggml = C.CDLL(os.path.join(bin_dir, "ggml.dll"))
    lib = C.CDLL(os.path.join(bin_dir, "llama.dll"))
    ggml.ggml_backend_load_all_from_path.argtypes = [C.c_char_p]
    ggml.ggml_backend_load_all_from_path(bin_dir.encode())
    lib.llama_backend_init()
    lib.llama_model_default_params.restype = _Blob
    lib.llama_context_default_params.restype = _Blob
    lib.llama_model_load_from_file.argtypes = [C.c_char_p, _Blob]
    lib.llama_model_load_from_file.restype = C.c_void_p
    lib.llama_init_from_model.argtypes = [C.c_void_p, _Blob]
    lib.llama_init_from_model.restype = C.c_void_p
    lib.llama_model_get_vocab.argtypes = [C.c_void_p]
    lib.llama_model_get_vocab.restype = C.c_void_p
    lib.llama_vocab_n_tokens.argtypes = [C.c_void_p]
    lib.llama_vocab_n_tokens.restype = C.c_int32
    lib.llama_vocab_is_eog.argtypes = [C.c_void_p, C.c_int32]
    lib.llama_vocab_is_eog.restype = C.c_bool
    lib.llama_tokenize.argtypes = [C.c_void_p, C.c_char_p, C.c_int32, C.POINTER(C.c_int32), C.c_int32,
                                   C.c_bool, C.c_bool]
    lib.llama_tokenize.restype = C.c_int32
    lib.llama_token_to_piece.argtypes = [C.c_void_p, C.c_int32, C.c_char_p, C.c_int32, C.c_int32, C.c_bool]
    lib.llama_token_to_piece.restype = C.c_int32
    lib.llama_get_memory.argtypes = [C.c_void_p]
    lib.llama_get_memory.restype = C.c_void_p
    lib.llama_memory_seq_rm.argtypes = [C.c_void_p, C.c_int32, C.c_int32, C.c_int32]
    lib.llama_memory_seq_rm.restype = C.c_bool
    lib.llama_memory_seq_cp.argtypes = [C.c_void_p, C.c_int32, C.c_int32, C.c_int32, C.c_int32]
    lib.llama_memory_seq_cp.restype = None
    lib.llama_memory_clear.argtypes = [C.c_void_p, C.c_bool]
    lib.llama_memory_clear.restype = None
    lib.llama_decode.argtypes = [C.c_void_p, _Batch]
    lib.llama_decode.restype = C.c_int32
    lib.llama_get_logits_ith.argtypes = [C.c_void_p, C.c_int32]
    lib.llama_get_logits_ith.restype = C.POINTER(C.c_float)
    lib.llama_model_chat_template.argtypes = [C.c_void_p, C.c_char_p]
    lib.llama_model_chat_template.restype = C.c_char_p
    lib.llama_chat_apply_template.argtypes = [C.c_char_p, C.POINTER(_ChatMessage), C.c_size_t, C.c_bool,
                                              C.c_char_p, C.c_int32]
    lib.llama_chat_apply_template.restype = C.c_int32
    return lib


class _ChatMessage(C.Structure):
    _fields_ = [("role", C.c_char_p), ("content", C.c_char_p)]


class _NoRoom(RuntimeError):
    pass


class _Job:
    __slots__ = ("slot", "target", "logits", "done", "error", "tail", "rows")

    def __init__(self, slot: int, target: list[int], tail: int = 1) -> None:
        self.slot, self.target = slot, target
        self.logits = None
        # logits after each of the last `tail` tokens (draft verification), in order
        self.tail = tail
        self.rows: list = []
        self.error: Optional[BaseException] = None
        self.done = threading.Event()


class Model:
    """One model, one context, `slots` sequences sharing a unified KV cache."""

    def __init__(self, model_path: str, bin_dir: str, threads: int = 2, slots: int = 4, n_ctx: int = 2048) -> None:
        self.lib = lib = _load(bin_dir)
        self.model = lib.llama_model_load_from_file(model_path.encode(), lib.llama_model_default_params())
        if not self.model:
            raise RuntimeError("model could not be loaded: " + model_path)
        cp = lib.llama_context_default_params()
        u32 = (C.c_uint32 * 9).from_buffer(cp.b)
        u32[_N_CTX // 4] = n_ctx
        u32[_N_BATCH // 4] = 512
        u32[_N_UBATCH // 4] = 512
        u32[_N_SEQ_MAX // 4] = slots
        i32 = (C.c_int32 * 9).from_buffer(cp.b)
        i32[_N_THREADS // 4] = threads
        i32[_N_THREADS_BATCH // 4] = threads
        cp.b[_KV_UNIFIED] = 1
        self.ctx = lib.llama_init_from_model(self.model, cp)
        if not self.ctx:
            raise RuntimeError("context could not be created")
        self.vocab = lib.llama_model_get_vocab(self.model)
        self.n_vocab = lib.llama_vocab_n_tokens(self.vocab)
        self.mem = lib.llama_get_memory(self.ctx)
        self.n_ctx = n_ctx
        self.slots = slots
        self.pieces: list[bytes] = [self._piece(t) for t in range(self.n_vocab)]
        self.text = [p.decode("utf-8", errors="replace") for p in self.pieces]
        self.eog = {t for t in range(self.n_vocab) if lib.llama_vocab_is_eog(self.vocab, t)}
        # slot state: the tokens its KV holds; busy = taken by a request
        self.kv: list[list[int]] = [[] for _ in range(slots)]
        self.busy = [False] * slots
        self._lock = threading.Condition()
        self._jobs: list[_Job] = []
        self._active = 0
        self.stats = {"decodes": 0, "tokens": 0, "reused": 0, "shared": 0, "ms": 0.0}
        threading.Thread(target=self._batcher, name="llama-batcher", daemon=True).start()

    # ------------------------------------------------------------ tokens

    def _piece(self, t: int) -> bytes:
        buf = C.create_string_buffer(64)
        n = self.lib.llama_token_to_piece(self.vocab, t, buf, 64, 0, True)
        if n < 0:
            buf = C.create_string_buffer(-n)
            n = self.lib.llama_token_to_piece(self.vocab, t, buf, -n, 0, True)
        return buf.raw[:max(0, n)]

    def tokenize(self, text: str, add_special: bool = True) -> list[int]:
        raw = text.encode("utf-8")
        cap = len(raw) + 8
        buf = (C.c_int32 * cap)()
        n = self.lib.llama_tokenize(self.vocab, raw, len(raw), buf, cap, add_special, True)
        if n < 0:
            cap = -n
            buf = (C.c_int32 * cap)()
            n = self.lib.llama_tokenize(self.vocab, raw, len(raw), buf, cap, add_special, True)
        return list(buf[:n])

    def detokenize(self, ids: list[int]) -> str:
        return b"".join(self.pieces[i] for i in ids).decode("utf-8", errors="replace")

    # ------------------------------------------------------------ slots

    def acquire(self, tokens: list[int]) -> int:
        with self._lock:
            while all(self.busy):
                self._lock.wait()
            best, best_n = -1, -1
            for s in range(self.slots):
                if self.busy[s]:
                    continue
                n = _common(self.kv[s], tokens)
                if n > best_n:
                    best, best_n = s, n
            self.busy[best] = True
            self._active += 1
            return best

    def release(self, slot: int) -> None:
        with self._lock:
            self.busy[slot] = False
            self._active -= 1
            self._lock.notify_all()

    def logits(self, slot: int, target: list[int], tail: int = 1):
        """Make the slot hold `target` and return the logits after its last token
        (with `tail` > 1: a list, the logits after each of the last `tail` tokens)."""
        job = _Job(slot, list(target), max(1, min(tail, len(target))))
        with self._lock:
            self._jobs.append(job)
            self._lock.notify_all()
        job.done.wait()
        if job.error is not None:
            raise job.error
        return job.rows if tail > 1 else job.logits

    def _batcher(self) -> None:
        while True:
            with self._lock:
                while not self._jobs:
                    self._lock.wait()
                # requests run in parallel (the completer asks four at once): wait until
                # every active request has its job in, at most 3 ms
                end = time.perf_counter() + 0.003
                while len(self._jobs) < self._active:
                    left = end - time.perf_counter()
                    if left <= 0:
                        break
                    self._lock.wait(left)
                jobs, self._jobs = self._jobs, []
            try:
                try:
                    self._run(jobs)
                except _NoRoom:
                    # the cache was full and is empty now: every job from its start
                    self._run([j for j in jobs if not j.done.is_set()])
            except BaseException as e:      # noqa: BLE001 - handed to the waiting request
                for j in jobs:
                    if not j.done.is_set():
                        j.error = e
                        j.done.set()

    def _run(self, jobs: list[_Job]) -> None:
        lib, mem = self.lib, self.mem
        targets = {j.slot for j in jobs}
        plan = []
        for j in jobs:
            j.rows = []
            kv = self.kv[j.slot]
            n = _common(kv, j.target)
            # a longer prefix in a slot nobody writes now: share its cells
            src, src_n = -1, n
            for s in range(self.slots):
                if s in targets:
                    continue
                m = _common(self.kv[s], j.target)
                if m > src_n:
                    src, src_n = s, m
            n = min(src_n if src >= 0 else n, len(j.target) - j.tail)    # the last tokens are evaluated again
            plan.append((j, src, n))
        for j, src, n in plan:
            if src >= 0:
                lib.llama_memory_seq_rm(mem, j.slot, -1, -1)
                lib.llama_memory_seq_cp(mem, src, j.slot, 0, n)
                self.kv[j.slot] = self.kv[src][:n]
                self.stats["shared"] += n
            else:
                lib.llama_memory_seq_rm(mem, j.slot, n, -1)
                self.kv[j.slot] = self.kv[j.slot][:n]
                self.stats["reused"] += n
        # one batch for all (split if a long prompt does not fit)
        pending = [(j, j.target[n:], n) for j, _, n in plan]
        while pending:
            chunk, size = [], 0
            rest = []
            for j, toks, start in pending:
                take = toks[:max(0, 512 - size)]
                if not take:
                    rest.append((j, toks, start))
                    continue
                chunk.append((j, take, start, len(take) == len(toks)))
                size += len(take)
                if len(take) < len(toks):
                    rest.append((j, toks[len(take):], start + len(take)))
            self._decode(chunk)
            pending = rest

    def _decode(self, chunk) -> None:
        lib = self.lib
        n = sum(len(t) for _, t, _, _ in chunk)
        tok = (C.c_int32 * n)()
        pos = (C.c_int32 * n)()
        nseq = (C.c_int32 * n)()
        seq_arr = (C.c_int32 * n)()
        seq = (C.POINTER(C.c_int32) * n)()
        out = (C.c_int8 * n)()
        k = 0
        rows = []
        for j, toks, start, last in chunk:
            for i, t in enumerate(toks):
                tok[k] = t
                pos[k] = start + i
                nseq[k] = 1
                seq_arr[k] = j.slot
                seq[k] = C.cast(C.byref(seq_arr, 4 * k), C.POINTER(C.c_int32))
                out[k] = 1 if start + i >= len(j.target) - j.tail else 0
                if out[k]:
                    rows.append((j, k, last and i == len(toks) - 1))
                k += 1
        b = _Batch(n, tok, None, pos, nseq, seq, out)
        t0 = time.perf_counter()
        r = lib.llama_decode(self.ctx, b)
        if r != 0:
            # no room in the cache: start over with an empty one
            lib.llama_memory_clear(self.mem, True)
            self.kv = [[] for _ in range(self.slots)]
            self.stats["full"] = self.stats.get("full", 0) + 1
            raise _NoRoom(f"llama_decode returned {r}")
        self.stats["decodes"] += 1
        self.stats["tokens"] += n
        self.stats["ms"] += 1000 * (time.perf_counter() - t0)
        for j, toks, start, last in chunk:
            self.kv[j.slot] = self.kv[j.slot][:start] + list(toks)
        for j, k, final in rows:
            ptr = lib.llama_get_logits_ith(self.ctx, k)
            if np is not None:
                j.logits = np.ctypeslib.as_array(ptr, shape=(self.n_vocab,)).copy()
            else:
                j.logits = ptr[:self.n_vocab]
            if j.tail > 1:
                j.rows.append(j.logits)
            if final:
                j.done.set()

    # ------------------------------------------------------------ the API

    def completion(self, body: dict) -> dict:
        prompt = body.get("prompt", "")
        tokens = self.tokenize(prompt, True) if isinstance(prompt, str) else list(prompt)
        n_predict = max(1, int(body.get("n_predict", 1)))
        n_probs = int(body.get("n_probs", 0))
        bias = {int(a): float(v) for a, v in (body.get("logit_bias") or [])}
        if not tokens:
            tokens = self.tokenize("\n", False)
        if body.get("mora_draft") and not n_probs and not bias:
            # a revision of the prompt's own text (editor.revise): drafts from the prompt
            gen, _ended = self.generate(tokens, n_predict, tokens)
            text = self.detokenize([t for t in gen if t not in self.eog])
            for stop in body.get("stop") or []:
                if stop:
                    text = text.split(stop)[0]
            return {"content": text, "completion_probabilities": [], "tokens_evaluated": len(tokens), "stop": True}
        # mora's own early stops (the server ignores them): a phrase is cut where its
        # joint probability falls below the floor or at punctuation anyway - the tokens
        # after that were computed for nothing (~55 ms each)
        floor = body.get("mora_stop_below")
        stop_chars = body.get("mora_stop_chars") or ""
        joint = 0.0
        slot = self.acquire(tokens)
        steps, gen = [], []
        try:
            seq = list(tokens)
            for _ in range(n_predict):
                if steps and floor is not None and joint < floor:
                    break
                if steps and stop_chars and any(ch in stop_chars for ch in steps[-1]["token"]):
                    break
                lg = self.logits(slot, seq)
                lp_all, top = _logprobs(lg, max(1, n_probs))
                chosen = _argmax_biased(lg, bias)
                item = {"id": chosen, "token": self.text[chosen], "logprob": float(lp_all(chosen)),
                        "bytes": list(self.pieces[chosen])}
                if n_probs:
                    item["top_logprobs"] = [{"id": int(t), "token": self.text[t], "logprob": float(v),
                                             "bytes": list(self.pieces[t])} for t, v in top[:n_probs]]
                steps.append(item)
                joint += item["logprob"]
                gen.append(chosen)
                if chosen in self.eog:
                    break
                seq.append(chosen)
        finally:
            self.release(slot)
        out = {"content": self.detokenize(gen), "completion_probabilities": steps,
               "tokens_evaluated": len(tokens), "stop": True}
        if body.get("return_tokens"):
            out["tokens"] = gen
        return out

    def chat_prompt(self, messages: list[dict]) -> str:
        """`messages` in the model's own chat template, ready for the assistant's turn."""
        tmpl = self.lib.llama_model_chat_template(self.model, None)
        if not tmpl:
            raise RuntimeError("the model has no chat template")
        keep = [(str(m.get("role", "user")).encode(), str(m.get("content", "")).encode()) for m in messages]
        arr = (_ChatMessage * len(keep))(*[_ChatMessage(r, c) for r, c in keep])
        cap = 2 * sum(len(r) + len(c) for r, c in keep) + 256
        buf = C.create_string_buffer(cap)
        n = self.lib.llama_chat_apply_template(tmpl, arr, len(keep), True, buf, cap)
        if n > cap:
            buf = C.create_string_buffer(n)
            n = self.lib.llama_chat_apply_template(tmpl, arr, len(keep), True, buf, n)
        if n < 0:
            raise RuntimeError("the chat template is not supported")
        return buf.raw[:n].decode("utf-8", errors="replace")

    def chat(self, body: dict) -> dict:
        """The OpenAI chat API, as far as mora's revision uses it: greedy, one choice."""
        messages = body.get("messages") or []
        tokens = self.tokenize(self.chat_prompt(messages), True)
        limit = max(1, int(body.get("max_tokens") or 512))
        # the text to revise: where the answer's drafts come from
        source = self.tokenize(str(messages[-1].get("content", "")) if messages else "", False)
        gen, ended = self.generate(tokens, limit, source)
        return {"choices": [{"index": 0, "message": {"role": "assistant",
                                                     "content": self.detokenize([t for t in gen if t not in self.eog])},
                             "finish_reason": "stop" if ended else "length"}],
                "usage": {"prompt_tokens": len(tokens), "completion_tokens": len(gen)}}

    DRAFT_MAX = 12

    def generate(self, tokens: list[int], limit: int, source: list[int]) -> tuple[list[int], bool]:
        """Greedy generation with drafts looked up in `source` (prompt lookup decoding).

        A revision copies most of its input: after the last tokens generated, the
        tokens that followed them in the input are a good guess for what comes
        next. Up to DRAFT_MAX of them are checked in one decode and kept as far as
        the model would have chosen them itself - the output is exactly the greedy
        one, only fewer decodes are needed (each costs as much as one token on a
        CPU that waits for memory)."""
        slot = self.acquire(tokens)
        gen: list[int] = []
        near = 0
        try:
            while len(gen) < limit:
                seq = tokens + gen
                draft, at = _lookup(seq, source, min(self.DRAFT_MAX, limit - len(gen) - 1), near) if gen else ([], 0)
                rows = self.logits(slot, seq + draft, tail=len(draft) + 1) if draft else [self.logits(slot, seq)]
                for i, lg in enumerate(rows):
                    best = int(np.argmax(lg)) if np is not None else max(range(len(lg)), key=lg.__getitem__)
                    gen.append(best)
                    self.stats["drafted"] = self.stats.get("drafted", 0) + (i < len(draft))
                    if best in self.eog:
                        return gen, True
                    if i >= len(draft) or best != draft[i] or len(gen) >= limit:
                        break
                    self.stats["accepted"] = self.stats.get("accepted", 0) + 1
                    near = at + i + 1
        finally:
            self.release(slot)
        return gen, False


def _lookup(seq: list[int], source: list[int], most: int, near: int = 0, longest: int = 3) -> tuple[list[int], int]:
    """The tokens that followed the end of `seq` in `source` (longest match first,
    the nearest one at or after `near` first - a revision walks through its input),
    and where they start."""
    if most <= 0 or not source:
        return [], near
    order = list(range(near, len(source))) + list(range(0, near))
    for n in range(min(longest, len(seq)), 0, -1):
        tail = seq[-n:]
        for i in order:
            if source[i:i + n] == tail and i + n < len(source):
                return source[i + n:i + n + most], i + n
    return [], near


def _common(a: list[int], b: list[int]) -> int:
    n = min(len(a), len(b))
    i = 0
    while i < n and a[i] == b[i]:
        i += 1
    return i


def _logprobs(lg, n: int):
    """(token -> log P, [(token, log P)] of the n likeliest), raw softmax."""
    if np is not None:
        m = float(lg.max())
        lse = m + math.log(float(np.exp(lg - m).sum()))
        n = min(n, len(lg))
        idx = np.argpartition(-lg, n - 1)[:n]
        idx = idx[np.argsort(-lg[idx])]
        return (lambda t: float(lg[t]) - lse), [(int(t), float(lg[t]) - lse) for t in idx]
    m = max(lg)
    lse = m + math.log(sum(math.exp(x - m) for x in lg))
    import heapq
    idx = heapq.nlargest(n, range(len(lg)), key=lg.__getitem__)
    return (lambda t: lg[t] - lse), [(t, lg[t] - lse) for t in idx]


def _argmax_biased(lg, bias: dict) -> int:
    if np is not None:
        best = int(lg.argmax())
        if not bias:
            return best
        bv = float(lg[best]) + bias.get(best, 0.0)
        for t, b in bias.items():
            if 0 <= t < len(lg) and float(lg[t]) + b > bv:
                best, bv = t, float(lg[t]) + b
        return best
    return max(range(len(lg)), key=lambda t: lg[t] + bias.get(t, 0.0))


# ---------------------------------------------------------------- HTTP

def serve(model: Model, host: str, port: int) -> None:
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *a):
            pass

        def _send(self, code: int, obj) -> None:
            data = json.dumps(obj).encode()
            self.send_response(code)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            if self.path.startswith("/health"):
                self._send(200, {"status": "ok"})
            elif self.path.startswith("/stats"):
                self._send(200, model.stats)
            else:
                self._send(404, {"error": "not found"})

        def do_POST(self):
            n = int(self.headers.get("Content-Length") or 0)
            try:
                body = json.loads(self.rfile.read(n) or b"{}")
                if self.path == "/completion":
                    self._send(200, model.completion(body))
                elif self.path == "/v1/chat/completions":
                    self._send(200, model.chat(body))
                elif self.path == "/tokenize":
                    ids = model.tokenize(body.get("content", ""), bool(body.get("add_special", False)))
                    if body.get("with_pieces"):
                        self._send(200, {"tokens": [{"id": i, "piece": model.text[i]} for i in ids]})
                    else:
                        self._send(200, {"tokens": ids})
                elif self.path == "/detokenize":
                    self._send(200, {"content": model.detokenize(list(body.get("tokens") or []))})
                else:
                    self._send(404, {"error": "not found"})
            except Exception as e:      # noqa: BLE001
                self._send(500, {"error": str(e)})

    ThreadingHTTPServer.daemon_threads = True
    srv = ThreadingHTTPServer((host, port), Handler)
    srv.serve_forever()


FROZEN_FLAG = "--llama-dll"


def child_command() -> tuple[list[str], dict]:
    """How to start this module as a child process, and its environment. From a
    source checkout `python -m mora.ai.llama_dll` with the package on PYTHONPATH;
    in the packaged app sys.executable is mora.exe, which has no -m - the
    launcher hands FROZEN_FLAG to main() instead."""
    env = dict(os.environ)
    if getattr(sys, "frozen", False):
        return [sys.executable, FROZEN_FLAG], env
    root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    env["PYTHONPATH"] = root + (os.pathsep + env["PYTHONPATH"] if env.get("PYTHONPATH") else "")
    return [sys.executable, "-m", "mora.ai.llama_dll"], env


def main(argv: list[str]) -> None:
    def opt(name: str, default: str) -> str:
        return argv[argv.index(name) + 1] if name in argv else default
    model_path = opt("-m", "")
    bin_dir = opt("--bin", os.environ.get("MORA_LLAMA_BIN", ""))
    if not bin_dir:
        bin_dir = os.path.join(os.path.dirname(os.path.dirname(model_path)), "bin")
    threads = int(opt("-t", "2"))
    slots = int(opt("-np", "4"))
    n_ctx = int(opt("-c", "2048"))
    model = Model(model_path, bin_dir, threads, slots, n_ctx)
    serve(model, opt("--host", "127.0.0.1"), int(opt("--port", "8080")))


if __name__ == "__main__":
    main(sys.argv[1:])
