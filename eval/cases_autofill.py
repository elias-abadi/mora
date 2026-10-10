'Regression cases for word completion: type each prefix and compare the resulting suggestion, including fixtures that require silence.'
from __future__ import annotations

import json
import sys
import time
from collections import defaultdict
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from mora.engine.core import Engine
from mora.settings import DEFAULTS as SETTINGS_DEFAULTS  # noqa: E402


def load_cases(path: Path = BASE / "eval" / "cases_autofill.tsv"):
    out = []
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        typed, wanted, category = line.split("\t")
        out.append((typed, wanted, category))
    return out


def suggestion_for(engine: Engine, typed: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    for ch in typed:
        engine.key(ch)
    sug = engine.decoder.current
    return "-" if sug is None else sug.form


def judge(got: str, wanted: str) -> bool:
    if wanted.startswith("~"):
        stem = wanted[1:]
        return got != "-" and (got.lower().startswith(stem.lower())
                               or stem.lower().startswith(got.lower()))
    return got == wanted


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_ = "--show" in sys.argv
    cfg = dict(SETTINGS_DEFAULTS, language="de")
    engine = Engine(DATA, language=str(cfg.get("language", "de")),
                    get_setting=cfg.get, load_personal=False)
    # Comparison overrides that leave stored settings untouched.
    for flag in sys.argv[1:]:
        if flag.startswith("--lam="):
            engine.recent.lam = float(flag.partition("=")[2])
        elif flag.startswith("--discount="):
            engine.recent.discount = float(flag.partition("=")[2])
        elif flag.startswith("--width="):
            engine.decoder.suggest_width = int(flag.partition("=")[2])
        elif flag.startswith("--threshold="):
            engine.decoder.show_cost = float(flag.partition("=")[2])
        elif flag == "--safe":
            engine.decoder.safe_prefix = True
        elif flag == "--no-recent":
            engine.decoder.recent = None
    print(f"lam={engine.recent.lam} discount={engine.recent.discount} "
          f"width={engine.decoder.suggest_width} threshold={engine.decoder.show_cost} "
          f"safe={engine.decoder.safe_prefix} recent={engine.decoder.recent is not None}")
    cases = [c for c in load_cases() if not args or c[2] in args]
    per = defaultdict(lambda: [0, 0])
    errors = []
    t0 = time.perf_counter()
    for typed, wanted, category in cases:
        got = suggestion_for(engine, typed)
        ok = judge(got, wanted)
        per[category][0] += ok
        per[category][1] += 1
        if ok and show_:
            print(f"  ok   [{category}] {typed} -> {got}")
        if not ok:
            errors.append((category, typed, wanted, got))
    print(f"\nCompletion cases ({time.perf_counter() - t0:.0f} s)")
    total = [0, 0]
    for category in sorted(per):
        valid_count, n = per[category]
        total[0] += valid_count
        total[1] += n
        print(f"  {category:10s} {valid_count:2d}/{n:2d}")
    print(f"  {'TOTAL':10s} {total[0]:2d}/{total[1]:2d}")
    if errors:
        print("\nUnresolved:")
        for category, typed, wanted, got in errors:
            print(f"  [{category}] {typed}")
            print(f"      gewuenscht: {wanted}")
            print(f"      bekommen  : {got}")
    return 0 if not errors else 1


if __name__ == "__main__":
    sys.exit(main())
