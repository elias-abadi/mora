'Detect and release stuck modifiers without overtaking queued presses or user-held keys. Physical state and inherited startup state need separate handling. Regressions from September 2026.'
from __future__ import annotations

import types
import unittest
from unittest import mock

from mora.win import hook
from mora.win.hook import TypingAssistant, VK_MASK, _KEYEVENTF_KEYUP, _without_chars


class _Hook:
    def __init__(self, down=()):
        self._down = set(down)
        self.physical_at = 0.0

    def physically_down(self, vks):
        return bool(self._down & set(vks))


def _assistant(system_holds, user_holds=()):
    sent = []
    engine = types.SimpleNamespace(reset=lambda **_: None, diagnostic_snapshot=dict,
                                   decoder=types.SimpleNamespace(context_prefix=""))
    a = TypingAssistant(engine, get_setting=lambda _k: True,
                        inject=lambda block: sent.append(block) or True)
    a.hook = _Hook(user_holds)
    stop_event = set(system_holds)
    patch = mock.patch.object(hook, "modifier_held", lambda vk: vk in stop_event)
    patch.start()
    return a, sent, stop_event, patch


class ModifierWatch(unittest.TestCase):
    def test_stuck_ctrl_is_released(self):
        a, sent, stop_event, patch = _assistant({0x11})
        self.addCleanup(patch.stop)
        self.assertEqual(a._stuck_modifiers(), ["Ctrl"])
        a._release_modifiers(("Ctrl",))
        self.assertEqual(len(sent), 1)
        keys = [(e.ki.wVk, bool(e.ki.dwFlags & _KEYEVENTF_KEYUP)) for e in sent[0]]
        self.assertEqual(keys, [(0xA2, True), (0xA3, True)])
        self.assertEqual(a.modifier_releases, 1)

    def test_held_ctrl_is_kept(self):
        a, sent, stop_event, patch = _assistant({0x11}, user_holds={0xA2})
        self.addCleanup(patch.stop)
        self.assertEqual(a._stuck_modifiers(), [])
        a._release_modifiers(("Ctrl",))
        self.assertEqual(sent, [])

    def test_released_meanwhile_sends_nothing(self):
        a, sent, stop_event, patch = _assistant(set())
        self.addCleanup(patch.stop)
        a._release_modifiers(("Ctrl",))
        self.assertEqual(sent, [])

    def test_alt_with_mask_key(self):
        # Releasing a lone Alt key opens Notepad's menu hints.
        a, sent, stop_event, patch = _assistant({0x12})
        self.addCleanup(patch.stop)
        a._release_modifiers(("Alt",))
        self.assertEqual(sent[0][0].ki.wVk, VK_MASK)

    def test_trace_without_typed_text(self):
        trace = ["d41", "u41", "da2", "d54+2", "ua2", "d0d", "d5b", "dbe"]
        self.assertEqual(_without_chars(trace),
                         ["d·", "u·", "da2", "d·+2", "ua2", "d0d", "d5b", "d·"])



# Quiet mode: pause/fullscreen removes the hook while preserving ordered pass-through.

from mora.win.llhook import KeyEvent
from mora.settings import DEFAULTS


def _key_cap(vk, down=True, ctrl=False):
    return KeyEvent(vk=vk, scan=0, down=down, extended=False, shift=False, ctrl=ctrl,
                    alt=False, win=False, caps=False, time_ms=0)


class _RunningHook(_Hook):
    def __init__(self, down=()):
        super().__init__(down)
        self.stopped = False
        self.passthrough = False
        self.callback_ns_max = 0
        self.own_seen = 0

    def stop(self, timeout=1.0):
        self.stopped = True


def _with_settings(**values):
    sent = []
    settings_ = dict(DEFAULTS, **values)
    engine = types.SimpleNamespace(reset=lambda **_: None, diagnostic_snapshot=dict,
                                   decoder=types.SimpleNamespace(context_prefix=""))
    a = TypingAssistant(engine, get_setting=settings_.get,
                        inject=lambda block: sent.append(block) or True)
    return a, sent, settings_


