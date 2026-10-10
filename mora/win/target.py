"""The target model: what the program knows about the target application, how
sure it is, and whether it may therefore show something.

The core is self-calibration: every typed character moves the caret by its
advance width in the target app's font. From the pairs (characters, dx)
follow, for every candidate font, a size by least squares and a likelihood;
the posterior over the fonts and the spread of the size are the uncertainty.
Before that only the prior from the caret height applies.

The computation itself is pure Python (testable without a window); only
locating the font files reads the Windows registry, with a fallback.
"""
from __future__ import annotations

import math
import os
import sys
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Optional

from PIL import ImageFont

# Candidate fonts: UI fonts, monospace, serif. More are an entry here, not a
# rule.
CANDIDATE_FONTS = ("Segoe UI", "Consolas", "Cascadia Mono", "Arial", "Calibri", "Verdana",
                   "Tahoma", "Times New Roman", "Courier New", "Georgia")
REF_PX = 100

# Prior of the font height from the caret height, per source: GDI carets are
# as tall as the font (ascent+descent), font/caret ratio 0.75..1.00; Chromium
# carets are line boxes, 0.57..0.87.
PRIOR_RATIO = {"win32": (0.85, 0.08), "msaa": (0.72, 0.12), "uia": (0.55, 0.12)}
# Messrauschen einer Cursorposition in Pixeln (Rundung, Subpixel)
PIXEL_SIGMA = 1.0
# Show only if the relative uncertainty of the size is below this
SHOW_REL_SIGMA = 0.15
# Characters whose width is almost the same in every font say little about the font
MAX_OBSERVATIONS = 40


def _font_file(family: str) -> Optional[str]:
    """Find the TrueType file for a Windows font name (registry), else None."""
    wanted = family.casefold().strip()
    fonts_dir = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"
    if sys.platform == "win32":
        try:
            import winreg
            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                                r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts") as key:
                fallback = None
                for index in range(winreg.QueryInfoKey(key)[1]):
                    name, filename, _kind = winreg.EnumValue(key, index)
                    clean = name.split("(", 1)[0].strip().casefold()
                    if clean == wanted or clean.startswith(wanted + " "):
                        candidate = Path(filename)
                        if not candidate.is_absolute():
                            candidate = fonts_dir / candidate
                        if candidate.exists():
                            if clean == wanted:
                                return str(candidate)
                            fallback = fallback or str(candidate)
                if fallback:
                    return fallback
        except OSError:
            pass
    guess = {"segoe ui": "segoeui.ttf", "consolas": "consola.ttf", "arial": "arial.ttf",
             "calibri": "calibri.ttf", "verdana": "verdana.ttf", "tahoma": "tahoma.ttf",
             "times new roman": "times.ttf", "courier new": "cour.ttf", "georgia": "georgia.ttf",
             "cascadia mono": "CascadiaMono.ttf"}.get(wanted)
    if guess and (fonts_dir / guess).exists():
        return str(fonts_dir / guess)
    return None


@lru_cache(maxsize=32)
def font_metrics(family: str) -> Optional["FontMetrics"]:
    path = _font_file(family)
    if not path:
        return None
    try:
        font = ImageFont.truetype(path, REF_PX)
    except OSError:
        return None
    ascent, descent = font.getmetrics()
    return FontMetrics(family, path, font, (ascent + descent) / REF_PX)


@dataclass
class FontMetrics:
    family: str
    path: str
    font: ImageFont.FreeTypeFont
    line_ratio: float               # (ascent + descent) / font size
    _widths: dict = field(default_factory=dict)

    def advance(self, text: str) -> float:
        """Advance of the text in units of the font size (1.0 = 1 px per px of size)."""
        total = 0.0
        for ch in text:
            w = self._widths.get(ch)
            if w is None:
                try:
                    w = self.font.getlength(ch) / REF_PX
                except Exception:
                    w = 0.5
                self._widths[ch] = w
            total += w
        return total

    @property
    def monospace(self) -> bool:
        return abs(self.advance("i") - self.advance("m")) < 0.01


@dataclass
class Estimate:
    font_px: float
    sigma_px: float
    family: str
    family_p: float
    monospace: bool
    observations: int
    show: bool
    background_dark: Optional[bool]


