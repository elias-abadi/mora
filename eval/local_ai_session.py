"""End-to-end check of the local AI inside the engine, without the keyboard hook.

Types noisy English sentences key by key into a real Engine with a real
LocalAI. AI results are applied the way the hook does it: from a queue,
after the keys typed so far, through Engine.ai_apply. A small pause after
each word imitates human typing speed (default 120 ms per word).

usage: python eval/local_ai_session.py [--n 20] [--pause 0.12] [--seed 3]
"""
from __future__ import annotations

import queue
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.noise import NoiseModel  # noqa: E402
from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.core import Engine  # noqa: E402
from mora.settings import DEFAULTS  # noqa: E402


class Screen:
    def __init__(self):
        self.buf: list[str] = []

    def apply(self, actions):
        for a in actions:
            if a[0] == "edit":
                _, back, text = a
                if back:
                    del self.buf[len(self.buf) - back:]
                self.buf.extend(text)

    @property
    def text(self):
        return "".join(self.buf)


def main():
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 20
    pause = float(sys.argv[sys.argv.index("--pause") + 1]) if "--pause" in sys.argv else 0.12
    seed = int(sys.argv[sys.argv.index("--seed") + 1]) if "--seed" in sys.argv else 3
    use_ai = "--no-ai" not in sys.argv
    cfg = dict(DEFAULTS, language="en")
    eng = Engine(BASE / "mora" / "data", language="en", get_setting=cfg.get, load_personal=False)
    q: "queue.Queue" = queue.Queue()
    ai = None
    if use_ai:
        ai = LocalAI(BASE / "mora" / "data" / "dict_en.tsv", eng.channel)
        ai.on_result = q.put
        ai.start()
        t = time.time()
        while not ai.ready and time.time() - t < 90:
            time.sleep(0.2)
        assert ai.ready, "local AI did not start"
        eng.ai = ai
    sents = [l.strip() for l in (BASE / "eval" / "sentences_en.txt").read_text(encoding="utf-8").splitlines()
             if l.strip() and not l.startswith("#")][:n]
    nm = NoiseModel(seed=seed, per_char=0.05, case_omit=0.3, comma_omit=0.5, space_omit=0.0)
    words_total = words_wrong_in = words_wrong_out = 0
    ai_edits = 0
    for s in sents:
        eng.recent.reset()
        eng.reset(start_certain=True, clean_start=True)
        while not q.empty():
            q.get_nowait()
        scr = Screen()
        noisy = nm.corrupt(s)

        def drain():
            nonlocal ai_edits
            while True:
                try:
                    item = q.get_nowait()
                except queue.Empty:
                    return
                if item[0] == "correct":
                    acts = eng.ai_apply(item[1], item[2])
                    if acts:
                        ai_edits += 1
                    scr.apply(acts)

        for ch in noisy:
            acts = eng.key(ch)
            scr.apply(acts)
            scr.buf.append(ch)
            if ch == " " and ai is not None:
                time.sleep(pause)
            drain()
        if ai is not None:
            time.sleep(0.6)
            drain()
        out = scr.text
        gw, iw, ow = s.split(), noisy.split(), out.split()
        words_total += len(gw)
        words_wrong_in += sum(a != b for a, b in zip(iw, gw)) + abs(len(iw) - len(gw))
        words_wrong_out += sum(a != b for a, b in zip(ow, gw)) + abs(len(ow) - len(gw))
        if "--show" in sys.argv:
            print("IN :", noisy)
            print("OUT:", out)
            print("GLD:", s)
            print()
    print({"ai": use_ai, "words": words_total, "wrong_in": words_wrong_in, "wrong_out": words_wrong_out,
           "ai_edits": ai_edits, **(ai.snapshot() if ai else {})})
    if ai:
        ai.stop()


if __name__ == "__main__":
    main()