class OrderedPassThrough(unittest.TestCase):
    'A modifier release must never overtake its swallowed, queued press.'

    def setUp(self):
        p = mock.patch.object(hook, "foreground_target", lambda: 0)
        p.start()
        self.addCleanup(p.stop)

    def test_pause_mid_press_does_not_overtake(self):
        a, sent, settings_ = _with_settings()
        self.assertTrue(a.on_hook_key(_key_cap(0xA2)))          # Ctrl pressed, swallowed
        settings_["enabled"] = False                       # Paused while a Ctrl event is still queued.
        release = _key_cap(0xA2, down=False)
        self.assertTrue(a.on_hook_key(release), "the release must not slip past")
        while not a.queue.empty():
            a._run_once()
        keys = [(e.ki.wVk, bool(e.ki.dwFlags & _KEYEVENTF_KEYUP)) for b in sent for e in b]
        self.assertEqual(keys, [(0xA2, False), (0xA2, True)])
        # With the queue drained, the next key passes straight through.
        self.assertFalse(a.on_hook_key(_key_cap(0x41)))

    def test_admin_window_gets_keys_immediately(self):
        # UIPI silently discards injected keys sent to elevated windows.
        a, sent, _e = _with_settings()
        self.assertTrue(a.on_hook_key(_key_cap(0xA2)))           # Ctrl in flight
        with mock.patch.object(hook, "process_elevated", lambda _pid: True):
            self.assertFalse(a.on_hook_key(_key_cap(0xA2, down=False)))

    def test_quiet_mode_passes_through(self):
        a, sent, _e = _with_settings()
        a._quiet = True
        self.assertFalse(a.on_hook_key(_key_cap(0x41)))


class QuietMode(unittest.TestCase):
    def test_teardown_waits_for_held_ctrl(self):
        a, sent, _e = _with_settings()
        a.hook = _RunningHook(down={0xA2})                  # user holds Ctrl
        a._hook_running = True
        a._quiet = True
        with mock.patch.object(hook, "modifier_held", lambda vk: False):
            a._hook_teardown(deadline=0.2)
        # A deadline expiration still tears down the hook, after draining.
        self.assertTrue(a.hook.stopped)
        self.assertFalse(a._hook_running)

    def test_teardown_cancelled_when_quiet_ends(self):
        a, sent, _e = _with_settings()
        a.hook = _RunningHook()
        a._hook_running = True
        a._quiet = False
        with mock.patch.object(hook, "modifier_held", lambda vk: False):
            a._hook_teardown(deadline=0.05)
        self.assertFalse(a.hook.stopped)

    def test_status_reports_quiet_mode(self):
        a, _g, _e = _with_settings()
        a.hook = _RunningHook()
        a._quiet = True
        self.assertTrue(a.diagnostic_snapshot()["ruhe"])


class InheritedModifier(unittest.TestCase):
    'A stuck modifier inherited at hook startup must expire unless a physical event confirms it.'

    def _hook(self, system_holds):
        from mora.win import llhook
        h = llhook.LowLevelHook(lambda _e: False, lambda _e: None)
        with mock.patch.object(llhook.user32, "GetAsyncKeyState",
                               lambda vk: 0x8000 if vk in system_holds else 0), \
                mock.patch.object(llhook.threading, "Thread"), \
                mock.patch.object(h._ready, "wait"):
            h.start()
        return h

    def test_unconfirmed_expires(self):
        h = self._hook({0xA2})
        self.assertTrue(h.physically_down((0xA2,)))       # Immediately after startup.
        h._inherited_since -= h.INHERITED_S
        self.assertFalse(h.physically_down((0xA2,)))      # never confirmed -> stuck

    def test_repeat_confirms(self):
        h = self._hook({0xA2})
        h._inherited.discard(0xA2)                           # As if the physical key had generated an event.
        h._inherited_since -= h.INHERITED_S
        self.assertTrue(h.physically_down((0xA2,)))


class Fullscreen(unittest.TestCase):
    def test_query_returns_bool(self):
        from mora.win import quiet_mode
        self.assertIn(quiet_mode.fullscreen_active(), (True, False))

    def test_own_window_never_fullscreen_by_rect(self):
        from mora.win import quiet_mode
        with mock.patch.object(quiet_mode.shell32, "SHQueryUserNotificationState",
                               lambda _p: 1),                 mock.patch.object(quiet_mode, "_covers_screen", lambda _h: True):
            self.assertFalse(quiet_mode.fullscreen_active(lambda _h: True))
            self.assertTrue(quiet_mode.fullscreen_active(lambda _h: False))


if __name__ == "__main__":
    unittest.main()
