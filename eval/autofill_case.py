"""Casing of autofill cards: is the card spelled right from the start, and does it stay?

The user's finding (2026-10-22): cards often ignored capitalisation ("büro"
instead of "Büro", "Essen" after "wir", a lowercase sentence start), and after
Tab the autocorrection either flipped the word visibly or left it wrong.

The model's word choice is not under test here, only its spelling: a stand-in
for the local AI answers every completion with the case's word in lower case -
exactly what mora/ai/complete.py hands over (`ranked` keys are lower case) - and
mora's real Engine does the rest. Per case:

    (a) card   - the first word of the card is spelled as expected
    (b) stays  - after Tab and the following keys no edit reaches back into the
                 accepted word, and it is still spelled as expected on screen

Cases: eval/cases_autofill_case_<lang>.tsv
    context <TAB> typed prefix <TAB> expected word <TAB> keys after Tab <TAB> note
("\\n" in the context is a line break; Tab adds the space itself, tab_space.)

usage: python eval/autofill_case.py [--lang de|en|all] [--show] [--lattice] [--hf <checkpoint>]
    --hf       the model's casing split from a real checkpoint (German: mora-de2,
               C:/idee/lokal-ki/train/out/mora-de2); without it the model abstains
    --lattice  no model: the card from mora's own lattice (decoder.suggest),
               judged only where it offers the same word
"""
from __future__ import annotations

import math
import sys
from pathlib import Path

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from mora.ai.scorer import Lex  # noqa: E402
from mora.engine.core import Engine  # noqa: E402
from mora.settings import DEFAULTS  # noqa: E402

TAB_SPACE = "--no-tab-space" not in sys.argv     # without it the space after Tab is typed


class _Scorer:
    def __init__(self, word: str):
        self.word = word
        self.tok = {}
        self.sub = {}
        self.spelled = {}
        self.exact = {}

    def words(self):
        return [(self.word, math.log(0.9))] if self.word else []

    def complete(self, typed, n=1):
        return [(self.word, 0.9)] if self.word.startswith(typed.lower()) else []


class FakeAI:
    """The local AI with a fixed answer: `word` (lower case) for every context."""

    def __init__(self, lang: str, lex: Lex, channel):
        self.lang = lang
        self.lex = lex
        self.channel = channel
        self.ready = True
        self.word = ""
        self.phrases = None

    def scorer(self, ctx):
        return _Scorer(self.word)

    def completion_near(self, ctx, typed):
        if self.word.startswith(typed.lower()) and len(self.word) > len(typed):
            return [(self.word, 0.9)], True
        return [], True

    def phrase_for(self, ctx):
        return ""

    def update_personal(self, words):
        pass

    def case_of(self, ctx, word):
        """The model's casing split, as LocalAI.case_of - from a real checkpoint with
        --hf (transformers on the CPU), otherwise not known."""
        if HF is None:
            return None
        return HF.case_of(ctx, word)

    def __getattr__(self, name):
        if name.startswith("request_"):
            return lambda *a, **k: None
        raise AttributeError(name)


class HFCase:
    """log P(" Word") - log P(" word") after ctx from a transformers checkpoint, the
    word end included (as LocalAI.word_logp) - what the exact completion's beam
    adds up per casing (mora/ai/complete.py, `cased`)."""

    def __init__(self, path: str):
        import torch
        from transformers import AutoModelForCausalLM, AutoTokenizer
        self.torch = torch
        self.tok = AutoTokenizer.from_pretrained(path)
        self.model = AutoModelForCausalLM.from_pretrained(path, dtype=torch.float32)
        self.model.eval()
        self.cache: dict = {}

    def _lp(self, ctx: str, word: str) -> float:
        tok, torch = self.tok, self.torch
        prompt = ctx if ctx.strip() else "\n"
        ids_p = tok(prompt, add_special_tokens=False)["input_ids"]
        ids_w = tok(" " + word, add_special_tokens=False)["input_ids"]
        with torch.no_grad():
            lp = torch.log_softmax(self.model(torch.tensor([ids_p + ids_w])).logits[0], -1)
        total = sum(lp[len(ids_p) + k - 1, t].item() for k, t in enumerate(ids_w))
        top = torch.topk(lp[len(ids_p) + len(ids_w) - 1], 50)
        mass = 0.0
        for v, i in zip(top.values.tolist(), top.indices.tolist()):
            s = tok.decode([i])
            if s[:1].isspace() or (s[:1] and not s[:1].isalnum() and s[:1] != "'"):
                mass += math.exp(v)
        return total + math.log(max(mass, 1e-4))

    def case_of(self, ctx: str, word: str) -> float:
        key = (ctx, word.lower())
        if key not in self.cache:
            w = word.lower()
            self.cache[key] = self._lp(ctx, w[:1].upper() + w[1:]) - self._lp(ctx, w)
        return self.cache[key]


