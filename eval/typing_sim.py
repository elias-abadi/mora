"""Simulated typist on the product model: what is left wrong, how many keys, how calm the card.

Every word of the sentences is typed key by key with typos from mora's noise
model (all words, `--rate` per character). After each key the autofill strategy
may show a card; the simulated user presses Tab as soon as the card shows the
word they mean (cost: the keys so far + Tab, Tab adds the space). Without Tab,
the word ends with a space and the word correction (LocalAI.decide) decides.

Reported per strategy:
  left wrong   words that end up different from the intended word (lower case)
  keys         keystrokes per intended character (incl. spaces), lower is better
  wrong cards  cards shown with a word the user did not mean, per 100 words
  card churn   card appears / changes its word / vanishes, per word (calm = low)

The left context is the clean intended text (as in local_ai_bench.py), so all
strategies see the same model calls and differ only in their decisions.

usage: python eval/typing_sim.py [--set dev|test] [--rate 0.05] [--seed 1]
"""
from __future__ import annotations

import json
import math
import random
import re
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.noise import NoiseModel  # noqa: E402
from mora.ai.runtime import LocalAI  # noqa: E402
from mora.ai import scorer as scorer_mod  # noqa: E402
from mora.engine.channel import Channel  # noqa: E402

WORD = re.compile(r"[A-Za-z][A-Za-z']*")
SETS = {"test": BASE / "eval" / "sentences_en.txt",
        "dev": Path("C:/idee/lokal-ki/eval/en_dev.txt")}


def sentences(path: Path) -> list[str]:
    return [l.strip() for l in path.read_text(encoding="utf-8").splitlines()
            if l.strip() and not l.startswith("#")]


def build_items(sents, rate, seed):
    rng = random.Random(seed)
    out = []
    for si, s in enumerate(sents):
        nm = NoiseModel(seed=seed * 7919 + si, per_char=rate, space_insert=0, case_omit=0)
        for m in list(WORD.finditer(s))[1:]:
            w = m.group(0)
            t = w
            for _ in range(5):
                t = nm.corrupt_word(w)
                if t and " " not in t:
                    break
            if not t or " " in t:
                t = w
            out.append({"ctx": s[:m.start()].rstrip(), "w": w, "typed": t, "prev": out[-1] if out and out[-1]["sent"] == si else None, "sent": si})
            rng.random()
    return out


def run_sim(items, strategies, decisions, dists, channel):
    res = {}
    for name, strat in strategies.items():
        wrong = keys = chars = wrong_cards = churn = tabs = 0
        typo_words = typo_fixed = 0
        for k, it in enumerate(items):
            w, t = it["w"].lower(), it["typed"]
            sc = dists[k]
            chars += len(w) + 1
            shown = None
            taken = False
            state = {}
            for n in range(1, len(t) + 1):
                offer = strat(sc, t[:n], channel, state)
                word = offer[0] if offer else None
                if word != shown:
                    churn += 1
                    shown = word
                    if word is not None and word != w:
                        wrong_cards += 1
                if word == w and (len(w) > n or t[:n].lower() != w):
                    keys += n + 1
                    taken = True
                    tabs += 1
                    break
            if shown is not None and not taken:
                churn += 1          # the card vanishes at the space
            if t.lower() != w:
                typo_words += 1
            if not taken:
                keys += len(t) + 1
                final = decisions[k]
                if final != w:
                    wrong += 1
                elif t.lower() != w:
                    typo_fixed += 1
            elif t.lower() != w:
                typo_fixed += 1
        n = len(items)
        res[name] = {"left_wrong%": round(100 * wrong / n, 2), "keys/char": round(keys / chars, 4),
                     "saved%": round(100 * (1 - keys / chars), 1), "tabs%": round(100 * tabs / n, 1),
                     "wrong_cards/100w": round(100 * wrong_cards / n, 1), "churn/word": round(churn / n, 3),
                     "typos_fixed%": round(100 * typo_fixed / max(1, typo_words), 1)}
    return res


# --------------------------------------------------------------- strategies

