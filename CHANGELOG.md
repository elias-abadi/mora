# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and the project uses
[Semantic Versioning](https://semver.org/).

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
