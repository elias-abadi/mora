'The live notch in a real Tk window, with isolated UI state.'
from unittest.mock import patch

from mora.ui.control_center import NOTCH_H, NOTCH_W
from mora.ui.notch_live import Live
from mora.ui.screens import Rect
from test_control_center import UiCase


class Clock:
    def __init__(self):
        self.t = 50.0

    def __call__(self):
        return self.t


class LiveIsland(UiCase):
    def build_up(self, ui, clock):
        ui.ui.set("access_mode", "notch")
        ui.ui.set("bubble_visible", True)
        ui.animate = False
        self._patches = [patch("mora.ui.screens.work_area", return_value=Rect(0, 0, 1600, 900)),
                         patch("mora.ui.screens.dpi_scale", return_value=1),
                         patch.object(ui.root, "winfo_pointerxy", return_value=(100, 600))]
        for p in self._patches:
            p.start()
            self.addCleanup(p.stop)
        ui._follow_notch()
        ui.root.update()

    def step(self, ui, clock, seconds=0.1):
        clock.t = round(clock.t + seconds, 6)
        ui._follow_notch()
        ui._live_tick()
        ui.root.update()
        return ui.root.geometry()

    def test_window_unchanged_while_typing(self):
        clock = Clock()
        live = Live(epoch=lambda: 7, clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            geometry_values = {self.step(ui, clock, 0)}
            for i in range(120):
                if i % 5 == 4:
                    live.correction("nciht", "nicht", 7)
                live.key_cap()
                geometry_values.add(self.step(ui, clock, 0.12))
            self.assertEqual(len(geometry_values), 1, geometry_values)
            self.assertEqual(ui.stage, "dot")
        self.drive(body, live=live)

    def test_open_and_close_after_pause(self):
        clock = Clock()
        live = Live(epoch=lambda: 7, clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            idle = ui.root.winfo_width(), ui.root.winfo_height()
            self.assertEqual(idle, (NOTCH_W, NOTCH_H))
            live.correction("nciht", "nicht", 7)
            live.key_cap()
            levels = []
            for _ in range(60):
                self.step(ui, clock)
                if not levels or levels[-1] != ui.stage:
                    levels.append(ui.stage)
            self.assertEqual(levels, ["dot", "live", "dot"])
            self.assertEqual((ui.root.winfo_width(), ui.root.winfo_height()), idle)
        self.drive(body, live=live)

    def test_display_hangs_centered_at_top_edge(self):
        clock = Clock()
        live = Live(epoch=lambda: 7, clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            live.correction("nciht", "nicht", 7)
            for _ in range(10):
                self.step(ui, clock)
            self.assertEqual(ui.stage, "live")
            w = ui.root.winfo_width()
            self.assertGreater(w, NOTCH_W * 3)
            self.assertEqual(ui.root.winfo_y(), 0)
            self.assertAlmostEqual(ui.root.winfo_x() + w / 2, 800, delta=1)
        self.drive(body, live=live)

    def test_click_on_cap_undoes(self):
        clock = Clock()
        live = Live(epoch=lambda: 7, clock=clock)
        called = []

        def body(ui):
            self.build_up(ui, clock)
            live.correction("nciht", "nicht", 7)
            for _ in range(10):
                self.step(ui, clock)
            x0, y0, x1, y1 = ui._live_metrics.cap
            ui._live_click((x0 + x1) // 2, (y0 + y1) // 2)
            self.assertEqual(called, [7])
            for _ in range(3):
                self.step(ui, clock)
            self.assertEqual(ui.stage, "dot", "it collapses after clicking")
        self.drive(body, live=live, on_undo=called.append)

    def test_island_reports_its_area(self):
        clock = Clock()
        live = Live(epoch=lambda: 7, clock=clock)
        areas = []

        def body(ui):
            self.build_up(ui, clock)
            live.correction("nciht", "nicht", 7)
            for _ in range(10):
                self.step(ui, clock)
            links, top, right, bottom = areas[-1]
            self.assertEqual((right - links, bottom - top),
                             (ui.root.winfo_width(), ui.root.winfo_height()))
        self.drive(body, live=live, on_notch_area=areas.append)

    def test_ai_progress_without_panel(self):
        clock = Clock()
        live = Live(clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            live.ai_start("Improving")
            self.step(ui, clock)
            self.assertEqual(ui.stage, "live")
            self.assertTrue(ui._live_image.running)
            live.ai_end("Applied", "3 words changed")
            for _ in range(5):
                self.step(ui, clock)
            self.assertEqual((ui.stage, ui._live_image.text), ("live", "Applied"))
        self.drive(body, live=live)

    def test_disabled_keeps_the_tab(self):
        clock = Clock()
        live = Live(clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            ui.ui.set("notch_activity", False)
            live.ai_start("Improving")
            self.step(ui, clock)
            self.assertEqual(ui.stage, "dot")
        self.drive(body, live=live)

    def test_switch_theme_during_display(self):
        clock = Clock()
        live = Live(clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            live.language("English")
            for _ in range(10):
                self.step(ui, clock)
            self.assertEqual(ui.stage, "live")
            ui._set_theme("dark")
            self.assertEqual(ui.stage, "live")
        self.drive(body, live=live)

    def test_access_off_slides_out_and_disappears(self):
        # 26 September 2026: disabling the notch hides its handle; tool results still appear.
        clock = Clock()
        live = Live(clock=clock)

        def body(ui):
            self.build_up(ui, clock)
            ui.ui.set("access_mode", "keyboard")
            ui._collapse()
            ui.root.withdraw()
            ui.root.update()

            def tick(seconds=0.1):
                clock.t = round(clock.t + seconds, 6)
                ui._live_tick()
                ui.root.update()

            tick()
            self.assertEqual((ui.stage, ui.root.state()), ("dot", "withdrawn"))
            live.ai_start("Improving")
            tick()
            self.assertEqual((ui.stage, ui.root.state()), ("live", "normal"))
            self.assertEqual(ui.root.winfo_y(), 0)
            live.ai_end("Applied", "3 words changed")
            for _ in range(80):
                tick()
            self.assertEqual((ui.stage, ui.root.state()), ("dot", "withdrawn"))
        self.drive(body, live=live)
