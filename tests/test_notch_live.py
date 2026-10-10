'Live-notch timing without a window. Typing suppresses messages; pauses, pending work and completion follow the documented timing transitions.'
import unittest

from mora.ui.notch_live import Live


class Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class Sequence:
    'Type on a schedule and poll the notch every 100 ms, like the live UI.'

    def __init__(self, epoch_follows=True):
        self.clock = Clock()
        self.epoch = 0
        self.live = Live(epoch=(lambda: self.epoch) if epoch_follows else None, clock=self.clock)
        self.images = []            # every new frame (None = tab)

    def look(self):
        picture = self.live.display()
        if not self.images or self.images[-1] != picture:
            self.images.append(picture)
        return picture

    def wait(self, seconds):
        end = self.clock.t + seconds
        while self.clock.t < end - 1e-9:
            self.clock.t = round(self.clock.t + 0.1, 6)
            self.look()

    def key_cap(self, correction=None):
        self.epoch += 1
        if correction:
            self.live.correction(*correction, epoch=self.epoch)
        self.live.key_cap()

    def type_text(self, keystrokes, distance=0.12, correction_at=()):
        for i in range(keystrokes):
            self.key_cap(("nciht", "nicht") if i in correction_at else None)
            self.wait(distance)

    @property
    def shown(self):
        return [b for b in self.images if b is not None]


class QuietMode(unittest.TestCase):
    def test_fast_typing_with_many_corrections_shows_nothing(self):
        f = Sequence()
        f.type_text(200, correction_at=range(5, 200, 6))
        self.assertEqual(f.shown, [], "the notch stays quiet during typing")

    def test_fresh_correction_appears_once_after_pause(self):
        f = Sequence()
        f.type_text(30)
        f.key_cap(("nciht", "nicht"))
        f.wait(6)
        self.assertEqual(len(f.shown), 1)
        self.assertEqual(f.shown[0].text, "nciht → nicht")
        self.assertEqual(f.shown[0].key_cap, "Ctrl+Z")
        self.assertIsNone(f.images[-1], "und verschwindet von selbst")

    def test_appears_only_after_idle_time(self):
        f = Sequence()
        f.key_cap(("nciht", "nicht"))
        f.wait(Live.IDLE - 0.15)
        self.assertEqual(f.shown, [])
        f.wait(0.3)
        self.assertEqual(len(f.shown), 1)

    def test_stale_correction_is_not_shown_later(self):
        f = Sequence()
        f.key_cap(("nciht", "nicht"))
        f.type_text(5)
        f.wait(5)
        self.assertEqual(f.shown, [], "further typing makes the result stale")

    def test_keystroke_ends_display_immediately(self):
        f = Sequence()
        f.key_cap(("nciht", "nicht"))
        f.wait(1.0)
        self.assertIsNotNone(f.look())
        f.key_cap()
        self.assertIsNone(f.look())

    def test_no_open_close_open(self):
        'Typing dismisses an offer; a correction and short pause must not immediately reopen it.'
        f = Sequence()
        f.key_cap(("nciht", "nicht"))
        f.wait(1.0)
        f.key_cap(("dre", "der"))
        f.wait(0.1)
        f.wait(Live.IDLE)            # The idle deadline has passed, but the pointer is not quite far enough away.
        switch_until_here = len(f.images)
        f.wait(3.5)
        sequence_of = f.images
        # at most: frame, gone, (gap) frame, gone
        self.assertLessEqual(len(sequence_of), 5, sequence_of)
        self.assertGreaterEqual(switch_until_here, 2)

    def test_stays_under_the_pointer(self):
        f = Sequence()
        f.key_cap(("nciht", "nicht"))
        f.wait(1.0)
        f.live.hold(True)
        f.wait(10)
        self.assertIsNotNone(f.look())
        f.live.hold(False)
        f.wait(0.2)
        self.assertIsNone(f.look())

    def test_click_consumes_the_display(self):
        f = Sequence()
        f.key_cap(("nciht", "nicht"))
        f.wait(1.0)
        f.live.consumed()
        self.assertIsNone(f.look())
        f.wait(5)
        self.assertEqual(len(f.shown), 1, "it must not reappear")


class AiAndLanguage(unittest.TestCase):
    def test_ai_shows_immediately_even_while_typing(self):
        f = Sequence()
        f.live.ai_start("Improving")
        self.assertTrue(f.look().running)
        f.type_text(10)
        self.assertTrue(f.look().running)

    def test_ai_result_shows_without_idle_time(self):
        f = Sequence()
        f.live.ai_start("Improving")
        f.wait(1)
        f.live.ai_end("Applied", "format kept")
        picture = f.look()
        self.assertEqual((picture.text, picture.running), ("Applied", False))
        f.key_cap()
        self.assertIsNotNone(f.look(), "a keystroke does not remove the result")
        f.wait(Live.DURATION_AI + 0.2)
        self.assertIsNone(f.look())

    def test_an_error_stays_longer(self):
        f = Sequence()
        f.live.ai_end("Nothing changed", ok=False)
        f.look()
        f.wait(Live.DURATION_AI + 0.5)
        self.assertIsNotNone(f.look())

    def test_language_switch_waits_for_idle(self):
        f = Sequence()
        f.live.language("English")
        f.type_text(20)
        self.assertEqual(f.shown, [])
        f.wait(3)
        self.assertEqual([b.kind for b in f.shown], ["language"])

    def test_never_shown_messages_expire(self):
        f = Sequence()
        f.live.language("English")
        f.type_text(int((Live.DECAY + 2) / 0.12))
        f.wait(3)
        self.assertEqual(f.shown, [])


if __name__ == "__main__":
    unittest.main()
