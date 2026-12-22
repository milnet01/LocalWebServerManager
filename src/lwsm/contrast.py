"""How readable a theme's colours are: WCAG 2.1 contrast, and CIEDE2000.

Core module — no Qt at all (`docs/standards/coding-overrides.md § O1`).

One home for the arithmetic, because two things judge a theme by it and must
agree: `tests/test_theme.py` holds every built-in theme to `shortfalls` being
empty (`docs/standards/testing-overrides.md § T8`), and the app warns with the
same list when a theme is imported (LWSM-1630 § 4.6).
`scripts/derive_state_tokens.py` solves the built-in state colours with it.

The formula is WCAG 2.1's, transcribed from the specification rather than
recalled: relative luminance is the sRGB channel linearised at the 0.03928
threshold and weighted 0.2126 / 0.7152 / 0.0722, and contrast is
(lighter + 0.05) / (darker + 0.05).
"""

from __future__ import annotations

import itertools
import math
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from typing import Literal

# § T8's two floors. Text is the stricter one because a state word is read, not
# merely noticed; a focus ring is a non-text indicator (WCAG 1.4.11 / 2.4.11).
TEXT_FLOOR = 4.5
INDICATOR_FLOOR = 3.0
# § T8 holds the two assistive palettes to 7:1 on text pairs, "because a theme
# whose whole purpose is contrast has to be held to more than the floor
# everything else meets". Here beside the other two so the test and
# `scripts/derive_state_tokens.py` cannot hold different values (LWSM-1278).
HIGH_CONTRAST_FLOOR = 7.0


def _channel(value: int) -> float:
    srgb = value / 255
    if srgb <= 0.03928:
        return srgb / 12.92
    return ((srgb + 0.055) / 1.055) ** 2.4


def relative_luminance(hex_colour: str) -> float:
    raw = hex_colour.lstrip("#")
    if len(raw) == 3:
        raw = "".join(channel * 2 for channel in raw)
    if len(raw) != 6:
        raise ValueError(f"not a 6-digit hex colour: {hex_colour!r}")
    red, green, blue = (int(raw[i : i + 2], 16) for i in (0, 2, 4))
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def contrast_ratio(foreground: str, background: str) -> float:
    first = relative_luminance(foreground)
    second = relative_luminance(background)
    lighter, darker = max(first, second), min(first, second)
    return (lighter + 0.05) / (darker + 0.05)


# LWSM-1338: the least CIEDE2000 difference between any two state tokens in
# one palette. All seven states can sit in one list, so every pair counts, not
# only the ones the ADR puts side by side. 15 is well past the ~10 at which two
# colours read as clearly different; the author's choice, open to the user's.
STATE_SEPARATION = 15.0


def _lab(hex_colour: str) -> tuple[float, float, float]:
    """sRGB to CIELAB under D65, the standard conversion."""
    rgb = [_channel(int(hex_colour[i : i + 2], 16)) for i in (1, 3, 5)]
    x = (0.4124 * rgb[0] + 0.3576 * rgb[1] + 0.1805 * rgb[2]) / 0.95047
    y = 0.2126 * rgb[0] + 0.7152 * rgb[1] + 0.0722 * rgb[2]
    z = (0.0193 * rgb[0] + 0.1192 * rgb[1] + 0.9505 * rgb[2]) / 1.08883

    def f(t: float) -> float:
        return t ** (1 / 3) if t > 0.008856 else 7.787 * t + 16 / 116

    return 116 * f(y) - 16, 500 * (f(x) - f(y)), 200 * (f(y) - f(z))