class TargetModel:
    """State for ONE target window: caret source and height, observations
    (characters, dx), background class.
    """

    def __init__(self, families: tuple[str, ...] = CANDIDATE_FONTS) -> None:
        self.metrics = [m for m in (font_metrics(f) for f in families) if m is not None]
        self.obs: list[tuple[str, float]] = []
        self.caret_height: Optional[int] = None
        self.caret_source: str = "win32"
        self.bg_samples: list[bool] = []      # True = dark
        self._last_x: Optional[int] = None
        self._last_y: Optional[int] = None
        self._pending_text = ""

    # ---------------------------------------------------------- Observation

    def caret(self, x: int, y: int, height: int, source: str, typed_since: str) -> None:
        """New caret position after `typed_since` typed characters. Same line and at
        least one character: an advance observation.
        """
        self.caret_height = height
        self.caret_source = source
        if self._last_x is not None and self._last_y is not None and typed_since:
            same_line = abs(y - self._last_y) <= max(2, height // 3)
            dx = x - self._last_x
            if same_line and dx > 0 and all(ch.isprintable() for ch in typed_since):
                self.obs.append((typed_since, float(dx)))
                if len(self.obs) > MAX_OBSERVATIONS:
                    del self.obs[0]
        self._last_x, self._last_y = x, y

    def forget_position(self) -> None:
        """The caret jumped (Backspace, edit, click): the next shift does not count."""
        self._last_x = None
        self._last_y = None

    def background(self, rgb: Optional[tuple[int, int, int]]) -> None:
        if rgb is None:
            return
        lum = 0.299 * rgb[0] + 0.587 * rgb[1] + 0.114 * rgb[2]
        self.bg_samples.append(lum < 128)
        if len(self.bg_samples) > 12:
            del self.bg_samples[0]

    # ------------------------------------------------------------ estimation

    def _prior(self) -> tuple[float, float]:
        h = float(self.caret_height or 18)
        mu, s = PRIOR_RATIO.get(self.caret_source, PRIOR_RATIO["win32"])
        return h * mu, h * s

    def estimate(self) -> Estimate:
        mu0, sigma0 = self._prior()
        bg_dark: Optional[bool] = None
        if self.bg_samples:
            dark = sum(self.bg_samples)
            if dark >= 0.7 * len(self.bg_samples):
                bg_dark = True
            elif dark <= 0.3 * len(self.bg_samples):
                bg_dark = False
        if not self.obs or not self.metrics:
            show = sigma0 / mu0 < SHOW_REL_SIGMA
            return Estimate(mu0, sigma0, "Segoe UI", 0.0, False, 0, show, bg_dark)

        # Per font: size by least squares with the prior as an additional
        # observation, then the likelihood of the residuals.
        results = []
        for m in self.metrics:
            W = [m.advance(t) for t, _ in self.obs]
            D = [d for _, d in self.obs]
            # Regression d = s * W with prior s ~ N(mu0, sigma0)
            num = sum(d * w for d, w in zip(D, W)) / PIXEL_SIGMA ** 2 + mu0 / sigma0 ** 2
            den = sum(w * w for w in W) / PIXEL_SIGMA ** 2 + 1.0 / sigma0 ** 2
            s = num / den
            var_s = 1.0 / den
            resid = sum((d - s * w) ** 2 for d, w in zip(D, W)) / PIXEL_SIGMA ** 2
            loglik = -0.5 * resid - 0.5 * ((s - mu0) / sigma0) ** 2 + 0.5 * math.log(var_s)
            results.append((loglik, s, var_s, m))
        top = max(r[0] for r in results)
        weights = [math.exp(r[0] - top) for r in results]
        z = sum(weights)
        probs = [w / z for w in weights]
        best_i = max(range(len(results)), key=lambda i: probs[i])
        _, s_best, var_best, m_best = results[best_i]
        mean_s = sum(p * r[1] for p, r in zip(probs, results))
        # Uncertainty: spread within the best font plus between the fonts
        var_between = sum(p * (r[1] - mean_s) ** 2 for p, r in zip(probs, results))
        sigma = math.sqrt(var_best + var_between)
        show = sigma / max(s_best, 1.0) < SHOW_REL_SIGMA and s_best >= 6.0
        return Estimate(s_best, sigma, m_best.family, probs[best_i], m_best.monospace,
                        len(self.obs), show, bg_dark)


class TargetRegistry:
    """One target model per window (HWND); forgets the oldest after many windows."""

    def __init__(self) -> None:
        self._models: dict[int, TargetModel] = {}

    def for_window(self, hwnd: int) -> TargetModel:
        m = self._models.get(hwnd)
        if m is None:
            if len(self._models) > 32:
                self._models.pop(next(iter(self._models)))
            m = TargetModel()
            self._models[hwnd] = m
        return m
