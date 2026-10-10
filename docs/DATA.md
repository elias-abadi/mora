# Language data

mora ships pre-built language data in `mora/data/`. This page lists where the
data come from, under which licence, and how to rebuild them.

## Sources

| Source | Used for | Licence |
|---|---|---|
| [Leipzig Corpora Collection](https://wortschatz.uni-leipzig.de/en/download), `deu_news_2024_1M` and `eng_news_2024_1M` (Universität Leipzig) | word frequencies and casing, co-occurrences, adjacency n-grams, comma statistics, sentence-start statistics | [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/) per the [terms of usage](https://wortschatz.uni-leipzig.de/en/usage) for downloadable corpora |
| [hermitdave/FrequencyWords](https://github.com/hermitdave/FrequencyWords) (OpenSubtitles 2018) | informal-register word frequencies | content [CC BY-SA 4.0](https://creativecommons.org/licenses/by-sa/4.0/) |
| Windows Spell Checking API (installed language packs) | verb paradigms and validation while building; optional suggestions at runtime | queried locally, nothing redistributed |
| Hand-reviewed lists in this repository (`vocabulary_*.tsv`, `phrases_*.tsv`, `autocorrect.txt`, `technical_terms_de.txt`) | everyday and technical vocabulary, fixed phrases, shorthands | MIT, like the code |

Verified against the Leipzig terms and downloads pages on 10 October 2026.
The general web query service uses CC BY-NC; the terms explicitly assign
**CC BY 4.0 to the downloadable text corpora** used here. SentiWS has different
terms and is not used by mora.

Citation for the Leipzig corpora:

> D. Goldhahn, T. Eckart & U. Quasthoff: *Building Large Monolingual
> Dictionaries at the Leipzig Corpora Collection: From 100 to 200 Languages.*
> Proceedings of LREC 2012.

## Licence of the data files

The word lists `dict_de.tsv` and `dict_en.tsv` mix frequencies from both
corpora above and are therefore distributed under **CC BY-SA 4.0**. The
n-gram, bigram, compound, comma and sentence-start tables are derived only from
the Leipzig corpora and are distributed under **CC BY 4.0**. Attribution:
Leipzig Corpora Collection, Universität Leipzig; FrequencyWords by Hermit Dave.

The runtime tables contain word forms, counts and rates, not the original
sentence corpora. Model snapshots containing the mixed dictionaries also carry
CC BY-SA 4.0. Full license texts and attribution ship in
[`mora/data/NOTICE.md`](../mora/data/NOTICE.md) and `mora/data/licenses/`.

## Rebuilding

The build scripts are in `tools/data/`. None of them is needed to run mora.

1. Download a corpus package from the Leipzig Corpora Collection (for example
   `deu_news_2024_1M.tar.gz`) and unpack it into `corpus/`.
2. Download `de_50k.txt` / `en_50k.txt` from FrequencyWords.
3. Run the builders, for example:

   ```powershell
   python -m tools.data.build_dict --lang de --leipzig corpus/deu_news_2024_1M/deu_news_2024_1M-words.txt --subs de_50k.txt
   python -m tools.data.build_ngrams --lang de
   python -m tools.data.build_bigrams --lang de --corpus corpus/deu_news_2024_1M
   python -m tools.data.build_paradigms --lang de
   python -m tools.data.build_lm --lang de
   ```

4. Run the benchmark (`python -m eval.benchmark`) before and after; a data
   change that lowers the protection score is a regression even if correction
   improves.

`build_paradigms`, `clean_dict` and `clean_paradigms` query the Windows Spell
Checking API and need the corresponding Windows language pack.

## Evaluation independence

The historical German builder selects its bigram interpolation weight using
`eval/sentences_de.txt`. Results involving those sentences are development
measurements, not an independent held-out estimate. English keeps a fixed
untuned prior of 0.5. Regression case collections are useful for comparisons
but should not be presented as representative population accuracy.
