'Remove nonwords from dictionaries using installed Windows language packs, reviewed vocabulary and corpus evidence. Preserve editorially reviewed words; report-only mode allows inspection before writing.'
from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
sys.path.insert(0, str(ROOT))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

from mora.engine.channel import Channel  # noqa: E402
from mora.engine.spelling import distance  # noqa: E402

# The first regional provider supplies suggestions for condition 2. Other regions only contribute
# word acceptance.
REGIONS = {
    "en": ("en-US", "en-CA"),
    "de": ("de-DE", "de-AT", "de-CH"),
}

# Required frequency ratio: known typos differ by factors 260–6535, whereas centre/center differ
# by about two. A factor of 100 separates these cases comfortably.
FACTOR = 100.0

# Maximum channel alignment cost in nats. Short words require a strict bound because
# abbreviations often resemble common words by chance; longer words use the engine's _ALIGN_FLOOR
# bound.
CHANNEL_SHORT = -7.0
CHANNEL_LONG = -12.0

# Cache spell-checker responses: checking 126,000 words takes about four minutes per region and
# should not be repeated needlessly.
CACHE = ROOT / "eval" / "spellcache"


def casings(word: str) -> list[str]:
    'Yield the meaningful casing variants of one word stem.'
    forms = [word, word.lower()]
    if word[:1].islower():
        forms.append(word[:1].upper() + word[1:])
    seen, removed_values = set(), []
    for f in forms:
        if f not in seen:
            seen.add(f)
            removed_values.append(f)
    return removed_values


class Checker:
    'One native spell checker per locale, with persistent response caching.'

    def __init__(self, regions: tuple[str, ...]) -> None:
        from mora.win.spelling_win import WindowsSpeller
        self.regions = regions
        # Query the active language first for suggestions, then other languages only for
        # acceptance.
        self.all_regions = tuple(regions) + tuple(
            g for language in REGIONS for g in REGIONS[language] if g not in regions)
        self.foreign_vocabulary: set[str] = set()
        self.speller = {}
        self.memory = {}
        self.new_value = 0
        for g in self.all_regions:
            path = CACHE / f"{g}.json"
            self.memory[g] = json.loads(path.read_text("utf-8")) if path.exists() else {}
            try:
                self.speller[g] = WindowsSpeller(g)
            except Exception as errors:
                print(f"  Locale {g} unavailable ({errors}); skipping")

    def question(self, region: str, word: str):
        '(accepted, suggestions), from the cache or Windows.'
        memory = self.memory[region]
        if word in memory:
            return memory[word][0], memory[word][1]
        speller = self.speller.get(region)
        if speller is None:
            return True, []                 # a missing region removes nothing
        try:
            result = speller.check(word)
        except Exception:
            return True, []
        answer = [bool(result.correct), list(result.suggestions)]
        memory[word] = answer
        self.new_value += 1
        return answer[0], answer[1]

    def accepted(self, word: str) -> str | None:
        'Return the locale accepting the word in any meaningful casing.'
        for region in self.all_regions:
            # Capitalization counts only in the active language. German accepts the name Fo and
            # would otherwise protect English fo, a typo for of. Lowercase wich is a real German
            # past-tense form and remains valid.
            if region in self.regions:
                forms = casings(word)
            elif word.lower() in self.foreign_vocabulary:
                # A foreign-language word needs evidence in that language's dictionary too.
                # Theoretical German happend must not protect the English typo for happened
                # (rates 445 versus 392,077).
                forms = [word, word.lower()]
            else:
                continue
            for form in forms:
                if self.question(region, form)[0]:
                    return region
        return None

    def suggestions(self, word: str) -> list[str]:
        return self.question(self.regions[0], word)[1]

    def save_clipboard(self) -> None:
        CACHE.mkdir(parents=True, exist_ok=True)
        for region, memory in self.memory.items():
            (CACHE / f"{region}.json").write_text(
                json.dumps(memory, ensure_ascii=False), encoding="utf-8")

    def close(self) -> None:
        for speller in self.speller.values():
            try:
                speller.close()
            except Exception:
                pass


def load_list(path: Path) -> tuple[list[tuple[str, int]], list[str]]:
    'Read word/count pairs while preserving header lines.'
    head, lines = [], []
    for raw_value in path.read_text(encoding="utf-8").splitlines():
        if raw_value.startswith("#"):
            head.append(raw_value)
            continue
        parts = raw_value.split("\t")
        if len(parts) >= 2 and parts[1].strip().isdigit():
            lines.append((parts[0], int(parts[1])))
    return lines, head


def protected(language: str) -> set[str]:
    'Editorially reviewed words take precedence over checker judgments.'
    removed_values: set[str] = set()
    path = BASE / f"vocabulary_{language}.tsv"
    if path.exists():
        for raw_value in path.read_text(encoding="utf-8").splitlines():
            if raw_value.startswith("#") or not raw_value.strip():
                continue
            removed_values.add(raw_value.split("\t")[0].lower())
    return removed_values


def separator_form(deep: str, suggestions: list[str]) -> str | None:
    'Return the suggestion that only inserts a separator, or None.'
    for s in suggestions:
        if s.replace(" ", "").replace("'", "").replace("’", "").lower() != deep:
            continue
        if "'" in s or "’" in s:
            return s
        parts = s.split()
        if (" " in s and s.islower() and len(parts) == 2
                and len(parts[0]) <= 4 and len(parts[-1]) >= 2):
            return s
    return None


