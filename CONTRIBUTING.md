# Contributing

Thanks for taking the time to look at mora. Bug reports, measurements and pull
requests are welcome.

## Set up

mora runs on Windows 10/11 with Python 3.11 or newer.

```powershell
git clone https://github.com/elias-abadi/mora.git
cd mora
python -m venv .venv
.venv\Scripts\activate
pip install -e ".[dev]"
python -m mora
```

Only one instance runs at a time. To stop it, use the tray icon or
`python -m mora --quit`.

## Tests

Each test file builds its own language engine (several hundred MB), so the
full suite runs every file in its own process:

```powershell
python tools/run_tests.py                 # everything, one process per file
python tools/run_tests.py --only core     # files with "core" in the name
python -m pytest tests/test_core.py       # a single file directly
```

Tests that need the Windows Spell Checking API use the installed language
packs (English and German). Tests that open windows use isolated settings and
temporary data folders; they never touch your real profile.

## Measuring language quality

Unit tests protect behavior; the evaluation scripts measure quality. Run them
before and after any change to the engine or the data:

```powershell
python -m eval.benchmark              # correction, protection and completion per language
python -m eval.benchmark --spellcheck # the same with the Windows spell checker, as users see it
python -m eval.cases                  # regression cases collected from real use
python -m eval.explain_suggestion "vielen da"   # why is this suggested?
```

A change that improves correction but lowers *protection* (correct sentences
left untouched) is a regression. Every reported mistake should end up as a
line in `eval/cases_correction_<lang>.tsv` (wrong sentence) or
`eval/cases_protection_<lang>.tsv` (sentence that must stay as typed).

## Code layout

See [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md). In short:

- `mora/engine` — the language model, no Windows code, fully unit-testable.
- `mora/win` — keyboard hook, input injection, caret and text access.
- `mora/ui` — Tk user interface.
- `tools/` — data builders and developer tools; `eval/` — quality measurement.

## Guidelines

- Keep `mora/engine` free of Windows imports.
- The hook callback must stay constant-time. Anything slow belongs in the
  worker thread.
- New thresholds need a measurement, not a guess. Put the number and how it was
  measured in a comment next to the constant.
- Never persist typed sentences or contextual word pairs. Default logs contain
  counts and categories only; document any explicit debug mode that includes text.
- Use English for code, comments and commit messages.
