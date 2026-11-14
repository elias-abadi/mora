# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

## [Unreleased]

### Typing assistance
- The revision's working sign is three small dots that rise in turn, in the
  card's text colour (white on the dark capsule, dark on a light sheet). The
  green sparkle is gone, also from the short messages.
- New setting "Suggestions appear": at once (default) or only after a short
  pause in typing.
- With the suggestion style "Inline", the card stands in where the field's font
  is not known or the suggestion repairs typed letters; before, nothing showed.
- Fixed: "weil ich sie gehen sehe" got a comma after "ich" ("weil" was read as
  an imperative).
- German commas that only the end of the clause shows: infinitive groups
  ("..., um den Bus zu erwischen"), relative clauses with both commas of an
  inserted one, "bis/als/seit/während/damit" clauses, after an imperative, after
  "Ja/Nein/Danke" and a greeting, "teuer, aber schön", noun enumerations. On
  held-out hand-written sentences 51 % -> 88 % of the commas, no wrong ones
  (docs/measurements/2026-11-13-commas.md).
- No comma in comparisons any more ("genauso gut wie das andere", "schneller als
  erwartet") and none inside the clause ("Falls du Fragen, hast ...").
- Correct text is left alone in three more cases: "Bevor wir gehen, muss ich"
  (was "müssen ich"), "was ich kochen soll" (was "koche soll"), "nicht mehr da."
  (was "Da.").

### Interface
- The AI revision follows the card's look: while it thinks, only a small
  pulsing sparkle with three dots (no "Thinking", no "esc" cap); the result is
  smaller, light on a light page, with one small return key at the end of the
  text instead of an "enter" cap and a round button. Enter, Esc and the click
  work as before; "Card look: Capsule" brings the old one back.
- The suggestion card says less: only the word, smaller, and light on a light
  page ("Paper"). Settings -> Writing -> Card look brings back the capsule with
  the tab key or picks a look in between.
- A click on the tray icon opens a Windows 11 style quick settings flyout:
  autocorrect, autofill, commas, language, quiet in games, pause, settings and
  quit. It follows the taskbar's theme and edge and closes on Esc or a click
  elsewhere.
- mora has an app window: the Start menu entry (or starting mora again) opens
  it. Overview with today's numbers, all settings, your words and phrases, and
  About. Navigation on the left, light and dark following Windows.
- The island at the top of the screen is no longer the way in; its tab is off
  by default and can be switched back on under App & shortcuts.

### Diagnostics
- mora measures how typing feels: key to application, key to card, how long a
  card stands and how often it changes or flashes. Durations and counts only,
  in `mora-status.json` under "feel"; `python tools/feel_report.py` prints them.

## [1.0.0] - 2026-10-10

First public release.

### Typing assistance
- Noisy-channel decoder over a sentence lattice: typos, missing and extra
  spaces, capitalization and commas are corrected by one model and one cost
  threshold, while you type, up to two words back.
- Word completion with Tab, shown in a small bubble above the word or as
  inline ghost text.
- Personal model that learns your vocabulary and your typical slips from your
  own backspaces, storing counts only.
- English and German, with automatic detection of the language being typed.
- Undo the last correction with Ctrl+Z.

### Tools
- Snippets with their own shortcuts.
- *Improve selection* and *Translate selection* through any OpenAI-compatible
  endpoint (optional, off until you add a key).
- Calculator, including "calculate the selected text".
- Quiet mode: the keyboard hook is removed while a full-screen application
  (such as a game) is in front.

### Safety
- Ordered input pipeline: corrections preserve key order, with Unicode packet
  boundaries split for TSF editors; backlog drains without language processing.
- Password fields, elevated windows and full-screen games are left alone.

### Privacy
- Password checks at input capture, processing and every explicit tool; when a
  field's privacy status cannot be verified, assistance pauses. Focus changes
  invalidate cached permission, and private fields never reach learning.
- Selection capture for AI and translation runs in the background, so delayed
  clipboard rendering never blocks the tools window; late results for another
  target are discarded.

### Documentation
- First-start introduction, developer documentation, screenshots, Windows CI,
  installer build workflow, issue forms and bundled language-data notices.