HF = None


def load(lang: str):
    out = []
    for line in (BASE / "eval" / f"cases_autofill_case_{lang}.tsv").read_text(encoding="utf-8").splitlines():
        if not line.strip() or line.startswith("#"):
            continue
        cols = line.split("\t")
        cols += [""] * (5 - len(cols))
        ctx, typed, want, after, note = cols[:5]
        out.append((ctx.replace("\\n", "\n"), typed, want, after, note))
    return out


def make_engine(lang: str, lattice: bool):
    cfg = dict(DEFAULTS, language=lang, autofill=True, local_ai=not lattice, tab_space=TAB_SPACE,
               auto_language=False)
    eng = Engine(DATA, language=lang, get_setting=cfg.get, load_personal=False)
    ai = None
    if not lattice:
        ai = FakeAI(lang, Lex(DATA / f"dict_{lang}.tsv"), eng.channel)
        # the casing comes after the word choice and is the same for every path; the
        # exact path is the one that needs no scorer internals
        eng.AI_EXACT_LANGS = {"de", "en"}
        eng.AI_TYPO_TOLERANT = False
        eng.ai_attach(ai)
    return eng, ai


def run_case(eng, ai, ctx, typed, want, after):
    """-> (card first word or None, accepted word on screen at the end, reached back)."""
    if hasattr(eng, "recent"):
        eng.recent.reset()
    eng.reset(start_certain=True, clean_start=True)
    eng._ai_prev = ""
    if ai is not None:
        ai.word = want.lower()
    screen: list[str] = []
    state = {"card": None, "low": None}

    def take(actions):
        for a in actions:
            if a[0] == "edit":
                _, back, text = a
                if back:
                    if state["low"] is not None and len(screen) - back < state["low"]:
                        state["reach"] = True
                    del screen[len(screen) - back:]
                screen.extend(text)
            elif a[0] == "suggest":
                state["card"] = a[1]

    def key(ch):
        take(eng.key(ch, defer_suggestion=True))
        screen.append(ch)
        take(eng.suggestion_actions(ch))

    for ch in ctx:
        if ch == "\n":
            # as the hook does on Enter: the line is finished, the engine starts over,
            # certain of a sentence start only after a sentence end (hook._sentence_start_after_enter)
            line = "".join(eng.decoder.O).rstrip(" \t")
            take(eng.finish_line())
            screen.append("\n")
            eng.reset(start_certain=bool(eng.is_sentence_end(line + "\n")), clean_start=True)
            continue
        key(ch)
    if ctx and not ctx.endswith(("\n", " ")):
        key(" ")
    for ch in typed:
        key(ch)
    if not typed:
        # the card right after the space
        pass
    sug = state["card"]
    card = sug.form.split()[0] if sug is not None and sug.form.split() else None
    if sug is None or card is None or card.lower() != want.lower():
        return card, None, False
    start = len(screen) - len(typed)
    take(eng.accept())
    state["low"] = start + len(card)    # an edit that deletes back into the word
    state["reach"] = False
    for ch in ("" if TAB_SPACE else " ") + after:
        key(ch)
    text = "".join(screen)
    return card, text[start:start + len(card)], state["reach"]


def main() -> int:
    langs = ["de", "en"] if "--lang" not in sys.argv or sys.argv[sys.argv.index("--lang") + 1] == "all" \
        else [sys.argv[sys.argv.index("--lang") + 1]]
    lattice = "--lattice" in sys.argv
    global HF
    if "--hf" in sys.argv:
        HF = HFCase(sys.argv[sys.argv.index("--hf") + 1])
    show = "--show" in sys.argv
    bad = 0
    for lang in langs:
        eng, ai = make_engine(lang, lattice)
        cases = load(lang)
        card_ok = stay_ok = judged = 0
        errors = []
        for ctx, typed, want, after, note in cases:
            card, final, reach = run_case(eng, ai, ctx, typed, want, after)
            if card is None or card.lower() != want.lower():
                if not lattice:
                    errors.append((note, ctx, typed, want, card, "no card"))
                continue
            judged += 1
            a = card == want
            b = a and final == want and not reach
            card_ok += a
            stay_ok += b
            if not (a and b):
                errors.append((note, ctx, typed, want, card, f"after Tab: {final!r}{' (reached back)' if reach else ''}"))
            elif show:
                print(f"  ok  [{note}] {ctx!r} + {typed!r} -> {card}")
        n = len(cases)
        print(f"{lang}: {n} cases, judged {judged}: (a) card right {card_ok}/{judged}, "
              f"(b) right and unchanged after Tab {stay_ok}/{judged}")
        for note, ctx, typed, want, card, why in errors:
            print(f"   [{note}] {ctx!r} + {typed!r}: want {want}, card {card} - {why}")
        bad += len(errors)
    return 0 if not bad else 1


if __name__ == "__main__":
    sys.exit(main())
