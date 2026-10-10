"""Password fields never enter the engine, profile, clipboard or text oracle."""
import ctypes
import time
from types import SimpleNamespace
from unittest.mock import Mock, patch

from mora.win.privacy import PrivacyGuard, native_password
from mora.win.hook import TypingAssistant
from mora.win.simulated_input import key_event
from mora.win.text_win import TextInspector, TextContext
from mora.win.tool_bridge import ToolBridge, CapturedTarget
from mora.engine.core import DEFAULTS


def guard():
    instance = PrivacyGuard.__new__(PrivacyGuard)
    instance._generation = 1
    instance._state = None
    instance._events_ok = True
    return instance


def test_unknown_stale_password_and_changed_focus_are_denied():
    privacy = guard()
    with patch('mora.win.privacy.foreground_target', return_value=101), \
         patch('mora.win.privacy.focus_hwnd', return_value=102), \
         patch('mora.win.privacy.native_password', return_value=False):
        assert not privacy.allows_input()
        privacy._state = (1, 101, 102, time.monotonic())
        assert privacy.allows_input()
        privacy.invalidate()
        assert not privacy.allows_input()
        for state in [(1, 101, 102, time.monotonic()), (2, 201, 102, time.monotonic()),
                      (2, 101, 202, time.monotonic()), (2, 101, 102, time.monotonic()-1)]:
            privacy._state = state
            assert not privacy.allows_input()


def test_uia_password_and_provider_failure_never_publish_permission():
    privacy = guard()
    element = SimpleNamespace(CurrentIsPassword=True, CurrentHasKeyboardFocus=True)
    element.GetCurrentPropertyValueEx = Mock(side_effect=lambda *_: element.CurrentIsPassword)
    reader = SimpleNamespace(available=True, _focused_text_element=lambda: element)
    with patch('mora.win.privacy.foreground_target', return_value=101), \
         patch('mora.win.privacy.focus_hwnd', return_value=102), \
         patch('mora.win.privacy.native_password', return_value=False):
        assert privacy._read(reader) is None
        element.CurrentIsPassword = False
        assert privacy._read(reader)[:3] == (1, 101, 102)
        element.GetCurrentPropertyValueEx.assert_called_with(30019, True)
        # Unsupported UIA properties use a reserved COM object; an unavailable
        # property must never inherit the convenience getter's False default.
        for unsupported in (object(), None, 0, "False"):
            element.CurrentIsPassword = unsupported
            assert privacy._read(reader) is None
        element.CurrentIsPassword = False
        reader.available = False
        assert privacy._read(reader) is None
        reader.available = True
        reader._focused_text_element = lambda: (privacy.invalidate() or element)
        assert privacy._read(reader) is None


def test_private_key_is_not_translated_processed_or_learned_after_focus_returns():
    engine = Mock()
    assistant = TypingAssistant(engine, DEFAULTS.get, inject=lambda _: True)
    assistant.privacy = Mock()
    assistant.privacy.allows_input.return_value = False
    event = key_event('s')
    assistant._capture_input(event)
    assert event.private
    assistant.privacy.allows_input.return_value = True
    with patch('mora.win.hook.translate') as translate:
        assistant._handle_key(event)
    translate.assert_not_called()
    engine.key.assert_not_called()
    engine.personal.learn.assert_not_called()
    assert assistant._trace == []
    engine.reset.assert_called_once_with(start_certain=False, clean_start=False)


def test_private_shortcuts_and_tab_pass_through_without_tools():
    assistant = TypingAssistant(Mock(), DEFAULTS.get, inject=lambda _: True)
    assistant.privacy = Mock()
    assistant.privacy.allows_input.return_value = False
    with patch.object(assistant, '_configured_hotkey') as hotkey:
        assert assistant.on_hook_key(key_event('s')) is False
    hotkey.assert_not_called()
    assert assistant.queue.get_nowait()[0] == 'observe'


def test_private_explicit_actions_never_use_clipboard_or_oracle():
    assistant = Mock()
    assistant.input_allowed.return_value = False
    inspector = Mock()
    bridge = ToolBridge(assistant, inspector)
    with patch('mora.win.tool_bridge.clipboard_win.save_clipboard') as backup:
        assert bridge.capture(copy=True).reason == 'private'
        assert bridge.selected_text(CapturedTarget(1, 2, '', fetch_later=True)) is None
    inspector.get_context.assert_not_called()
    backup.assert_not_called()


