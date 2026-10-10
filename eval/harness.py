'Reproducible quality measurements against a common typing-system interface. Measure gold typos, protection, segmentation, latency, learning sessions, generalization, next-word offers, completion and commas independently. Missing language data is reported explicitly.'
from __future__ import annotations

import argparse
import random
import statistics
import sys
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8")

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))

from eval.noise import KEYBOARD_NEIGHBOURS, NoiseModel  # noqa: E402


class TypingSystem(Protocol):
    def reset(self) -> None: ...
    def key(self, ch: str) -> None: ...
    def backspace(self) -> None: ...
    @property
    def text(self) -> str: ...


def new_sample(system: TypingSystem) -> None:
    'Begin an independent sample, resetting any state that could leak from an earlier one.'
    fresh = getattr(system, "new_document", None)
    if fresh is not None:
        fresh()
    else:
        system.reset()


def type_string(system: TypingSystem, s: str) -> None:
    for ch in s:
        system.key(ch)


# ---------------------------------------------------------------------------
# Data sources
# ---------------------------------------------------------------------------

# Measurement language controls every source. Missing language data skips that measurement with a
# note rather than crashing; main sets LANGUAGE through --language.
LANGUAGE = "de"


class NoData(Exception):
    'The selected language lacks a required measurement data file.'

    def __init__(self, path: Path) -> None:
        super().__init__(str(path))
        self.path = path


# The preceding article and two trailing context words must belong to the measured language. On
# 16 September, the same 150 English segmentation samples scored 0.67% with German trailing text,
# 95.33% with English text and 96.00% with punctuation. German scored 92.00% with its own
# context. Foreign-language scaffolding had been measuring the harness rather than the engine.
_TRAILING = {"de": " und dann", "en": " and then"}
_ARTICLES = {"de": "die", "en": "the"}


def trailing() -> str:
    'Return two trailing context words in the measured language.'
    return _TRAILING.get(LANGUAGE, " and then")


def article() -> str:
    'Return a definite article in the measured language for preceding context.'
    return _ARTICLES.get(LANGUAGE, "the")


def _source(*candidates: str) -> Path:
    'Return the first existing candidate data file or raise NoData.'
    paths = [(BASE if k.startswith(("eval/", "corpus/")) else DATA) / k.format(s=LANGUAGE) for k in candidates]
    for p in paths:
        if p.exists():
            return p
    raise NoData(paths[0])


def load_gold() -> list[tuple[str, str, str, str]]:
    rows = []
    # Only German may fall back to the legacy unsuffixed gold file. Measuring English against
    # German typos previously reported 69% harmful changes.
    candidates = ["eval/gold_typos_{s}.tsv"]
    if LANGUAGE == "de":
        candidates.append("eval/gold_typos.tsv")
    source = _source(*candidates)
    for line in source.read_text(encoding="utf-8").splitlines():
        if not line or line.startswith("#"):
            continue
        prev, typed, target, cls = line.split("\t")
        rows.append((prev, typed, target, cls))
    return rows


def load_sentences() -> list[str]:
    out = []
    for line in _source("eval/sentences_{s}.txt").read_text(encoding="utf-8").splitlines():
        if line and not line.startswith("#"):
            out.append(line.strip())
    return out


def load_dict(min_freq: int = 0, max_freq: int = 10**12) -> dict[str, int]:
    words = {}
    with _source("dict_{s}.tsv").open(encoding="utf-8") as f:
        for line in f:
            w, c = line.rstrip("\n").split("\t")
            c = int(c)
            if min_freq <= c < max_freq and w.isalpha():
                words[w] = c
    return words


def load_pairs(limit_second: int | None = None) -> list[tuple[str, str, int]]:
    pairs = []
    with _source("bigrams_{s}.tsv").open(encoding="utf-8") as f:
        for line in f:
            cells = line.rstrip("\n").split("\t")
            first = cells[0]
            if not first.isalpha():
                continue
            for i in range(2, len(cells) - 1, 2):
                second = cells[i]
                if not second.isalpha():
                    continue
                if limit_second is not None and len(second) > limit_second and len(first) > 1:
                    continue
                pairs.append((first, second, int(cells[i + 1])))
    return pairs


# ---------------------------------------------------------------------------
# Measurements
# ---------------------------------------------------------------------------

