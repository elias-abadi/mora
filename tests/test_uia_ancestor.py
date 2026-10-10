"""Electron-style UIA trees may expose text selection on an ancestor."""
import types
import unittest

from mora.win.text_win import TextInspector, _UIA_TextPattern2Id, _UIA_TextPatternId


class _Clone:
    def __init__(self, text):
        self.text = text

    def MoveEndpointByUnit(self, *_):
        return 0

    def ExpandToEnclosingUnit(self, *_):
        return None

    def GetText(self, _limit):
        return self.text


class _Range:
    def __init__(self):
        self.clones = iter((_Clone("vorher feler"), _Clone("feler danach"),
                            _Clone("vorher feler danach")))

    def GetText(self, _limit):
        return "feler"

    def Clone(self):
        return next(self.clones)


class _Element:
    def __init__(self, pattern=None):
        self.pattern = pattern

    def GetCurrentPattern(self, pattern_id):
        if pattern_id == _UIA_TextPattern2Id:
            return self.pattern
        if pattern_id == _UIA_TextPatternId:
            return None
        return None


class UiaAncestorSelection(unittest.TestCase):
    def test_selection_pattern_is_found_on_parent(self):
        text_range = _Range()
        selection = types.SimpleNamespace(
            Length=1, GetElement=lambda _index: text_range)
        pattern = types.SimpleNamespace(GetSelection=lambda: selection)
        raw_pattern = types.SimpleNamespace(QueryInterface=lambda _interface: pattern)
        focused = _Element()
        parent = _Element(raw_pattern)
        walker = types.SimpleNamespace(
            GetParentElement=lambda element: parent if element is focused else None)
        automation = types.SimpleNamespace(
            GetFocusedElement=lambda: focused, RawViewWalker=walker)

        inspector = TextInspector.__new__(TextInspector)
        inspector._uia = automation
        inspector._UIA = types.SimpleNamespace(
            IUIAutomationTextPattern=object, IUIAutomationValuePattern=object)

        context = inspector._read_uia(256)

        self.assertEqual(context.selection, "feler")
        self.assertEqual(context.source, "uia_text")
        self.assertIs(context.uia_element, parent)
        self.assertIs(context.uia_range, text_range)


if __name__ == "__main__":
    unittest.main()
