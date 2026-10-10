"""The shared search and command field, without UI.

A line of text becomes a list of entries; the window only draws the list.
That is why the whole evaluation is testable here without Tk.

Important for the boundary to the typing engine: commands are evaluated only
here, i.e. only for text typed into mora's own window. Nothing happens in
other applications; a "/calc" in an e-mail stays ordinary text.
"""
from __future__ import annotations

from dataclasses import dataclass, field

from mora import calculator
from mora.snippets import Snippet, SnippetStore

__all__ = ["Item", "Result", "COMMANDS", "evaluate", "MAX_QUERY"]

MAX_QUERY = 400
MAX_RESULTS = 40


@dataclass(frozen=True)
class Item:
    """One row in the window.

    ``text`` is the insertable content (None = nothing to insert).
    ``action`` is a request to the UI: ``settings``, ``snippets``, ``new``,
    ``edit:<id>`` or ``complete:<text>`` (complete the field).
    """
    kind: str
    title: str
    subtitle: str = ""
    text: str | None = None
    action: str | None = None
    snippet_id: str | None = None


@dataclass(frozen=True)
class Result:
    items: list[Item] = field(default_factory=list)
    hint: str = ""
    error: str = ""


@dataclass(frozen=True)
class Command:
    name: str
    argument: str
    summary: str
    example: str


COMMANDS: tuple[Command, ...] = (
    Command("/help", "", "Show available commands.", "/help"),
    Command("/calc", "Expression", "Calculate with numbers, operators and parentheses.", "/calc 12.5 * 4"),
    Command("/snippet", "name", "Find your saved snippets.", "/snippet greeting"),
    Command("/new", "", "Create a new snippet.", "/new"),
    Command("/settings", "", "Open settings.", "/settings"),
)

_BY_NAME = {c.name: c for c in COMMANDS}
# Explicit aliases make commands discoverable.
_ALIASES = {"/hilfe": "/help", "/baustein": "/snippet", "/bausteine": "/snippet", "/neu": "/new", "/einstellungen": "/settings", "/help": "/help", "/?": "/help", "/h": "/help", "/rechne": "/calc",
            "/rechner": "/calc", "/b": "/snippet", "/snippets": "/snippet",
            "/settings": "/settings", "/optionen": "/settings"}


def _help_items() -> list[Item]:
    return [Item("help", f"{c.name} {c.argument}".strip(), c.summary,
                 action=f"complete:{c.name} " if c.argument else f"complete:{c.name}")
            for c in COMMANDS]


def _snippet_item(snippet: Snippet) -> Item:
    star = "★ " if snippet.favorite else ""
    return Item("snippet", f"{star}{snippet.name}", (f"{snippet.abbr}  ·  {snippet.preview}" if snippet.abbr else snippet.preview),
                text=snippet.text, snippet_id=snippet.id)


def _calc_item(expression: str) -> Item:
    """Preview only, nothing is passed on. Only a deliberate choice passes it on."""
    try:
        value = calculator.evaluate(expression)
    except calculator.CalculatorError as exc:
        return Item("error", str(exc), f"/calc {expression.strip()}")
    return Item("calc", value, f"{expression.strip()} =  {value}   ·  Enter to insert", text=value)


def _command_matches(query: str) -> list[Item]:
    needle = query.strip().casefold()
    hits = [c for c in COMMANDS if c.name.startswith(needle)]
    for short, full in _ALIASES.items():
        if short.startswith(needle) and _BY_NAME[full] not in hits:
            hits.append(_BY_NAME[full])
    return [Item("help", f"{c.name} {c.argument}".strip(), c.summary,
                 action=f"complete:{c.name} " if c.argument else f"complete:{c.name}")
            for c in hits]


def evaluate(query: str, store: SnippetStore | None = None) -> Result:
    """Evaluate an input line. Changes nothing; only returns entries."""
    text = str(query or "")
    if len(text) > MAX_QUERY:
        return Result([], "", f"Input is too long (maximum {MAX_QUERY} characters).")
    stripped = text.strip()
    snippets = store.find("", MAX_RESULTS) if store is not None else []

    if not stripped:
        items = [_snippet_item(s) for s in snippets]
        if not items:
            items = [Item("hint", "No snippets yet", "Create your first with /new.", action="new")]
        return Result(items, "Search tools and snippets · /help for commands")

    if stripped.startswith("/"):
        head, _, argument = stripped.partition(" ")
        name = _ALIASES.get(head.casefold(), head.casefold())
        command = _BY_NAME.get(name)
        if command is None:
            hits = _command_matches(head)
            if hits:
                return Result(hits, "Keep typing or press Enter")
            return Result(_help_items(), "", f"„{head}” is not a command. Try one of these:")
        return _run(command, argument.strip(), store)

    # search without slash.
    items: list[Item] = []
    if calculator.looks_like_expression(stripped):
        items.append(_calc_item(stripped))
    if store is not None:
        items += [_snippet_item(s) for s in store.find(stripped, MAX_RESULTS)]
    items += _command_matches("/" + stripped)[:3]
    if not items:
        return Result([], "", f"No matches for “{stripped}”. Try /help for commands.")
    return Result(items, "Enter to insert the selected item")


def _run(command: Command, argument: str, store: SnippetStore | None) -> Result:
    if command.name == "/help":
        return Result(_help_items(), "Example: " + COMMANDS[1].example)

    if command.name == "/calc":
        if not argument:
            return Result([Item("hint", "Example: /calc 12.5 * 4",
                                "Numbers, operators and parentheses.")],
                          "Select the result to insert it")
        item = _calc_item(argument)
        if item.kind == "error":
            return Result([], "", item.title)
        return Result([item], "Enter to insert the result")

    if command.name == "/snippet":
        if store is None:
            return Result([], "", "Snippets are unavailable.")
        hits = store.find(argument, MAX_RESULTS)
        items = [_snippet_item(s) for s in hits]
        items.append(Item("action", "New snippet", "Add a name, shortcut and text.", action="new"))
        hint = f"{len(hits)} snippet(s)" if argument else "All snippets"
        return Result(items, hint)

    if command.name == "/new":
        return Result([Item("action", "New snippet", "Add a name, shortcut and text.", action="new")],
                      "Enter to create a snippet")

    return Result([Item("action", "Settings", "Writing, appearance and access.", action="settings")],
                  "Enter to open settings")