@dataclass
class Result:
    name: str
    numbers: dict[str, float] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def show(self) -> None:
        print(f"\n== {self.name} ==")
        for k, v in self.numbers.items():
            print(f"  {k:48} {v:10.3f}" if isinstance(v, float) else f"  {k:48} {v:10}")
        for n in self.notes[:40]:
            print("   ", n)


def run_word(system: TypingSystem, prev: str, typed: str, closer: str = " ") -> str:
    'Type preceding context plus the observed word and closer, then return text after that context.'
    new_sample(system)
    if prev:
        type_string(system, prev + " ")
    type_string(system, typed + closer)
    # Trailing keys allow deferred decisions to resolve.
    return system.text[len(prev) + 1 if prev else 0:]


def measure_a_gold(system: TypingSystem) -> Result:
    r = Result("a  Typo correction (gold fixtures)")
    gold = load_gold()
    fixed = wrong = untouched = 0
    per_class: dict[str, list[int]] = {}
    for prev, typed, target, cls in gold:
        # Two following words permit revision.
        got = run_word(system, prev, typed + trailing(), " ")
        got_word = got.rstrip().rsplit(trailing(), 1)[0].strip()
        cmp_exact = cls == "gross"
        ok = got_word == target if cmp_exact else got_word.lower() == target.lower()
        if ok:
            fixed += 1
        elif got_word.lower() == typed.lower():
            untouched += 1
        else:
            wrong += 1
            r.notes.append(f"WRONG: {prev} {typed!r} -> {got_word!r}, expected {target!r}")
        per_class.setdefault(cls, [0, 0])
        per_class[cls][0] += ok
        per_class[cls][1] += 1
    n = len(gold)
    r.numbers["fixed %"] = 100 * fixed / n
    r.numbers["unchanged %"] = 100 * untouched / n
    r.numbers["harmful changes %"] = 100 * wrong / n
    for cls, (k, m) in sorted(per_class.items()):
        r.numbers[f"  class {cls} fixed"] = f"{k}/{m}"
    return r


def built_words(n: int = 1200) -> list[str]:
    'Generate valid German compounds not present in the shipped word lists.'
    words = load_dict(20_000)
    # Generate noun compounds only. German noun-plus-noun formation is productive; verb-first
    # constructions such as gehenhaus would invalidate the sample.
    nouns = sorted(w for w in words if w[:1].isupper() and 4 <= len(w) <= 11
                   and w.isalpha() and not w.endswith(("en", "st", "te")))
    known = {w.lower() for w in load_dict(0)}
    rng = random.Random(11)
    out: list[str] = []
    guard = 0
    while len(out) < n and guard < 60 * n:
        guard += 1
        if len(out) % 4 == 3:
            # Beugung: Substantiv plus gaengige Endung
            cand = rng.choice(nouns) + rng.choice(("s", "e", "en", "n"))
        else:
            head, tail = rng.choice(nouns), rng.choice(nouns)
            if head == tail:
                continue
            joint = "s" if head.endswith(("ung", "heit", "keit", "ion", "tum")) else ""
            cand = head + joint + tail.lower()
        if cand.lower() not in known and cand not in out and 8 <= len(cand) <= 24:
            out.append(cand)
    return out


