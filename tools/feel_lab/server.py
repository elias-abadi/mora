"""mora feel lab: try card designs and suggestion logic on the real local model.

A small local web server (http://127.0.0.1:8095) in front of the product code
(mora.ai.runtime.LocalAI with the default model). The page draws the cards; the
server only answers what mora would suggest or correct. Nothing leaves the PC.

  /suggest  {ctx, typed, logic}          -> {word, p, fixes}   card for the word being typed
  /correct  {ctx, typed}                 -> {best}             word correction at the space
  /lookback {ctx, typed, decided, next}  -> {best}             second look once the next word is there
"""
from __future__ import annotations

import json
import math
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE = HERE.parents[1]
sys.path.insert(0, str(BASE))

from mora.ai import suggest as suggest_mod  # noqa: E402
from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

PORT = 8095
ai = LocalAI(BASE / "mora" / "data" / "dict_en.tsv", Channel())


def suggest(ctx: str, typed: str, logic: str) -> dict:
    sc = ai._dist(ctx)
    if not typed:
        words = sc.words()
        if words and math.exp(words[0][1]) >= 0.6:
            return {"word": words[0][0], "p": round(math.exp(words[0][1]), 3), "fixes": False}
        return {"word": None}
    if logic == "now":
        opts = sc.complete(typed, n=1)
        if opts and opts[0][1] >= 0.5:
            return {"word": opts[0][0], "p": round(opts[0][1], 3), "fixes": False}
        return {"word": None}
    got = suggest_mod.offer(sc, typed, ai.channel, ai.lex)
    if got is None:
        return {"word": None}
    w, p, fixes = got
    return {"word": w, "p": round(p, 3), "fixes": fixes}


def lookback(ctx, typed, decided, nxt) -> dict:
    best = suggest_mod.second_look(ai, ctx, typed, decided, nxt)
    return {"best": best}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _send(self, code, body, ctype):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path in ("/", "/index.html"):
            self._send(200, (HERE / "index.html").read_bytes(), "text/html; charset=utf-8")
        else:
            self._send(404, b"", "text/plain")

    def do_POST(self):
        req = json.loads(self.rfile.read(int(self.headers.get("Content-Length", 0))) or b"{}")
        t = time.perf_counter()
        try:
            if self.path == "/suggest":
                res = suggest(req.get("ctx", ""), req.get("typed", ""), req.get("logic", "new"))
            elif self.path == "/correct":
                ctx, typed = req.get("ctx", ""), req.get("typed", "")
                best = typed
                if typed and ctx.strip():
                    low, _ = ai.decide(ctx, typed)
                    if low != typed.lower():
                        best = low[:1].upper() + low[1:] if typed[:1].isupper() else low
                res = {"best": best}
            elif self.path == "/lookback":
                res = lookback(req.get("ctx", ""), req.get("typed", ""), req.get("decided", ""), req.get("next", ""))
            else:
                return self._send(404, b"", "text/plain")
        except Exception as e:          # the lab must keep running
            res = {"error": repr(e)}
        res["ms"] = round(1000 * (time.perf_counter() - t), 1)
        self._send(200, json.dumps(res).encode(), "application/json")


def main():
    print("starting the local model ...", flush=True)
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    ai._dist("Hello")
    print(f"ready: http://127.0.0.1:{PORT}", flush=True)
    try:
        ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
    finally:
        ai.stop()


if __name__ == "__main__":
    main()
