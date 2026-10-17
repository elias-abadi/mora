# Archived features

mora does one thing, very well: **writing help while typing** - autofill and
word-level autocorrection, in English with a small local model on the CPU
(`mora/ai/`). Everything else is archived.

| Feature | State | Code that stays for now |
|---|---|---|
| Tool menu (Ctrl+Shift+F8) | shortcut no longer reserved | `mora/win/tool_bridge.py`, tool pages in `mora/ui/control_center.py` |
| Translate selection (Ctrl+Shift+F10) | off, shortcut no longer reserved | `mora/translator.py` |
| Calculator (Ctrl+Shift+F7) | off, shortcut no longer reserved | `mora/calculator.py` |
| Snippets and snippet shortcuts | off, shortcuts no longer reserved | `mora/snippets.py` |
| AI revision of a selection (Ctrl+Shift+F9) | archived 17 October: mora does autofill, autocorrection and a sentence check while typing; shortcut no longer reserved | `mora/ai_improver.py`, `mora/ai/editor.py` (its model now serves the sentence check) |
| Sentence check after each sentence | archived 18 October: the basics only - autofill and autocorrection; setting `sentence_check` off, no second model loaded | `mora/ai/sentence.py`, `mora/ai/editor.py`, `Engine._ai_sentence`, `hook._sentence_result` |
| Cloud AI provider (Groq) | not used by default; `ai_backend = "cloud"` with a key in the archived revision path | `mora/ai_improver.py` |

The tools are switched off in `ui/ui_state.py` (`ARCHIVED_TOOLS` ignores an old
"on" in a stored profile) and are no longer listed on the settings page. Their
code is removed together with the rebuild of the interface; until then the
history of `main` keeps everything that was here.
