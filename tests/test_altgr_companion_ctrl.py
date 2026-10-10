'Windows synthesizes a companion left Ctrl for AltGr, including injected AltGr events. Reinjecting that companion late can leave Ctrl stuck. These regressions cover the physical and injected event sequences from 29 September 2026.'
from __future__ import annotations

import unittest

from mora.win.llhook import MARKER, SCAN_ALTGR_CTRL, VK_LCONTROL, VK_RMENU, altgr_companion


class AltGrCompanion(unittest.TestCase):
    def test_windows_ctrl_for_injected_altgr_passes(self):
        self.assertTrue(altgr_companion(VK_LCONTROL, SCAN_ALTGR_CTRL, injected=True, ours=False))

    def test_physical_altgr_ctrl_stays_user_key(self):
        # Without the injected flag, the event is physical: swallow it and count it.
        self.assertFalse(altgr_companion(VK_LCONTROL, SCAN_ALTGR_CTRL, injected=False, ours=False))

    def test_real_ctrl_stays_user_key(self):
        self.assertFalse(altgr_companion(VK_LCONTROL, 0x1D, injected=True, ours=False))
        self.assertFalse(altgr_companion(VK_LCONTROL, 0x1D, injected=False, ours=False))

    def test_own_injection_not_duplicated(self):
        self.assertFalse(altgr_companion(VK_LCONTROL, SCAN_ALTGR_CTRL, injected=True, ours=True))

    def test_left_ctrl_only(self):
        self.assertFalse(altgr_companion(VK_RMENU, SCAN_ALTGR_CTRL, injected=True, ours=False))

    def test_marker_unchanged(self):
        self.assertEqual(MARKER, 0x54415353)


if __name__ == "__main__":
    unittest.main()
