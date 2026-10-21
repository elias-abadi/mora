"""How close does mora get to "I don't have to type anymore"? Next-word cards and phrases.

A simulated typist writes each sentence (optionally with typos). At every word
start the card may show a next word (top of the model's distribution, if
p >= --card) and while typing the typo-tolerant completion (mora.ai.suggest).
Like the product, a card carries the model's greedy continuation behind its word
when that is likely enough (a phrase); Tab takes the whole card. The user takes a
card only if ALL of it is what they meant.

Variants differ in the card bound, the phrase bound and where phrases go.
Reported: keys saved, cards shown with something unwanted (per 100 words), and
"word right, phrase wrong" = cards that would have been taken without the phrase.

usage: python eval/predict_sim.py [--set test|dev] [--rate 0.0]
"""
from __future__ import annotations

import json
import math
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.typing_sim import SETS, sentences  # noqa: E402
from eval.noise import NoiseModel  # noqa: E402
from mora.ai import suggest  # noqa: E402
from mora.ai.runtime import LocalAI, _prompt  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

SUB = "--sub" in sys.argv
WORD = re.compile(r"[A-Za-zÄÖÜäöüß][A-Za-zÄÖÜäöüß']*")


def phrase_steps(ai, ctx, cache={}, n_words=4):
    """Greedy continuation after ctx as [(word, cumulative logp), ...] (product rules)."""
    if ctx in cache:
        return cache[ctx]
    r = ai._post("/completion", {"prompt": _prompt(ctx), "n_predict": 2 * n_words, "temperature": 0,
                                 "cache_prompt": True, "n_probs": 1})
    out, text, logp, at = [], "", 0.0, 0.0
    for step in r.get("completion_probabilities", []):
        tok = step.get("token", "")
        if tok.startswith(" ") and text.strip():
            out.append((text.strip(), at))
            text = ""
            if len(out) >= n_words:
                break
        if not tok or any(ch in tok for ch in ".,;:!?\n\t()\"") or not tok.strip(" ").replace("'", "").isalpha():
            if tok and tok[:1] in ".,;:!?" and text.strip():
                out.append((text.strip(), at))
            break
        logp += step.get("logprob", -99.0)
        at = logp
        text += tok
    cache[ctx] = out
    return out


def cut(steps, bound):
    """Words of the phrase whose joint probability stays >= bound."""
    if bound is None:
        return []
    floor = math.log(bound)
    return [w for w, lp in steps if lp >= floor]


def simulate(ai, sents, rate, seed, variants, stream=False):
    from mora.engine.phrase_memory import PhraseMemory
    ch = ai.channel
    res = {name: {"keys": 0, "chars": 0, "wrong": 0, "phrase_spoiled": 0, "phrase_words": 0, "cards": 0,
                  "keys2": 0, "chars2": 0, "personal": 0}
           for name in variants}
    mems = {name: (PhraseMemory() if v.get("memory") else None) for name, v in variants.items()}
    prevs = {name: "" for name in variants}
    for si, s in enumerate(sents):
        late = si >= len(sents) // 2
        words = [(m.group(0), m.start()) for m in WORD.finditer(s)]
        nm = NoiseModel(seed=seed * 7919 + si, per_char=rate, space_insert=0, case_omit=0)
        typed_forms = []
        for w, _ in words:
            t = nm.corrupt_word(w) if rate > 0 else w
            typed_forms.append(t if t and " " not in t else w)
        for name, v in variants.items():
            r = res[name]
            mem, prev = mems[name], prevs[name]
            k0, c0 = r["keys"], r["chars"]
            i = 0 if (stream and prev) else 1       # a first word without context is typed
            if i == 1:
                r["keys"] += len(words[0][0]) + 1
                r["chars"] += len(words[0][0]) + 1
            while i < len(words):
                w, pos = words[i]
                ctx = (prev + "\n" + s[:pos]) if (stream and prev) else s[:pos]
                ctx = ctx if pos == 0 else ctx.rstrip()
                sc = ai._dist(ctx)
                want = [x.lower() for x, _ in words[i:]]
                took = 0
                # next-word card at the word start
                if SUB:
                    ai._subs(ctx, [x for x, _ in sorted(sc.tok.items(), key=lambda y: -y[1]) if len(x) >= 3][:3])
                top = sc.words()
                cards = []
                own = mem.predict(ctx) if mem is not None else None
                if own is not None and not own[0][0].isalpha():
                    own = None
                if own is not None and own[1] >= 0.5:
                    cards.append((0, own[0].lower(), mem.continuation(ctx, own[0])))
                elif v["card"] is not None and top and math.exp(top[0][1]) >= v["card"]:
                    cards.append((0, top[0][0], None))
                t = typed_forms[i]
                for n in range(1, len(t) + 1):
                    if (own is not None and own[1] >= 0.4 and own[0].lower().startswith(t[:n].lower())
                            and len(own[0]) > n):
                        cards.append((n, own[0].lower(), mem.continuation(ctx, own[0])))
                        continue
                    if SUB:
                        ai._subs(ctx, sc.sub_wanted(t[:n], 2))
                    o = suggest.offer(sc, t[:n], ch, ai.lex, bound=v["bound"])
                    if o:
                        cards.append((n, o[0], None))
                shown_prev = None
                for n, word, mine in cards:
                    phrase = []
                    if mine is not None:
                        phrase = WORD.findall(mine)
                    elif v["phrase"] is not None and (n == 0 or v["phrase_in_word"]):
                        phrase = cut(phrase_steps(ai, (ctx + " " + word).strip()), v["phrase"])
                    card = [word] + [p.lower() for p in phrase]
                    if card != shown_prev:
                        r["cards"] += 1
                    if v.get("stepwise") and card[0] == want[0]:
                        # Tab takes one word at a time: the matching start of the card
                        k = 0
                        while k < len(card) and k < len(want) and card[k] == want[k]:
                            k += 1
                        took = k
                        r["keys"] += n + k
                        r["phrase_words"] += k - 1
                        r["personal"] += k if mine is not None else 0
                        break
                    if card == want[:len(card)]:
                        took = len(card)
                        r["keys"] += n + 1
                        r["phrase_words"] += len(card) - 1
                        break
                    if card != shown_prev:
                        r["wrong"] += 1
                        if word == want[0] and len(card) > 1:
                            r["phrase_spoiled"] += 1
                    shown_prev = card
                if not took:
                    r["keys"] += len(t) + 1
                    took = 1
                for k in range(took):
                    r["chars"] += len(words[i + k][0]) + 1
                i += took
            if late:
                r["keys2"] += r["keys"] - k0
                r["chars2"] += r["chars"] - c0
            if mem is not None:
                mem.learn(s, continues=True)
            prevs[name] = (prev + "\n" + s)[-600:] if prev else s
    n_words = sum(len(WORD.findall(s)) for s in sents)
    out = {}
    for name, r in res.items():
        out[name] = {"saved%": round(100 * (1 - r["keys"] / r["chars"]), 1),
                     "wrong/100w": round(100 * r["wrong"] / n_words, 1),
                     "spoiled_by_phrase/100w": round(100 * r["phrase_spoiled"] / n_words, 1),
                     "words_via_phrase%": round(100 * r["phrase_words"] / n_words, 1),
                     "saved%_2nd_half": round(100 * (1 - r["keys2"] / max(1, r["chars2"])), 1),
                     "words_from_own_phrases%": round(100 * r["personal"] / n_words, 1)}
    return out


