"""The quiet look of the thinking capsule and the revision card: it follows the
suggestion card's style, is smaller, and has one thing to press."""
from mora.ui import overlay
from mora.ui import revision_preview as rp

RUNS = rp.diff_runs("ich wollte fragen ob das geht weil ich viel zu tun hab",
                    "Ich wollte fragen, ob das geht, weil ich viel zu tun habe.")
PAPER = overlay.CARD_STYLES["paper"]


def _pair(state, line=20, dark=False, **kw):
    old = rp.render_revision(state, font_px=overlay.card_font_px(line, 1.0), **kw)
    new = rp.render_revision(state, font_px=overlay.card_font_px(line, 1.0, PAPER), style=PAPER,
                             background_dark=dark, **kw)
    return old, new


def test_without_a_style_and_with_the_capsule_nothing_changes():
    a = rp.render_revision("result", font_px=14, runs=RUNS)
    b = rp.render_revision("result", font_px=14, runs=RUNS, style=overlay.CAPSULE)
    assert a[0].tobytes() == b[0].tobytes() and a[1:] == b[1:]


def test_thinking_is_only_three_dots():
    (old, _, _), (new, text_x, button) = _pair("working", phase=0.2)
    assert button is None and new.height <= old.height and new.width <= old.width
    assert max(old.width, new.width) < 90       # no sparkle, no word, no "esc" cap
    for img in (old, new):                      # nothing green: the dots are the text colour
        assert all(abs(r - g) < 12 and abs(g - b_) < 12 for r, g, b_, a_ in img.getdata() if a_ > 200)


def test_the_dots_move_with_the_phase_but_the_size_does_not():
    frames = [rp.render_revision("working", font_px=13, style=PAPER, background_dark=False, phase=p)[0]
              for p in (0.05, 0.4, 0.75)]
    assert len({f.size for f in frames}) == 1
    assert len({f.tobytes() for f in frames}) == 3


def test_result_is_smaller_and_keeps_a_button_inside_the_card():
    (old, _, old_box), (new, _, box) = _pair("result", runs=RUNS)
    assert new.width < old.width and new.height < old.height
    pad = overlay.SHADOW_PAD
    assert box is not None and pad <= box[0] < box[2] <= new.width - pad
    assert pad <= box[1] < box[3] <= new.height - pad
    assert (box[2] - box[0]) * (box[3] - box[1]) < (old_box[2] - old_box[0]) * (old_box[3] - old_box[1])


def test_the_key_gets_a_row_of_its_own_when_the_last_line_is_full():
    long = "wort " * 60
    img, _, box = rp.render_revision("result", font_px=13, style=PAPER, background_dark=False,
                                     runs=[(long.strip(), "same")])
    short, _, _ = rp.render_revision("result", font_px=13, style=PAPER, background_dark=False,
                                     runs=[("kurz", "same")])
    pad = overlay.SHADOW_PAD
    assert box[3] <= img.height - pad and short.height < img.height


def test_paper_is_light_on_a_light_page_and_dark_on_a_dark_one():
    pad = overlay.SHADOW_PAD
    for state, kw in (("working", {"phase": 0.1}), ("result", {"runs": RUNS}), ("message", {"title": "Nothing to change"})):
        light = rp.render_revision(state, font_px=13, style=PAPER, background_dark=False, **kw)[0]
        dark = rp.render_revision(state, font_px=13, style=PAPER, background_dark=True, **kw)[0]
        unknown = rp.render_revision(state, font_px=13, style=PAPER, background_dark=None, **kw)[0]
        at = (pad + 3, light.height // 2)
        assert light.getpixel(at)[0] > 230 and dark.getpixel(at)[0] < 80 and unknown.getpixel(at)[0] < 80
