"""Shortcut revision with a local editing model, through mora's real pipeline.

Inputs: test sentences (English and German) with typos, commas removed and a
lowercase start, plus hand-made grammar errors. Each goes through
AiImprover.improve with the local editor (same prompt, same fidelity checks
as a provider). Reported per language:
  err_in / err_out  word+punctuation differences to the gold sentence
  invented          output words in neither the input nor the gold (rewording)
  rejected          answers the fidelity checks refused (nothing replaced)
  s/text            median seconds per text

usage: python eval/local_editor_bench.py <editor.gguf> [--n 20]
"""
from __future__ import annotations

import difflib
import random
import re
import statistics
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from eval.noise import NoiseModel  # noqa: E402
from mora.ai.editor import LocalEditor  # noqa: E402
from mora.ai_improver import AiError, AiImprover  # noqa: E402

GRAMMAR = {
    "en": [
        ("he dont like it.", "He doesn't like it."),
        ("She have two cats and a dog.", "She has two cats and a dog."),
        ("Their going to the store later.", "They're going to the store later."),
        ("Its a nice day isnt it", "It's a nice day, isn't it?"),
        ("Can you sent me the file before monday?", "Can you send me the file before Monday?"),
        ("We was late because of the traffic.", "We were late because of the traffic."),
        ("I am agree with you on this point.", "I agree with you on this point."),
        ("The meeting have been moved to thursday.", "The meeting has been moved to Thursday."),
    ],
    "de": [
        ("ich habe gestern mit ihm geredet aber er hat nicht zugehört", "Ich habe gestern mit ihm geredet, aber er hat nicht zugehört."),
        ("Wir haben uns gefreut das du gekommen bist.", "Wir haben uns gefreut, dass du gekommen bist."),
        ("Der Kinder spielen im Garten.", "Die Kinder spielen im Garten."),
        ("Ich weiß nicht ob er heute kommt.", "Ich weiß nicht, ob er heute kommt."),
        ("Er hat mir gesagt das er später kommt.", "Er hat mir gesagt, dass er später kommt."),
        ("Danke für deine Hilfe ich weiß das sehr zu schätzen.", "Danke für deine Hilfe, ich weiß das sehr zu schätzen."),
        ("Kannst du mir die Unterlagen bis morgen schiken?", "Kannst du mir die Unterlagen bis morgen schicken?"),
        ("Wir treffen uns am montag um zehn Uhr.", "Wir treffen uns am Montag um zehn Uhr."),
    ],
}
REPLAY = "--replay" in sys.argv
PASSES = int(sys.argv[sys.argv.index("--passes") + 1]) if "--passes" in sys.argv else 1
SHOW = int(sys.argv[sys.argv.index("--show") + 1]) if "--show" in sys.argv else 4
TOK = re.compile(r"\w+|[^\w\s]")


def toks(s):
    return TOK.findall(s)


def errors(a, b):
    sm = difflib.SequenceMatcher(a=toks(a), b=toks(b), autojunk=False)
    return sum(max(i2 - i1, j2 - j1) for op, i1, i2, j1, j2 in sm.get_opcodes() if op != "equal")


def cases(lang, n, seed=5):
    path = BASE / "eval" / f"sentences_{lang}.txt"
    sents = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip() and not l.startswith("#")]
    rng = random.Random(seed)
    rng.shuffle(sents)
    nm = NoiseModel(seed=seed, per_char=0.03, case_omit=0.0, comma_omit=1.0, space_omit=0.0)
    out = []
    for s in sents[:n]:
        noisy = nm.corrupt(s)
        if rng.random() < 0.5:
            noisy = noisy[:1].lower() + noisy[1:]
        out.append((noisy, s))
    return out + GRAMMAR[lang]


class _Ready:
    ready = True


_ENGINES = {}


def replay(text: str, lang: str) -> str:
    """Type the text once through mora's own engine (spelling, commas, case rules)."""
    from mora.engine.core import Engine
    from mora.settings import DEFAULTS
    eng = _ENGINES.get(lang)
    if eng is None:
        cfg = dict(DEFAULTS, language=lang, auto_language=False)
        eng = _ENGINES[lang] = Engine(BASE / "mora" / "data", language=lang, get_setting=cfg.get,
                                      load_personal=False)
    eng.recent.reset()
    eng.reset(start_certain=True, clean_start=True)
    buf: list[str] = []
    for ch in text + " ":
        for a in eng.key(ch):
            if a[0] == "edit":
                _, back, new = a
                if back:
                    del buf[len(buf) - back:]
                buf.extend(new)
        buf.append(ch)
    for a in eng.finish_line():
        if a[0] == "edit":
            _, back, new = a
            if back:
                del buf[len(buf) - back:]
            buf.extend(new)
    return "".join(buf).rstrip(" ")


def main():
    model = sys.argv[1]
    n = int(sys.argv[sys.argv.index("--n") + 1]) if "--n" in sys.argv else 20
    editor = LocalEditor(model=model)
    with tempfile.TemporaryDirectory() as d:
        imp = AiImprover(d, get_setting=lambda k: {"ai_mode": "correct"}.get(k, ""))
        imp.local, imp.editor = _Ready(), editor
        t0 = time.perf_counter()
        editor.endpoint()
        print(f"{model}: loaded in {time.perf_counter() - t0:.1f} s")
        for lang in ("en", "de"):
            e_in = e_out = invented = rejected = 0
            secs, shown = [], []
            for noisy, gold in cases(lang, n):
                t = time.perf_counter()
                src = noisy
                try:
                    out = imp.improve(src)
                    if PASSES > 1:
                        out = imp.improve(out)
                except AiError:
                    out = src
                    rejected += 1
                secs.append(time.perf_counter() - t)
                e_in += errors(noisy, gold)
                e_out += errors(out, gold)
                new = set(w.lower() for w in toks(out)) - set(w.lower() for w in toks(noisy) + toks(gold))
                invented += len([w for w in new if w.isalpha()])
                if len(shown) < SHOW and out != gold:
                    shown.append((noisy, out, gold))
            print(f"  {lang}: err_in {e_in}  err_out {e_out}  invented {invented}  rejected {rejected}  "
                  f"s/text {statistics.median(secs):.2f}")
            for noisy, out, gold in shown:
                print(f"     IN  {noisy}\n     OUT {out}\n     GLD {gold}")
    editor.stop()


if __name__ == "__main__":
    main()
