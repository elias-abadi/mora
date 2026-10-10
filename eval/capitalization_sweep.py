'Measure capitalization over common nouns, ambiguous noun/verb forms and verb paradigms. Test both missed noun capitals and incorrect capitals on finite verbs.'
from __future__ import annotations

import json
import random
import sys
import time
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from mora.engine.core import Engine
from mora.settings import DEFAULTS as SETTINGS_DEFAULTS  # noqa: E402

# Contexts that require a German noun.
NOUN_FRAMES = [
    "der {} ist wichtig",
    "die {} war gut",
    "das {} kommt später",
    "ein {} genügt uns",
    "mit dem {} geht es",
    "in diesem {} bleibt es",
    "der aktuelle {} ist gut",
    "ein guter {} hilft dabei",
    "die neue {} kommt bald",
    "das alte {} bleibt hier",
    "wir haben einen {} gefunden",
    "sie hat die {} gesehen",
]
# Contexts in which the same word must remain lowercase.
LOWER_FRAMES = [
    "wir {} das morgen",
    "sie {} es heute",
    "ich will das nicht {}",
    "du kannst gerne {}",
    "wir müssen noch {}",
]


def load_engine() -> Engine:
    cfg = dict(SETTINGS_DEFAULTS, language="de")
    return Engine(DATA, language=str(cfg.get("language", "de")),
                  get_setting=cfg.get, load_personal=False)


def type_text(engine: Engine, sentence: str) -> str:
    engine.recent.reset()
    engine.reset(start_certain=False, clean_start=True)
    doc = ""
    for ch in sentence + " ":
        for action in engine.key(ch):
            if action[0] == "edit":
                back, text = action[1], action[2]
                doc = doc[:-back] if back else doc
                doc += text
        doc += ch
    return doc.strip()


def substantive(engine: Engine, count: int) -> list[str]:
    'Common words whose corpus casing predominantly identifies nouns.'
    lex = engine.lexicon
    out = []
    for word in lex.words:
        if not word[:1].isupper() or len(word) < 4 or not word.isalpha():
            continue
        if lex.noun_logp(word.lower()) is None:
            continue
        out.append(word)
    random.seed(11)
    random.shuffle(out)
    return out[:count]


def ambiguous_words(engine: Engine, count: int) -> list[str]:
    'Nouns whose lowercase verb forms are more frequent in the corpus.'
    lex = engine.lexicon
    out = []
    for word in lex.words:
        if not word[:1].isupper() or len(word) < 4 or not word.isalpha():
            continue
        low = word.lower()
        if lex.noun_logp(low) is not None or lex.noun_form_logp(low) is None:
            continue
        out.append(word)
    random.seed(13)
    random.shuffle(out)
    return out[:count]


def verb_forms(engine: Engine, count: int) -> list[str]:
    'Known finite verb forms and infinitives; no noun casing is inferred from them.'
    g = engine.decoder.grammar
    out = sorted(f for f in g.forms if len(f) >= 4 and f.isalpha())
    random.seed(12)
    random.shuffle(out)
    return out[:count]


def main() -> int:
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    show_ = "--shown" in sys.argv
    count = int(args[0]) if args else 1200
    engine = load_engine()

    t0 = time.perf_counter()
    noun = substantive(engine, count)
    caught_up = 0
    missed: list[str] = []
    for i, word in enumerate(noun):
        frame = NOUN_FRAMES[i % len(NOUN_FRAMES)]
        got = type_text(engine, frame.format(word.lower()))
        if word in got.split():
            caught_up += 1
        elif len(missed) < 40:
            missed.append(f"{frame.format(word.lower())!r} -> {got!r}")

    ambiguous = ambiguous_words(engine, count)
    ambiguous_correct = 0
    two_open: list[str] = []
    for i, word in enumerate(ambiguous):
        frame = NOUN_FRAMES[i % len(NOUN_FRAMES)]
        got = type_text(engine, frame.format(word.lower()))
        if word in got.split():
            ambiguous_correct += 1
        elif len(two_open) < 40:
            two_open.append(f"{frame.format(word.lower())!r} -> {got!r}")

    verbs = verb_forms(engine, count)
    mistakes: list[str] = []
    for i, word in enumerate(verbs):
        frame = LOWER_FRAMES[i % len(LOWER_FRAMES)]
        sentence = frame.format(word)
        got = type_text(engine, sentence)
        if word.capitalize() in got.split():
            mistakes.append(f"{sentence!r} -> {got!r}")

    duration = time.perf_counter() - t0
    print(f"\nCapitalization sweep ({duration:.0f} s, {count} phrases each)")
    print(f"  Recovered nouns        : {100 * caught_up / max(1, len(noun)):5.1f} % "
          f"({caught_up}/{len(noun)})")
    print(f"  Ambiguous nouns        : {100 * ambiguous_correct / max(1, len(ambiguous)):5.1f} % "
          f"({ambiguous_correct}/{len(ambiguous)})")
    print(f"  Incorrect verb forms   : {100 * len(mistakes) / max(1, len(verbs)):5.2f} % "
          f"({len(mistakes)}/{len(verbs)})")
    if show_:
        print("\n  Not recovered:")
        for line in missed:
            print("   ", line)
        print("\n  Ambiguous words not recovered:")
        for line in two_open:
            print("   ", line)
        print("\n  Incorrectly capitalized:")
        for line in mistakes[:40]:
            print("   ", line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
