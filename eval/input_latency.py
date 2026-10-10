'Compare synchronous suggestions with delivery before suggestion work.\n\nNo keyboard injection or personal data. Times cover Engine.key, not OS/UI.\n'
import json
import sys
import time
from pathlib import Path

BASE = Path(__file__).resolve().parents[1]
DATA = BASE / "mora" / "data"
sys.path.insert(0, str(BASE))
from mora.engine.core import Engine


def main():
    engine = Engine(DATA, load_personal=False)
    sentences = [
        "wir können die Benachrichtigungseinstellungen bearbeiten ",
        "du empfiehlst eine Verbesserung der Benutzeroberfläche ",
        "bitte prüfe die Buchungsbestätigung und die Reiseunterlagen ",
        "ich möchte die Terminverschiebung morgen bestätigen ",
        "die Eingabeverzögerung soll möglichst gering bleiben ",
    ]
    samples = {False: [], True: []}
    for iteration in range(5):
        for deferred in (False, True) if iteration % 2 == 0 else (True, False):
            for sentence in sentences:
                engine.reset()
                for ch in sentence:
                    start = time.perf_counter()
                    engine.key(ch, defer_suggestion=deferred)
                    samples[deferred].append((time.perf_counter() - start) * 1000)
                    if deferred and engine.text:
                        engine.suggestion_actions(ch)
    report = {}
    for deferred, values in samples.items():
        values.sort()
        report["delivery_before_suggestions" if deferred else "synchronous_suggestions"] = {
            "characters": len(values), "p50_ms": round(values[len(values)//2], 3),
            "p99_ms": round(values[int(len(values)*0.99)], 3),
            "mean_ms": round(sum(values)/len(values), 3),
        }
    corpus = {line.split("\t")[0] for line in (DATA / "dict_de.tsv").read_text(encoding="utf-8").splitlines()}
    extra = {line.split("\t")[0] for line in (DATA / "vocabulary_de.tsv").read_text(encoding="utf-8-sig").splitlines() if "\t" in line}
    report["vocabulary"] = {"reviewed_forms": len(extra), "new_forms": len(extra - corpus)}
    print(json.dumps(report, indent=2))


if __name__ == "__main__":
    main()
