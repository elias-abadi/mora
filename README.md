# mora

**A typing assistant for Windows that fixes typos, capitalization and German commas
while you type. Entirely offline.**

[![A typed sentence, "I type fatser than I spell", corrects itself, then the mora logo appears. Click to watch the film.](docs/media/hero.webp)](#the-film)

**[Watch the film](#the-film)** (1 minute, with sound) ·
**[Download for Windows](https://github.com/elias-abadi/mora/releases/latest)** (10/11, no admin rights) ·
[Architecture](docs/ARCHITECTURE.md)

## The film

https://github.com/user-attachments/assets/2c69f970-28b0-4a3f-9c79-97319e1438c3

## What it does

![Three examples: Tab completes "questions", the space bar turns "recieved" into "received", and a comma appears in "Ich glaube, dass er morgen kommt."](docs/media/typing.webp)

- **Finishes the word.** A small card shows the suggestion, Tab takes it.
- **Fixes the typo.** Wrong, swapped, missing and extra letters, missing spaces and
  capitalization. Ctrl+Z takes a correction back, and mora learns from it.
- **Adds the comma.** German commas, placed once the clause makes them clear.

It works in ordinary text fields across Windows, in German and English.

## How it decides

![The typo "fatser" could be "faster" (74%) or "father" (25%). After the next word, "than", "faster" reaches 99.97% and the word is corrected.](docs/media/decision.webp)

You type *fatser*. That could be *faster* (74%) or *father* (25%), so mora waits.
Then you type *than*. Now *faster* is at 99.97%, and the word is corrected.

The bar is 95% because breaking a correct word counts 20 times worse than missing a
typo. Letters, spaces, capitals and commas all go through this same rule.
[More on the model](#how-it-works)

<sub>These are the decoder's real probabilities. Every correction and suggestion in the
film was recorded from mora's engine; [docs/film](docs/film) has the recording and the
code that draws it.</sub>

## Measured

![327 of 327 correct texts were left untouched. One keystroke takes 1.6 ms, about a tenth of a 60 Hz frame.](docs/media/measured.webp)

| Result | |
| --- | --- |
| **327 of 327** | correct texts left untouched |
| **197 of 205** | expected corrections made |
| **1.6 ms** | median decoding time per keystroke (p99: 8.4 ms) |
| **1,072** | tests passing |

The texts are regression collections, not an accuracy estimate for arbitrary writing.
[Full tables, raw data and how to reproduce them](#measurements)

## Private by design

- Ordinary typing is processed on your PC and never leaves it.
- Password fields are excluded from correction and learning.
- mora stores counts, never the sentences you type.

Only the optional AI and translation tools can use the network, and only on text you
select. [Details](#privacy)

## Install and start

Windows 10 or 11, 64-bit. The installer includes Python and both language models.

1. Run `mora-setup-1.0.0.exe` from the [release assets](https://github.com/elias-abadi/mora/releases/latest). Installation is per user
   and requires no administrator rights. Builds are not code-signed, so
   SmartScreen asks for confirmation. Windows Smart App Control blocks unsigned
   applications entirely; on such PCs, [run mora from source](#run-from-source).
2. Launch **mora** from the Start menu. The first-start introduction explains
   completions, undo, privacy and optional tools.
3. Type in an ordinary text field. Press **Tab** to accept a visible completion
   and **Ctrl+Z** to undo mora's last correction.

Open tools from the small handle or **Ctrl+Shift+F8**. The system tray menu also
opens tools, pauses assistance and quits. **Settings → Writing** controls typing
features and language; appearance, shortcuts and optional tools have their own
settings. Starting with Windows is an explicit setting.

<details>
<summary><b>All shortcuts</b></summary>

| Default shortcut | Action |
|---|---|
| Tab | Accept the visible completion |
| Ctrl+Z | Undo mora's most recent correction |
| Ctrl+Shift+F8 | Open tools |
| Ctrl+Shift+F9 | Improve selected text |
| Ctrl+Shift+F10 | Translate selected text |
| Ctrl+Shift+F7 | Calculate selected text |
| Ctrl+Shift+F11 | Pause or resume assistance |
| Ctrl+Alt+Q | Quit |

Shortcuts can be recorded in settings. Inside tools, Tab moves focus,
Ctrl+L focuses search, Ctrl+, opens settings, Alt+Left goes back, and Ctrl+N
creates a snippet.

</details>

## Writing and tools

![mora 1.0 tools window and settings in light and dark themes](docs/screenshots/mora-keyboard-overview.png)

- Contextual correction can revise up to two recent words. Correct text is
  protected by an asymmetric cost rule: a wrong correction costs more than a
  missed one.
- Suggestions appear above the word or as inline ghost text, when the caret
  can be located reliably.
- Local learning adapts vocabulary and typical typing errors. The Words page
  lets you inspect and manage learned entries.
- Snippets insert reusable text through search or a personal shortcut.
- The calculator works in the tools window or on selected text.
- Optional AI editing uses an OpenAI-compatible endpoint you configure.
  Translation can use an installed Argos model, an explicitly configured
  LibreTranslate server, or the configured AI connection. AI is not required
  for ordinary typing assistance. Argos requires a source installation with
  its optional dependency and models; the standalone bundle uses configured AI
  or LibreTranslate providers. `MORA_TRANSLATE_PROVIDER` selects `auto`, `ai`,
  `argos` or `libretranslate`; `MORA_TRANSLATE_URL` sets an explicit server URL.

## Privacy

Ordinary typing is processed locally. Password controls are excluded from
correction and learning; assistance pauses when their privacy status cannot
be verified. Elevated applications and full-screen quiet mode bypass assistance.

The profile in `%LOCALAPPDATA%\mora` stores learned word counts, error counts,
settings, snippets and an API key encrypted for your Windows account. It does
not save typed sentences or word-pair histories. Normal logs contain timings,
counts and categories. `MORA_DEBUG=1` is an explicit developer mode that can
include ordinary text fragments in logs; avoid it with private text.

Selected text is sent to a provider only when you invoke a network-backed
editing or translation tool. Its endpoint and privacy policy then apply.
The selection is read in a background job so delayed clipboard responses do
not hold up the tools window. Clipboard contents are restored after fallback
selection capture where the application permits it.

Uninstalling preserves the profile for future upgrades. See [SECURITY.md](SECURITY.md)
for the password-field model and vulnerability reporting.

## Run from source

Use Windows with Python 3.11 or newer, including Tcl/Tk:

```powershell
git clone https://github.com/elias-abadi/mora.git
cd mora
python -m venv .venv
.venv\Scripts\Activate.ps1
python -m pip install -e ".[dev]"
python -m mora
```

The first source launch builds model snapshots; subsequent launches reuse them.
Install the German and English Windows spelling language packs for the native
spell-checker path. The local decoder also works without these providers.
Stop with `python -m mora --quit` or the tray menu.

## How it works

The idea in one sentence: the text you meant passed through a noisy channel
(fingers, layout, haste) on its way to the keyboard. mora searches for the most
probable intended text given everything typed so far, including what came
*after* the mistake.

- **Channel model.** Wrong keys are weighted by keyboard distance. Swapped,
  missing or extra keys, spaces, Shift and commas are all edit operations with
  their own probabilities. A double error is just two operations.
- **Language model.** Word frequencies plus n-grams from one million news
  sentences per language, with a character model for unknown words. That
  character model makes German compounds like *Krimihandlung* cheap and
  *Krimhandlung* expensive. A thin grammar layer adds evidence that two words of
  context cannot give, such as verb agreement and *its/it's*.
- **Incremental decoding.** On every key, a lattice is updated over the whole
  sentence, not just the current word. That lets the next word decide an
  uncertain correction: *fatser than* → *faster than*. A word stays open for
  at most two words.
- **Decision rule.** An edit happens only if
  `P(fix) · benefit > (1 − P(fix)) · cost of destroying a correct word`.
  With a cost ratio of 20:1, the threshold is about 95 %. Rules like "never touch
  short words" or "protect names" follow from this rule and are not hard-coded.
- **Safe input path.** A low-level keyboard hook only stamps and queues events.
  A worker thread owns the engine and re-injects keys in order. If the worker
  fails or falls behind, mora drains the queue and gets out of the way.

Details, including the learning rules and the threading budget, are in
[docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).

## Measurements

Measured on Windows 11 (build 26200), Python 3.12, AMD Ryzen (Zen 3), with warm
model snapshots and an empty temporary profile. Local figures, not guarantees
for other machines.

| Performance | Result |
| --- | ---: |
| Load both language models | 1.09 s |
| Memory with both models loaded | 488 MB |
| Decoder latency per keystroke, p50 / p99 | 1.59 / 8.44 ms |
| Open settings / calculator (median) | 60 / 47 ms |

Decoder figures are medians of three independent processes; model memory excludes
the UI and accessibility workers. Raw data: [performance](docs/measurements/2026-10-10-performance.json).

| Regression collection | German | English |
| --- | ---: | ---: |
| Expected correction made | 112/120 (93.3%) | 85/85 (100%) |
| Correct text left alone | 191/191 (100%) | 136/136 (100%) |
| Expected completion offered | 25/30 (83.3%) | 23/28 (82.1%) |

These are regression collections, not accuracy estimates for arbitrary writing.
Of the German misses, seven corrections were not made and one differed from the
expected text; no collection produced an unwanted completion. Raw data:
[quality](docs/measurements/2026-10-10-quality.json), methodology in
[Language data](docs/DATA.md).

Reproduce:

```powershell
python -m eval.benchmark --spellcheck
python tools/performance_audit.py --latency-runs 3 --skip-live-app
python tools/run_tests.py --report test-report.txt
```

The test runner starts one process per test file with a temporary profile, which
keeps COM and Tk state isolated. On 10 October 2026, 1,072 tests passed in 96 files, plus one documented
expected failure (an editor that changes text without exposing it). GitHub Actions runs the suite on
Python 3.11 and 3.12. Five files that drive real windows and keystrokes, and one
case that depends on the German keyboard layout, need a desktop session; they run
locally only and are listed as "not run on CI" in the report. A tagged build produces the installer after its
packaged self-test passes.

## Known limits

mora 1.0 is an early release. The main branch already has better German commas (51% to
88% on held-out sentences, no wrong commas) and a quieter suggestion card; the film shows
the card of 1.0. See the [changelog](CHANGELOG.md).

mora uses local statistical context and grammar hints. It cannot resolve every
meaning-based error, distant reference or ambiguous comma. Correction benchmarks
are regression collections, not accuracy estimates for arbitrary writing.

Accessibility support varies between applications. Missing caret information
can hide suggestions; unavailable or stale privacy information pauses assistance.
Applications must expose password status correctly. When an editor changes text
without exposing that change, a correction may disagree with the document;
pause mora in editors where this happens. The bounded revision and verification
checks reduce this risk but do not eliminate it.

AI editing also uses a local heuristic to reject some unwanted answers or large
rewrites. It does not guarantee preservation of meaning. Review generated text.

## Build, contribute and licenses

```powershell
.\packaging\build.ps1
```

The build creates a standalone bundle, loads both models in a packaged self-test,
and compiles a per-user installer with Inno Setup 6. See
[the build guide](packaging/BUILD.md), [contributing](CONTRIBUTING.md),
[architecture](docs/ARCHITECTURE.md), [design constraints](DESIGN.md), and
[changelog](CHANGELOG.md).

## How it was built

mora was developed with substantial help from AI coding assistants (Claude and
ChatGPT/Codex). I set the direction, used it daily, reported and reproduced
the failures, and decided what shipped; the assistants wrote most of the code
and helped design the measurements. The regression collections, the test suite
and the benchmarks above are how the result is checked, independent of who
or what wrote a given line.

## License

Copyright Elias Abadi. Code: [MIT](LICENSE). Data: [CC BY 4.0 and CC BY-SA 4.0](mora/data/NOTICE.md).
Thanks to the Leipzig Corpora Collection and FrequencyWords for the source data.
