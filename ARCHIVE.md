# Archived features

mora does two things: **writing help while typing** (autofill and autocorrection,
in English with a small local model on the CPU, `mora/ai/`) and the **AI revision
of a selection** on a shortcut (local by default). Everything else is archived.

| Feature | State | Code that stays for now |
|---|---|---|
| Tool menu (Ctrl+Shift+F8) | shortcut no longer reserved | `mora/win/tool_bridge.py`, tool pages in `mora/ui/control_center.py` |
| Translate selection (Ctrl+Shift+F10) | off, shortcut no longer reserved | `mora/translator.py` |
| Calculator (Ctrl+Shift+F7) | off, shortcut no longer reserved | `mora/calculator.py` |
| Snippets and snippet shortcuts | off, shortcuts no longer reserved | `mora/snippets.py` |
| Cloud AI provider (Groq) as default | replaced by the local model; still reachable with `ai_backend = "cloud"` | `mora/ai_improver.py` |

The tools are switched off in `ui/ui_state.py` (`ARCHIVED_TOOLS` ignores an old
"on" in a stored profile) and are no longer listed on the settings page. Their
code is removed together with the rebuild of the interface; until then the
history of `main` keeps everything that was here.
