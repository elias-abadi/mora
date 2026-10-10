# Security

mora installs a low-level keyboard hook and can type into other applications.
That makes its security properties worth stating explicitly.

## What mora does and does not do

- **No typed text leaves the machine** unless you explicitly select text and
  invoke *Improve selection* or *Translate selection*. Only that selection is
  sent to the explicitly configured network provider. Translation may instead
  use an installed local Argos model.
- **No sentence history is written to disk by default.** The personal profile stores word
  counts, typo-channel counts and undo counts — not sentences, not word pairs.
  Default logs contain timings, counters and categories. The explicit
  `MORA_DEBUG=1` developer mode can record ordinary text fragments; do not
  enable it while handling private text.
- **The API key** is encrypted with Windows DPAPI for the current user account
  (`%LOCALAPPDATA%\mora\ai-key.bin`) and never logged.
- **Elevated windows** (administrator applications, many games with
  anti-cheat) do not accept input from a normal process. mora detects this and
  passes keys through untouched.
- **Password fields** never enter the typing engine or its learned-word profile.
  Native `ES_PASSWORD` and UI Automation `IsPassword` are checked. Assistance
  requires a recent positive privacy check; unknown or stalled providers leave
  keys untouched. Focus events invalidate the check, including browser field
  changes within a single native window. Applications must expose their password
  status correctly; a custom field that falsely reports ordinary text cannot be
  distinguished from ordinary text.

## Reporting a vulnerability

Please do not open a public issue for security problems. Use GitHub's
[private vulnerability reporting](https://github.com/elias-abadi/mora/security/advisories/new)
instead. Include the version, application and reproduction steps without passwords, API keys or private text.
