'Show all decoder candidates and their scores for a typed prefix. This developer diagnostic explains why a suggestion wins.'
from __future__ import annotations
import json, math, sys
from pathlib import Path
BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))
if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")
from mora.engine.core import Engine
from mora.settings import DEFAULTS as SETTINGS_DEFAULTS

cfg = dict(SETTINGS_DEFAULTS, language="de")
engine = Engine(DATA, language=str(cfg.get("language", "de")), get_setting=cfg.get,
                load_personal=False)
for typed in sys.argv[1:]:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    for ch in typed:
        engine.key(ch)
    dec = engine.decoder
    scored = getattr(dec, "last_scored", {}) or {}
    sug = dec.current
    word = typed.split(" ")[-1]
    print(f"\n{typed!r}   Prefix {word!r}   Threshold {dec.show_cost}")
    print(f"  Suggestion: {sug.form if sug else '-'}")
    for form, (p, v) in sorted(scored.items(), key=lambda kv: -kv[1][0])[:10]:
        mark = "*" if sug and form == sug.form else " "
        print(f"  {mark} {form:24s} p={p:6.3f}  savings*p={v:6.2f}")
    if not scored:
        print("  (no candidates)")
