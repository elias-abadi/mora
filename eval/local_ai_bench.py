"""Word-level correction benchmark on the product code (mora.ai.runtime.LocalAI.decide).

Every word of the test sentences (index >= 1) is typed clean or with a typo
from mora's noise model; the left context is correct. Reports corrected /
broken words, time per word and exact model calls per word. A second pass
types clean sentences full of rare names and jargon (nothing may change), and
an optional personal-words pass checks that the user's own words are kept and
found as correction targets.

usage: python eval/local_ai_bench.py [--model file.gguf] [--protect path]
"""
from __future__ import annotations

import json
import random
import re
import statistics
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.noise import NoiseModel  # noqa: E402
from mora.ai.runtime import LocalAI  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

LANG = sys.argv[sys.argv.index("--lang") + 1] if "--lang" in sys.argv else "en"
WORD = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß']*")
LETTERS = re.compile(r"[A-Za-zÄÖÜäöüß]+")


def sentences(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")]


def items(sents, seed=7, corrupt=True):
    rng = random.Random(seed)
    out = []
    for si, s in enumerate(sents):
        for m in list(WORD.finditer(s))[1:]:
            w = m.group(0)
            if not LETTERS.fullmatch(w):
                continue
            typed = w
            if corrupt and rng.random() < 0.5:
                for k in range(50):
                    nm = NoiseModel(seed=seed * 1000 + si * 37 + m.start() + k * 7919, per_char=0.18,
                                    space_insert=0, case_omit=0)
                    t = nm.corrupt_word(w)
                    if t != w and t and " " not in t:
                        typed = t
                        break
            out.append({"ctx": s[:m.start()].rstrip(), "w": w, "typed": typed})
    return out


def run(ai, its, names_rule=True):
    lat = []
    calls0 = ai.stats["exact_calls"]
    for it in its:
        t = time.perf_counter()
        if names_rule and it["typed"][:1].isupper() and it["ctx"][-1:] not in ("", ".", "!", "?", ":", '"'):
            # as core._ai_boundary: a capital mid-sentence never reaches the model
            best = it["typed"].lower()
        else:
            best, _ = ai.decide(it["ctx"], it["typed"])
        lat.append(time.perf_counter() - t)
        it["out"] = best
    bad = [i for i in its if i["typed"] != i["w"]]
    good = [i for i in its if i["typed"] == i["w"]]
    lat.sort()
    if "--show-missed" in sys.argv:
        for i in bad:
            if i["out"] != i["w"].lower():
                print(f"   missed: {i['typed']} -> {i['out']} (want {i['w']})   | ...{i['ctx'][-40:]}")
    if "--show-broken" in sys.argv:
        for i in good:
            if i["out"] != i["w"].lower():
                print(f"   broken: {i['w']} -> {i['out']}   | ...{i['ctx'][-40:]}")
    return {"fixed%": round(100 * sum(i["out"] == i["w"].lower() for i in bad) / max(1, len(bad)), 1),
            "broken%": round(100 * sum(i["out"] != i["w"].lower() for i in good) / max(1, len(good)), 1),
            "ms_med": round(1000 * statistics.median(lat), 1), "ms_p90": round(1000 * lat[int(.9 * len(lat))], 1),
            "exact_per_word": round((ai.stats["exact_calls"] - calls0) / len(its), 2)}


def main():
    model = sys.argv[sys.argv.index("--model") + 1] if "--model" in sys.argv else (
        "mora-v2-q8_0.gguf" if LANG == "de" else None)
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{LANG}.tsv", Channel(), model=model, threads=4)
    ai.lang = LANG
    ai.start()
    t = time.time()
    while not ai.ready and time.time() - t < 90:
        time.sleep(0.2)
    assert ai.ready
    test = sentences(BASE / "eval" / f"sentences_{LANG}.txt")
    print("test   ", json.dumps(run(ai, items(test), names_rule=LANG == "en")))
    protect = Path(sys.argv[sys.argv.index("--protect") + 1]) if "--protect" in sys.argv else \
        Path(f"C:/idee/lokal-ki/eval/{LANG}_protect.txt")
    if protect.exists():
        print("protect file", protect)
        print("protect", json.dumps(run(ai, items(sentences(protect), corrupt=False), names_rule=LANG == "en")))
    if LANG != "en":
        ai.stop()
        return
    # personal words: lowercase jargon that would otherwise be at risk
    own = {"kubectl": 3.0, "pnpm": 3.0, "lowkey": 3.0, "gzipped": 3.0, "webhook": 3.0, "tahini": 3.0}
    ai.update_personal(own)
    checks = [("Just run", "kubectl", "kubectl"), ("Just run", "kubetcl", "kubectl"),
              ("The repo uses", "pnmp", "pnpm"), ("That party was", "lowkey", "lowkey"),
              ("extra", "tahin", "tahini")]
    got = [(typed, ai.decide(ctx, typed)[0], want) for ctx, typed, want in checks]
    print("personal", sum(g == w for _, g, w in got), "/", len(got), got)
    ai.stop()


if __name__ == "__main__":
    main()
