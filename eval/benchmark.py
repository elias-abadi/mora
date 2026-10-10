'Type evaluation fixtures and compare actual and expected text. Correction measures hits, misses and harmful changes; protection measures correct text left untouched; autofill measures expected suggestions, silence and unwanted offers. Run python -m eval.benchmark --language en --measurement correction --show 40.'
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from mora.engine.core import DEFAULTS, Engine  # noqa: E402


class Tipper:
    'An engine and shadow buffer simulate character-by-character typing. Warm asynchronous spelling first so measurements reflect available results rather than cold lookup misses.'

    def __init__(self, language: str, spelling: bool = False, **overrides) -> None:
        self.values = dict(DEFAULTS)
        self.values["language"] = language
        self.values["autofill"] = True
        self.values["autocorrect"] = True
        self.values["commas"] = True
        self.values.update(overrides)
        checking = None
        if spelling:
            from mora.win.spelling_win import SpellingWorker
            checking = SpellingWorker(language)
            for _ in range(40):
                if checking.available is not None:
                    break
                time.sleep(0.05)
            if not checking.available:
                checking = None
        self.spelling = checking
        self.e = Engine(DATA, language=language, get_setting=self.values.get,
                        load_personal=False, spelling=checking)
        self.buf: list[str] = []

    def warm_up(self, texts) -> None:
        'Populate the asynchronous spell-checker cache before measurement.'
        if self.spelling is None:
            return
        for round_ in range(3):
            for text in texts:
                self.type_text(text)
            time.sleep(0.5)

    def close(self) -> None:
        if self.spelling is not None:
            self.spelling.close()
            self.spelling = None

    def reset(self) -> None:
        self.buf.clear()
        self.e.recent.reset()
        self.e.reset(start_certain=False)

    def _apply(self, actions) -> None:
        for act in actions:
            if act[0] == "edit":
                _, back, text = act
                if back:
                    del self.buf[len(self.buf) - back:]
                self.buf.extend(text)

    def type_text(self, s: str) -> str:
        self.reset()
        for ch in s:
            self._apply(self.e.key(ch))
            self.buf.append(ch)
        return "".join(self.buf)

    def suggestion(self, s: str):
        'Type a prefix and return its current suggestion.'
        self.reset()
        last = None
        for ch in s:
            self._apply(self.e.key(ch, defer_suggestion=True))
            self.buf.append(ch)
            last = None
            for act in self.e.suggestion_actions(ch):
                if act[0] == "suggest":
                    last = act[1]
        return last


# ---------------------------------------------------------------------------
# Load case collections
# ---------------------------------------------------------------------------

def load(path: Path) -> list[tuple[str, ...]]:
    if not path.exists():
        return []
    lines = []
    for raw_value in path.read_text(encoding="utf-8").splitlines():
        raw_value = raw_value.rstrip("\n")
        if not raw_value.strip() or raw_value.lstrip().startswith("#"):
            continue
        lines.append(tuple(raw_value.split("\t")))
    return lines


# ---------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------

def measure_correction(language: str, cases, spelling: bool = False) -> dict:
    t = Tipper(language, spelling=spelling)
    t.warm_up([f[0] for f in cases if f])
    hits, failure, harm = 0, [], []
    for case_value in cases:
        if len(case_value) < 2:
            continue
        input_value, should = case_value[0], case_value[1]
        brand = case_value[2] if len(case_value) > 2 else ""
        actual_value = t.type_text(input_value)
        if actual_value == should:
            hits += 1
        elif actual_value == input_value:
            failure.append((input_value, should, actual_value, brand))
        else:
            harm.append((input_value, should, actual_value, brand))
    t.close()
    return {"total": len(cases), "hits": hits,
            "misses": failure, "harm": harm}


def measure_protection(language: str, cases, spelling: bool = False) -> dict:
    t = Tipper(language, spelling=spelling)
    t.warm_up([f[0] for f in cases if f])
    intact_count, violated = 0, []
    for case_value in cases:
        text = case_value[0]
        brand = case_value[1] if len(case_value) > 1 else ""
        actual_value = t.type_text(text)
        if actual_value == text:
            intact_count += 1
        else:
            violated.append((text, text, actual_value, brand))
    t.close()
    return {"total": len(cases), "hits": intact_count,
            "misses": [], "harm": violated}


def measure_autofill(language: str, cases, spelling: bool = False) -> dict:
    t = Tipper(language, spelling=spelling)
    hits, wrong, still = 0, [], []
    for case_value in cases:
        if len(case_value) < 2:
            continue
        prefix, should = case_value[0], case_value[1]
        brand = case_value[2] if len(case_value) > 2 else ""
        sug = t.suggestion(prefix)
        if should == "-":
            # Expected '-' means no suggestion. These negative cases matter: a no-prefix card
            # costs attention and an ambiguous key must stay silent.
            if sug is None:
                hits += 1
            else:
                wrong.append((prefix, should, sug.form, brand))
        elif sug is None:
            still.append((prefix, should, "-", brand))
        elif sug.form.lower() == should.lower():
            hits += 1
        else:
            wrong.append((prefix, should, sug.form, brand))
    t.close()
    return {"total": len(cases), "hits": hits,
            "misses": still, "harm": wrong}


MEASUREMENTS = {
    "correction": (measure_correction, "cases_correction_{}.tsv"),
    "protection": (measure_protection, "cases_protection_{}.tsv"),
    "autofill": (measure_autofill, "cases_autofill_{}.tsv"),
}


def report(name: str, language: str, result: dict, show: int) -> None:
    g = result["total"]
    tr = result["hits"]
    quote = (100.0 * tr / g) if g else 0.0
    print(f"\n[{language}] {name}: {tr}/{g} = {quote:.1f}%"
          f"  (misses {len(result['misses'])},"
          f" harmful changes {len(result['harm'])})")
    for title, list_ in (("MISS", result["misses"]),
                         ("HARM", result["harm"])):
        for input_value, should, actual_value, brand in list_[:show]:
            print(f"  {title:8} [{brand}]")
            print(f"    input   : {input_value}")
            print(f"    expected: {should}")
            print(f"    actual  : {actual_value}")
        rest = len(list_) - show
        if rest > 0:
            print(f"  ... {rest} more {title}")


def main() -> int:
    p = argparse.ArgumentParser()
    p.add_argument("--language", default="all")
    p.add_argument("--measurement", default="all")
    p.add_argument("--show", type=int, default=15)
    p.add_argument("--brand", default="", help="only cases with this label")
    p.add_argument("--spellcheck", dest="checking", action="store_true",
                   help="measure with Windows spell checking")
    args = p.parse_args()

    languages = ["de", "en"] if args.language == "all" else [args.language]
    names = list(MEASUREMENTS) if args.measurement == "all" else [args.measurement]

    total_sum = {"total": 0, "hits": 0}
    for language in languages:
        for name in names:
            fn, pattern_value = MEASUREMENTS[name]
            cases = load(BASE / "eval" / pattern_value.format(language))
            if args.brand:
                cases = [f for f in cases
                          if len(f) > 2 and f[2] == args.brand]
            if not cases:
                print(f"\n[{language}] {name}: no cases")
                continue
            result_value = fn(language, cases, args.checking)
            report(name, language, result_value, args.show)
            total_sum["total"] += result_value["total"]
            total_sum["hits"] += result_value["hits"]
    g, t = total_sum["total"], total_sum["hits"]
    if g:
        print(f"\nTOTAL: {t}/{g} = {100.0 * t / g:.1f}%")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
