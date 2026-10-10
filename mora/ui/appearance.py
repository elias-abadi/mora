"""Semantic colors shared by mora's controls and suggestion cards.

The visual language follows the island: dark is the island itself - almost
black, with system greys and a green "on" on top. Light is the same system by
day. `notch_render` takes its island colours from here so that the island
and the rest of the UI never drift apart. Every text reaches a contrast of at
least 4.5:1 on every surface (test_appearance).
"""
from types import SimpleNamespace

LIGHT = SimpleNamespace(
    CARD="#FAFAFC", TEXT="#202024", MUTED="#606068", ACCENT="#202024",
    BORDER="#DEDEE5", FIELD="#EEEEF2", HOVER="#F0F0F4", SELECTED="#E5E5EC",
    PLACEHOLDER="#696971", DANGER="#C92B36", SNIPPET_BORDER="#DEDEE5",
    PRIMARY_HOVER="#3A3A3C", SWITCH_ON="#34C759", SWITCH_OFF="#D1D1D6",
    GROUP="#FFFFFF", LINK="#005EBB", FOCUS="#80808C",
    KNOB="#FFFFFF",
)
DARK = SimpleNamespace(
    CARD="#111113", TEXT="#F5F5F7", MUTED="#AFAFB8", ACCENT="#F5F5F7",
    BORDER="#38383F", FIELD="#222226", HOVER="#252529", SELECTED="#303036",
    PLACEHOLDER="#A0A0AA", DANGER="#FF6961", SNIPPET_BORDER="#38383F",
    PRIMARY_HOVER="#D1D1D6", SWITCH_ON="#30D158", SWITCH_OFF="#39393D",
    GROUP="#1C1C20", LINK="#82B8FF", FOCUS="#8A8A96",
    KNOB="#FFFFFF",
)


def palette(mode):
    return DARK if mode == "dark" else LIGHT
