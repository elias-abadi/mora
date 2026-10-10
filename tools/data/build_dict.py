'Build dictionaries from Leipzig case-preserving news counts and informal FrequencyWords subtitle counts. Normalize both to occurrences per billion and mix their frequencies; casing comes from Leipzig. See docs/DATA.md for attribution and data licenses. Run as python -m tools.data.build_dict --lang de --leipzig PATH --subs PATH.'
from __future__ import annotations

import argparse
import unicodedata
from collections import defaultdict
from pathlib import Path

from mora.engine.lexicon import ONE_LETTER_BY_LANGUAGE, is_word_form

# Weight both registers. Informal subtitles receive slightly more weight than news because
# typical input is chat and email.
WEIGHT_NEWS = 0.45
WEIGHT_SUBS = 0.55

# Threshold for treating a word as capitalized. Sentence starts inflate uppercase counts, so the
# threshold must be well above 0.5.
CAPITAL_THRESHOLD = 0.62

# Between this bound and its complement both casings occur regularly; retain both.
BOTH_CASES_MIN = 0.22

MAX_WORDS = 120_000
# Minimum length, with language-specific single-letter exceptions from ONE_LETTER_BY_LANGUAGE.
# English a and I must remain available.
MIN_LEN = 2
SINGLE_LETTER: frozenset = frozenset()
MAX_LEN = 30

# Narrow reviewed data repairs, not blanket removal of apostrophe-free words: can, won, Don,
# haven, Ain, well, were, hell, shed, shell, wont, cant and wed have independent meanings and
# retain their rates.
EN_FRAGMENT_REPAIRS = {w: w + "'t" for w in
                       "didn doesn isn wasn wouldn couldn aren shouldn weren hasn hadn needn".split()}
EN_CONTRACTION_REPAIRS = dict(pair.split(":") for pair in (
    "dont:don't im:i'm youre:you're didnt:didn't ive:i've doesnt:doesn't "
    "isnt:isn't wasnt:wasn't theyre:they're aint:ain't havent:haven't "
    "couldnt:couldn't arent:aren't youll:you'll youve:you've wouldnt:wouldn't "
    "weve:we've youd:you'd shouldnt:shouldn't mustve:must've hed:he'd"
).split())


def repair_english_counts(counts: dict[str, float]) -> dict[str, float]:
    'Transfer only counts assigned to an unambiguously incorrect form; do not renormalize.'
    fixed = dict(counts)
    for wrong, target in (EN_FRAGMENT_REPAIRS | EN_CONTRACTION_REPAIRS).items():
        mass = fixed.pop(wrong, 0.0)
        if mass:
            fixed[target] = fixed.get(target, 0.0) + mass
    return fixed

def is_plain_word(word: str) -> bool:
    if len(word) > MAX_LEN:
        return False
    if len(word) < MIN_LEN and word not in SINGLE_LETTER:
        return False
    if not is_word_form(word):
        return False
    # Reject malformed encoding and non-Latin scripts. Use the engine's word-structure rule for
    # straight apostrophes between letters; typographic apostrophes are neither normalized nor
    # added as trie characters.
    for ch in word:
        if ch != "'" and "LATIN" not in unicodedata.name(ch, ""):
            return False
    return True


def read_leipzig(path: Path) -> dict[str, int]:
    'Read id, word and count columns, preserving original spelling.'
    counts: dict[str, int] = {}
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.rstrip("\n").split("\t")
            if len(parts) < 3:
                continue
            word, freq = parts[1], parts[2]
            if not is_plain_word(word):
                continue
            try:
                counts[word] = counts.get(word, 0) + int(freq)
            except ValueError:
                continue
    return counts


def read_subtitles(path: Path) -> dict[str, int]:
    """Format: word frequency, entirely lowercase."""
    counts: dict[str, int] = {}
    with path.open("r", encoding="utf-8", errors="replace") as f:
        for line in f:
            parts = line.split()
            if len(parts) != 2:
                continue
            word, freq = parts[0].lower(), parts[1]
            if not is_plain_word(word):
                continue
            try:
                counts[word] = counts.get(word, 0) + int(freq)
            except ValueError:
                continue
    return counts


