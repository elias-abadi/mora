"""The suggestion card's styles (setting "card_style"): the capsule stays as it was,
the quieter ones are smaller and say less, and the revision card is not affected."""
import pytest

from mora import settings
from mora.ui import overlay


@pytest.fixture(autouse=True)
def _capsule_again():
    yield
    overlay.set_card_style("capsule")


def _card(style, word="tomorrow", keep=3, line=20, dark=False, **kw):
    overlay.set_card_style(style)
    px = overlay.card_font_px(line, 1.0, overlay.card_style())
    return overlay.render_card(word, keep, px, dark, **kw)[0]


def test_paper_is_the_default_and_unknown_names_fall_back():
    assert settings.DEFAULTS["card_style"] == "paper"
    assert overlay.requested_style == "capsule"            # without the app: as before
    assert overlay.set_card_style("nonsense") is overlay.CAPSULE
    assert overlay.set_card_style(None) is overlay.CAPSULE
    assert set(overlay.CARD_STYLES) == {"capsule", "slim", "minimal", "paper"}


def test_quieter_styles_are_smaller_in_both_directions():
    capsule = _card("capsule")
    slim, minimal = _card("slim"), _card("minimal")
    assert slim.height < capsule.height and slim.width < capsule.width
    assert minimal.height == slim.height and minimal.width < slim.width   # no Tab sign


def test_quieter_styles_show_one_word_only():
    with_alts = _card("capsule", alts=("tonight", "Tom"))
    assert with_alts.width > _card("capsule").width
    for name in ("slim", "minimal", "paper"):
        assert _card(name, alts=("tonight", "Tom")).size == _card(name).size


def test_a_style_change_is_not_served_from_the_picture_cache():
    first = _card("capsule").tobytes()
    assert _card("minimal").tobytes() != first
    assert _card("capsule").tobytes() == first


def test_paper_follows_the_page_tone():
    pad = overlay.SHADOW_PAD
    light = _card("paper", dark=False)
    dark = _card("paper", dark=True)
    middle = light.height // 2
    assert light.getpixel((pad + 3, middle))[0] > 230        # a light sheet on a light page
    assert dark.getpixel((pad + 3, middle))[0] < 80          # the raised grey on a dark page
    assert _card("minimal", dark=False).getpixel((pad + 3, middle))[0] < 60


def test_width_stays_the_same_while_the_word_is_typed():
    # one weight for the whole word: no shimmer of the right edge, in every style
    for name in overlay.CARD_STYLES:
        widths = {_card(name, "received", keep).width for keep in range(1, 8)}
        assert len(widths) == 1, name


def test_the_revision_card_keeps_the_capsule_colours_and_size():
    before = (overlay._card_colors(None), overlay.card_font_px(20, 1.0))
    overlay.set_card_style("paper")
    assert (overlay._card_colors(None), overlay.card_font_px(20, 1.0)) == before


def test_the_setting_accepts_only_known_styles(tmp_path):
    store = settings.Settings(tmp_path / "settings.json")
    for name in overlay.CARD_STYLES:
        assert store._valid("card_style", name)
    assert not store._valid("card_style", "huge")
