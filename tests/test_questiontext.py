"""A stranger's text in a question (`lwsm.questiontext`), without the question.

That each question uses it is `test_mainwindow.py`'s.
"""

from __future__ import annotations

import re


def test_every_unicode_space_separator_is_in_the_run_guard() -> None:
    """The guard names the space separators by hand, because enumerating the
    category at import costs more than the list is worth; this is the check
    that the list is the category."""
    import unicodedata

    from lwsm.questiontext import _SPACE_SEPARATORS

    expected = {
        chr(code) for code in range(0x110000) if unicodedata.category(chr(code)) == "Zs"
    }

    assert set(_SPACE_SEPARATORS) == expected


def test_an_escaped_code_point_above_the_bmp_keeps_all_its_digits() -> None:
    """Review-code 2026-11-15 10.1: `\\u{ord:04x}` showed U+E0041 as `\\ue0041`,
    which reads as `\\ue004` then "1"."""
    from lwsm.questiontext import no_layout_forgery

    assert no_layout_forgery("a\U000e0041b") == "a\\U000e0041b"
    assert no_layout_forgery("a\u202eb") == "a\\u202eb"


def test_the_command_cut_never_lands_inside_an_escape() -> None:
    """10.1: the cut left a dangling `\\ue00` when it fell mid-escape."""
    from lwsm.questiontext import MAX_COMMAND_CHARS, shown_command

    for pad in range(MAX_COMMAND_CHARS - 14, MAX_COMMAND_CHARS):
        shown = shown_command("x" * pad + "\U000e0041" * 3 + "\u202e" * 3)
        assert len(shown) <= MAX_COMMAND_CHARS
        assert shown.endswith("…")
        body = shown[:-1]
        tail = body[body.rfind("\\") :] if "\\" in body else ""
        assert tail == "" or re.fullmatch(r"\\(?:u[0-9a-f]{4}|U[0-9a-f]{8})", tail), (
            f"pad {pad}: cut inside an escape: {tail!r}"
        )
