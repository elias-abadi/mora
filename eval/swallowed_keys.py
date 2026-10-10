'Measure typing integrity in real Windows editors with deterministic input and trace collection. This is an interactive developer tool and must not run against an unsuspecting active application.'
from __future__ import annotations

import argparse
import collections
import contextlib
import json
import random
import re
import sys
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mora.engine.core import DEFAULTS, Engine
from mora.win import hook
from mora.win.hook import QUEUE_PANIC, TypingAssistant, _KEYEVENTF_KEYUP, _KEYEVENTF_UNICODE
from mora.win.llhook import VK_BACK, VK_CONTROL, VK_SHIFT
from mora.engine.channel import Channel
from mora.engine.lexicon import PERSONAL_BASE, PersonalTrie
from mora.engine.personal import PersonalModel
from mora.win.simulated_input import FakeScreen, key_event, special

EDITORS = ("immediate", "delayed", "blind", "mismatch", "backlog", "tsf")
WORDS = re.compile(r"[^\W_]+(?:['’][^\W_]+)*", re.UNICODE)


def words(value: str) -> list[str]:
    return [w.casefold() for w in WORDS.findall(value)]


def events_of(block: list) -> list[str]:
    result = []
    for event in block:
        ki = event.ki
        if ki.dwFlags & _KEYEVENTF_UNICODE:
            name = repr(chr(ki.wScan))
        elif ki.wVk == VK_BACK:
            name = "BACK"
        else:
            name = f"VK_{ki.wVk:02x}"
        result.append(("up:" if ki.dwFlags & _KEYEVENTF_KEYUP else "dn:") + name)
    return result


class Editor(FakeScreen):
    def __init__(self, mode: str, tsf_old: bool = False):
        super().__init__()
        self.mode = mode
        self.pending: collections.deque = collections.deque()
        self.blocks_seen: list[dict] = []
        self.now = 0
        self.external = None
        self._changed = False
        self.ctrl_held = False
        self.tsf_old = tsf_old
        self.tsf_dropped: list[dict] = []

    def _apply(self, events: list) -> None:
        for event in events:
            ki = event.ki
            if ki.wVk == VK_CONTROL and not ki.dwFlags & _KEYEVENTF_UNICODE:
                self.ctrl_held = not bool(ki.dwFlags & _KEYEVENTF_KEYUP)
            elif ki.wVk == 0x5A and self.ctrl_held and not ki.dwFlags & _KEYEVENTF_UNICODE:
                # Application undo is not emulated; the shortcut is not a typed z.
                continue
            else:
                super().inject([event])

    def inject(self, block: list) -> bool:
        self.blocks_seen.append({"t_ms": self.now, "events": events_of(block)})
        if self.mode == "delayed":
            self.pending.extend(block)
        elif self.mode == "tsf":
            # Split SendInput after Unicode packets. The TSF simulator discards physical keys
            # following VK_PACKET in the same call; the old implementation sent the entire block
            # together.
            for part in ([block] if self.tsf_old else hook._sections(block)):
                seen_packet = False
                accepted, dropped = [], []
                for event in part:
                    packet = bool(event.ki.dwFlags & _KEYEVENTF_UNICODE)
                    if packet:
                        seen_packet = True
                    if seen_packet and not packet:
                        dropped.append(event)
                    else:
                        accepted.append(event)
                if dropped:
                    self.tsf_dropped.append({"t_ms": self.now,
                                             "events": events_of(dropped)})
                self._apply(accepted)
        else:
            self._apply(block)
        return True

    def flush(self, count: int | None = None) -> None:
        if count is None:
            count = len(self.pending)
        for _ in range(min(count, len(self.pending))):
            # One target event at a time, preserving SendInput/worker order.
            self._apply([self.pending.popleft()])

    def change_external(self) -> None:
        if self._changed or len(self.text) < 6:
            return
        # The editor replaces a visible character without notifying the engine or hook. The caret
        # stays at the field end.
        hits = list(WORDS.finditer(self.text))
        at = hits[-1].end() - 1 if hits and len(hits[-1].group()) >= 3 else None
        if at is None:
            return
        old = self.text[at]
        self.text = self.text[:at] + self.text[at + 1:]
        self.external = {"t_ms": self.now, "at": at, "old": old, "new": ""}
        self._changed = True


_ENGINES: dict[str, Engine] = {}


def get_engine(language: str) -> Engine:
    if language not in _ENGINES:
        _ENGINES[language] = Engine(ROOT / "mora" / "data", language=language, load_personal=False)
    engine = _ENGINES[language]
    engine.reset(start_certain=False)
    # Each sentence is independent so Ctrl+Z learning cannot alter later cases.
    engine.lexicon.personal = PersonalTrie(PERSONAL_BASE)
    engine.personal = PersonalModel(engine.lexicon)
    engine.stats = engine.personal.stats
    engine.lm.personal_logp = engine.personal.logp
    engine.lm.personal_weight = 0.0
    engine.channel = Channel()
    engine.decoder.ch = engine.channel
    engine.lm.invalidate()
    return engine