def exact(bound):
    def f(sc, typed, channel, state):
        opts = sc.complete(typed, n=1)
        if opts and opts[0][1] >= bound and len(opts[0][0]) > len(typed):
            return opts[0]
        return None
    return f


def main():
    args = sys.argv
    which = args[args.index("--set") + 1] if "--set" in args else "dev"
    rate = float(args[args.index("--rate") + 1]) if "--rate" in args else 0.05
    seed = int(args[args.index("--seed") + 1]) if "--seed" in args else 1
    only = args[args.index("--only") + 1].split(",") if "--only" in args else None
    channel = Channel()
    ai = LocalAI(BASE / "mora" / "data" / "dict_en.tsv", channel)
    ai.start()
    while not ai.ready:
        time.sleep(0.2)
    items = build_items(sentences(SETS[which]), rate, seed)
    t0 = time.perf_counter()
    dists = [ai._dist(it["ctx"]) for it in items]
    decisions = [ai.decide(it["ctx"], it["typed"])[0] for it in items]
    ms = 1000 * (time.perf_counter() - t0) / len(items)
    from eval import typing_strategies as S
    strategies = {"exact@0.5 (now)": exact(0.5), "exact@0.6": exact(0.6), "exact@0.4": exact(0.4)}
    strategies.update(S.strategies(ai.lex))
    if only:
        strategies = {k: v for k, v in strategies.items() if any(o in k for o in only)}
    extra = S.lookback(ai, items, decisions, gate=(args[args.index("--gate") + 1] if "--gate" in args else "all")) if hasattr(S, "lookback") and "--lookback" in args else None
    from mora.ai import suggest as product
    strategies["product (mora.ai.suggest)"] = lambda sc, typed, ch, st: (lambda o: o[:2] if o else None)(
        product.offer(sc, typed, ch, ai.lex))
    for b in ():
        strategies[f"product@{b}"] = (lambda bb: lambda sc, typed, ch, st: (lambda o: o[:2] if o else None)(
            product.offer(sc, typed, ch, ai.lex, bound=bb)))(b)
    t1 = time.perf_counter()
    n_calls = 0
    for k, it in enumerate(items[:300]):
        for n in range(1, len(it["typed"]) + 1):
            product.offer(dists[k], it["typed"][:n], channel, ai.lex)
            n_calls += 1
    offer_ms = 1000 * (time.perf_counter() - t1) / max(1, n_calls)
    res = run_sim(items, strategies, decisions, dists, channel)
    if "--second" in args:
        second = list(decisions)
        t2 = time.perf_counter()
        looked = 0
        for k, it in enumerate(items):
            nxt = items[k + 1] if k + 1 < len(items) and items[k + 1]["prev"] is it else None
            if nxt is None:
                continue
            if product.suspicious(ai.lex, it["typed"], decisions[k]):
                looked += 1
            second[k] = product.second_look(ai, it["ctx"], it["typed"], decisions[k], decisions[k + 1])
        print(f"second look: {looked} words looked at, {1000 * (time.perf_counter() - t2) / max(1, looked):.0f} ms each")
        res.update({k + " + second look": v for k, v in run_sim(
            items, {"product (mora.ai.suggest)": strategies["product (mora.ai.suggest)"],
                    "exact@0.5 (now)": strategies["exact@0.5 (now)"]}, second, dists, channel).items()})
    print(f"offer() {offer_ms:.2f} ms per key")
    ai.stop()
    print(f"set={which} rate={rate} seed={seed} words={len(items)} typo_words="
          f"{sum(1 for it in items if it['typed'].lower() != it['w'].lower())} model_ms/word={ms:.0f}")
    for k, v in res.items():
        print(f"{k:28s} {json.dumps(v)}")
    if extra:
        print("lookback", json.dumps(extra))
    if "--residual" in args:
        for r in residual(items, decisions):
            print("  residual", r)


def residual(items, decisions):
    return [(it["ctx"][-30:], it["typed"], decisions[k], it["w"]) for k, it in enumerate(items)
            if decisions[k] != it["w"].lower()]


if __name__ == "__main__":
    main()