def main():
    args = sys.argv
    which = args[args.index("--set") + 1] if "--set" in args else "test"
    rate = float(args[args.index("--rate") + 1]) if "--rate" in args else 0.0
    model = args[args.index("--model") + 1] if "--model" in args else None
    lang = args[args.index("--lang") + 1] if "--lang" in args else "en"
    if lang == "de" and model is None:
        model = "mora-v2-q8_0.gguf"          # the product's German model (main.LOCAL_AI_DE_MODEL)
    ai = LocalAI(BASE / "mora" / "data" / f"dict_{lang}.tsv", Channel(), model=model, threads=4)
    ai.lang = lang
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    V = lambda card, phrase, inword=True, bound=0.45: {"card": card, "phrase": phrase,
                                                        "phrase_in_word": inword, "bound": bound}
    variants = {
        "now: card .6, phrase .4 everywhere": V(0.6, 0.4),
        "no phrases": V(0.6, None),
        "phrase .4 only on next-word card": V(0.6, 0.4, False),
        "phrase .6": V(0.6, 0.6),
        "card .5, phrase .6": V(0.5, 0.6),
        "card .4, phrase .6": V(0.4, 0.6),
        "card .3, phrase .6": V(0.3, 0.6),
        "card .5, no phrases": V(0.5, None),
        "stepwise Tab, card .5, phrase .2": dict(V(0.5, 0.2), stepwise=True),
        "stepwise Tab, card .4, phrase .1": dict(V(0.4, 0.1), stepwise=True),
    }
    variants["stepwise + own phrases"] = dict(V(0.5, 0.2), stepwise=True, memory=True)
    if "--memory" in args:
        variants = {k: variants[k] for k in ("stepwise Tab, card .5, phrase .2", "stepwise + own phrases")}
    if "--few" in args:
        variants = {k: variants[k] for k in ("now: card .6, phrase .4 everywhere", "stepwise Tab, card .5, phrase .2")}
    if "--many" in args:
        variants = {"stepwise card .5 bound .45": dict(V(0.5, 0.2), stepwise=True),
                    "stepwise card .4 bound .35": dict(V(0.4, 0.2, True, 0.35), stepwise=True),
                    "stepwise card .3 bound .3": dict(V(0.3, 0.2, True, 0.3), stepwise=True)}
    t0 = time.perf_counter()
    path = SETS.get(which) or BASE / "eval" / f"{which}.txt"
    res = simulate(ai, sentences(path), rate, 1, variants, stream="--stream" in args)
    ai.stop()
    print(f"set={which} rate={rate} model={ai.model} ({time.perf_counter() - t0:.0f} s)")
    for k, v in res.items():
        print(f"{k:38s} {json.dumps(v)}")


if __name__ == "__main__":
    main()
