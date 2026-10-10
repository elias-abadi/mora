'Build adjacent word-pair counts from Leipzig text corpora. These developer tools are optional: mora ships prebuilt tables. Count case-preserving words and punctuation, keeping held-out sentences out of training.'
from __future__ import annotations

import argparse
import json
import re
from collections import defaultdict
from pathlib import Path
from typing import Iterator

# Limit stored followers per word: the long tail adds startup memory without useful suggestions.
MAX_FOLLOWERS = 24

# Pairs below this rate are dropped (noise).
MIN_RATE = 20.0
# Minimum word and pair counts required for meaningful adjacency distributions.
MIN_HEAD_COUNT = 20
MIN_PAIR_COUNT = 2


def read_words(path: Path) -> dict[str, str]:
    ids: dict[str, str] = {}
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) >= 3:
                ids[parts[0]] = parts[1]
    return ids


def read_pairs(corpus: Path) -> dict[tuple[str, str], float]:
    'Read a Leipzig archive into {(previous, next): rate per billion}.'
    words_file = next(corpus.glob("*-words.txt"), None)
    co_file = next(corpus.glob("*-co_n.txt"), None)
    if words_file is None or co_file is None:
        raise SystemExit(f"{corpus}: -words.txt oder -co_n.txt fehlt")

    ids = read_words(words_file)
    raw: dict[tuple[str, str], int] = {}
    with co_file.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            first, second = ids.get(parts[0]), ids.get(parts[1])
            if not first or not second:
                continue
            try:
                count = int(parts[2])
            except ValueError:
                continue
            raw[(first, second)] = raw.get((first, second), 0) + count

    total = sum(raw.values()) or 1
    return {pair: count * 1e9 / total for pair, count in raw.items()}


def load_vocabulary(path: Path) -> tuple[set[str], dict[str, str]]:
    'Return both exact-case and lowercase vocabulary indexes.'
    exact: set[str] = set()
    folded: dict[str, str] = {}
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            word = line.split("\t", 1)[0]
            if word:
                exact.add(word)
                folded.setdefault(word.lower(), word)
    return exact, folded


def build(corpora: list[Path], dictionary: Path, out: Path) -> None:
    exact, folded = load_vocabulary(dictionary)
    print(f"  Word list: {len(exact)} entries")

    merged: dict[tuple[str, str], float] = defaultdict(float)
    for corpus in corpora:
        pairs = read_pairs(corpus)
        print(f"  {corpus.name}: {len(pairs)} Paare")
        for (first, second), rate in pairs.items():
            if not first or not first[0].isalpha():
                continue
            # Retain only pairs whose follower can be suggested. Other rows consume memory
            # without ever appearing.
            if second in exact:
                target = second
            elif second.lower() in folded:
                target = folded[second.lower()]
            else:
                continue
            merged[(first.lower(), target)] += rate

    followers: dict[str, list[tuple[float, str]]] = defaultdict(list)
    for (first, second), rate in merged.items():
        if rate >= MIN_RATE:
            followers[first].append((rate, second))

    lines = []
    kept = 0
    for first, items in followers.items():
        items.sort(reverse=True)
        # Normalize by all followers, including omitted rows, to avoid inflating probabilities.
        total = sum(rate for rate, _ in items)
        top = items[:MAX_FOLLOWERS]
        kept += len(top)
        cells = []
        for rate, word in top:
            cells.append(word)
            cells.append(str(max(1, round(rate))))
        lines.append("\t".join([first, str(max(1, round(total)))] + cells))

    lines.sort()
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  -> {out.name}: {len(lines)} words, {kept} continuations")

    for probe in ("sehr", "vielen", "ich", "zum", "guten", "es"):
        for line in lines:
            if line.startswith(probe + "\t"):
                cells = line.split("\t")
                pairs_text = ", ".join(
                    f"{cells[i]}({cells[i + 1]})" for i in range(2, min(12, len(cells)), 2)
                )
                print(f"     {probe:8} -> {pairs_text}")
                break


TOKEN_RE = re.compile(r"[^\W\d_]+|[,.;:!?]", re.UNICODE)


def read_sentences(paths: list[Path]) -> "Iterator[list[str]]":
    'Yield tokenized sentences, recognizing Leipzig id/tab/text records.'
    for path in paths:
        files = sorted(path.glob("*sentences*.txt")) if path.is_dir() else [path]
        for f in files:
            with f.open("r", encoding="utf-8", errors="replace") as fh:
                for line in fh:
                    # Leipzig: "<id>\t<satz>"
                    if "\t" in line:
                        line = line.split("\t", 1)[1]
                    tokens = TOKEN_RE.findall(line.strip())
                    if len(tokens) >= 2:
                        yield tokens


def build_from_sentences(paths: list[Path], dictionary: Path, out: Path) -> None:
    """Echte Nachbarschaftszaehlungen, Satzzeichen als eigene Token."""
    exact, folded = load_vocabulary(dictionary)
    counts: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
    totals: dict[str, int] = defaultdict(int)
    n_sent = 0
    for tokens in read_sentences(paths):
        n_sent += 1
        if n_sent % 200_000 == 0:
            print(f"  {n_sent} sentences")
        prev = "<s>"
        for tok in tokens:
            if tok in ",.;:!?":
                target = tok
            elif tok in exact:
                target = tok
            elif tok.lower() in folded:
                target = folded[tok.lower()]
            else:
                target = None
            if target is not None:
                counts[prev][target] += 1
                totals[prev] += 1
            prev = target if target is not None else "<s>"
    lines = []
    kept = 0
    for first, foll in counts.items():
        if totals[first] < MIN_HEAD_COUNT:
            continue
        top = sorted(foll.items(), key=lambda kv: -kv[1])[:MAX_FOLLOWERS]
        cells: list[str] = []
        for word, n in top:
            if n < MIN_PAIR_COUNT:
                continue
            cells.append(word)
            cells.append(str(n))
        if not cells:
            continue
        kept += len(cells) // 2
        lines.append("\t".join([first, str(totals[first])] + cells))
    lines.sort()
    out.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  -> {out.name}: {len(lines)} Koepfe, {kept} Fortsetzungen aus {n_sent} Saetzen")
    params = out.with_name(out.name.replace("bigrams_", "lm_").replace(".tsv", ".json"))
    if params.exists():
        data = json.loads(params.read_text(encoding="utf-8"))
        data["bigram_kind"] = "adjacency"
        params.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"  -> {params.name}: bigram_kind = adjacency")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", required=True)
    ap.add_argument("--corpus", action="append", type=Path, default=[],
                    help="Leipzig package containing *-co_n.txt co-occurrence counts")
    ap.add_argument("--sentences", action="append", type=Path, default=[],
                    help="file or folder with one sentence per line (actual adjacency)")
    args = ap.parse_args()

    base = Path(__file__).resolve().parents[2] / "mora" / "data"
    print(f"[{args.lang}]")
    if args.sentences:
        build_from_sentences(args.sentences, base / f"dict_{args.lang}.tsv",
                             base / f"bigrams_{args.lang}.tsv")
    elif args.corpus:
        build(args.corpus, base / f"dict_{args.lang}.tsv", base / f"bigrams_{args.lang}.tsv")
    else:
        raise SystemExit("--sentences oder --corpus angeben")


if __name__ == "__main__":
    main()
