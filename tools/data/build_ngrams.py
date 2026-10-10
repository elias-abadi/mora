'Count real successor frequencies from Leipzig sentence corpora. Build bigram and trigram tables, optionally for an additional named source. Reserve held-out sentences for evaluation and retain only contexts meeting the configured minimum counts.'
from __future__ import annotations

import argparse
import io
import re
import sys
import tarfile
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BASE = ROOT / "mora" / "data"
BOS = "<s>"
COMMA = ","
TOKEN = re.compile(r"([^\W\d_]+(?:['’][^\W\d_]+)*)|(,)|(\S)", re.UNICODE)
SENTENCE_END = frozenset(".!?")
# Named corpus sources determine output suffixes. With no --source, use ngram<n>_<language>.tsv;
# named sources add their name. ngrams_<language>.json controls runtime selection and mixing;
# this script only builds tables.
SOURCES = {
    "news": {"de": "deu_news_2024_1M.tar.gz", "en": "eng_news_2024_1M.tar.gz"},
}
CORPORA = SOURCES["news"]
HELDOUT_EVERY = 100


def sentences(archive: Path):
    with tarfile.open(archive, "r:gz") as t:
        for m in t:
            if m.name.endswith("-sentences.txt"):
                for line in io.TextIOWrapper(t.extractfile(m), encoding="utf-8"):
                    tab = line.find("\t")
                    yield line[tab + 1:].rstrip("\n")
                return
    raise SystemExit(f"No -sentences.txt in {archive}")


def count_words(archive: Path, heldout: Path):
    bi: dict[str, int] = defaultdict(int)
    tri: dict[str, int] = defaultdict(int)
    n_sentences = n_token = 0
    with heldout.open("w", encoding="utf-8") as ho:
        for i, sentence in enumerate(sentences(archive)):
            if i % HELDOUT_EVERY == HELDOUT_EVERY - 1:
                ho.write(sentence + "\n")
                continue
            n_sentences += 1
            # u and v are lowercase context keys. v is BOS at sentence start and None after an
            # interruption such as a number, bracket, hyphen or quote.
            u, v = None, BOS
            for m in TOKEN.finditer(sentence):
                word, comma, other_ = m.groups()
                if word is not None:
                    form = word.replace("’", "'")
                    key = form.lower()
                elif comma is not None:
                    form = key = COMMA
                else:
                    u, v = (None, BOS) if other_ in SENTENCE_END else (None, None)
                    continue
                n_token += 1
                if v is not None and v != BOS:
                    bi[v + "\t" + form] += 1
                    if u is not None:
                        tri[u + " " + v + "\t" + form] += 1
                u, v = v, key
            if n_sentences % 100_000 == 0:
                print(f"  {n_sentences:>9} sentences, {len(bi):>9} pairs, {len(tri):>9} triples", flush=True)
    return bi, tri, n_sentences, n_token


def write_(table: dict[str, int], path: Path, min_context: int, min_number: int, top: int) -> tuple[int, int]:
    followers: dict[str, list[tuple[int, str]]] = defaultdict(list)
    n: dict[str, int] = defaultdict(int)
    t: dict[str, int] = defaultdict(int)
    for key, c in table.items():
        context, form = key.split("\t", 1)
        n[context] += c
        t[context] += 1
        if c >= min_number:
            followers[context].append((c, form))
    context_values = entries = 0
    with path.open("w", encoding="utf-8") as f:
        for context in sorted(followers):
            if n[context] < min_context:
                continue
            list_ = sorted(followers[context], key=lambda x: (-x[0], x[1]))[:top]
            f.write(f"{context}\t{n[context]}\t{t[context]}\t"
                    + "\t".join(f"{form}\t{c}" for c, form in list_) + "\n")
            context_values += 1
            entries += len(list_)
    return context_values, entries


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    ap = argparse.ArgumentParser()
    ap.add_argument("--lang", default="de")
    ap.add_argument("--corpus", type=Path)
    ap.add_argument("--source", default="",
                    help="corpus source name, used in output filenames "
                         "(ngram<n>_<language>_<name>.tsv); empty uses the base filename.")
    ap.add_argument("--min-count", dest="min_number", type=int, default=2)
    ap.add_argument("--min-context2", type=int, default=5)
    ap.add_argument("--min-context3", type=int, default=8)
    ap.add_argument("--top2", type=int, default=400)
    ap.add_argument("--top3", type=int, default=80)
    args = ap.parse_args()
    source = args.source.strip()
    if args.corpus:
        archive = args.corpus
    elif source and source in SOURCES:
        archive = ROOT / "corpus" / SOURCES[source][args.lang]
    elif source:
        raise SystemExit(f"Quelle '{source}' ist unbekannt - bitte --corpus angeben "
                         f"oder sie in QUELLEN eintragen. Bekannt: {', '.join(sorted(SOURCES))}")
    else:
        archive = ROOT / "corpus" / CORPORA[args.lang]
    appendix = f"_{source}" if source else ""
    t0 = time.time()
    print(f"Lese {archive.name}" + (f" als Quelle '{source}'" if source else ""))
    bi, tri, n_sentences, n_token = count_words(
        archive, ROOT / "corpus" / f"heldout_{args.lang}{appendix}.txt")
    print(f"{n_sentences} sentences, {n_token} tokens, {len(bi)} pairs, {len(tri)} triples ({time.time() - t0:.0f} s)")
    for name, table, mk, top in (("ngram2", bi, args.min_context2, args.top2),
                                   ("ngram3", tri, args.min_context3, args.top3)):
        path = BASE / f"{name}_{args.lang}{appendix}.tsv"
        k, e = write_(table, path, mk, args.min_number, top)
        print(f"{path.name}: {k} contexts, {e} entries, {path.stat().st_size / 1e6:.1f} MB")
    print(f"fertig ({time.time() - t0:.0f} s)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
