"""A stranger's text, made safe to show inside a question.

Core layer, no Qt. A question before a start or a stop names a project, a
folder and a command line that someone else may have chosen; these keep such a
value from drawing a line, a heading or a different path of its own.
"""

from __future__ import annotations

import re
import unicodedata

# The most of a foreign command line the disclosure box shows, counted as shown.
# Longer than a display name's bound: its arguments are what the user judges the
# process by.
MAX_COMMAND_CHARS = 500
# The most of a project's name the questions before a start show.
MAX_NAME_IN_QUESTION = 80


# Characters that change how the trust prompt is laid out rather than adding a
# glyph to it. Chosen by category because the set is not guessable: measured
# against a real QMessageBox on 2026-09-02, Qt breaks the line on U+2028 (Zl)
# and U+2029 (Zp) as well as CR and LF, and does NOT break on VT, FF or U+0085
# NEL — so a fix written from the obvious literals would have added three dead
# branches and still missed the two live ones. Cf earns its place separately:
# U+202E renders `start<RLO>abc.sh` pixel-identically to `starths.cba`, which
# is a forged path in the one dialog whose job is naming what will run. Cs, a
# lone surrogate, because Qt drops it without a word (measured 2026-10-01), so
# the prompt would show text that differs from what runs (LWSM-1365).
_FORGING_CATEGORIES = frozenset({"Cc", "Cf", "Cs", "Zl", "Zp"})

# Every space separator (category Zs). None adds a line or reorders text, but a
# run of them lays a prompt out thousands of pixels wide, which pushes what
# follows off screen.
_SPACE_SEPARATORS = (
    "\u0020\u00a0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007"
    "\u2008\u2009\u200a\u202f\u205f\u3000"
)
# Letters and a symbol that draw as nothing, so a run of them widens a prompt
# as spaces do (LWSM-1608). Not Zs, so named here.
_BLANK_LOOKING = (
    "\N{HANGUL CHOSEONG FILLER}\N{HANGUL JUNGSEONG FILLER}\N{HANGUL FILLER}"
    "\N{HALFWIDTH HANGUL FILLER}\N{BRAILLE PATTERN BLANK}"
)
# Longer than any real command line's alignment, short enough to stay as typed.
_SPACE_RUN = re.compile(f"[{_SPACE_SEPARATORS}{_BLANK_LOOKING}]{{9,}}")

# Kept readable where a reader would recognise the name; everything else in
# those categories has no conventional spelling and goes out as its code point.
_NAMED_ESCAPES = {"\r": "\\r", "\n": "\\n", "\t": "\\t"}


def _code_point_escape(char: str) -> str:
    """`\\uXXXX` for the BMP, `\\UXXXXXXXX` above it, so the digits never run on."""
    code = ord(char)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


# An escape `no_layout_forgery` emits, so a cut can avoid landing inside one.
_ESCAPE_TOKEN = re.compile(r"\\(?:u[0-9a-f]{4}|U[0-9a-f]{8}|s\{\d+\}|[rnt])")


def short_name(name: str) -> str:
    """`name` cut in the middle where it is long, so that its end, which may be
    all that tells two apart, still shows. Cut before it is escaped."""
    if len(name) <= MAX_NAME_IN_QUESTION:
        return name
    half = MAX_NAME_IN_QUESTION // 2
    return f"{name[:half]}\N{HORIZONTAL ELLIPSIS}{name[-half:]}"


def name_lines(names: list[str]) -> str:
    """Project names, one per line and indented, each unable to forge a line."""
    return "\n".join(f"  {no_layout_forgery(name)}" for name in names)


def no_layout_forgery(value: str) -> str:
    """A value from someone else's tree, rendered so it cannot forge layout.

    `MainWindow._confirm_dialog` is one plain-text block whose headings are its only
    structure, and all three of its fields are names a stranger may have
    chosen. A line break in one lets it draw a heading of its own, and a
    direction override lets it draw a different path from the same bytes.

    Named for what it defends rather than for how: it escaped CR and LF alone
    when it was `_no_line_breaks`, which is exactly the reading that let
    U+2028 through (LWSM-1196).

    A name holding characters in these categories legitimately — a soft
    hyphen, an emoji joiner — is shown escaped. That is the same stated loss
    as the literal backslash-n below: neither can forge the dialog, which is
    what this is defending.

    A run of nine or more space separators of any kind, or of the letters
    that draw as nothing, is shown as `\\s{n}`, so it cannot widen the prompt
    past what follows it.
    """
    escaped = "".join(
        _NAMED_ESCAPES.get(char)
        or (
            _code_point_escape(char)
            if unicodedata.category(char) in _FORGING_CATEGORIES
            else char
        )
        for char in value
    )
    return _SPACE_RUN.sub(lambda run: f"\\s{{{len(run.group())}}}", escaped)


def shown_command(cmdline: str) -> str:
    """A foreign command line as the disclosure shows it: escaped, then clipped.

    Clipped after the escape so the bound counts what is drawn, and the cut is
    marked with an ellipsis so it reads as cut.
    """
    shown = no_layout_forgery(cmdline)
    if len(shown) <= MAX_COMMAND_CHARS:
        return shown
    cut = MAX_COMMAND_CHARS - 1
    for token in _ESCAPE_TOKEN.finditer(shown):
        if token.start() >= cut:
            break
        if token.end() > cut:
            cut = token.start()
            break
    return shown[:cut] + "\u2026"