def corpus(language: str) -> list[tuple[str, str, str]]:
    if language == "de":
        result = [
            ("Wenn u weiter schreibst.", "Wenn du weiter schreibst.", "within_word"),
            ("ich glaube dass wir gehen.", "ich glaube, dass wir gehen.", "comma"),
            ("das ist nciht richtig.", "das ist nicht richtig.", "previous_word"),
            ("wir gehen morgen. dann kommen wir.", "Wir gehen morgen. Dann kommen wir.", "sentence_end"),
            ("das ist nciht richtig.", "das ist nicht richtig.", "backspace"),
            ("das ist nciht richtig.", "das ist nciht richtig.", "ctrl_z"),
        ]
    else:
        result = [
            ("When u write more.", "When you write more.", "within_word"),
            ("I thnik we can go.", "I think we can go.", "previous_word"),
            ("I thnik we can go.", "I think we can go.", "backspace"),
            ("I thnik we can go.", "I thnik we can go.", "ctrl_z"),
            ("If the link doesn't work I'll send you a fresh copy before we leave.",
             "If the link doesn't work, I'll send you a fresh copy before we leave.",
             "long_backlog"),
        ]
    file = ROOT / "eval" / f"cases_correction_{language}.tsv"
    for line in file.read_text(encoding="utf-8-sig").splitlines():
        if not line or line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) >= 2 and parts[0] and parts[1]:
            result.append((parts[0], parts[1], parts[2] if len(parts) > 2 else "tsv"))
    return result


def missing_or_extra(actual: list[str], expected: list[str]) -> tuple[list[str], list[str]]:
    # A multiset comparison detects missing or duplicated words. Changing a single word alone is
    # not swallowed input.
    a, b = collections.Counter(actual), collections.Counter(expected)
    return list((b - a).elements()), list((a - b).elements())


def changed_words(actual: list[str], typed: list[str], intended: list[str],
                  corrections: set[str]) -> list[dict]:
    if len(actual) != len(typed) or len(actual) != len(intended):
        return []
    return [{"position": i + 1, "field": a, "typed": t, "intended": e}
            for i, (a, t, e) in enumerate(zip(actual, typed, intended))
            if a not in (t, e) and a not in corrections]


def run_case(sentence: str, intended: str, tag: str, mode: str, seed: int,
             language: str = "de", actions: list[tuple[str, int]] | None = None,
             tsf_old: bool = False) -> dict:
    rng = random.Random(seed)
    engine = get_engine(language)
    settings = dict(DEFAULTS, enabled=True, autocorrect=True, commas=True, autofill=False)
    editor = Editor(mode, tsf_old)
    trace: list[dict] = []
    edits: list[dict] = []
    shadow_mismatches: list[dict] = []
    original_key_for_char = hook.key_for_char
    old_comma = (patch("mora.win.hook.key_for_char", side_effect=lambda ch, *args:
                 None if ch == "," else original_key_for_char(ch, *args))
                 if mode == "tsf" and tsf_old else contextlib.nullcontext())
    with patch.object(engine, "_get", side_effect=settings.get), \
         patch("mora.win.hook.foreground_target", return_value=1), old_comma:
        assistant = TypingAssistant(engine, settings.get, inject=editor.inject)
        assistant.require_display_ack = True
        assistant.line_end = (lambda: None) if mode == "blind" else (lambda: True)
        original = assistant._prepare_edit

        def record_edit(back, text, ev, before, released=()):
            block = original(back, text, ev, before, released)
            edits.append({"t_ms": editor.now, "back": back, "text": text,
                          "before": before, "events": events_of(block or []),
                          "aborted": block is None})
            return block

        assistant._prepare_edit = record_edit
        if actions is None:
            actions = [(ch, 20 if (mode == "backlog" and len(sentence) >= 40) or rng.random() < .2
                        else rng.randint(40, 120))
                       for i, ch in enumerate(sentence + " ")]
        now, worker_ready, next_paint = 0, 0, 25

        def work(until: int) -> None:
            nonlocal worker_ready, next_paint
            while not assistant.queue.empty() and worker_ready <= until:
                editor.now = worker_ready
                assistant._run_once()
                worker_ready += rng.randint(5, 60) if mode == "backlog" else 2
                if mode == "delayed" and worker_ready >= next_paint:
                    editor.now = next_paint
                    editor.flush(3 + rng.randrange(8))
                    next_paint += 25
                shadow_now = engine.text
                if (not editor.pending and shadow_now and
                        not editor.text[:editor.caret].endswith(shadow_now) and
                        len(shadow_mismatches) < 10):
                    shadow_mismatches.append({"t_ms": editor.now, "field": editor.text,
                                              "shadow": shadow_now})
            if assistant.queue.empty():
                worker_ready = max(worker_ready, until)

        for ch, interval in actions:
            now += interval
            work(now)
            editor.now = now
            if mode == "mismatch" and not editor._changed and now > 400:
                editor.change_external()
            if ch == "<BACK>":
                down, up = special(VK_BACK), special(VK_BACK, down=False)
            elif ch == "<CTRL+Z>":
                assistant.on_hook_key(special(VK_CONTROL, ctrl=True))
                down, up = special(0x5A, ctrl=True), special(0x5A, down=False, ctrl=True)
            else:
                down, up = key_event(ch), key_event(ch, down=False)
                # FakeScreen follows the physical Shift state in immediate mode.
                if down.shift:
                    assistant.on_hook_key(special(VK_SHIFT))
            for event in (down, up):
                event.time_ms = now
                swallowed = assistant.on_hook_key(event)
                if not swallowed:
                    editor.inject([__import__("importlib").import_module("mora.win.hook")._key_input(event.vk, event.scan,
                                                                  not event.down, event.extended)])
            if ch not in ("<BACK>", "<CTRL+Z>") and down.shift:
                assistant.on_hook_key(special(VK_SHIFT, down=False))
            if ch == "<CTRL+Z>":
                assistant.on_hook_key(special(VK_CONTROL, down=False))
            trace.append({"t_ms": now, "key": ch, "queue": assistant.queue.qsize()})
        work(10**9)
        editor.flush()
        actual, shadow = editor.text, engine.text
        missing, extra = missing_or_extra(words(actual), words(intended))
        correction_words = {word for edit in edits if not edit["aborted"]
                            for word in words(edit["text"])}
        changed = changed_words(words(actual), words(sentence), words(intended), correction_words)
        # The engine clears sentence context at sentence end. An empty shadow then says nothing
        # about missing words in the document.
        shadow_missing, shadow_extra = (missing_or_extra(words(actual[-len(shadow):]), words(shadow))
                                        if shadow else ([], []))
        return {
            "sentence": sentence, "intended": intended, "tag": tag, "mode": mode,
            "tsf_variant": ("old" if tsf_old else "new") if mode == "tsf" else None,
            "tsf_dropped": editor.tsf_dropped,
            "seed": seed, "field": actual, "shadow": shadow,
            "keystrokes": trace, "corrections": edits, "blocks": editor.blocks_seen,
            "external_change": editor.external, "queue_max": max((t["queue"] for t in trace), default=0),
            "shadow_mismatches": shadow_mismatches,
            "queue_panic": QUEUE_PANIC, "missing_intended": missing, "extra_intended": extra,
            "missing_shadow": shadow_missing, "extra_shadow": shadow_extra,
            "changed_words": changed,
            "violation": bool(shadow_missing or shadow_extra or
                             changed or len(words(actual)) != len(words(intended))),
        }


