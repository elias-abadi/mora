# mora design constraints

The constraints the implementation follows: the statistical model, how edits
are justified, and the input invariants that keep typing safe. How the code is
organized is described in [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md);
measurements live in `docs/measurements/`, with their environment and commands.

## Model and decisions

Let O be observed input and T intended text. Decode the posterior proportional
to `P(T) * P(O | T)`. Compare candidates in log probability.

The channel covers substitutions, insertions, omissions, transpositions, missing
or extra spaces, case errors and missing commas. Transliteration belongs to the
channel rather than a separate replacement list. Rates have measured priors and
learn from user corrections. Repeated mistakes must not create an unlimited
bonus for an incorrect spelling.

The prior combines word frequencies, smoothed adjacency n-grams, character
probabilities for unknown words, compound and inflection evidence, and personal
counts. Thin language-specific grammar layers supply evidence beyond the short
n-gram context. Editorial vocabulary and phrase confidences must be distinguished
from measured corpus rates.

An edit is justified by expected utility: saved keystrokes when correct, weighted
against the larger cost of a wrong change. The cost ratio is shared across edit
types. Defer uncertain changes until following context resolves them. Revision
depth is bounded at two words. Displaying an offer has an attention cost too;
correct offers should provide enough expected savings to justify appearing.

## Input invariants

1. The low-level hook stamps and queues events; it does not decode text, access
   the clipboard, call a network service or wait on UI Automation.
2. A worker owns the engine and ordered injection. Physical keys must not
   overtake swallowed keys, including modifier releases during pause or focus
   changes. Re-injected events carry an explicit marker.
3. The shadow document and exposed target text must agree before destructive
   edits where verification is available. A contradiction resets the context.
   Delayed document updates are not automatically contradictions.
4. A correction preserves event order: delete, replacement, then triggering key.
   SendInput blocks are split after Unicode packets when later physical keys
   would otherwise be lost by TSF. This is ordered delivery, not a transactional
   guarantee across all target applications.
5. On worker failure or excessive backlog, drain swallowed events in order and
   stop language processing. Elevated targets require immediate physical
   pass-through because UIPI rejects reinjection.
6. Tab accepts only an acknowledged, still-current displayed offer. Navigation,
   clicks and focus changes invalidate relevant context and stale tool targets.
7. Password text must never reach decoding, learning, text inspection, clipboard
   fallback or diagnostic event traces. Require a recent explicit non-password
   privacy result; uncertainty denies assistance. Check at capture and processing.
8. UIA and clipboard work runs away from the Tk event loop. Late selection
   results must not reopen or overwrite another target. Clipboard transactions
   are serialized.

## Privacy and learning

Persist only aggregate word, channel and undo counts, plus explicitly configured
settings and snippets. Never persist typed sentences or word-pair histories.
Keep recent document context in memory. Default logs contain counts, categories
and timings. Developer debug mode may include ordinary text fragments and must
be documented explicitly.

Password decisions use native ES_PASSWORD plus UI Automation IsPassword.
Foreground and object-focus events invalidate the cached permission. A hung or
missing accessibility provider leaves assistance disabled. A custom application
that falsely reports an ordinary field cannot be recognized as a password field.

Selected text leaves the machine only through an explicitly invoked configured
tool. Keep API keys under per-user Windows DPAPI. Package source data and license
notices, never the local user's profile, key, logs or diagnostics.

## Runtime budgets

| Metric | Design target or test budget |
|---|---|
| Hook callback | constant work; original p99 target < 0.2 ms; GIL scheduling can cause outliers |
| Decoder per key | p50 < 2 ms; original p99 target < 8 ms; regression test limit < 10 ms |
| Warm model startup | < 2 s |
| Both-core model process | < 500 MB working set |
| Language core working set | < 280 MB per language |
| Complete running application | < 600 MB working set; target 500 MB |
| UI settings opening | < 150 ms median |
| UI calculator opening | < 100 ms median |
| 1,000 activity frames | < 20 ms drawing time |

These are separate metrics: model-process memory is not full-application memory;
UI drawing time is not network response time. Report failing budgets. Do not
raise thresholds to conceal a regression. Repeat latency in independent quiet
processes and report within-run variation and between-run spread.

Snapshots use content fingerprints so source timestamps changing during install
do not force a rebuild. They are a performance cache, not a substitute for source
data. A source checkout can rebuild them; packaged releases include both models.

## Verification

Measure correction, protection, segmentation, latency, sessions, generalization,
next-word offers, completion and commas independently (`eval/harness.py`). Every
sample starts with a fresh document context so unrelated sentences do not leak
recent vocabulary. Language scaffolding must match the measured language.

Never tune against held-out fixtures as training data. Preserve negative cases
and distinguish unchanged mistakes from harmful corrections. Fixture benchmarks
are evidence about those fixtures, not general language accuracy claims.

Run test files in independent processes and temporary profile directories. Test
native input, modifier ordering, TSF packet boundaries, privacy focus changes,
clipboard delays, target staleness, first-start persistence and UI layout at
100%, 125%, 150% and 200% scaling. Keep expected failures visible. In particular,
an unobserved external edit without a text oracle remains a known limit.

## Scope limits

The language model is not a semantic parser. Distant agreement, ambiguous
real-word errors and arbitrary punctuation can remain unresolved. Missing or
unreliable accessibility information restricts assistance. Third-party editors
can alter text after verification; no universal input transaction is available.
Optional AI edits require user review and cannot guarantee preserved meaning.
