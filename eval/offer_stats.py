'Report completion outcomes from profile counters, with optional baseline comparison. This reads aggregate counts rather than typed sentences.'
from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from mora.app_paths import user_data_dir

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"

LANGUAGES = ("de", "en")

# Flat counters introduced on 15 September.
FLAT = ("keys", "offers", "w_words", "w_shown", "w_taken", "w_right",
         "w_wrong", "w_missed_keys", "accepts")

# Prefix-length buckets: one, two, three and four or more.
PREFIX = (("w_k1", "1 letter"), ("w_k2", "2"), ("w_k3", "3"), ("w_k4", "4+"))

# Confidence buckets in fifths. Display depends on savings (probability times saved keys), so an
# offer with p=0.2 can still appear if it saves eight characters.
SURE = (("w_p0", "p < 0.2"), ("w_p2", "0.2 - 0.4"), ("w_p4", "0.4 - 0.6"),
          ("w_p6", "0.6 - 0.8"), ("w_p8", "p >= 0.8"))


def _stats(language: str) -> dict:
    path = user_data_dir() / f"personal_{language}.json"
    if not path.exists():
        return {}
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    raw = data.get("stats")
    if not isinstance(raw, dict):
        return {}
    values = {}
    for name, value in raw.items():
        try:
            values[name] = float(value)
        except (TypeError, ValueError):
            continue
    return values


def _reference_points() -> list[Path]:
    return sorted((user_data_dir() / "measurements").glob("offers_baseline_*.json"))


def _baseline(path: Path | None = None) -> tuple[str, dict]:
    """Load the latest baseline, or return an empty one."""
    choice = path or (_reference_points()[-1] if _reference_points() else None)
    if choice is None:
        return "-", {}
    try:
        data = json.loads(choice.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return choice.name, {}
    return data.get("recorded", choice.name), data.get("counts") or {}


def _quote(top: float, bottom: float) -> str:
    if bottom <= 0:
        return "    -"
    return f"{100.0 * top / bottom:5.1f}"


def _line(name: str, shown: float, correct: float, width: int = 22) -> str:
    return (f"  {name:<{width}} {shown:7.0f} {correct:9.0f}"
            f" {_quote(correct, shown)} %")


def _section(title: str, columns_value, values: dict) -> list[str]:
    lines = [f"\n  {title:<22} {'shown':>7} {'correct':>9} {'rate':>7}"]
    total_g = total_r = 0.0
    for key, name in columns_value:
        g = values.get(key, 0.0)
        r = values.get(key + "_ok", 0.0)
        total_g += g
        total_r += r
        lines.append(_line(name, g, r))
    if total_g <= 0:
        return [f"\n  {title}: no counts yet "
                "(detailed counters were introduced on 17 September 2026)"]
    lines.append(_line("total", total_g, total_r))
    return lines


def report(only_language: str | None = None) -> str:
    state_value, alt = _baseline()
    output_value = ["Completion outcomes from aggregate profile counters",
           f"Baseline: {state_value}"]
    for language in LANGUAGES:
        if only_language and language != only_language:
            continue
        now = _stats(language)
        if not now:
            output_value.append(f"\n[{language}] no profile")
            continue
        before = {k: float(v or 0) for k, v in (alt.get(language) or {}).items()}
        delta = {k: now.get(k, 0.0) - before.get(k, 0.0) for k in now}
        output_value.append(f"\n[{language}] since baseline: "
                   f"{delta.get('keys', 0):.0f} keystrokes, "
                   f"{delta.get('w_words', 0):.0f} eligible words")
        for name, values in (("total", now), ("since baseline", delta)):
            shown = values.get("w_shown", 0.0)
            correct = values.get("w_right", 0.0) + values.get("w_taken", 0.0)
            words = values.get("w_words", 0.0)
            output_value.append(
                f"  {name:<18} shown {_quote(shown, words)} % of eligible words"
                f" | correct {_quote(correct, shown)} %"
                f" | accepted {_quote(values.get('w_taken', 0.0), shown)} %"
                f" | missed potential {values.get('w_missed_keys', 0.0):.0f} keystrokes")
        output_value += _section("by prefix length", PREFIX, now)
        output_value += _section("by confidence p", SURE, now)
        card = now.get("w_karte", 0.0)
        if card > 0:
            output_value.append(
                f"\n  Card without prefix    {card:7.0f} "
                f"{now.get('w_karte_ok', 0.0):9.0f} "
                f"{_quote(now.get('w_karte_ok', 0.0), card)} %"
                f"  (accepted {_quote(now.get('w_karte_taken', 0.0), card)} %)")
        else:
            output_value.append("\n  Card without prefix: no counts yet")
    output_value.append("\nObserved acceptance per displayed offer (one Tab per acceptance):")
    for language in LANGUAGES:
        if only_language and language != only_language:
            continue
        now = _stats(language)
        shown = now.get("w_shown", 0.0)
        if shown <= 0:
            continue
        rate = now.get("w_taken", 0.0) / shown
        output_value.append(f"  [{language}] accepted {100 * rate:.1f} % - one displayed offer "
                   f"therefore saves {rate:.3f} keystrokes")
    return "\n".join(output_value)


def write_baseline() -> Path:
    state_value = {}
    for language in LANGUAGES:
        values = _stats(language)
        if values:
            state_value[language] = {k: v for k, v in sorted(values.items())}
    today = time.strftime("%Y-%m-%d")
    folder = user_data_dir(create=True) / "measurements"
    folder.mkdir(exist_ok=True)
    path = folder / f"offers_baseline_{today}.json"
    path.write_text(json.dumps({
        "recorded": today,
        "purpose": ("Baseline for evaluating the `offers` display threshold. "
                  "Counters distinguish prefix length, "
                  "confidence and cards (core._score_offer). "
                  "Later reports subtract these counts. Counters are never "
                  "reset."),
        "counts": state_value,
    }, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--baseline", action="store_true",
                   help="save today's counts as a baseline")
    p.add_argument("--language", choices=LANGUAGES, help="one language only")
    args = p.parse_args()
    if args.baseline:
        path = write_baseline()
        print(f"Baseline written: {path.name}")
        return 0
    print(report(args.language))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
