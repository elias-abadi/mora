'Measure context-sensitive decoding on held-out sentences rather than training data.'
from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))
sys.path.insert(0, str(BASE / "eval"))

from benchmark import Tipper  # noqa: E402

WORD = re.compile(r"[^\W\d_]+")


def suitable(sentence: str) -> bool:
    # Use only words, spaces and basic punctuation to avoid also measuring numbers, quotes and
    # hyphens.
    return bool(re.fullmatch(r"[^\W\d_][^\W\d_ ,.!?']*[ ,.!?'\w]*", sentence)) and not re.search(r"[\d\"„“»«()\-–/:;]", sentence)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--language", default="de")
    ap.add_argument("--sentences", type=int, default=400)
    ap.add_argument("--show", type=int, default=0)
    args = ap.parse_args()
    path = BASE / "corpus" / f"heldout_{args.language}.txt"
    sentences = [s for s in path.read_text(encoding="utf-8").splitlines() if suitable(s)]
    step = max(1, len(sentences) // args.sentences)
    sentences = sentences[::step][:args.sentences]
    t = Tipper(args.language)
    words = peak = rank_sum = rank_count = shown = shown_correct = 0
    limits = next_shown = next_correct = 0
    examples = []
    for sentence in sentences:
        t.new_value()
        tokens = sentence.split(" ")
        for i, raw_value in enumerate(tokens):
            word = raw_value.rstrip(",.!?")
            rest = raw_value[len(word):]
            measure = i > 0 and len(word) >= 5 and word.isalpha()
            for n, ch in enumerate(word, 1):
                actions = t.e.key(ch)
                t._apply(actions)
                t.buf.append(ch)
                if measure and n == 3:
                    words += 1
                    scored = getattr(t.e.decoder, "last_scored", {}) or {}
                    ranking = sorted(scored, key=lambda f: -scored[f][0])
                    if ranking and ranking[0] == word:
                        peak += 1
                    elif len(examples) < args.show:
                        examples.append(f"{' '.join(tokens[max(0, i - 3):i])} {word[:3]}| -> "
                                         f"{ranking[:3]} (echt {word})")
                    if word in ranking:
                        rank_sum += ranking.index(word) + 1
                        rank_count += 1
                    sug = t.e.decoder.current
                    if sug is not None:
                        shown += 1
                        shown_correct += sug.form == word
            for ch in rest + (" " if i + 1 < len(tokens) else ""):
                actions = t.e.key(ch)
                t._apply(actions)
                t.buf.append(ch)
                if ch == " " and i + 1 < len(tokens):
                    limits += 1
                    sequence_of = tokens[i + 1].rstrip(",.!?")
                    sug = next((a[1] for a in actions if a[0] == "suggest" and a[1] is not None
                                and a[1].typed == ""), None)
                    if sug is not None:
                        next_shown += 1
                        next_correct += sug.form == sequence_of
    print(f"Sentences {len(sentences)}, words {words}, boundaries {limits}")
    print(f"prefix3  top correct %      {100.0 * peak / max(1, words):6.2f}")
    print(f"prefix3  mean rank        {rank_sum / max(1, rank_count):6.2f}  (in list: {100.0 * rank_count / max(1, words):.1f} %)")
    print(f"words receiving a suggestion %            {100.0 * shown / max(1, words):6.2f}")
    print(f"shown, correct %       {100.0 * shown_correct / max(1, shown):6.2f}")
    print(f"next-word shown %             {100.0 * next_shown / max(1, limits):6.2f}")
    print(f"next-word of shown, correct %       {100.0 * next_correct / max(1, next_shown):6.2f}")
    for b in examples:
        print("  ", b)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