def delta_e2000(first: str, second: str) -> float:
    """CIEDE2000 colour difference (Sharma, Wu and Dalal's formulation)."""
    l1, a1, b1 = _lab(first)
    l2, a2, b2 = _lab(second)
    c_bar = (math.hypot(a1, b1) + math.hypot(a2, b2)) / 2
    g = 0.5 * (1 - math.sqrt(c_bar**7 / (c_bar**7 + 25**7)))
    a1p, a2p = (1 + g) * a1, (1 + g) * a2
    c1p, c2p = math.hypot(a1p, b1), math.hypot(a2p, b2)
    h1p = math.degrees(math.atan2(b1, a1p)) % 360
    h2p = math.degrees(math.atan2(b2, a2p)) % 360
    dlp, dcp = l2 - l1, c2p - c1p
    dh = 0.0 if c1p * c2p == 0 else h2p - h1p
    if dh > 180:
        dh -= 360
    elif dh < -180:
        dh += 360
    dhp = 2 * math.sqrt(c1p * c2p) * math.sin(math.radians(dh / 2))
    lbp, cbp = (l1 + l2) / 2, (c1p + c2p) / 2
    if c1p * c2p == 0:
        hbp = h1p + h2p
    elif abs(h1p - h2p) <= 180:
        hbp = (h1p + h2p) / 2
    elif h1p + h2p < 360:
        hbp = (h1p + h2p + 360) / 2
    else:
        hbp = (h1p + h2p - 360) / 2
    t = (
        1
        - 0.17 * math.cos(math.radians(hbp - 30))
        + 0.24 * math.cos(math.radians(2 * hbp))
        + 0.32 * math.cos(math.radians(3 * hbp + 6))
        - 0.20 * math.cos(math.radians(4 * hbp - 63))
    )
    rotation = 30 * math.exp(-(((hbp - 275) / 25) ** 2))
    rc = 2 * math.sqrt(cbp**7 / (cbp**7 + 25**7))
    sl = 1 + 0.015 * (lbp - 50) ** 2 / math.sqrt(20 + (lbp - 50) ** 2)
    sc = 1 + 0.045 * cbp
    sh = 1 + 0.015 * cbp * t
    rt = -math.sin(math.radians(2 * rotation)) * rc
    return math.sqrt(
        (dlp / sl) ** 2
        + (dcp / sc) ** 2
        + (dhp / sh) ** 2
        + rt * (dcp / sc) * (dhp / sh)
    )


# The tokens drawn as text. The state tokens colour the state *word*, not just
# the glyph, so they are text pairs and take § T8's 4.5:1 rather than the 3:1
# an indicator gets.
TEXT_TOKENS = (
    "text",
    "muted_text",
    "attention",
    "state_running",
    "state_starting",
    "state_wrong_port",
    "state_foreign",
    "state_blocked",
    "state_failed",
    "state_stopped",
    "state_unknown",
)

# `window` is not the only background a token lands on: lists and text boxes
# are drawn on `base`. No widget paints `alt_base` today, and it is held to the
# floor anyway, because the day one does is not the day to discover the pair
# fails.
SURFACES = ("window", "base", "alt_base")

STATE_TOKENS = tuple(token for token in TEXT_TOKENS if token.startswith("state_"))


@dataclass(frozen=True)
class Shortfall:
    """Two colours of a theme that are too hard to tell apart."""

    kind: Literal["text", "selected", "focus", "outline", "alike"]
    first: str  # a token
    second: str  # a token
    # A contrast ratio, or for `alike` a CIEDE2000 difference.
    measured: float
    needed: float


def shortfalls(
    colours: Mapping[str, str], text_floor: float = TEXT_FLOOR
) -> tuple[Shortfall, ...]:
    """Every pair of `colours` below its floor, in `_measured_pairs`' order.

    `colours` maps every theme token to "#rrggbb". `text_floor` is
    `HIGH_CONTRAST_FLOOR` for the two assistive themes.
    """
    return tuple(
        pair
        for pair in _measured_pairs(colours, text_floor)
        if pair.measured < pair.needed
    )


def _measured_pairs(
    colours: Mapping[str, str], text_floor: float
) -> Iterator[Shortfall]:
    """Every pair a theme is judged by (LWSM-1630 § 4.6), measured."""

    def contrast(
        kind: Literal["text", "selected", "focus", "outline"],
        first: str,
        second: str,
        needed: float,
    ) -> Shortfall:
        ratio = contrast_ratio(colours[first], colours[second])
        return Shortfall(kind, first, second, ratio, needed)

    for token, surface in itertools.product(TEXT_TOKENS, SURFACES):
        yield contrast("text", token, surface, text_floor)
    # A selection, and a pressed button, draw `base` text on `accent`.
    yield contrast("selected", "base", "accent", text_floor)
    for surface in SURFACES:
        yield contrast("focus", "accent", surface, INDICATOR_FLOOR)
    for surface in SURFACES:
        yield contrast("outline", "border", surface, INDICATOR_FLOOR)
    for first, second in itertools.combinations(STATE_TOKENS, 2):
        difference = delta_e2000(colours[first], colours[second])
        yield Shortfall("alike", first, second, difference, STATE_SEPARATION)
    # Only an EQUAL colour counts here: a state word near the text colour still
    # reads as itself, one drawn in it carries no state at all.
    for token in STATE_TOKENS:
        if colours[token] == colours["text"]:
            yield Shortfall("alike", token, "text", 0.0, STATE_SEPARATION)