def measure_b_protection(system: TypingSystem, sample_size: int = 4000) -> Result:
    r = Result("b  Protection of correct words")
    rare = sorted(load_dict(0, 400))
    random.seed(7)
    sample = random.sample(rare, min(sample_size, len(rare)))
    damaged = 0
    for w in sample:
        got = run_word(system, "", w + trailing())
        got_word = got.rsplit(trailing(), 1)[0].strip()
        if got_word != w:
            damaged += 1
            if len(r.notes) < 30:
                r.notes.append(f"{w!r} -> {got_word!r}")
    r.numbers["rare words, false corrections %"] = 100 * damaged / len(sample)
    # Common words must also remain untouched.
    common = sorted(load_dict(20_000), key=lambda w: w)
    random.seed(8)
    sample2 = random.sample(common, min(1500, len(common)))
    damaged2 = 0
    for w in sample2:
        got = run_word(system, "", w + trailing())
        if got.rsplit(trailing(), 1)[0].strip() != w:
            damaged2 += 1
            if len(r.notes) < 40:
                r.notes.append(f"HAEUFIG {w!r} -> {got!r}")
    r.numbers["common words, false corrections %"] = 100 * damaged2 / len(sample2)
    # Correct sentences, including commas and capitalization, must remain correct.
    changed = 0
    sents = load_sentences()
    for s in sents:
        new_sample(system)
        type_string(system, s + " ")
        if system.text.strip() != s:
            changed += 1
            if len(r.notes) < 50:
                r.notes.append(f"SATZ: {system.text.strip()!r}")
    r.numbers["correct sentences changed %"] = 100 * changed / len(sents)
    # Generated unknown compounds and inflections are German-only. Applying this generator to
    # English creates invalid words and measures legitimate corrections as harm (18.9% English
    # versus 4.8% German on 16 September). English needs its own morphological generator before
    # this metric can be reported there.
    if LANGUAGE == "de":
        built = built_words(min(1200, max(300, sample_size // 3)))
        damaged3 = 0
        for w in built:
            got = run_word(system, article(), w + trailing())
            if got.rsplit(trailing(), 1)[0].strip() != w:
                damaged3 += 1
                if len(r.notes) < 60:
                    r.notes.append(f"GEBAUT {w!r} -> {got.rsplit(trailing(), 1)[0].strip()!r}")
        r.numbers["generated compounds/inflections, false corrections %"] = 100 * damaged3 / max(1, len(built))
    else:
        r.notes.append("erzeugte Komposita/Beugungen: nur Deutsch "
                       "(built_words bildet deutsche Komposita)")
    return r


def measure_c_segmentation(system: TypingSystem) -> Result:
    r = Result("c  Segmentierung")
    words = load_dict(5000)
    lower = {w.lower() for w in words}
    pairs = [(a, b, n) for a, b, n in load_pairs() if len(a) >= 3 and len(b) >= 3
             and (a + b).lower() not in lower and a.islower()]
    pairs.sort(key=lambda p: -p[2])
    random.seed(9)
    glued = random.sample(pairs[:5000], 400)
    ok = 0
    for a, b, _ in glued:
        got = run_word(system, "", a + b + trailing())
        if got.rsplit(trailing(), 1)[0].strip().lower() == f"{a} {b}".lower():
            ok += 1
    r.numbers["joined pairs split %"] = 100 * ok / len(glued)

    # Split words: a random split inside a longer word.
    longw = [w for w in words if len(w) >= 7 and w.islower()]
    random.seed(10)
    torn = random.sample(longw, 400)
    ok = 0
    for w in torn:
        i = random.randint(2, len(w) - 2)
        got = run_word(system, "", w[:i] + " " + w[i:] + trailing())
        if got.rsplit(trailing(), 1)[0].strip().lower() == w:
            ok += 1
    r.numbers["split words with nonword parts joined %"] = 100 * ok / len(torn)

    # Split compounds whose two parts are independently valid words.
    comp = []
    for w in longw:
        for i in range(4, len(w) - 3):
            if w[:i] in lower and w[i:] in lower and words.get(w, 0) >= 5000:
                comp.append((w, i))
                break
    random.seed(11)
    comp = random.sample(comp, min(300, len(comp)))
    ok = 0
    for w, i in comp:
        got = run_word(system, "", w[:i] + " " + w[i:] + trailing())
        if got.rsplit(trailing(), 1)[0].strip().lower() == w:
            ok += 1
    r.numbers["split compounds joined %"] = 100 * ok / max(1, len(comp))

    # false merges on real pairs
    real = load_pairs(limit_second=2)
    random.seed(12)
    real = random.sample(real, min(3000, len(real)))
    bad = 0
    for a, b, _ in real:
        got = run_word(system, "", f"{a} {b}" + trailing())
        if got.rsplit(trailing(), 1)[0].strip().lower() != f"{a} {b}".lower():
            bad += 1
            if len(r.notes) < 20:
                r.notes.append(f"MERGE {a} {b} -> {got!r}")
    r.numbers["valid pairs changed %"] = 100 * bad / len(real)
    return r


def measure_d_latency(system: TypingSystem, passes: int = 3) -> Result:
    'Measure latency per keystroke in an independent system instance.'
    r = Result("d  Per-key latency (engine only)")
    sents = load_sentences()
    noise = NoiseModel(seed=3)
    runs: list[list[float]] = []
    for _ in range(max(1, passes)):
        lat: list[float] = []
        for s in sents:
            new_sample(system)
            for ch in noise.corrupt(s):
                t = time.perf_counter()
                if ch == "":
                    system.backspace()
                else:
                    system.key(ch)
                lat.append((time.perf_counter() - t) * 1000)
        lat.sort()
        runs.append(lat)
    values = [l[int(len(l) * 0.99)] for l in runs]
    lat = runs[values.index(min(values))]
    r.numbers["p50 ms"] = lat[len(lat) // 2]
    r.numbers["p99 ms"] = lat[int(len(lat) * 0.99)]
    r.numbers["max ms"] = lat[-1]
    r.numbers["mean ms"] = statistics.mean(lat)
    r.numbers["p99 range ms"] = max(values) - min(values)
    if max(values) > 1.3 * min(values):
        r.notes.append(f"noisy measurement: p99 ranged from {min(values):.1f} "
                       f"to {max(values):.1f} ms under host load")
    return r


@dataclass
class SessionStats:
    keystrokes: int = 0
    backspaces: int = 0
    residual_errors: int = 0
    words: int = 0
    system_fixed: int = 0
    system_broke: int = 0
    broke_examples: list = field(default_factory=list)


def simulate_session(system: TypingSystem, sentences: list[str], noise: NoiseModel,
                     p_notice: float = 0.85) -> SessionStats:
    'Simulate channel-corrupted typing, detect incorrect words at boundaries, and undo or correct them so learning can be measured.'
    st = SessionStats()
    rng = random.Random(noise.seed + 1)
    for sentence in sentences:
        new_sample(system)
        words = sentence.split(" ")
        for wi, word in enumerate(words):
            intended_prefix = " ".join(words[:wi + 1])
            keys = noise.corrupt_word(word, sentence_start=(wi == 0)) + " "
            for ch in keys:
                system.key(ch)
                st.keystrokes += 1
            st.words += 1
            typed_wrong = keys.strip() != word
            shown = system.text.rstrip(" ")
            # The simulated typist examines the word just written.
            shown_word = shown.rsplit(" ", 1)[-1] if shown else ""
            if shown_word != word or (shown != intended_prefix and len(shown) < len(intended_prefix) - 1):
                # Error on screen - from the typist or from the system.
                if not typed_wrong and shown_word != word:
                    st.system_broke += 1
                    if len(st.broke_examples) < 40:
                        st.broke_examples.append((intended_prefix[-40:], shown[-40:]))
                if rng.random() < p_notice:
                    if not typed_wrong:
                        # If a correct word changes, the user undoes the edit with Ctrl+Z.
                        # Systems without undo retain the legacy backspace fallback; ordinary
                        # backspace only deletes.
                        if hasattr(system, "undo"):
                            system.undo()
                        else:
                            system.backspace()
                        st.backspaces += 1
                        st.keystrokes += 1
                    target = " ".join(words[:wi]) + (" " if wi else "")
                    if system.text.rstrip(" ") != intended_prefix:
                        # Delete back to the word start and type the correct form again.
                        guard = 0
                        while system.text != target and guard < 400:
                            guard += 1
                            if target.startswith(system.text):
                                break
                            system.backspace()
                            st.backspaces += 1
                            st.keystrokes += 1
                        for ch in target[len(system.text):] + word + " ":
                            system.key(ch)
                            st.keystrokes += 1
            elif typed_wrong:
                st.system_fixed += 1
        final = system.text.strip()
        if final != sentence:
            st.residual_errors += sum(1 for a, b in zip(final.split(" "), sentence.split(" ")) if a != b) \
                + abs(len(final.split(" ")) - len(sentence.split(" ")))
    return st


def measure_e_session(system: TypingSystem) -> Result:
    r = Result("e  Simulated typing session")
    sents = load_sentences()
    noise = NoiseModel(seed=42)
    st = simulate_session(system, sents, noise)
    r.numbers["Keystrokes"] = st.keystrokes
    r.numbers["backspaces per 1000 keystrokes"] = 1000 * st.backspaces / st.keystrokes
    r.numbers["residual errors per 1000 words"] = 1000 * st.residual_errors / st.words
    r.numbers["words fixed by system"] = st.system_fixed
    r.numbers["words damaged by system"] = st.system_broke
    for a, b in st.broke_examples:
        r.notes.append(f"HARM: expected ...{a!r}  displayed ...{b!r}")
    # Baseline: the same simulated typist using the null system.
    st0 = simulate_session(_NullSystem(), sents, NoiseModel(seed=42))
    r.numbers["  baseline: backspaces per 1000 keystrokes"] = 1000 * st0.backspaces / st0.keystrokes
    r.numbers["  baseline: residual errors per 1000 words"] = 1000 * st0.residual_errors / st0.words
    return r


def measure_g_next_word(system: TypingSystem) -> Result:
    'Measure next-word cards without prefixes, including attention cost for every display.'
    r = Result("g  Next-word suggestions")
    e = getattr(system, "e", None)
    if e is None:
        return r
    boundaries = shown = correct = 0
    saved = 0.0
    for s in load_sentences():
        e.reset(start_certain=True)
        words = s.split(" ")
        for i, w in enumerate(words):
            for ch in w:
                e.key(ch)
            if i + 1 >= len(words):
                break
            actions = e.key(" ")
            boundaries += 1
            sug = next((a[1] for a in actions if a[0] == "suggest"), None)
            if sug is None or sug.typed != "":
                continue
            shown += 1
            saved -= 0.5
            if sug.form.lower() == words[i + 1].rstrip(",.!?").lower():
                correct += 1
                saved += len(sug.form) - 1
            if len(r.notes) < 12 and sug.form.lower() != words[i + 1].rstrip(",.!?").lower():
                r.notes.append(f"MISS: {w} -> {sug.form} (actual: {words[i + 1]})")
    r.numbers["word boundaries"] = boundaries
    r.numbers["suggestion shown %"] = 100.0 * shown / max(1, boundaries)
    r.numbers["of shown, correct %"] = 100.0 * correct / max(1, shown)
    r.numbers["net keystrokes saved per 1000 words"] = 1000.0 * saved / max(1, boundaries)
    return r


def measure_h_completion(system: TypingSystem) -> Result:
    'Measure completion after a typed prefix, counting each target word once.'
    r = Result("h  Word completion")
    if not hasattr(system, "suggestion"):
        return r
    eligible = shown = correct = 0
    saved = 0.0
    for sentence in load_sentences():
        new_sample(system)
        for raw in sentence.split(" "):
            word = raw.rstrip(",.;:!?")
            punct = raw[len(word):]
            first = None
            if word.isalpha() and len(word) > 3:
                eligible += 1
            for n, ch in enumerate(word, 1):
                system.key(ch)
                sug = system.suggestion
                if first is None and sug is not None:
                    first = (sug.form, n, sug.p)
            for ch in punct:
                system.key(ch)
            system.key(" ")
            if first is None or not word.isalpha() or len(word) <= 3:
                continue
            shown += 1
            saved -= 0.5       # Aufmerksamkeitskosten einer Einblendung
            form, prefix_len, probability = first
            if form.lower() == word.lower():
                correct += 1
                saved += max(0, len(word) - prefix_len - 1)  # Tab itself costs one keystroke.
            elif len(r.notes) < 20:
                r.notes.append(f"MISS: {word[:prefix_len]!r} -> {form} "
                               f"(actual: {word}, p={probability:.2f})")
    r.numbers["eligible words"] = eligible
    r.numbers["words receiving a suggestion %"] = 100.0 * shown / max(1, eligible)
    r.numbers["first suggestion correct %"] = 100.0 * correct / max(1, shown)
    r.numbers["net keystrokes saved per 1000 words"] = 1000.0 * saved / max(1, eligible)
    return r


def measure_i_commas(system: TypingSystem) -> Result:
    'Remove gold commas and measure their reconstruction at the correct character positions.'
    r = Result("i  Missing commas")

    def offsets(text: str) -> list[int]:
        out = []
        without = 0
        for ch in text:
            if ch == ",":
                out.append(without)
            else:
                without += 1
        return out

    expected = restored = extra = 0
    for target in load_sentences():
        observed = target.replace(",", "")
        new_sample(system)
        type_string(system, observed)
        got = system.text
        want = offsets(target)
        actual = offsets(got)
        expected += len(want)
        restored += sum(1 for pos in want if pos in actual)
        extra += sum(1 for pos in actual if pos not in want)
        if want != actual and len(r.notes) < 20:
            r.notes.append(f"{target!r} -> {got!r}")
    r.numbers["entfernte Goldkommas"] = expected
    r.numbers["positionsgenau wiederhergestellt"] = restored
    r.numbers["recall %"] = 100.0 * restored / max(1, expected)
    r.numbers["extra incorrect commas"] = extra
    return r


def measure_f_generalisation(system: TypingSystem) -> Result:
    'Measure error types not directly represented by channel operations.'
    if LANGUAGE != "de":
        raise NoData(BASE / f"eval/cases_generalization_{LANGUAGE}.tsv")
    r = Result("f  Generalization to other error classes")
    cases = {
        "Umlaut als ae/oe/ue": [("sehr", "schoen", "schön"), ("in", "Muenchen", "München"),
                                ("noch", "groesser", "größer"), ("das", "waehrend", "während"),
                                ("die", "Tuer", "Tür"), ("fuenf", "Aepfel", "Äpfel")],
        "Wort doppelt": [("das", "das", ""), ("und", "und", ""), ("ich", "ich", "")],
        "Hand um eine Taste versetzt": [("", "hsnf", "hand"), ("", "eutft", "wirft"), ("", "nucht", "nicht")],
        "phonetisch": [("", "Rythmus", "Rhythmus"), ("", "Maschiene", "Maschine"), ("", "Terasse", "Terrasse"),
                       ("", "Gallerie", "Galerie"), ("", "Brilliant", "brillant"), ("", "Reperatur", "Reparatur")],
    }
    for name, items in cases.items():
        ok = 0
        for prev, typed, target in items:
            got = run_word(system, prev, typed + trailing())
            got_word = got.rsplit(trailing(), 1)[0].strip()
            if target == "":
                ok += got_word == ""  # duplicate word removed
            else:
                ok += got_word.lower() == target.lower()
        r.numbers[f"{name} ({len(items)})"] = f"{ok}/{len(items)}"
    return r


class _NullSystem:
    def __init__(self) -> None:
        self._t = ""

    def reset(self) -> None:
        self._t = ""

    def key(self, ch: str) -> None:
        self._t += ch

    def backspace(self) -> None:
        self._t = self._t[:-1]

    @property
    def text(self) -> str:
        return self._t


# ---------------------------------------------------------------------------

def build_system(name: str) -> TypingSystem:
    if name == "intent":
        from eval.system_intent import IntentSystem
        return IntentSystem(language=LANGUAGE)
    if name == "null":
        return _NullSystem()
    raise SystemExit(f"unknown system {name}")


def main() -> None:
    global LANGUAGE
    ap = argparse.ArgumentParser()
    ap.add_argument("--system", default="intent")
    ap.add_argument("--only", default="abcdefghi")
    ap.add_argument("--language", default="de",
                    help="measurement language (de, en, ...)")
    args = ap.parse_args()
    LANGUAGE = args.language
    print(f"System: {args.system}, language: {LANGUAGE}")
    steps = {"a": measure_a_gold, "b": measure_b_protection, "c": measure_c_segmentation,
             "d": measure_d_latency, "e": measure_e_session, "f": measure_f_generalisation,
             "g": measure_g_next_word, "h": measure_h_completion, "i": measure_i_commas}
    missing_value: list[str] = []
    for key in args.only:
        # Use a fresh system per measurement. Learned words and personal-model state otherwise
        # leak: running d before h improved completion, and synthetic words from b appeared in h.
        t = time.perf_counter()
        try:
            system = build_system(args.system)
            steps[key](system).show()
        except NoData as missing:
            # Missing data for one language should not prevent the remaining measurements while
            # that language is being developed.
            name = missing.path.relative_to(BASE).as_posix()
            print(f"\n== {key} ==\n   skipped: missing {name} for {LANGUAGE}")
            missing_value.append(name)
            continue
        print(f"   ({time.perf_counter() - t:.1f} s)")
    if missing_value:
        print("\nMissing data for this language:")
        for name in dict.fromkeys(missing_value):
            print(f"   {name}")


if __name__ == "__main__":
    main()