def typo_of(word: str, suggestions: list[str], rate: dict[str, int],
                   lower_value: set[str], prefix_targets: dict[str, list[str]],
                   factor: float, channel) -> str | None:
    'Return a much more frequent neighbor for which this word is a plausible typo.'
    # An uppercase-only form is a name. Protect names rather than changing Dacre to Dare, Lonard
    # to Leonard or Mrs Smith to Mars Smith; missing suggestions are safer than renaming people.
    if word[:1].isupper() and word.lower() not in lower_value:
        return None
    deep = word.lower()
    # First handle separator-only replacements such as alot/a lot, ofthe/of the and thats/that's.
    # Letters stay unchanged and there is no competing root (spelling.separator_only).
    separated = separator_form(deep, suggestions)
    if separated is not None:
        return separated
    # Without a separator-only suggestion, a trailing s may be informal shorthand. Preserve machs
    # rather than accepting the provider's letter-changing machst.
    if len(deep) > 2 and deep.endswith("s") and deep[:-1] in rate:
        return None
    # A known-word prefix of at least five letters is usually shorthand, as in bedien or vergess.
    # Shorter prefixes would protect arbitrary fragments such as ot/other.
    if len(deep) >= 5 and any(f.startswith(deep) and len(f) > len(deep)
                              for f in prefix_targets.get(deep[:5], ())):
        return None
    limit = 1 if len(word) <= 4 else 2
    barrier = CHANNEL_SHORT if len(word) <= 4 else CHANNEL_LONG
    own_ = rate.get(deep, 0)
    for s in suggestions:
        target = s.lower()
        # Whitespace-only suggestions are especially clear: the word boundary changes but no
        # letters do.
        if " " in target or "'" in target or "’" in target:
            continue                        # Already decided above.
        if not target.isalpha() or distance(word.lower(), target) > limit:
            continue
        frequency_ = rate.get(target, 0)
        # A unique suggestion has no competing reading, so one tenth of the frequency ratio
        # suffices, matching spelling.unique_replacement. occured/occurred differs by only 92 and
        # previously survived the factor-100 rule despite being unambiguous.
        needed = factor / 10.0 if len(suggestions) == 1 else factor
        if not frequency_ or frequency_ < needed * max(own_, 1):
            continue
        if channel.log_align(target, word.lower()) < barrier:
            continue
        return s
    return None


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--language", default="en", choices=sorted(REGIONS))
    p.add_argument("--factor", type=float, default=FACTOR)
    p.add_argument("--verify", action="store_true", help="report only")
    p.add_argument("--show", type=int, default=40)
    args = p.parse_args()

    path = BASE / f"dict_{args.language}.tsv"
    lines, head = load_list(path)
    rate: dict[str, int] = {}
    for w, f in lines:                     # capitalization variants merge
        rate[w.lower()] = max(rate.get(w.lower(), 0), f)
    # Check actual lowercase forms. rate merges casings and would incorrectly classify every
    # proper name as having lowercase use.
    lower_value = {w for w, _ in lines if w.islower()}
    # Group by the first five letters to avoid scanning all 124,000 words for every prefix query.
    prefix_targets: dict[str, list[str]] = {}
    for w, _ in lines:
        if len(w) > 5:
            prefix_targets.setdefault(w.lower()[:5], []).append(w.lower())
    protection = protected(args.language)

    channel = Channel()
    checker = Checker(REGIONS[args.language])
    # Lowercase vocabulary of the other supported languages.
    for other in REGIONS:
        if other == args.language:
            continue
        further = BASE / f"dict_{other}.tsv"
        if further.exists():
            checker.foreign_vocabulary |= {w.lower() for w, _ in load_list(further)[0]}
    t0 = time.time()
    remove: list[tuple[str, int, str]] = []
    keep_despite_rejection = 0
    try:
        for i, (word, frequency) in enumerate(lines):
            if word.lower() in protection:
                continue
            if checker.accepted(word) is not None:
                continue
            target = typo_of(word, checker.suggestions(word), rate, lower_value,
                                  prefix_targets, args.factor, channel)
            if target is None:
                keep_despite_rejection += 1
                continue
            remove.append((word, frequency, target))
            if i and i % 20000 == 0:
                print(f"  {i}/{len(lines)}  streichen={len(remove)}  {time.time()-t0:.0f}s",
                      flush=True)
    finally:
        checker.save_clipboard()
        checker.close()

    share = 100.0 * len(remove) / max(len(lines), 1)
    print(f"\n[{args.language}] {len(lines)} words, {len(remove)} removed ({share:.1f}%), {keep_despite_rejection} rejected but retained (condition 2 unmet), {checker.new_value} new queries, {time.time()-t0:.0f}s")

    report = ROOT / "eval" / f"removed_{args.language}.tsv"
    report.parent.mkdir(parents=True, exist_ok=True)
    with report.open("w", encoding="utf-8") as fh:
        fh.write("# removed from dict_%s.tsv - word, rate, interpreted as\n" % args.language)
        for word, frequency, target in sorted(remove, key=lambda r: -r[1]):
            fh.write(f"{word}\t{frequency}\t{target}\n")
    print(f"Report: {report}")

    for word, frequency, target in sorted(remove, key=lambda r: -r[1])[:args.show]:
        print(f"  {word:24} {frequency:>10}  ->  {target}")

    if args.verify:
        return 0

    gone = {w for w, _, _ in remove}
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        for line in head:
            fh.write(line + "\n")
        for word, frequency in lines:
            if word not in gone:
                fh.write(f"{word}\t{frequency}\n")
    print(f"Rewrote {path.name}: {len(lines) - len(gone)} words")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
