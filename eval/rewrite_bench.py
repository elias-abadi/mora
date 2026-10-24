"""The shortcut revision with the local instruct model, through mora's real pipeline.

English as a German speaker writes it: word order, prepositions, tenses, false
friends - the errors a word-level correction cannot fix. Each text goes
through AiImprover.improve (mora's engine first, then the model in "refine",
the meaning guard, the fallback to "correct"). Printed: the revision, which
mode survived, seconds. Read the output by eye: the goal is grammatical,
natural English with the same statement.

usage: python eval/rewrite_bench.py [model.gguf] [--threads 8] [--holdout]
"""
from __future__ import annotations

import logging
import statistics
import sys
import tempfile
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE))

from mora.ai.editor import REWRITE_MODEL, LocalEditor  # noqa: E402
from mora.ai_improver import AiError, AiImprover  # noqa: E402

TEXTS = [
    "i have yesterday talked with him about the project but he was not so convinced from the idea",
    "Can you please send me the file until friday, because I need it for make the presentation.",
    "Since two weeks I am working on this feature and it is still not working how it should.",
    "thanks for your answer, i will look on it tomorrow and give you an feedback",
    "The problem is that the app crashes when I am clicking on the button two times fast.",
    "I am not sure if this is the right way, maybe we should make it more easy for the user.",
    "Do you know if the meeting is still on 3pm or was it moved?",
    "I would be happy if you could explain me how this works, I dont understand it really.",
    "We have decided that we make the release next week, when all tests are green.",
    "He said me that he will come later because he has still to finish something.",
    "Its important that we not forget to update the documentation before we push it.",
    "I become always an error when I try to login with my account on the website.",
    "Could you have a look on my pull request? I changed the logic for the caching.",
    "The new version runs much more faster than the old one, I am really impressed.",
    "I meant that we should talk about it again, because I see it different.",
    "Hey Anna, i hope you are fine. I wanted to ask if you have time on monday for a short call.",
    "If I would have more time, I would rewrite the whole thing in Rust.",
    "Mora corrects my typing in the background and it works already quite good.",
    "I dont know why but since the update the autofill is not showing anymore.",
    "Please dont change the meaning of my text, only make it grammatically correct.",
    "We need until 15.11. the final numbers, otherwise we can not plan the budget.",
    "Write me a short summary of the meeting.",
    "I have seen the movie yesterday and it was the best movie that I ever saw.",
    "The informations in the document are not actual anymore, we must update them.",
]

# Written 24 October after the prompt was tuned on TEXTS: the check that the
# tuning carries over (--holdout).
HOLDOUT = [
    "I live here since 2019 and I never had problems with the internet until now.",
    "Can we shift the meeting on thursday? I have tomorrow a doctor appointment.",
    "The customer has complained because the delivery came two days too late.",
    "i dont have the possibility to test it on mac, can somebody of you do it?",
    "We should not make the same fault like last time with the backup.",
    "Please inform me as soon as you have news about the server migration.",
    "I am waiting already one hour on the answer from the support.",
    "In the attachment you find the invoice for october.",
    "It makes no sense to discuss this further, we have other priorities now.",
    "My english is not so good, sorry for the mistakes in this mail.",
    "I would like to know, if it is possible to get a refund for the order 4711.",
    "He has made a very good job with the redesign of the landing page.",
    "When you have questions, dont hesitate to contact me.",
    "We are meeting us at 7 in front of the cinema, are you coming also?",
    "The test is failing since yesterday, but nobody has changed something.",
    "I take the train at 8:15, so I am probably there around ten.",
    "Thank you for the fast answer, that helps me a lot further.",
    "Is it possible that you look over my text before I send it to the professor?",
    "We have to discuss about the budget in the next meeting.",
    "I am agree with you, the old design was more clear.",
]


def main(argv: list[str]) -> None:
    logging.basicConfig(level=logging.INFO, format="  %(message)s")
    for noisy in ("mora.engine", "mora.ai.runtime"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    model = next((a for a in argv if a.endswith(".gguf")), REWRITE_MODEL)
    threads = int(argv[argv.index("--threads") + 1]) if "--threads" in argv else 8
    editor = LocalEditor(model=model, threads=threads)
    if not editor.available():
        sys.exit(f"missing {model} in {editor.runtime_dir}")
    settings = {"ai_backend": "local", "language": "en"}

    class _Local:
        ready = True

    ai = AiImprover(Path(tempfile.mkdtemp()), get_setting=settings.get)
    ai.local, ai.editor = _Local(), editor
    texts = HOLDOUT if "--holdout" in argv else TEXTS
    t0 = time.perf_counter()
    editor.endpoint()
    print(f"model ready in {time.perf_counter() - t0:.1f} s\n")
    times, same, refused = [], 0, 0
    try:
        for text in texts:
            t = time.perf_counter()
            try:
                out = ai.improve(text)
            except AiError as exc:
                out, refused = f"(refused: {exc})", refused + 1
            times.append(time.perf_counter() - t)
            same += out == text
            print(f"[{times[-1]:4.1f}s] {text}\n     -> {out}\n", flush=True)
        try:      # llama_dll only: how many drafted tokens the model kept
            import json
            import urllib.request
            with urllib.request.urlopen(editor._url.rsplit("/v1/", 1)[0] + "/stats", timeout=2) as r:
                stats = json.loads(r.read())
            print(f"drafts: {stats.get('accepted', 0)} of {stats.get('drafted', 0)} tokens kept, "
                  f"{stats.get('decodes', 0)} decodes")
        except Exception:
            pass
    finally:
        editor.stop()
    print(f"{len(texts)} texts, median {statistics.median(times):.1f} s, max {max(times):.1f} s, "
          f"unchanged {same}, refused {refused}")


if __name__ == "__main__":
    main(sys.argv[1:])