def run(editor: str, count: int, seed: int, language: str) -> list[dict]:
    cases = corpus(language)
    rng = random.Random(seed)
    modes = EDITORS if editor == "all" else (editor,)
    out = []
    for mode in modes:
        for i in range(count):
            sentence, intended, tag = cases[i % len(cases)]
            case_seed = rng.randrange(2**31)
            actions = None
            if tag in ("backspace", "ctrl_z"):
                prefix = "das ist nciht " if language == "de" else "I thnik "
                rest = " richtig. " if language == "de" else " we can go. "
                local_rng = random.Random(case_seed)
                actions = [(ch, local_rng.randint(40, 120)) for ch in prefix]
                actions.append(("<BACK>" if tag == "backspace" else "<CTRL+Z>", 50))
                actions += [(ch, local_rng.randint(40, 120)) for ch in rest]
            for old in ((True, False) if mode == "tsf" else (False,)):
                out.append(run_case(sentence, intended, tag, mode, case_seed,
                                    language, actions, tsf_old=old))
    return out


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--editor", choices=("all",) + EDITORS, default="all")
    parser.add_argument("--sentences", type=int, default=20)
    parser.add_argument("--seed", type=int, default=23)
    parser.add_argument("--language", choices=("de", "en"), default="de")
    parser.add_argument("--json", action="store_true", help="complete event traces as JSON")
    args = parser.parse_args()
    results = run(args.editor, args.sentences, args.seed, args.language)
    violations = [r for r in results if r["violation"]]
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
        return
    print(f"Sentences: {len(results)} ({args.sentences} per mode and TSF variant)")
    for mode in (EDITORS if args.editor == "all" else (args.editor,)):
        if mode == "tsf":
            for variant in ("old", "new"):
                count = sum(r["violation"] for r in results
                            if r["mode"] == mode and r["tsf_variant"] == variant)
                print(f"tsf {variant}: {count} violations")
        else:
            print(f"{mode}: {sum(r['violation'] for r in results if r['mode'] == mode)} violations")
    print("First 10 smallest cases by keystroke count:")
    for r in sorted(violations, key=lambda x: (len(x["keystrokes"]), len(x["sentence"])))[:10]:
        print(json.dumps({k: r[k] for k in ("mode", "tsf_variant", "sentence", "field", "shadow",
                                            "missing_intended", "extra_intended",
                                            "missing_shadow", "extra_shadow",
                                            "changed_words", "seed")},
                         ensure_ascii=False))


if __name__ == "__main__":
    main()
