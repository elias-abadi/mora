"""Does mora get better the more one writes? A learning curve on one writer's text.

A simulated typist writes eval/persona_<lang>.txt from a FRESH profile (temporary
personal model and phrase memory), key by key against the real Engine and the
real local AI - the same loop as eval/autofill_e2e.py. Reported per block of
sentences: keys saved and wrong cards; and for the last part of the file (the
test, never seen as a whole sentence) the same numbers.

  --learn off   nothing is learned: no personal words, no phrases (the baseline)
  --learn words only the personal words, no phrases
  --learn on    everything, as in the user's profile (learn_phrases on)

usage: python eval/learning_curve.py [--lang de] [--learn on] [--test 30] [--block 10]
"""
from __future__ import annotations

import json
import queue
import re
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.core import Engine  # noqa: E402
from mora.engine.phrase_memory import PhraseMemory  # noqa: E402
from mora.settings import DEFAULTS  # noqa: E402

WORD = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß']*")


def arg(name, default):
    return type(default)(sys.argv[sys.argv.index(name) + 1]) if name in sys.argv else default


def main():
    lang, learn = arg("--lang", "de"), arg("--learn", "on")
    n_test, block, pause = arg("--test", 30), arg("--block", 10), arg("--pause", 0.15)
    tmp = Path(tempfile.mkdtemp(prefix="mora-learn-"))
    cfg = dict(DEFAULTS, language=lang, autofill=True, local_ai=True, tab_space=True,
               learn_phrases=learn == "on")
    eng = Engine(BASE / "mora" / "data", language=lang, get_setting=cfg.get,
                 personal_path=tmp / f"personal_{lang}.json")
    if learn == "off":
        eng.personal.observe = lambda form, weight: None
    q: "queue.Queue" = queue.Queue()
    kw = {"model": "mora-de2-q8_0.gguf"} if lang == "de" else {}
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{lang}.tsv", eng.channel, **kw)
    ai.lang = lang
    ai.phrases = PhraseMemory(tmp / "phrases.bin")
    ai.on_result = q.put
    ai.start()
    t = time.time()
    while not ai.ready and time.time() - t < 120:
        time.sleep(0.2)
    assert ai.ready, "local AI did not start"
    eng.ai_attach(ai)
    sents = [l.strip() for l in (BASE / "eval" / f"persona_{lang}.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")]
    first_test = len(sents) - n_test
    rows = []           # per sentence: (chars, keys, words, wrong cards, own word taken)

    for si, s in enumerate(sents):
        eng.recent.reset()
        eng.reset(start_certain=True, clean_start=True)
        while not q.empty():
            q.get_nowait()
        sug = [None]

        def take(actions):
            for a in actions:
                if a[0] == "suggest":
                    sug[0] = a[1]

        def settle(last):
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
            take(eng.suggestion_actions(ch))
            settle(ch)

        tokens = re.findall(r"\S+", s)
        keys = wrong = 0
        seen_wrong: set = set()
        i = 0
        while i < len(tokens):
            tok = tokens[i]
            m = WORD.match(tok)
            word = m.group(0) if m else ""
            rest = tok[len(word):]
            done, pos, step = False, 0, 1
            while word and not done:
                cur = sug[0]
                if cur is not None:
                    # Tab inserts the WHOLE card (since 24 October): it is taken only if all
                    # of it is what comes next; the last word without its punctuation.
                    shown = cur.form.split() or [""]
                    k = 1 if getattr(Engine, "TAB_WORD_BY_WORD", False) else len(shown)
                    want = tokens[i:i + k]
                    end = WORD.match(want[-1]) if len(want) == k else None
                    fits = end is not None and shown[:k - 1] == want[:k - 1] and shown[k - 1] == end.group(0)
                    if fits and pos < len(word):
                        take(eng.accept())
                        keys += 1
                        done, step = True, k
                        settle(" ")
                        last = tokens[i + k - 1]
                        for ch in last[len(WORD.match(last).group(0)):]:
                            key(ch); keys += 1      # punctuation after the card
                        break
                    if shown[0] and (cur.form, i) not in seen_wrong:
                        seen_wrong.add((cur.form, i))
                        wrong += 1                  # a card that cannot be taken
                if pos >= len(word):
                    break
                key(word[pos]); keys += 1
                pos += 1
            if not done:
                for ch in rest:
                    key(ch); keys += 1
                key(" "); keys += 1
            i += step
        settle(" ")
        rows.append((len(s) + 1, keys, len(tokens), wrong))
    eng.reset()

    def part(rs):
        chars, keys = sum(r[0] for r in rs), sum(r[1] for r in rs)
        words = sum(r[2] for r in rs)
        return {"saved_pct": round(100 * (1 - keys / max(1, chars)), 1),
                "wrong_per_100w": round(100 * sum(r[3] for r in rs) / max(1, words), 1)}

    res = {"lang": lang, "learn": learn, "sentences": len(sents),
           "blocks": [part(rows[b:b + block])["saved_pct"] for b in range(0, len(rows), block)],
           "train": part(rows[:first_test]), "test": part(rows[first_test:]),
           "personal_words": len(eng.personal.counts),
           "phrases": len(ai.phrases.phrases()), "threshold": eng.ai_threshold()}
    print(json.dumps(res))
    ai.stop()


if __name__ == "__main__":
    main()
