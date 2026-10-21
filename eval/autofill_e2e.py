"""Autofill end to end: a real Engine with the real local AI, key by key, like the hook.

A simulated typist writes each sentence (clean, or with typos at --rate). After
every key the engine's suggestion is read as the hook does it (key with
deferred suggestion, then suggestion_actions; model answers from the queue ->
suggestion_actions again). The typist presses Tab as soon as the card's FIRST
word is the word they mean (Tab takes a phrase word by word).

Reported: keys per intended character (incl. spaces, lower = better), words
taken by Tab, wrong cards (a card word the typist did not mean, counted once
per distinct form and word, per 100 words), words left wrong.

Runs unchanged on older commits (only Engine.key/suggestion_actions/accept/ai_apply).

usage: python eval/autofill_e2e.py [--n 40] [--lang en] [--rate 0.0] [--pause 0.15] [--show]
"""
from __future__ import annotations

import json
import queue
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.core import Engine  # noqa: E402
from mora.settings import DEFAULTS  # noqa: E402

WHOLE = "--whole" in sys.argv
WORD = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß']*")


def arg(name, default):
    return type(default)(sys.argv[sys.argv.index(name) + 1]) if name in sys.argv else default


def main():
    n, lang, rate = arg("--n", 40), arg("--lang", "en"), arg("--rate", 0.0)
    pause = arg("--pause", 0.15)
    cfg = dict(DEFAULTS, language=lang, autofill=True, local_ai=True, tab_space=True)
    for kv in sys.argv:
        if kv.startswith("set:"):
            k, v = kv[4:].split("=", 1)
            cfg[k] = json.loads(v)
    # A/B switches for the parts of 2026-10-19 that reach English too
    if "--no-sub" in sys.argv and hasattr(LocalAI, "request_sub"):
        del LocalAI.request_sub             # endings / exact stem forms from the context
    if "--no-phrase" in sys.argv and hasattr(LocalAI, "phrase_for"):
        del LocalAI.phrase_for              # whole phrases on the card
    eng = Engine(BASE / "mora" / "data", language=lang, get_setting=cfg.get, load_personal=False)
    q: "queue.Queue" = queue.Queue()
    model = arg("--model", "")
    kw = {"model": model} if model else {}
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{lang}.tsv", eng.channel, **kw)
    if hasattr(ai, "lang"):
        ai.lang = lang
    ai.on_result = q.put
    ai.start()
    t = time.time()
    while not ai.ready and time.time() - t < 120:
        time.sleep(0.2)
    assert ai.ready, "local AI did not start"
    if hasattr(eng, "ai_attach"):
        eng.ai_attach(ai)
    else:
        eng.ai = ai
    src = BASE / "eval" / f"sentences_{lang}.txt"
    sents = [l.strip() for l in src.read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")][:n]
    noise = None
    if rate > 0:
        from eval.noise import NoiseModel
        noise = NoiseModel(seed=arg("--seed", 1), per_char=rate, case_omit=0.0, comma_omit=0.0, space_omit=0.0)

    keys = chars = words = taken = wrong_cards = phrase_wrong = left_wrong = 0
    latency = []
    t_run = time.time()
    for s in sents:
        if hasattr(eng, "recent"):
            eng.recent.reset()
        eng.reset(start_certain=True, clean_start=True)
        while not q.empty():
            q.get_nowait()
        screen: list[str] = []
        sug = [None]

        def take(actions):
            for a in actions:
                if a[0] == "edit":
                    _, back, text = a
                    if back:
                        del screen[len(screen) - back:]
                    screen.extend(text)
                elif a[0] == "suggest":
                    sug[0] = a[1]

        def settle(last):
            # model answers arriving while the typist moves to the next key
            end = time.perf_counter() + pause
            while True:
                left = end - time.perf_counter()
                if left <= 0:
                    return
                try:
                    item = q.get(timeout=left)
                except queue.Empty:
                    return
                if item[0] == "ready":
                    take(eng.suggestion_actions(last))
                elif item[0] == "correct":
                    take(eng.ai_apply(item[1], item[2]))

        def key(ch):
            take(eng.key(ch, defer_suggestion=True))
            screen.append(ch)
            take(eng.suggestion_actions(ch))
            settle(ch)

        tokens = [t for t in re.findall(r"\S+", s)]
        chars += len(s) + 1
        seen_wrong: set = set()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            m = WORD.match(tok)
            word = m.group(0) if m else ""
            rest = tok[len(word):]
            typed_word = noise.corrupt(word) if (noise is not None and len(word) > 2) else word
            done = False
            pos = 0
            step = 1
            while word and not done:
                cur = sug[0]
                if cur is not None:
                    shown = cur.form.split() or [""]
                    first = shown[0]
                    # whole: Tab takes the whole card (before 2026-10-19), so all of it must
                    # be meant; otherwise Tab takes the first word
                    k = len(shown) if WHOLE else 1
                    want = tokens[i:i + k]
                    if shown[:k] == want and pos < len(word) and len(want) == k:
                        t0 = time.perf_counter()
                        take(eng.accept())
                        latency.append(time.perf_counter() - t0)
                        keys += 1
                        taken += k
                        step = k
                        done = True
                        settle(" ")
                        break
                    if first and (first, i) not in seen_wrong and (
                            first.lower() != word.lower() or (len(shown) > 1 and shown != tokens[i:i + len(shown)])):
                        seen_wrong.add((first, i))
                        if first.lower() != word.lower():
                            wrong_cards += 1
                        else:
                            phrase_wrong += 1
                if pos >= len(typed_word):
                    break
                key(typed_word[pos]); keys += 1
                pos += 1
            if not done:
                for ch in rest:
                    key(ch); keys += 1
                key(" "); keys += 1
            words += step
            i += step
        settle(" ")
        time.sleep(0.3)
        settle(" ")
        out = "".join(screen)
        got = WORD.findall(out)
        gold = WORD.findall(s)
        left_wrong += sum(a != b for a, b in zip(got, gold)) + abs(len(got) - len(gold))
        if "--show" in sys.argv:
            print("OUT:", out.strip())
            print("GLD:", s)
            print()
    res = {"lang": lang, "rate": rate, "sentences": len(sents), "words": words,
           "keys_per_char": round(keys / chars, 4), "taken": taken,
           "wrong_cards_per_100w": round(100 * wrong_cards / max(1, words), 1),
           "phrase_wrong_per_100w": round(100 * phrase_wrong / max(1, words), 1),
           "left_wrong": left_wrong, "min": round((time.time() - t_run) / 60, 1)}
    print(json.dumps(res))
    ai.stop()


if __name__ == "__main__":
    main()