def casing_profile(news: dict[str, int]) -> dict[str, tuple[str, float]]:
    'Return the capitalized variant and its share of the word count.'
    lower_count: dict[str, int] = defaultdict(int)
    upper_count: dict[str, int] = defaultdict(int)
    best_upper: dict[str, tuple[int, str]] = {}

    for word, freq in news.items():
        key = word.lower()
        if word.isupper() and len(word) > 1:
            continue  # All-capital acronyms and shouting do not supply casing evidence.
        if word[0].isupper():
            upper_count[key] += freq
            if freq > best_upper.get(key, (0, ""))[0]:
                best_upper[key] = (freq, word)
        else:
            lower_count[key] += freq

    profile: dict[str, tuple[str, float]] = {}
    for key in set(lower_count) | set(upper_count):
        up, low = upper_count.get(key, 0), lower_count.get(key, 0)
        total = up + low
        share = up / total if total else 0.0
        form = best_upper.get(key, (0, key[:1].upper() + key[1:]))[1]
        profile[key] = (form, share)
    return profile


def normalise(counts: dict[str, int]) -> dict[str, float]:
    """Absolute Haeufigkeiten -> Vorkommen pro Milliarde (korpusunabhaengig)."""
    total = sum(counts.values()) or 1
    return {word: freq * 1e9 / total for word, freq in counts.items()}


def build(leipzig_path: Path, subs_path: Path, out_path: Path, language: str = "de") -> None:
    news_raw = read_leipzig(leipzig_path)
    subs_raw = read_subtitles(subs_path)
    print(f"  Leipzig:     {len(news_raw):>7} word forms")
    print(f"  Subtitles:  {len(subs_raw):>7} word forms")

    profile = casing_profile(news_raw)

    # Lowercase and normalize both sources to make their frequencies comparable.
    news_folded: dict[str, int] = defaultdict(int)
    for word, freq in news_raw.items():
        news_folded[word.lower()] += freq

    news_pb = normalise(dict(news_folded))
    subs_pb = normalise(subs_raw)

    merged: dict[str, float] = {}
    for key in set(news_pb) | set(subs_pb):
        merged[key] = WEIGHT_NEWS * news_pb.get(key, 0.0) + WEIGHT_SUBS * subs_pb.get(key, 0.0)

    if language == "en":
        merged = repair_english_counts(merged)

    # Break equal-frequency ties deterministically, including at MAX_WORDS. Set iteration order
    # is unstable.
    ranked = sorted(merged.items(), key=lambda kv: (-kv[1], kv[0]))[:MAX_WORDS]

    rows: list[tuple[str, int]] = []
    both = 0
    for key, score in ranked:
        form, share = profile.get(key, (key[:1].upper() + key[1:], 0.0))
        if BOTH_CASES_MIN <= share <= 1 - BOTH_CASES_MIN:
            # Both casings can carry different meanings, as with dank/Dank and sie/Sie. Retain
            # both and divide frequency by the observed ratio so no meaning disappears.
            rows.append((form, max(1, round(score * share))))
            rows.append((key, max(1, round(score * (1 - share)))))
            both += 1
        elif share >= CAPITAL_THRESHOLD:
            rows.append((form, max(1, round(score))))
        else:
            rows.append((key, max(1, round(score))))

    # lower() can introduce characters, such as U+0130 becoming i plus U+0307. Validate the final
    # form against the trie alphabet too.
    lines = [f"{word}\t{count}" for word, count in rows if is_plain_word(word)]
    out_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(f"  -> {out_path.name}: {len(lines)} entries ({both} words with both casings)")
    print("     Top 15:", ", ".join(line.split("\t")[0] for line in lines[:15]))


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", required=True, choices=["de", "en"], help="de or en")
    ap.add_argument("--leipzig", required=True, type=Path)
    ap.add_argument("--subs", required=True, type=Path)
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args()

    global SINGLE_LETTER
    SINGLE_LETTER = ONE_LETTER_BY_LANGUAGE.get(args.lang, frozenset())
    out = args.out or Path(__file__).resolve().parents[2] / "mora" / "data" / f"dict_{args.lang}.tsv"
    print(f"[{args.lang}]")
    build(args.leipzig, args.subs, out, language=args.lang)


if __name__ == "__main__":
    main()
