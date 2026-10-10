# Language-data notices

The mora application code is Copyright (c) 2026 Elias Abadi, MIT licensed.
The data have separate licenses; the code license does not replace them.

## Leipzig Corpora Collection — CC BY 4.0

Source: Universität Leipzig, https://wortschatz.uni-leipzig.de/en/download
German and English news corpus packages: deu_news_2024_1M and eng_news_2024_1M.
Download terms: https://wortschatz.uni-leipzig.de/en/usage (checked 2026-10-10).

Citation: D. Goldhahn, T. Eckart and U. Quasthoff, Building Large Monolingual
Dictionaries at the Leipzig Corpora Collection: From 100 to 200 Languages,
Proceedings of LREC 2012.

mora extracts, filters and normalizes word frequencies, casing, co-occurrences,
adjacency n-grams and sentence-start counts. These derived tables use CC BY 4.0.
No original sentence corpus is included in the release bundle.
License: https://creativecommons.org/licenses/by/4.0/
Full text: licenses/CC-BY-4.0.txt.

## FrequencyWords — CC BY-SA 4.0

Source: FrequencyWords by Hermit Dave,
https://github.com/hermitdave/FrequencyWords, OpenSubtitles 2018 word frequencies.
Content license: https://creativecommons.org/licenses/by-sa/4.0/
Full text: licenses/CC-BY-SA-4.0.txt.

mora filters and normalizes these informal frequencies and mixes them with
Leipzig counts in dict_de.tsv and dict_en.tsv. These combined dictionaries,
and generated model snapshots containing them, are distributed under
CC BY-SA 4.0 with the source attributions above. No endorsement is implied.

## Reviewed additions — MIT

Reviewed vocabulary, fixed phrases, autocorrect mappings and technical-term
lists are original additions distributed under the repository's MIT license.
Verb tables were generated with local Windows spelling validation; no Windows
program or dictionary is redistributed. See docs/DATA.md for rebuilding details.
