# Architecture

mora is a system-wide typing assistant for Windows. It sits between the
physical keyboard and whatever application has focus, corrects typos while you
type, completes words, fixes capitalization and commas, and learns how *you*
type. Typing assistance runs locally. Explicitly invoked network-backed tools send
only the selected text to the configured provider.

This document explains the model behind it and how the pieces fit together.

- [1. The idea in one paragraph](#1-the-idea-in-one-paragraph)
- [2. The language model](#2-the-language-model)
- [3. The decision rule](#3-the-decision-rule)
- [4. Learning](#4-learning)
- [5. The input pipeline](#5-the-input-pipeline)
- [6. Finding the caret and drawing suggestions](#6-finding-the-caret-and-drawing-suggestions)
- [7. Threads and budgets](#7-threads-and-budgets)
- [8. Module map](#8-module-map)
- [9. Data files](#9-data-files)
- [10. Limits](#10-limits)
- [11. Related work](#11-related-work)

## 1. The idea in one paragraph

The user *intends* a text. What arrives at the keyboard hook is that text after
a noisy channel: fingers, keyboard layout, haste. Space, Shift and comma are
characters like any other and are just as noisy. mora searches for the
intended text with the highest probability given everything typed so far —
including what came *after* a mistake. That is a noisy-channel model decoded
as a lattice over the sentence rather than over the single word. Spelling
correction, word segmentation, capitalization, commas and completion are not
six mechanisms; they are six readings of the same posterior.

## 2. The language model

### 2.1 Channel: P(observed | intended)

The channel is an alignment of edit operations, each with a probability:

| Operation | Meaning |
|---|---|
| match | key as intended |
| substitution | wrong key, weighted by keyboard distance (neighbouring keys are likely) |
| insertion | extra key: key bounce, neighbour, or random |
| omission | missing key |
| transposition | two adjacent keys swapped |
| missing space | two words glued together |
| extra space | one word split apart |
| missing / extra Shift | wrong case |
| missing comma | comma not typed |
| transliteration | `ae` → `ä`, `ss` → `ß` (per language, from `lm_<lang>.json`) |

The rates are priors of an online estimator, not constants: section 4
describes how they adapt to the user. A double error is not a special case; it
is the product of two operations.

### 2.2 Prior: P(intended)

Three layers, all in log-probability:

1. **Word model.** Unigram rates from a frequency list, adjacency bigrams and
   trigrams from one million news sentences per language, Witten–Bell smoothed.
   Punctuation is a token, so `P(, | think)` and `P(that | ,)` are ordinary
   transitions — a comma is not a special case. Word forms keep their casing:
   `Dank` and `dank` are different tokens with their own frequency.
2. **Character model for unknown words.** Every string gets a price, even one
   that is not in the lexicon. Compounds of known parts (measured: 55 % of
   unknown German words) and inflections are modelled as transitions in the
   lattice, so `Krimihandlung` is cheap and `Krimhandlung` is not.
3. **Personal model.** The user's own counts, mixed in with a large pseudo
   count so that a few sessions cannot outweigh the corpus.

German and English additionally have a thin grammar layer
(`mora/engine/german.py`, `mora/engine/english.py`) for things a two-word
context cannot see: verb agreement, nouns after articles, sentence-initial
capitals after abbreviations, `its`/`it's`. These layers only *propose*
candidates; the decision still goes through the same rule.

### 2.3 Decoding

The search is a lattice over the observed characters, updated incrementally on
every key, in two levels:

- **Character level** — a weighted Levenshtein automaton over a trie of the
  lexicon. A state is a trie node plus its channel cost. The value of an open
  word is the *mass of its whole subtree* (log P of "the intended word starts
  with this prefix"), not its best completion; otherwise open and closed
  hypotheses would not be comparable.
- **Word level** — when a state reaches a word end, the sentence hypothesis is
  extended with language-model and channel costs. A typed space does not force
  a word end (it may be noise) and a missing one does not prevent it.

The posterior of a word at position *i* is the normalised mass of all
hypotheses in the beam that carry it there. "Ambiguous" is therefore not a
rule but a low posterior. The "unknown word" hypothesis is never pruned —
otherwise names would be corrected with certainty.

Completion is the same state: the best character state sits on a trie node,
and the suggestion is the most probable continuation of the current
*hypothesis*, not of the typed prefix. That is why `vileich` is offered
`vielleicht`.

## 3. The decision rule

One currency (log-probability) and one rule. An edit replaces what was typed
only if its expected benefit is positive:

```
P(h | O) · C_fix  >  (1 − P(h | O)) · C_destroy
```

With a cost ratio of 20:1 — destroying a correct word is twenty times worse
than leaving a typo — the threshold is `20/21 ≈ 0.95`. It applies to every
kind of edit: letters, spaces, case and commas. A short word has many
neighbours and therefore a low posterior on its own; a known word has a high
prior, so no alternative reaches the threshold unless the context is
overwhelming. The usual hand-made guards ("never correct words shorter than
four letters", "never touch known words", "protect compounds") fall out of the
rule instead of being written down.

**Deferral.** The rule is evaluated on every key for every open word. A word is
open until the end of the word after next. If the evidence is enough at the
space bar, the edit happens there; if not, the next word may tip it (`deonnch
gibt` → `dennoch gibt`). A word that never reaches the threshold is closed *as
typed*.

**Showing suggestions.** A suggestion with posterior *p* and *r* remaining
characters saves `p · r` keystrokes in expectation; Tab costs one. It is shown
only when the expected saving exceeds the attention cost of showing it.

**Undo.** Ctrl+Z right after an edit restores what was typed. The undo itself
is evidence (section 4).

## 4. Learning

Learning is the same set of probabilities, updated by what the user keeps and
what they take back.

- **Soft counts.** When a word closes, every hypothesis at that position gets
  `P(w | O)`. A cleanly typed word gets almost 1. A probable typo gets little,
  and its correction gets the rest — so typing `behebn` teaches more about
  `beheben` than about `behebn`, and a typo never becomes a word.
- **The channel learns from backspace.** Deleting and retyping yields an
  aligned pair (deleted, retyped). Its operations update the channel counters
  under a Dirichlet prior: after a few hundred corrections the channel knows
  the user's hands and keyboard.
- **Undo is a count, not a blocklist.** After one undo the typed form is more
  likely next time; after two the alternative is practically gone.
- **Privacy.** Only counters are stored: word counts, channel counts and undo
  counts. No word pairs or sentences are stored, because those could be used
  to reconstruct what was typed.

## 5. The input pipeline

Changing text in somebody else's application is the hard engineering part.

- **One low-level hook** (`WH_KEYBOARD_LL`, set via ctypes in
  `mora/win/llhook.py`) receives every key. The callback does constant work
  (well under 0.1 ms): it stamps the event with a sequence number and hands it
  to the worker thread.
- **Swallow and re-inject in order.** While the engine is active, every event
  is swallowed and re-sent by the worker in the original order. An edit is
  ordered as backspaces, replacement and the triggering key. Blocks are split
  after Unicode packets to prevent TSF editors from discarding later real keys.
  Own events carry a marker in `dwExtraInfo`. This does not provide a universal
  transaction across application-specific input handling.
- **Fail open.** If the worker dies, falls behind, or `SendInput` is refused
  (elevated windows, games with anti-cheat), the hook passes keys straight
  through. A watchdog releases modifier keys that Windows believes are still
  held.
- **Verify before and after.** Where the application exposes its text (Win32
  edit controls, UI Automation), the document is read before an edit that
  reaches further back than the current word, and read back afterwards. A
  mismatch (another autocorrect, an IME) resets the context instead of fighting
  it. Where there is no text access, edits are limited to what passed through
  mora's own hands since the last click, focus change or navigation key.
- **Keys, not Unicode packets.** Replacement text is typed with the virtual
  keys of the active layout (`VkKeyScanEx`, verified with `ToUnicodeEx`),
  because some applications mishandle long blocks of `KEYEVENTF_UNICODE`
  packets. Insertions such as a comma move the caret with arrow keys instead of
  retyping the tail; in applications that apply injected arrows late
  (WebView2-based editors) mora retypes from the first difference instead.

## 6. Finding the caret and drawing suggestions

The caret is located through MSAA, Win32 and UI Automation, in that order
(`mora/win/caret_win.py`). The target model keeps, per window, the caret rect,
the font height as a distribution, and the reliability of the text oracle.
The font size calibrates itself from how far the caret moves per typed
character, so no per-application table is needed.

The default suggestion style is a small **bubble** above the word that shows
the whole word (typed part dimmed, missing part emphasised). It does not need
to know the target font, so it works everywhere a caret can be found. An
alternative **inline** style draws ghost text in the application's own font
when the target model is confident enough. Nothing is shown at an unknown
position.

mora has two ways in: a click on the tray icon opens a Windows 11 style quick
settings flyout above the taskbar (`flyout.py`), and the Start menu entry, a
second start or "Settings" in the flyout open an ordinary app window with
navigation on the left (`app_window.py`); `shell.py` connects both to the
settings. The selection tools and the optional "island" at the top edge of the
screen stay as before. Everything is plain Tk on one thread, with rounded
corners, dark title bars and the system accent from DWM and the registry
(`win11.py`, `fluent.py`).

## 7. Threads and budgets

```
hook thread      key -> sequence number -> worker queue        (constant time)
worker thread    owns the engine: decode, decide, inject       (p99 < 10 ms)
caret thread     caret position, focus changes, verification
privacy threads  fresh IsPassword checks and focus invalidation
selection jobs   delayed clipboard capture, serialized per tools window
ui thread        Tk: bubble, island, tools window, tray flyout, app window
```

The engine belongs to the worker thread alone; other threads send requests to
its queue. Language data are compiled into a snapshot (`cache/`) on first start
and loaded from the validated snapshot afterwards. See the README for fresh
startup measurements.

## 8. Module map

| Package | Module | Responsibility |
|---|---|---|
| `mora.engine` | `core` | Engine facade: keys in, edits and suggestions out; undo; learning |
| | `decoder`, `channel` | Lattice search and the channel model |
| | `lexicon`, `lm`, `charmodel` | Trie with probabilities, n-gram model, unknown-word model |
| | `german`, `english`, `sentence_context` | Grammar hints per language |
| | `language_guess`, `mixed_language` | Detect the language being typed; protect loanwords |
| | `personal`, `recent` | Persistent personal counts; words of the current document |
| | `spelling`, `snapshot`, `writing_patterns` | Native spell-checker policy, compiled data cache, fixed phrases |
| `mora.win` | `llhook`, `hook` | Low-level hook and the ordered input pipeline |
| | `caret_win`, `text_win`, `field_context`, `target` | Caret, text access, field geometry, target model |
| | `clipboard_win`, `tool_bridge` | Clipboard round-trips and inserting tool results into the original field |
| | `spelling_win` | Windows Spell Checking API in its own thread |
| | `quiet_mode`, `app_lifecycle` | Full-screen quiet mode, autostart and single instance |
| `mora.ui` | `control_center` | Tools window, settings, snippets, AI and translation flows |
| | `overlay`, `notch_live`, `notch_render` | Suggestion bubble and the top-edge island |
| | `shell`, `flyout`, `app_window`, `tray` | The ways in: tray icon, quick settings flyout, app window |
| | `win11`, `fluent`, `usage` | Windows 11 integration, Fluent colours and controls, daily counts |
| | `palette`, `glyphs`, `ui_widgets`, `appearance`, `brand` | Search, icons, widgets, colours |
| `mora` | `main`, `launcher`, `settings`, `app_paths` | Application wiring, entry point, settings, file locations |
| | `ai_improver`, `translator`, `snippets`, `calculator` | Optional tools |

`mora.engine` has no Windows dependency and is fully testable on its own.

## 9. Data files

All runtime data live in `mora/data/`. They are built offline by the scripts in
`tools/data/`; you do not need those scripts to run mora.

| File | Content |
|---|---|
| `dict_<lang>.tsv` | word form and rate per billion |
| `vocabulary_<lang>.tsv` | reviewed everyday and technical vocabulary on top of the corpus list |
| `bigrams_<lang>.tsv`, `ngram2_<lang>.tsv`, `ngram3_<lang>.tsv` | co-occurrence and adjacency statistics |
| `compound_<lang>.tsv` | first/last compound parts with their rates |
| `paradigms_<lang>.tsv`, `preterite_de.tsv` | verb paradigms |
| `phrases_<lang>.tsv` | fixed phrases for next-word suggestions |
| `sentence_start_<lang>.tsv` | words that are capitalized only at sentence start |
| `lm_<lang>.json` | channel and model parameters |
| `autocorrect.txt` | user-style shorthands (`bzw` → `bzw.`) |

See [DATA.md](DATA.md) for sources and licences.

## 10. Limits

Password permission is fail-closed: stale, unavailable or unknown accessibility
information disables assistance. Custom fields must expose their password status
correctly. Without a text oracle, external edits can desynchronize the document;
tests retain one expected failure for this case.


- **No language understanding.** The context is one to two words plus a few
  grammar hints. `das`/`dass` with a distant antecedent or commas before
  relative clauses without a statistically visible bigram stay partly open.
- **Correct words are rarely changed.** That is the asymmetry of the cost
  ratio, on purpose.
- **Only as far back as two words.** Older text is considered read and
  accepted.
- **No caret, no bubble; no text access, no revision further back than the
  current word.**
- **Elevated windows** (games with anti-cheat, Task Manager) silently discard
  injected input; mora passes keys through untouched there.

## 11. Related work

- Noisy-channel spelling correction: Kernighan, Church & Gale (1990); Brill &
  Moore (2000); context-sensitive correction: Mays, Damerau & Mercer (1991).
- Levenshtein automata over tries: Schulz & Mihov (2002). Smoothing:
  Witten & Bell (1991), Kneser & Ney (1995).
- Sentence-level decoding of noisy touch input: Vertanen et al., *VelociTap*
  (2015); Bayesian touch keyboards: Bi, Ouyang & Zhai (2013); personalised
  keyboards: Fowler et al. (2015).
- Compound splitting from corpus statistics: Koehn & Knight (2003).

What mora combines is a lattice over characters, spaces, case and commas for
the *physical* desktop keyboard, with decisions made while typing and a bounded
revision depth; one cost threshold for all kinds of edits; a channel that
learns from the user's own backspaces; and an input protocol that changes text
up to two words behind the caret in order.
