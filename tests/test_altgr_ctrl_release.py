'Regression from 5 October 2026: a swallowed physical AltGr companion Ctrl may never receive a Windows release. The hook must synthesize that release in queue order, after releasing AltGr, without treating it as an ordinary user-held Ctrl.'
from __future__ import annotations

import unittest
from unittest import mock

from mora.win import llhook
from mora.win.llhook import (SCAN_ALTGR_CTRL, VK_LCONTROL, VK_RMENU, KeyEvent, LowLevelHook,
                    altgr_ctrl_physical)


def _ev(vk, scan, down, injected=False):
    return KeyEvent(vk=vk, scan=scan, down=down, extended=vk == VK_RMENU, shift=False,
                    ctrl=False, alt=False, win=False, caps=False, time_ms=0, injected=injected)


class Trace:
    'Replay foreign keyboard events through the same sequence as the hook callback.'

    def __init__(self, swallow=True):
        self.reported: list[KeyEvent] = []
        self.swallow = swallow
        self.hook = LowLevelHook(on_key=self._on_key)

    def _on_key(self, ev):
        self.reported.append(ev)
        return self.swallow

    def key_activity(self, vk, scan, down, injected=False):
        h = self.hook
        h._inherited.discard(vk)
        (h._down.add if down else h._down.discard)(vk)
        ev = _ev(vk, scan, down, injected)
        h._altgr_ctrl_sequence(ev, self._on_key(ev))


class AltGrCtrlRelease(unittest.TestCase):
    def test_companion_ctrl_detected(self):
        self.assertTrue(altgr_ctrl_physical(VK_LCONTROL, SCAN_ALTGR_CTRL, injected=False))
        self.assertFalse(altgr_ctrl_physical(VK_LCONTROL, 0x1D, injected=False))
        self.assertFalse(altgr_ctrl_physical(VK_LCONTROL, SCAN_ALTGR_CTRL, injected=True))

    def test_swallowed_delivers_release_after_altgr(self):
        s = Trace(swallow=True)
        s.key_activity(VK_LCONTROL, SCAN_ALTGR_CTRL, True)
        s.key_activity(VK_RMENU, 0x38, True)
        s.key_activity(0x51, 0x10, True)
        s.key_activity(0x51, 0x10, False)
        s.key_activity(VK_RMENU, 0x38, False)
        sequence_of = [(e.vk, e.down) for e in s.reported]
        self.assertEqual(sequence_of[-2:], [(VK_RMENU, False), (VK_LCONTROL, False)])
        self.assertFalse(s.hook.physically_down((VK_LCONTROL,)),
                         "the modifier watchdog must see Ctrl as released")
        self.assertEqual(s.hook.altgr_ctrl_up, 1)

    def test_passed_through_injects_directly(self):
        s = Trace(swallow=False)
        with mock.patch.object(llhook.user32, "keybd_event") as inject:
            s.key_activity(VK_LCONTROL, SCAN_ALTGR_CTRL, True)
            s.key_activity(VK_RMENU, 0x38, True)
            s.key_activity(VK_RMENU, 0x38, False)
        # When passed through, Windows owns the companion Ctrl; do not synthesize it.
        inject.assert_not_called()
        self.assertEqual(s.hook.altgr_ctrl_up, 0)

    def test_swallowed_but_release_passed_through(self):
        s = Trace(swallow=True)
        s.key_activity(VK_LCONTROL, SCAN_ALTGR_CTRL, True)
        s.key_activity(VK_RMENU, 0x38, True)
        s.swallow = False
        with mock.patch.object(llhook.user32, "keybd_event") as inject:
            s.key_activity(VK_RMENU, 0x38, False)
        inject.assert_called_once()
        vk, _scan, flags, extra = inject.call_args.args
        self.assertEqual((vk, flags, extra), (VK_LCONTROL, llhook.KEYEVENTF_KEYUP, llhook.MARKER))

    def test_altgr_repeat_delivers_once(self):
        s = Trace(swallow=True)
        s.key_activity(VK_LCONTROL, SCAN_ALTGR_CTRL, True)
        s.key_activity(VK_RMENU, 0x38, True)
        s.key_activity(VK_RMENU, 0x38, True)      # Tastenwiederholung
        s.key_activity(VK_RMENU, 0x38, False)
        s.key_activity(VK_RMENU, 0x38, True)      # A new AltGr press without a companion Ctrl.
        s.key_activity(VK_RMENU, 0x38, False)
        self.assertEqual(sum(1 for e in s.reported if e.vk == VK_LCONTROL and not e.down), 1)

    def test_real_ctrl_with_altgr_untouched(self):
        s = Trace(swallow=True)
        s.key_activity(VK_LCONTROL, 0x1D, True)
        s.key_activity(VK_RMENU, 0x38, True)
        s.key_activity(VK_RMENU, 0x38, False)
        self.assertTrue(s.hook.physically_down((VK_LCONTROL,)), "the user is still holding Ctrl")
        self.assertEqual(s.hook.altgr_ctrl_up, 0)


if __name__ == "__main__":
    unittest.main()