def test_real_native_password_control_is_rejected_before_reading():
    user = ctypes.WinDLL('user32', use_last_error=True)
    user.CreateWindowExW.restype = ctypes.c_void_p
    user.CreateWindowExW.argtypes = [ctypes.c_ulong, ctypes.c_wchar_p, ctypes.c_wchar_p,
        ctypes.c_ulong, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p]
    user.DestroyWindow.argtypes = [ctypes.c_void_p]
    hwnd = user.CreateWindowExW(0, 'EDIT', 'private-test-value', 0x20, 0, 0, 100, 20,
                                None, None, None, None)
    assert hwnd
    try:
        assert native_password(hwnd)
        inspector = TextInspector.__new__(TextInspector)
        with patch('mora.win.text_win.send_msg') as read:
            assert inspector._read_win32_edit(120, hwnd).source == 'private'
        read.assert_not_called()
    finally:
        user.DestroyWindow(hwnd)


def test_uia_password_never_walks_ancestors_or_reads_patterns():
    focused = Mock(CurrentIsPassword=True)
    inspector = TextInspector.__new__(TextInspector)
    inspector._UIA = Mock()
    inspector._uia = Mock()
    inspector._uia.GetFocusedElement.return_value = focused
    assert inspector._read_uia(120, selection=True).source == 'private'
    focused.GetCurrentPattern.assert_not_called()
    inspector._uia.RawViewWalker.GetParentElement.assert_not_called()


def test_privacy_guard_threads_start_and_stop():
    privacy = PrivacyGuard()
    try:
        assert privacy._events_ready.wait(2)
        assert privacy._events_ok
    finally:
        privacy.stop()
    assert not privacy.allows_input()
    assert not privacy._events.is_alive()


def test_queued_key_is_denied_if_the_focus_becomes_private():
    engine = Mock()
    assistant = TypingAssistant(engine, DEFAULTS.get, inject=lambda _: True)
    assistant.privacy = Mock()
    assistant.privacy.allows_input.return_value = True
    event = key_event('s')
    assistant._capture_input(event)
    assert not event.private
    assistant.privacy.allows_input.return_value = False
    with patch('mora.win.hook.translate') as translate:
        assistant._handle_key(event)
    assert event.private
    translate.assert_not_called()
    engine.key.assert_not_called()
    assert assistant._trace == []


def test_private_elevated_keys_are_never_swallowed_for_reinjection():
    assistant = TypingAssistant(Mock(), DEFAULTS.get, inject=lambda _: True)
    assistant.privacy = Mock()
    assistant.privacy.allows_input.return_value = False
    assistant._queued = 1  # Another key is already pending.
    with patch('mora.win.hook.process_elevated', return_value=True):
        assert assistant.on_hook_key(key_event('s')) is False
    assert assistant.queue.get_nowait()[0] == 'observe'


def navigation_assistant():
    engine = Mock()
    engine.text = 'hel'
    assistant = TypingAssistant(engine, DEFAULTS.get, inject=Mock(return_value=True))
    assistant._target = assistant._offer_target = 101
    allowed = [True]
    assistant.privacy = Mock()
    assistant.privacy.allows_input.side_effect = lambda: allowed[0]
    assistant.privacy.invalidate.side_effect = lambda: allowed.__setitem__(0, False)
    return assistant, engine, allowed


def test_allowed_tab_accepts_without_invalidating_privacy_or_moving_focus():
    from mora.win.simulated_input import special
    from mora.win.llhook import VK_TAB
    assistant, engine, allowed = navigation_assistant()
    offer = object()
    assistant._visible_offer = engine.decoder.current = offer
    engine.accept.return_value = [('edit', 0, 'lo')]
    with patch('mora.win.hook.foreground_target', return_value=101), \
         patch.object(assistant, '_prepare_edit', return_value=[]):
        assistant._handle_key(special(VK_TAB))
    engine.accept.assert_called_once()
    assert assistant.accepts == 1
    assistant.privacy.invalidate.assert_not_called()
    assert allowed[0]


def test_enter_finishes_the_word_then_invalidates_before_delivery():
    from mora.win.simulated_input import special
    from mora.win.llhook import VK_RETURN
    assistant, engine, allowed = navigation_assistant()
    engine.finish_line.return_value = []
    delivery_permissions = []
    assistant.inject.side_effect = lambda _: delivery_permissions.append(allowed[0]) or True
    with patch('mora.win.hook.foreground_target', return_value=101):
        assistant._handle_key(special(VK_RETURN))
    engine.finish_line.assert_called_once()
    assistant.privacy.invalidate.assert_called_once()
    assert delivery_permissions == [False]


def test_unaccepted_tab_invalidates_before_delivery_and_blocks_following_keys():
    from mora.win.simulated_input import special
    from mora.win.llhook import VK_TAB
    assistant, engine, allowed = navigation_assistant()
    with patch('mora.win.hook.foreground_target', return_value=101):
        assistant._handle_key(special(VK_TAB))
        assistant._handle_key(key_event('s'))
    engine.accept.assert_not_called()
    engine.key.assert_not_called()
    assert not allowed[0]
