"""One project's row: what it shows, says and offers (`lwsm.projectrow`).

Some of these build a whole window, because a row is shown, updated and
focused through one. What the window does with a row's request is
`test_mainwindow.py`'s.

Headless under QT_QPA_PLATFORM=offscreen (`docs/standards/testing-overrides.md § T6`),
which conftest.py sets when it is unset.
"""

from __future__ import annotations

import dataclasses
import re
import socket
from pathlib import Path

import pytest
from PySide6.QtCore import (
    QEvent,
    QPoint,
    Qt,
)
from PySide6.QtGui import QFontMetrics
from PySide6.QtWidgets import QApplication, QWidget

from core_translator import marked
from lwsm import controller as controller_module
from lwsm import (
    mainwindow,
    projectrow,
    registry,
)
from lwsm.browsers import Browser
from lwsm.configfile import (
    MAX_DISPLAY_NAME_CHARS,
    display_text,
)
from lwsm.controller import (
    ProjectController,
    ProjectStatus,
)
from lwsm.mainwindow import MIN_TARGET_PX, MainWindow
from lwsm.ports import PortProbe
from lwsm.projectrow import STATE_GLYPHS, ProjectRow
from lwsm.theme import (
    Theme,
)
from lwsm.usage import Usage
from window_fixtures import (
    FIGURE,
    OUR_PID,
    SOCKET,
    FakeProbe,
    FakeScanResult,
    _action_text,
    _entries,
    assert_no_state_moves_a_button,
    browser_window,
    changed_pixels,
    cut_cells,
    focus_by_keyboard,
    record,
    rescan_window,
    row_named,
    rows_of,
    running_with,
    shown,
    tab_stops,
    two_rows,
    window_for,
    with_browser,
)

pytestmark = [
    pytest.mark.gui,
    pytest.mark.usefixtures("holders_are_the_projects_own_service"),
]


# --- INV-6: state as a word, and no glyph in the accessible name --------------


@pytest.mark.parametrize(
    ("port", "listening", "expected"),
    [
        (5005, [5005], ProjectStatus.RUNNING),
        (5005, [], ProjectStatus.STOPPED),
        (None, [], ProjectStatus.UNKNOWN),
    ],
)
def test_state_is_a_word_not_only_colour(
    qtbot, built, port, listening, expected
) -> None:
    window, _ = window_for(qtbot, built, [record("a", port)], FakeProbe(*listening))
    row = rows_of(window)[0]

    # Strip colour and glyph and the state is still readable — the greyscale
    # test design-accessibility.md § Accessibility makes the blunt version of.
    assert row._state.text() == str(expected)
    assert str(expected) in row.accessibleName()

    # A name built from the raw state cell would announce "black circle,
    # running, …" to a screen reader.
    for glyph in STATE_GLYPHS.values():
        assert glyph not in row.accessibleName(), row.accessibleName()


def test_accessible_name_never_says_port_none(qtbot, built) -> None:
    window, _ = window_for(qtbot, built, [record("a", None)], FakeProbe())
    name = rows_of(window)[0].accessibleName()

    assert "None" not in name
    assert name == "unknown, no port, named a"


def test_accessible_name_carries_the_word_port(qtbot, built) -> None:
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    assert (
        rows_of(window)[0].accessibleName() == "running, port 5005 (confirmed), named a"
    )


def test_a_row_is_keyboard_focusable(qtbot, built) -> None:
    from PySide6.QtCore import Qt

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    assert rows_of(window)[0].focusPolicy() == Qt.FocusPolicy.StrongFocus


# --- LWSM-1071: the AT tree is the surface a screen reader walks --------------


def accessible_children(widget) -> list[str]:
    """Every name Orca would find walking down from this widget.

    The row's own accessible name is not this surface. INV-6 asserted the name
    (correctly) while the glyph was exposed as a *child* named '●' — a test
    reading only the parent cannot see what a screen reader announces.
    """
    from PySide6.QtGui import QAccessible

    interface = QAccessible.queryAccessibleInterface(widget)
    assert interface is not None, "the row must be in the accessibility tree"
    return [
        interface.child(index).text(QAccessible.Text.Name)
        for index in range(interface.childCount())
    ]


@pytest.mark.parametrize(
    ("port", "listening"), [(5005, [5005]), (5005, []), (None, [])]
)
def test_the_glyph_is_never_a_child_of_the_accessibility_tree(
    qtbot, built, port, listening
) -> None:
    window, _ = window_for(qtbot, built, [record("a", port)], FakeProbe(*listening))
    row = rows_of(window)[0]

    names = accessible_children(row)
    for glyph in STATE_GLYPHS.values():
        assert glyph not in names, (
            f"a screen reader walking the row's children finds {glyph!r}: {names}"
        )


@pytest.mark.parametrize(
    ("port", "listening", "status"),
    [
        (5005, [5005], ProjectStatus.RUNNING),
        (5005, [], ProjectStatus.STOPPED),
        (None, [], ProjectStatus.UNKNOWN),
    ],
)
def test_the_glyph_is_still_painted_after_leaving_the_label(
    qtbot, built, port, listening, status
) -> None:
    """Removing the glyph from the AT tree must not remove it from the screen.

    `design-accessibility.md § Accessibility` requires three redundant
    signals — word, colour and glyph — and every assertion above this one
    would pass just as happily if the glyph had simply been deleted. So this
    looks at the pixels.
    """
    window, _ = window_for(qtbot, built, [record("a", port)], FakeProbe(*listening))
    row = rows_of(window)[0]
    with qtbot.waitExposed(window):
        window.show()

    assert row._glyph_text == STATE_GLYPHS[status]
    with_glyph = row.grab().toImage()

    # Blank it and re-render: the difference IS the glyph. An exact-colour match
    # would only work for the filled '●' — '○' and '?' are antialiased strokes,
    # so no pixel in them equals the pure token colour.
    row._glyph_text = ""
    without_glyph = row.grab().toImage()

    changed = sum(
        1
        for y in range(with_glyph.height())
        for x in range(row._glyph_x, row._glyph_x + row._glyph_width)
        if with_glyph.pixel(x, y) != without_glyph.pixel(x, y)
    )
    assert changed > 0, (
        f"nothing is drawn in the glyph column for {status}: the glyph left the "
        f"accessibility tree and the screen with it"
    )


@pytest.mark.parametrize(
    "direction",
    [Qt.LayoutDirection.LeftToRight, Qt.LayoutDirection.RightToLeft],
    ids=["ltr", "rtl"],
)
def test_the_glyph_sits_beside_the_state_word_in_either_direction(
    qtbot, built, direction
) -> None:
    """LWSM-1476. The box layout mirrors in a right-to-left layout, so the
    state word moves to the right edge; a glyph still painted at the left
    sat a whole row away from the word it belongs to.

    Measured from the pixels, over the whole row width, so it holds whatever
    `_glyph_x` says: blank the glyph, re-render, and the difference is where
    the glyph was. Both directions, so a glyph hardwired to either side
    fails one.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    window.setLayoutDirection(direction)
    row = rows_of(window)[0]
    with qtbot.waitExposed(window):
        window.show()
    qtbot.waitUntil(lambda: row.layoutDirection() == direction, timeout=2000)

    with_glyph = row.grab().toImage()
    row._glyph_text = ""
    without_glyph = row.grab().toImage()
    xs = [
        x
        for y in range(with_glyph.height())
        for x in range(with_glyph.width())
        if with_glyph.pixel(x, y) != without_glyph.pixel(x, y)
    ]
    assert xs, "no glyph was painted"

    word = row._state.geometry()
    if direction == Qt.LayoutDirection.RightToLeft:
        assert min(xs) >= word.right(), "the glyph is not on the word's right"
        gap = min(xs) - word.right()
    else:
        assert max(xs) <= word.left(), "the glyph is not on the word's left"
        gap = word.left() - max(xs)
    assert gap <= row._glyph_width, f"the glyph is {gap} px from its word"


@pytest.mark.parametrize("status", ProjectStatus)
@pytest.mark.parametrize("percent", [100, 200])
def test_the_glyph_is_level_with_the_first_line_of_the_state(
    qtbot, built, status, percent
) -> None:
    """LWSM-1659. A long state wraps, and a glyph centred on the cell sat beside
    the gap between two of its lines. Measured from the pixels."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    window.set_text_scale(percent)
    shown(qtbot, window)
    row = rows_of(window)[0]
    row.update_from(dataclasses.replace(row._view, status=status))
    QApplication.processEvents()

    def rows_of_ink(changes) -> list[int]:
        before = row.grab().toImage()
        changes()
        after = row.grab().toImage()
        return [
            y
            for y in range(before.height())
            if any(
                before.pixel(x, y) != after.pixel(x, y) for x in range(before.width())
            )
        ]

    glyph = rows_of_ink(lambda: setattr(row, "_glyph_text", ""))
    # The rest of the text blanked out keeps the first line where it was.
    first, *rest = row._state.text().split("\n")
    word = rows_of_ink(lambda: row._state.setText("\n".join(["", *(rest or [""])])))
    row_height = row._state.fontMetrics().height()
    assert glyph and word
    assert abs((glyph[0] + glyph[-1]) - (word[0] + word[-1])) / 2 <= row_height / 4
    assert first


def test_the_state_word_is_still_coloured_from_the_theme(qtbot, built) -> None:
    """LWSM-1077 moved the colour from composed CSS to a generated style sheet
    selecting on a dynamic property. This pins that the sheet reaches the label
    at all; the two tests below pin that the right rule wins — and only those
    two can see a missing re-polish, which this one stays green through.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    label = rows_of(window)[0]._state
    assert label.text() == "running"

    themed = label.grab().toImage()

    # Strip the generated sheet and re-polish: the difference is what the theme
    # layer contributes. Comparing against a pure token colour instead does not
    # work — the word's strokes are antialiased, so no pixel equals it exactly.
    window.setStyleSheet("")
    label.style().unpolish(label)
    label.style().polish(label)
    unthemed = label.grab().toImage()

    assert themed != unthemed, (
        "the state word renders identically with and without the theme's style "
        "sheet — the generated rules are not reaching it"
    )


def render_with_common_text(label, text: str = "MMMM"):
    """Grab a state label with its text forced to a fixed string.

    Two statuses render different *words* as well as different colours, so
    comparing them directly proves nothing about colour. Forcing the same text
    leaves the state token as the only thing that can still differ.
    """
    label.setText(text)
    return label.grab().toImage()


def test_the_state_word_takes_its_colour_from_the_status(qtbot, built) -> None:
    running = shown(
        qtbot, window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))[0]
    )
    stopped = shown(
        qtbot, window_for(qtbot, built, [record("a", 5005)], FakeProbe())[0]
    )

    assert render_with_common_text(
        rows_of(running)[0]._state
    ) != render_with_common_text(rows_of(stopped)[0]._state), (
        "running and stopped render the same colour — the token never reached the word"
    )


def test_a_status_change_repaints_the_word_in_the_new_token(qtbot, built) -> None:
    """A row that *changed* into a state must render like one built in it.

    Compared against a row born in the target state, with the text forced the
    same, so neither the initial polish nor the differing word can carry the
    assertion.
    """
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    shown(qtbot, window)

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    changed = rows_of(window)[0]._state
    assert changed.text() == "stopped"

    born = shown(qtbot, window_for(qtbot, built, [record("a", 5005)], FakeProbe())[0])
    fresh = rows_of(born)[0]._state

    assert render_with_common_text(changed) == render_with_common_text(fresh), (
        "a row that changed into 'stopped' renders differently from one built "
        "as 'stopped' — the new state token was never applied"
    )


def test_the_row_exposes_its_cells_and_its_buttons(qtbot, built) -> None:
    """The count is the assertion that would have caught this: the row exposed
    four children, and setAccessibleName("") did not remove the fourth —
    QAccessibleDisplay falls back to QLabel::text() when the name is empty.

    The buttons joined the list with LWSM-1010 and LWSM-1016, and are asserted
    **by exact name**, not merely counted. Each carries the project's name,
    because three rows of a bare "Start" leave a screen-reader user with three
    identical controls and no way to tell which is which (`§ O8`). The
    decorative glyph is still absent, which is what this test was written for.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    names = accessible_children(rows_of(window)[0])

    assert names == [
        "running",
        "a",
        "port 5005 (confirmed)",
        # LWSM-1187's browser picker. A control, so it carries its own name
        # rather than joining the row's announcement -- and it is present on
        # every row whether or not any browser is installed, because the
        # default entry always exists (LWSM-1315 shortened it, L06-L1 to "Auto").
        "Auto",
        "Start a",
        "Stop a",
        "Restart a",
        "Open a in a browser",
    ], names
    assert not any(glyph in name for name in names for glyph in STATE_GLYPHS.values())


# --- LWSM-1076: announced once per change, not once per second ----------------


@pytest.fixture
def announcements(monkeypatch):
    """Count the name-change notifications a screen reader would receive.

    `QAccessible.installUpdateHandler` — the observing seam Qt provides — is not
    exposed in PySide6, and AT-SPI is not reachable headless, so this models
    what the bus receives from the two sources that reach it:

    - **`setAccessibleName` with a different name.** Qt sends `NameChanged`
      itself, and sends nothing for an equal name. Measured on the bus
      2026-11-05 (LWSM-1477), PySide6 6.12 on a private Xvfb and AT-SPI bus:
      five changes gave five events, five equal names gave none. Until then
      this fixture counted only the manual event below, which is how a state
      change announced twice stayed green.
    - **A `NameChanged` the window or a row raises by hand**, through
      `QAccessible.updateAccessibility`.
    """
    from PySide6.QtGui import QAccessible

    raised: list[object] = []

    # A subclass, so what the window also reaches through this name — its
    # factory's `installFactory` and `Role` — is the real thing. A bare class
    # failed whichever test built the first window, or ran the first factory
    # call, under this fixture.
    class CountingAccessible(QAccessible):
        @staticmethod
        def updateAccessibility(event) -> None:
            if event.type() == QAccessible.Event.NameChanged:
                raised.append(event.object())

    original = projectrow.ProjectRow.setAccessibleName

    def counting_set_name(self, name: str) -> None:
        if name != self.accessibleName():
            raised.append(self)
        original(self, name)

    for module in (mainwindow, projectrow):
        monkeypatch.setattr(module, "QAccessible", CountingAccessible)
    monkeypatch.setattr(projectrow.ProjectRow, "setAccessibleName", counting_set_name)
    return raised


def test_a_state_change_is_announced(qtbot, built, announcements) -> None:
    """`design-accessibility.md § Accessibility` promises "a state change
    announces itself once" — once, so not also by a hand-raised event on top
    of the one `setAccessibleName` already sends (LWSM-1477)."""
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    announcements.clear()

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert rows_of(window)[0]._state.text() == "stopped"
    assert len(announcements) == 1, (
        f"a state change raised {len(announcements)} announcements, expected 1"
    )


def test_an_unchanged_row_is_never_re_announced(qtbot, built, announcements) -> None:
    """The naive half of this fix turns a once-a-second no-op into a
    once-a-second re-announcement of every unchanged row — the failure INV-13
    exists to prevent, arriving by another route.

    `_sync_rows` calls `update_from` on every row on every signal, and
    `QLabel::setText` short-circuits where setStyleSheet and setAccessibleName
    do not. Spec § 4.4: "the changed rows' text and tokens only".
    """
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    row = rows_of(window)[0]
    announcements.clear()

    # Three ticks with nothing changing, driven through the row directly so the
    # controller's own signal suppression cannot be what makes this pass.
    for _ in range(3):
        row.update_from(controller.rows()[0])

    assert announcements == [], (
        f"{len(announcements)} announcements for a row that did not change"
    )


# --- LWSM-1074: a wide window must not scatter the row ------------------------

# LWSM-1032's own acceptance: "assert name, state, port and controls all fall
# inside a 600 px-wide window". A magnifier user pans; content that spreads to
# the window's full width turns reading one row into a sweep and a memory test,
# which design-accessibility.md § Accessibility names as an anti-pattern outright.
READABLE_BAND_PX = 600


def lens_edge(row) -> int:
    """Where the row's controls end, less the room kept for the CPU and memory
    figure: the user chose that figure after the port knowing it widens the
    row past the band, so the band now holds everything else (LWSM-1556)."""
    return row.open_button.geometry().right() - row._port.usage_reserve()


def test_the_row_stays_grouped_when_the_window_is_wide(qtbot, built) -> None:
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
    row = rows_of(window)[0]

    right_edge = row._port.geometry().right()
    assert right_edge <= READABLE_BAND_PX, (
        f"at {window.width()} px wide the port cell ends at x={right_edge}, "
        f"outside the {READABLE_BAND_PX} px band the row must stay inside"
    )


def test_the_cells_keep_their_order_and_do_not_overlap(qtbot, built) -> None:
    """Guards the fix from the obvious over-correction — collapsing the stretch
    could just as easily pile the cells on top of each other."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
    row = rows_of(window)[0]

    state, name, port = row._state, row._name, row._port
    assert state.geometry().right() <= name.geometry().left()
    assert name.geometry().right() <= port.geometry().left()


# --- LWSM-1070: focusable is not the same as showing where the focus is -------


def test_focus_is_visible_not_merely_held(qtbot, built) -> None:
    """The row paints its own focus ring, because `QFrame` paints no
    focus indicator: `StyledPanel` never consults `State_HasFocus`.

    Asserted by rendering, because every property this could check instead —
    focusPolicy, hasFocus — was already true while the two images were
    byte-identical and Tab moved an invisible caret.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    # Both are context managers. Called bare they construct a waiter and wait
    # for nothing, which leaves the window inactive — and an inactive window
    # makes hasFocus() false, so the ring never paints and the test compares
    # two unfocused renders and passes for the wrong reason.
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    row = rows_of(window)[0]

    # Qt hands focus to the first focusable widget when the window is shown, so
    # the row already has it here. Without this the baseline grab is a *focused*
    # render, both images match, and the test reports "no ring" whether or not
    # one is painted.
    row.clearFocus()
    assert not row.hasFocus(), "the baseline must be an unfocused render"
    unfocused = row.grab().toImage()

    focus_by_keyboard(qtbot, row)
    assert row.hasFocus(), "the fixture must actually focus the row"
    focused = row.grab().toImage()

    difference = changed_pixels(unfocused, focused)
    assert difference > 0, (
        "focused and unfocused render identically — the focus ring is invisible"
    )
    # A handful of changed pixels would be an antialiasing artefact, not a ring.
    # The ring's own perimeter is roughly 2 * (w + h) * pen width.
    perimeter = 2 * (row.width() + row.height())
    assert difference > perimeter, (
        f"only {difference} pixels changed against a {perimeter}px perimeter — "
        f"too few to be a ring around the row"
    )


def test_a_row_focused_by_the_mouse_paints_no_ring(qtbot, built) -> None:
    """The ring is for the keyboard; a click focuses the row and draws nothing.

    The user's call (LWSM-1425): someone using the mouse can see what they
    clicked. Every Fusion control already behaved this way, so before this the
    row was the one thing that drew a ring on a click.

    A real click, not `setFocus(MouseFocusReason)`: Qt clears the window's
    `WA_KeyboardFocusChange` on the mouse press itself, and that is the signal
    the row reads.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    row = rows_of(window)[0]
    row.clearFocus()
    unfocused = row.grab().toImage()

    # Keyboard focus first, ring on screen: the click below must take it away
    # from a row that already has focus, where focus itself does not move.
    focus_by_keyboard(qtbot, row)
    assert changed_pixels(unfocused, row.grab().toImage()) > 0, (
        "a row focused by Tab paints no ring"
    )

    # The glyph column belongs to the row itself, not to a child control.
    qtbot.mouseClick(
        row,
        Qt.MouseButton.LeftButton,
        pos=QPoint(row._glyph_x + row._glyph_width // 2, row.height() // 2),
    )
    assert row.hasFocus(), "the click must actually focus the row"

    assert changed_pixels(unfocused, row.grab().toImage()) == 0, (
        "a row focused by a mouse click paints a focus ring"
    )


def test_a_status_change_requests_a_repaint(qtbot, built, monkeypatch) -> None:
    """The glyph is painted, so `update_from` has to mark the row dirty itself.

    **This asserts the call, not the pixels, and that is a deliberate retreat.**
    § 4.4 flags `self.update()` as a hazard because `grab()` repaints
    unconditionally, so no render-based test can see a missing repaint request
    (LWSM-1109). Trying anyway: a `paintEvent` counter stayed green with
    `self.update()` deleted, because the three labels change text on the same
    tick and the row is repainted regardless. In P02 there is no observable
    difference at all, so the mechanism is the only surface left — and a test
    that goes red on the mutation beats one that cannot.

    It stops being redundant at LWSM-1011, whose seven states allow a status to
    change while the word rendered for it does not: then nothing else dirties
    the row and only this call repaints the glyph.
    """
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    row = rows_of(window)[0]
    with qtbot.waitExposed(window):
        window.show()

    calls: list[int] = []
    real_update = row.update

    def spy(*args, **kwargs) -> None:
        calls.append(1)
        real_update(*args, **kwargs)

    # On the instance: `ProjectRow` is a Python class, so `self.update()`
    # resolves to this before QWidget.update.
    row.update = spy

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert calls, (
        "a status change did not request a repaint — at LWSM-1011 the painted "
        "glyph would keep its old colour until something else dirtied the row"
    )


def test_the_focus_ring_is_painted_in_the_accent_token(qtbot, built) -> None:
    """INV-17's two halves never met, so the ring's COLOUR was owned by nothing.

    One test asserts a contrast property of the `accent` *token*; the other
    asserts only that the focused and unfocused renders differ. Neither
    observes which colour the widget paints — so painting the ring in the
    *state* token left the whole suite green, and a palette whose state token
    sat at 2:1 would have shipped an invisible ring with INV-17 reporting
    green (LWSM-1105).

    QPainter antialiasing is off by default, so the ring's straight edges are
    the pen colour exactly and no tolerance is needed.
    """
    from PySide6.QtGui import QColor

    theme = Theme.default()
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    row = rows_of(window)[0]

    focus_by_keyboard(qtbot, row)
    assert row.hasFocus(), "the fixture must actually focus the row"
    focused = row.grab().toImage()

    # The middle of the top edge: ring, never text, on every row width.
    painted = QColor(focused.pixel(row.width() // 2, 0))

    assert painted == theme.focus_ring_color(), (
        f"the ring is painted {painted.name()}, not the accent token "
        f"{theme.focus_ring_color().name()}"
    )
    # Named explicitly, because the state token is what a plausible edit would
    # reach for and it is the mutation that left every test green.
    assert painted != theme.state_color(ProjectStatus.RUNNING), (
        "the ring is painted in the state token"
    )


def glyph_column_pixels(row, glyph: str = "●") -> list[int]:
    """The glyph column's pixels, with the glyph text forced to a constant.

    Two statuses paint different *shapes* as well as different colours, so
    comparing them directly proves nothing about colour — the same reasoning
    as `render_with_common_text` one level out. Forcing one glyph leaves the
    state token as the only thing that can still differ.
    """
    row._glyph_text = glyph
    row.update()
    image = row.grab().toImage()
    return [
        image.pixel(x, y)
        for y in range(image.height())
        for x in range(row._glyph_x, row._glyph_x + row._glyph_width)
    ]


def test_the_painted_glyph_takes_the_matching_state_token(qtbot, built) -> None:
    """§ 4.4 requires the glyph to take "the matching state token's colour",
    and colour is one of `design-accessibility.md § Accessibility`'s three
    redundant signals.

    Nothing checked it: INV-19 checks the glyph is *drawn* and INV-23 checks
    only the *word*, so painting every glyph in the `stopped` token regardless
    of state left the whole suite green (LWSM-1105).

    One row driven through two statuses by the real poll path, so the geometry,
    the font and the glyph text are all identical and the colour is the only
    remaining variable.
    """
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    assert row._view.status is ProjectStatus.RUNNING
    running = glyph_column_pixels(row)

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert row._view.status is ProjectStatus.STOPPED
    stopped = glyph_column_pixels(row)

    assert running != stopped, (
        "the glyph renders identically for running and stopped with the same "
        "glyph text — it is not taking the state token's colour"
    )


def test_the_focus_ring_grows_with_the_text(qtbot, built) -> None:
    """`§ O7`: sizes come from the text metric. A pixel constant would thin the
    ring to a hairline at LWSM-1032's 200 % text setting."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    small = row.focus_ring_width()

    font = row.font()
    font.setPointSizeF(font.pointSizeF() * 2)
    row.setFont(font)

    assert row.focus_ring_width() > small


def test_an_application_font_change_reflows_an_existing_row(qtbot, built) -> None:
    """INV-25 — `§ O8` clause 4's 200 % path, by the route a real control uses.

    `_apply_text_metrics`'s docstring says it is re-applied on every font change
    "so LWSM-1032's 100-200 % text-size control does not leave these stale". It
    was not: measured on 2026-08-07, `QApplication.setFont()` and
    `MainWindow.setFont()` each produced **zero** calls to it and left the row's
    metrics unchanged, because `setStyleSheet` makes QStyleSheetStyle resolve a
    font onto every descendant — which marks it explicitly set, so neither the
    `FontChange` event nor the new value propagates. Isolated against a bare
    `QWidget` tree: 1 `FontChange` without a style sheet, 0 with one.

    Only `row.setFont()` worked, and all three tests covering the 200 % path
    used exactly that — so the suite reported the path as covered while the
    route a text-size control actually takes was dead. This test drives the
    **application** font for that reason; driving the row's would restore the
    same blind spot.
    """
    from PySide6.QtWidgets import QApplication

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    before = (row._glyph_width, row.layout().contentsMargins().left())

    bigger = QApplication.font()
    bigger.setPointSizeF(bigger.pointSizeF() * 2)
    QApplication.setFont(bigger)
    qtbot.wait(1)

    after = (row._glyph_width, row.layout().contentsMargins().left())
    assert after != before, (
        f"the row's metrics are unchanged at {before} after the application "
        f"font doubled — the reflow never reached it"
    )
    assert row._glyph_width > before[0], (
        f"the glyph column shrank or held at {after[0]} from {before[0]}"
    )


# --- INV-13: rows are updated, not rebuilt ------------------------------------


def test_focus_survives_a_status_change(qtbot, built) -> None:
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    row = rows_of(window)[0]
    row.setFocus()

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    # Identity, not equality: a rebuilt layout would give a new widget and drop
    # focus mid-read for a magnifier user.
    assert rows_of(window)[0] is row
    assert row._state.text() == "stopped"


def test_keyboard_focus_is_still_held_after_a_status_change(qtbot, built) -> None:
    """INV-13's own words: the widget that had keyboard focus still has it
    (LWSM-1398). The test above checks the row is the same widget, in a window
    never shown, where nothing can hold focus at all."""
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    row = rows_of(window)[0]
    row.setFocus()
    assert row.hasFocus(), "the fixture must actually focus the row"

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert row._state.text() == "stopped", "the status must actually change"
    assert row.hasFocus(), "a status change took keyboard focus off the row"
    assert window.focusWidget() is row


# --- INV-7: the row follows a real socket, within 2 seconds -------------------


@pytest.mark.integration
def test_row_follows_a_real_socket(qtbot, built) -> None:
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.listen(1)
    try:
        controller = ProjectController([record("a", port)], PortProbe())
        built.append(controller)
        window = MainWindow(controller, Theme.default(), [])
        qtbot.addWidget(window)
        controller.start_polling()

        row = None
        qtbot.waitUntil(lambda: bool(rows_of(window)), timeout=2000)
        row = rows_of(window)[0]
        qtbot.waitUntil(lambda: row._state.text() == "running", timeout=2000)

        sock.close()
        qtbot.waitUntil(lambda: row._state.text() == "stopped", timeout=2000)
    finally:
        sock.close()


# --- LWSM-1082: the low-severity tail ------------------------------------------


def test_an_unmapped_state_does_not_crash_the_row(qtbot, built) -> None:
    """`STATE_GLYPHS[...]` and the theme's token map both ran inside a signal
    handler, so a state added by LWSM-1011 would be a UI crash rather than a
    missing glyph."""
    from enum import StrEnum

    from lwsm.controller import RowView

    class FutureStatus(StrEnum):
        # ADR-0004's seven states; LWSM-1011 splits the collapsed `running` into
        # these. A separate enum rather than a bare string, so the row is handed
        # the same shape a real new member would have.
        NEW = "running (sideways)"

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]

    invented = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=FutureStatus.NEW,
    )
    # A value a real member has would be found by every lookup.
    assert invented.status not in STATE_GLYPHS
    row.update_from(invented)

    # The word still carries the state, which is the signal that must survive.
    assert row._state.text() == "running\n(sideways)"


def test_the_row_resizes_its_cells_when_the_font_grows(qtbot, built) -> None:
    """Computed once, the minimum widths would go stale under LWSM-1032's
    100-200 % text-size control."""
    # No port, so the cell reads "no port", the floor's own text: a longer
    # cell widens the shared column past the floor, and the comparison below
    # would then measure the column rather than the floor (LWSM-1038).
    window, _ = window_for(qtbot, built, [record("a", None)], FakeProbe())
    row = rows_of(window)[0]
    state_before = row._state.minimumWidth()
    # The port cell too: `_port.setMinimumWidth` could be deleted outright and
    # the suite stayed green, because only the state cell was asserted
    # (LWSM-1109).
    port_before = row._port.minimumWidth()

    font = row.font()
    font.setPointSizeF(font.pointSizeF() * 2)
    row.setFont(font)

    assert row._state.minimumWidth() > state_before
    assert row._port.minimumWidth() > port_before


def glyph_ink_bounds(row) -> tuple[int, int]:
    """The leftmost and rightmost columns the glyph actually paints.

    Blank the glyph and re-render: the difference IS the glyph, which is the
    same trick `test_the_glyph_is_still_painted_after_leaving_the_label` uses
    and for the same reason — '○' and '?' are antialiased strokes, so no pixel
    in them equals the pure token colour.

    Scanned across the **whole row**, never across the reserved column: a
    count scoped to the column cannot see that the column is the problem.
    """
    with_glyph = row.grab().toImage()
    kept, row._glyph_text = row._glyph_text, ""
    without_glyph = row.grab().toImage()
    row._glyph_text = kept

    columns = [
        x
        for y in range(with_glyph.height())
        for x in range(with_glyph.width())
        if with_glyph.pixel(x, y) != without_glyph.pixel(x, y)
    ]
    assert columns, "the glyph painted nothing at all"
    return min(columns), max(columns)


def test_the_glyph_is_not_clipped_when_the_text_size_doubles(qtbot, built) -> None:
    """`coding-overrides.md § O8` clause 4: reflows at 200 % text size without clipping.

    `_glyph_width` and the widened left content margin were computed once in
    `__init__`, and `changeEvent`'s `FontChange` branch recomputed only the
    state and port minimum widths — while `_apply_text_metrics`'s own
    docstring claimed it kept sizes fresh. `paintEvent` draws into
    `QRect(self._glyph_x, 0, self._glyph_width, ...)` and `drawText` **clips**
    to that rectangle.

    Measured before the fix: 13 px reserved against 14 px needed at 200 % and
    22 px at 300 %, with the ink running to both edges of the reserved
    rectangle at both scales (unclipped at 100 %, ink [14, 20] inside a
    [11, 24) column). This is the setting the people who need the glyph will
    be using.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    shown(qtbot, window)

    font = row.font()
    font.setPointSizeF(font.pointSizeF() * 2)
    row.setFont(font)

    left, right = glyph_ink_bounds(row)
    last_column = row._glyph_x + row._glyph_width - 1

    # Strictly inside, not merely overlapping: clipped ink runs to the
    # rectangle's own edges, which is precisely what 200 % produced.
    assert row._glyph_x < left <= right < last_column, (
        f"the glyph paints columns [{left}, {right}] in a reserved column of "
        f"[{row._glyph_x}, {last_column}] — it is being clipped at 200 % text"
    )


# --- LWSM-1081: the strings are reachable by a translator ----------------------


def test_the_untranslated_words_are_unchanged(qtbot, built) -> None:
    """With no translator installed the source strings render as before, so
    INV-6's announcement and every existing assertion still hold."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    assert (
        rows_of(window)[0].accessibleName() == "running, port 5005 (confirmed), named a"
    )


def test_a_broken_translation_loses_the_number_not_the_window(qtbot, built) -> None:
    """A translation is data from outside the program.

    One that drops the placeholder must not take the row down — with
    `str.format` it raised KeyError inside a signal handler, which is
    LWSM-1082's crash class arriving by a new route.
    """
    from PySide6.QtCore import QCoreApplication, QTranslator

    class Broken(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return "{port} %2 porta"  # every placeholder wrong

    translator = Broken()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
        assert rows_of(window)[0]._port.text() == "{port} %2 porta\n{port} %2 porta"
    finally:
        app.removeTranslator(translator)


# --- LWSM-1016: open in browser ----------------------------------------------


class SlowStoppingSupervisor:
    """A supervisor whose stop never finishes, so a test can stand inside the
    window LWSM-1191 is about.

    `is_stopping` is answered from the future rather than a flag, so the fake's
    reservation lives exactly as long as the real one does.
    """

    def __init__(self, project: Path) -> None:
        from concurrent.futures import Future

        self._project = Path(project)
        self._running = {self._project: object()}
        self.future = Future()

    def running(self) -> dict:
        return dict(self._running)

    def stop_async(self, project: Path):
        self._running.pop(Path(project), None)
        return self.future

    def owns_pid(self, project: Path, pid: int) -> bool:
        return Path(project) == self._project and pid == OUR_PID

    def exited(self, project: Path) -> bool:
        return False

    def is_stopping(self, project: Path) -> bool:
        return Path(project) == self._project and not self.future.done()


def test_start_stays_disabled_while_a_stop_is_still_running(qtbot, built) -> None:
    """The supervisor refuses a Start issued mid-stop (LWSM-1168), so pressing
    one only produces an error — from a control that looked available.

    The route is narrower than LWSM-1191 was filed with, and was measured
    rather than argued. Stop and Restart are both gated on a derived `running`,
    which needs a port, so a project that has never had one cannot be stopped
    from the UI at all. What reaches this state is a project stopped WHILE it
    had a port whose port then goes away under it — which is what a rescan does
    to a project that declares none, and what LWSM-1190 made possible by
    stopping the scanner inventing one.

    LWSM-1133's branch then fires: a port-less project has nothing to wait for,
    so the overlay is dropped on the very next poll while `stop()` may still
    have seconds to run. Keeping the overlay is NOT the fix — that branch
    closed a real defect where a port-less project read `starting` for the
    session with every button dead. Start is gated on the reservation instead,
    which the supervisor knows and nothing needs to infer from the port.
    """
    from lwsm.supervisor import StopOutcome

    supervisor = SlowStoppingSupervisor(Path("/srv/a"))
    controller = ProjectController([record("a", 5005)], FakeProbe(5005), supervisor)
    built.append(controller)
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    row = rows_of(window)[0]
    assert row.stop_button.isEnabled(), "precondition: the project reads running"
    row.stop_button.click()
    assert not row.start_button.isEnabled(), (
        "precondition: the stopping overlay disables Start"
    )

    # The rescan that loses the port, with the stop still in flight.
    controller.set_records([record("a", None)])
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert not rows_of(window)[0].start_button.isEnabled()

    # And it comes BACK. Both halves are asserted here rather than in two
    # tests, because a blanket disable passes the first on its own and this is
    # the defect LWSM-1133 closed: a port-less project whose every button was
    # dead for the life of the session.
    # Inside the wait, not before it: completing the future runs the callback
    # on this thread, so the re-render happens synchronously and a wait armed
    # afterwards would time out on a signal it had already missed.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        supervisor.future.set_result(StopOutcome())

    assert rows_of(window)[0].start_button.isEnabled()


@pytest.mark.parametrize(
    ("status", "expected"),
    [
        # start, stop, restart, open
        (ProjectStatus.STOPPED, (True, False, False, False)),
        (ProjectStatus.RUNNING, (False, True, True, True)),
        (ProjectStatus.UNKNOWN, (True, False, False, False)),
        (ProjectStatus.STARTING, (False, False, False, False)),
        (ProjectStatus.STOPPING, (False, False, False, False)),
    ],
)
def test_which_buttons_each_state_offers(qtbot, status, expected) -> None:
    """Every state against every button, because the interesting ones are the
    two overlay states and no other test reaches them.

    Both overlay states disable all four: a second Stop while one is in flight
    would signal a group whose leader may already be reaped, a Start during a
    stop is the race the pre-flight check exists to refuse, and Open while
    `starting` would launch a browser at a port nothing has bound yet.
    """
    from lwsm.controller import RowView
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=status,
            # This test varies the STATE. Ownership is the other axis Open
            # depends on since LWSM-1141 and has its own test below; pinned true
            # here so a failure names the state that broke rather than both.
            managed=True,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    assert (
        row.start_button.isEnabled(),
        row.stop_button.isEnabled(),
        row.restart_button.isEnabled(),
        row.open_button.isEnabled(),
    ) == expected


# --- LWSM-1141: Open is offered only for a server this manager started --------


def test_ownership_alone_is_not_re_announced_to_a_screen_reader(
    qtbot, announcements
) -> None:
    """`managed` renders as button enablement and as no text at all.

    So the RowView equality check that gates the announcement stopped being
    sufficient on its own at LWSM-1141: a project leaving the supervisor's set
    changes the view without changing a word of what a screen reader reads out,
    and an announcement of an unchanged name is the once-a-second
    re-announcement that check exists to prevent — INV-22 arriving by a third
    route.

    Dies on removing the `name_changed` gate in `update_from`.
    """
    from lwsm.controller import RowView
    from lwsm.projectrow import ProjectRow

    view = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=ProjectStatus.RUNNING,
        managed=True,
    )
    row = ProjectRow(view, Theme.default())
    qtbot.addWidget(row)
    announced_before = row.accessibleName()
    announcements.clear()

    row.update_from(dataclasses.replace(view, managed=False))

    # `managed` no longer renders as enablement (LWSM-1012), so the tooltip is
    # what proves the row took the new view. The subject is unchanged: a field
    # that alters no rendered TEXT must not reach a screen reader.
    assert row.open_button.toolTip(), "the row did not take the new view"
    # And not hover-only (2026-10-01 review, L1-L4): a keyboard or screen-reader
    # user gets the same explanation. Dies on dropping the description.
    for button in (row.stop_button, row.restart_button, row.open_button):
        assert "did not start it" in button.accessibleDescription()
    assert row.accessibleName() == announced_before
    assert announcements == [], (
        "a change no screen reader can hear was announced to one"
    )


# --- LWSM-1032: design-accessibility.md § Accessibility's check table ------


def test_the_state_word_comes_first_in_the_row(qtbot, built) -> None:
    """`design-accessibility.md § Accessibility`: the word must be FIRST in the row, not
    merely present in it. A magnifier shows a small window onto the screen, so
    what the lens lands on when it reaches the row is the whole of what the
    user gets for free.

    Asserted against every other cell AND every button, because the buttons
    are what a "state on the right" layout would put in front of it.
    """
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()

    for row in rows_of(window):
        state_x = row._state.geometry().left()
        others = {
            "name": row._name,
            "port": row._port,
            "start": row.start_button,
            "stop": row.stop_button,
            "restart": row.restart_button,
            "open": row.open_button,
        }
        ahead = {
            name: widget.geometry().left()
            for name, widget in others.items()
            if widget.geometry().left() <= state_x
        }
        assert not ahead, f"{ahead} sit at or before the state word at x={state_x}"


def test_the_whole_row_including_its_controls_fits_one_lens_view(qtbot, built) -> None:
    """The band is `READABLE_BAND_PX`, and the promise covers "name, state,
    port and controls" — the controls being the half an earlier test left out,
    and the half furthest right.

    The name is `known-issue-011`'s own: `customer-dashboard-frontend-v2` is
    what that issue measured the band breaking on (port cell at 630 px on
    2026-08-07), so it is the fixture that has actually failed here. A budget
    that only holds for `a` is not a budget, and one checked against a shorter
    name than the one on record is the same mistake one letter along.
    """
    window, _ = window_for(
        qtbot,
        built,
        [record("customer-dashboard-frontend-v2", 5005)],
        FakeProbe(5005),
    )
    with qtbot.waitExposed(window):
        window.show()
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
    row = rows_of(window)[0]

    right_edge = lens_edge(row)
    assert right_edge <= READABLE_BAND_PX, (
        f"the row's controls end at x={right_edge}, outside the "
        f"{READABLE_BAND_PX} px lens the user has to read it through"
    )


STATE_CELL_WIDTH_PX = 120
"""A column width wide enough for every state word, applied to all five rows so
their geometry is identical and only the rendering differs."""


def state_ink(row: ProjectRow) -> bytes:
    """The state cell as a colour-blind user sees it: ink, or no ink.

    Greyscale ALONE is not the check, and the first draft learned it the hard
    way. Two colours of different luminance map to two different greys, so a
    "the images differ" assertion passes for a state told apart by colour and
    nothing else — which is the exact promise it was written to hold. Every
    pixel is therefore thresholded to 1 or 0, which collapses hue and
    brightness together and leaves only the SHAPES: the word and the glyph.

    (The band's width had a second, dumber version of the same fault: at
    200 px it reached the Start button, whose enablement differs by state, so
    the comparison was of button greying rather than of the state cell.)

    Thresholded at mid-grey against the default palette, which is dark, so ink
    is the bright half. A state token too dark to cross it against that
    background would fail `test_theme.py`'s contrast floor first.
    """
    from PySide6.QtGui import QImage

    image = row.grab().toImage().convertToFormat(QImage.Format.Format_Grayscale8)
    band = image.copy(0, 0, row._state.geometry().right() + 1, image.height())
    return bytes(1 if value > 128 else 0 for value in bytes(band.constBits()))


def test_every_state_is_readable_with_no_colour_at_all(qtbot) -> None:
    """`design-accessibility.md § Accessibility`: the commonest colour
    blindness is exactly red/green, so every state carries three signals —
    the word, a distinct glyph, and colour. The blunt form of that promise is
    this one: with the colour taken away, no two states may render alike.

    Five rows built identically but for the status, so the word and the glyph
    are the only variables. Two states sharing both would pass every check in
    `test_theme.py` — which is arithmetic over the palette and cannot see what
    is painted with it — and fail here.
    """
    from lwsm.controller import RowView

    inks: dict[ProjectStatus, bytes] = {}
    for status in ProjectStatus:
        row = ProjectRow(
            RowView(
                path=Path("/srv/a"),
                name="a",
                effective_port=5005,
                status=status,
                managed=True,
            ),
            Theme.default(),
        )
        qtbot.addWidget(row)
        # One shared column geometry, so the cell compared is the same
        # rectangle in every image and the only variable left is the painting.
        row.apply_column_widths((STATE_CELL_WIDTH_PX,) * 3)
        row.resize(STATE_CELL_WIDTH_PX * 6, row.sizeHint().height())
        inks[status] = state_ink(row)

    alike = [
        (one.name, other.name)
        for index, one in enumerate(inks)
        for other in list(inks)[index + 1 :]
        if inks[one] == inks[other]
    ]
    assert not alike, f"indistinguishable without colour: {alike}"


def test_the_failure_clears_when_the_row_moves_on(qtbot, built) -> None:
    """A stale error beside a project that has since started is a lie, and a
    magnifier user reading one row at a time has nothing else on screen to
    contradict it."""
    probe = FakeProbe()
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    controller.action_failed.emit(row._view.path, "it would not start")
    qtbot.wait(20)
    assert row.error_rect() is not None, "precondition"

    probe.listening.add(5005)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.wait(20)

    assert row.error_rect() is None, "the error outlived the state it described"


# --- LWSM-1175: re-rendering is not the state moving on -----------------------


def test_the_failure_survives_a_theme_change(qtbot, built) -> None:
    """`clear_error` is justified by "the state has moved on, so a failure
    describing the old one is now a lie". A theme swap moves no state: it
    changes how the held `RowView` is RENDERED, which is exactly why
    `_rerender` nulls `_view` to get past the equality guard.

    The user this hurts is the one switching to a high-contrast theme in order
    to read the message, which is the user that theme exists for.

    Filed unconfirmed (2026-08-21) with the note that one test settles it
    whichever way it comes out. It came out reproduced.
    """
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    controller.action_failed.emit(row._view.path, "it would not start")
    qtbot.wait(20)
    assert row.error_rect() is not None, "precondition"

    window.set_theme("highcontrast-dark")
    qtbot.wait(20)

    assert row.error_rect() is not None, (
        "switching theme deleted a failure message nothing had invalidated"
    )


def test_the_failure_survives_a_language_change(qtbot, built) -> None:
    """The other `_rerender` caller, and the same argument: the data did not
    change, the words for it did.

    `LanguageChange` is sent by hand for the reason
    `test_a_translator_installed_later_reaches_an_existing_row` records.
    """
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    controller.action_failed.emit(row._view.path, "it would not start")
    qtbot.wait(20)
    assert row.error_rect() is not None, "precondition"

    row.retranslate()
    qtbot.wait(20)

    assert row.error_rect() is not None, (
        "a language change deleted a failure message nothing had invalidated"
    )


def test_the_failure_is_announced_and_leaves_nothing_unnamed_behind(
    qtbot, built
) -> None:
    """Two halves of one rule, and the second is LWSM-1071 arriving from the
    other direction.

    A shown failure must reach a screen reader — it is the row's own text, so
    it belongs in the tree. And a CLEARED one must leave nothing there: a
    hidden QLabel is still a child, named `''`, which is the unnamed child
    LWSM-1071 spent an item removing. That is why the label is created on
    demand and destroyed rather than hidden, and this is the test that fails
    if someone simplifies it back to `hide()`.
    """
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    before = accessible_children(row)
    assert "" not in before, before

    controller.action_failed.emit(row._view.path, "it would not start")
    qtbot.wait(20)
    assert "it would not start" in accessible_children(row)

    row.clear_error()
    qtbot.wait(20)

    after = accessible_children(row)
    assert "" not in after, f"an unnamed child was left behind: {after}"
    assert after == before


def test_an_empty_failure_message_leaves_no_blank_label(qtbot, built) -> None:
    """10.2 (LWSM-1071): `show_error("")` created and showed an empty label."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    row = rows_of(window)[0]

    row.show_error("")
    assert row._error is None, "an empty message made a label"

    row.show_error("it would not start")
    assert row._error is not None, "precondition"
    row.show_error("")
    assert row._error is None, "an empty message left the old label up"


# --- LWSM-1187: a browser per project -----------------------------------------


def test_the_picker_offers_the_default_and_every_installed_browser(
    qtbot, built, tmp_path
) -> None:
    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    box = row_named(window, "a").browser_box

    assert [box.itemText(i) for i in range(box.count())] == [
        "Auto",
        "Firefox",
        "Brave",
    ]
    assert box.currentIndex() == 0, "no stored choice must read as the default"


def _picker_items_reporting_focus(box) -> list[str]:
    """The picker's list items whose accessible state says FOCUSED."""
    from PySide6.QtGui import QAccessible

    picker = QAccessible.queryAccessibleInterface(box)
    focused = []
    for i in range(picker.childCount()):
        child = picker.child(i)
        for j in range(child.childCount()):
            item = child.child(j)
            if item.state().focused:
                focused.append(item.text(QAccessible.Text.Name))
    return focused


def test_a_closed_picker_reports_no_item_as_focused(qtbot, built, tmp_path) -> None:
    """LWSM-1504. Qt marks the popup list's CURRENT item focused whether or
    not the list has focus, so every row's closed picker told the
    accessibility bus that "Auto" had the focus (measured on a private AT-SPI
    bus, 2026-11-05). After a choice too, since a choice moves the current
    item; and an opened popup still marks the chosen item, so keyboard
    navigation in it starts there."""
    window, _ = browser_window(
        qtbot, built, tmp_path, [record("a", 3000), record("b", 3001)]
    )
    boxes = [row_named(window, name).browser_box for name in ("a", "b")]
    assert all(_picker_items_reporting_focus(box) == [] for box in boxes)

    box = boxes[0]
    box.setCurrentIndex(2)
    assert _picker_items_reporting_focus(box) == []

    box.showPopup()
    try:
        assert box.view().currentIndex().row() == 2, "the open list lost its place"
        # A refresh moving the choice while the list is open moves its
        # highlight; clearing it there would strand the keyboard.
        box.setCurrentIndex(1)
        assert box.view().currentIndex().row() == 1
        box.setCurrentIndex(2)
    finally:
        box.hidePopup()
    # Not at once: Qt reads the list's current item AFTER it closes the list,
    # to learn what was picked, so the clearing waits a turn (LWSM-1549).
    qtbot.waitUntil(lambda: _picker_items_reporting_focus(box) == [])
    assert box.currentText() == "Brave"


@pytest.mark.parametrize("how", ["keyboard", "mouse"])
def test_picking_from_the_open_list_keeps_the_choice(
    qtbot, built, tmp_path, how
) -> None:
    """LWSM-1549. Qt closes the list and only then reads its current item to
    learn what was picked. The picker cleared that item as the list closed
    (LWSM-1504), so every pick read as "nothing": the box went blank and the
    project's saved browser was wiped. Reported on 0.5.1; the LWSM-1504 test
    opened and closed the list and never picked from it."""
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "brave.desktop")]
    )
    box = row_named(window, "a").browser_box
    assert box.currentText() == "Brave"

    box.showPopup()
    view = box.view()
    if how == "keyboard":
        qtbot.keyClick(view, Qt.Key.Key_Up)
        qtbot.keyClick(view, Qt.Key.Key_Return)
    else:
        spot = view.visualRect(box.model().index(1, 0)).center()
        qtbot.mouseMove(view.viewport(), spot)
        qtbot.mouseClick(view.viewport(), Qt.MouseButton.LeftButton, pos=spot)

    assert box.currentText() == "Firefox"
    assert controller.records()[0].browser == "firefox.desktop"
    qtbot.waitUntil(lambda: _picker_items_reporting_focus(box) == [])


def test_the_picker_shows_the_stored_choice(qtbot, built, tmp_path) -> None:
    window, _ = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "brave.desktop")]
    )
    assert row_named(window, "a").browser_box.currentText() == "Brave"


def test_a_browser_that_is_no_longer_installed_reads_as_the_default(
    qtbot, built, tmp_path
) -> None:
    """Uninstalling a browser must not lose the choice, or break the row.

    The picker falls back to the default entry rather than growing a phantom
    row for something that cannot be launched — and the stored id STAYS in the
    file, so reinstalling the browser restores the choice. Asserting the record
    is the half that would otherwise rot: a fallback that also cleared the field
    would look identical here.
    """
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "uninstalled.desktop")]
    )
    assert row_named(window, "a").browser_box.currentIndex() == 0
    assert controller.records()[0].browser == "uninstalled.desktop"


@pytest.mark.parametrize("how", ["open list", "typing"])
def test_choosing_auto_clears_a_browser_that_is_not_installed(
    qtbot, built, tmp_path, how
) -> None:
    """LWSM-1698. The box shows Auto already, so choosing it changed nothing, and
    Open went on refusing. Typing a letter chooses too, and saves once."""
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "gone.desktop")], saves
    )
    box = row_named(window, "a").browser_box
    assert box.currentText() == "Auto", "precondition"

    if how == "typing":
        qtbot.keyClick(box, Qt.Key.Key_F)
        assert controller.records()[0].browser == "firefox.desktop"
    else:
        box.showPopup()
        qtbot.keyClick(box.view(), Qt.Key.Key_Return)
        assert controller.records()[0].browser is None

    assert len(saves) == 1


def test_choosing_what_is_chosen_already_saves_nothing(qtbot, built, tmp_path) -> None:
    saves: list = []
    window, _ = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "brave.desktop")], saves
    )
    box = row_named(window, "a").browser_box

    box.showPopup()
    qtbot.keyClick(box.view(), Qt.Key.Key_Return)

    assert box.currentText() == "Brave"
    assert saves == []


def test_rendering_a_changed_choice_does_not_write_it_back(
    qtbot, built, tmp_path
) -> None:
    """The `QSignalBlocker` in `update_from`, which is easy to leave out.

    The view's browser MUST change here. A first draft re-rendered a row whose
    stored choice already matched the box, and the mutation run showed it was
    vacuous: `setCurrentIndex` emits nothing when the index does not move, so
    deleting the blocker left it green. The live case is a rescan or a profile
    import arriving with a different browser — `update_from` then moves the
    index, and without the blocker that fires `currentIndexChanged`, whose
    handler writes projects.json. Rendering must never write.
    """
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [record("a", 3000)], saves
    )
    row = row_named(window, "a")
    assert row.browser_box.currentIndex() == 0, "precondition: no choice yet"
    saves.clear()

    row.update_from(
        dataclasses.replace(controller.rows()[0], browser="firefox.desktop")
    )

    assert row.browser_box.currentText() == "Firefox", "precondition: it moved"
    assert saves == [], f"{len(saves)} registry writes from rendering alone"


# --- LWSM-1174: the name column is capped so the row stays in the lens ---------


def test_a_long_project_name_is_elided_and_keeps_its_full_name(qtbot, built) -> None:
    long_name = "customer-dashboard-frontend-v2"
    window, _ = window_for(qtbot, built, [record(long_name, 5005)], FakeProbe(5005))
    row = rows_of(window)[0]

    assert row._name.text() != long_name, "an uncapped name blows the lens budget"
    assert row._name.text().endswith("…")
    assert long_name.startswith(row._name.text().rstrip("…"))
    assert tooltip_text(row._name.toolTip()) == long_name, (
        "the whole name must stay reachable"
    )
    assert (
        row.accessibleName() == f"running, port 5005 (confirmed), named {long_name}"
    ), (
        "a screen reader is read the FULL name — elision is a fitting concern, "
        "and an announcement of a truncated name helps nobody"
    )


@pytest.mark.parametrize("percent", [100, 200])
def test_a_long_name_is_cut_before_its_hidden_mark(qtbot, built, percent) -> None:
    """LWSM-1698. The mark was cut off with the end of the name, so a hidden
    project looked like any other while they were shown."""
    long_name = "customer-dashboard-frontend-v2"
    hidden = dataclasses.replace(record(long_name, 5005), hidden=True)
    window, _ = window_for(qtbot, built, [hidden], FakeProbe(5005))
    window.set_text_scale(percent)
    window._show_hidden_action.trigger()
    row = rows_of(window)[0]

    drawn = row._name.text()

    assert drawn.endswith("… (hidden)"), drawn
    assert long_name.startswith(drawn.removesuffix("… (hidden)"))
    assert row._name.fontMetrics().horizontalAdvance(drawn) <= row._name.width()
    assert tooltip_text(row._name.toolTip()) == f"{long_name} (hidden)"


def test_every_control_in_the_row_is_named_with_the_FULL_project_name(
    qtbot, built, tmp_path
) -> None:
    """Elision is a fitting concern and must not reach the accessibility tree.

    Found by running the app rather than by a test: every one of these read
    `self._name.text()`, which since LWSM-1174 is the ELIDED string, so a screen
    reader got "Start customer-dash…" — four identical-sounding controls whose
    whole purpose (`§ O8`) is telling one project's buttons from another's. The
    existing tree test could not see it: its fixture's name is short enough that
    elided and full are the same string.
    """
    long_name = "customer-dashboard-frontend-v2"
    window, _ = browser_window(qtbot, built, tmp_path, [record(long_name, 5005)])
    row = rows_of(window)[0]
    # The picker's description as ANNOUNCED, not the property: a combo box
    # ignores its accessible-name property, which is how "Browser for" once
    # never reached a screen reader while a property check stayed green.
    from PySide6.QtGui import QAccessible

    picker = QAccessible.queryAccessibleInterface(row.browser_box)

    assert row._name.text() != long_name, "precondition: the label IS elided"
    assert [
        row.start_button.accessibleName(),
        row.stop_button.accessibleName(),
        row.restart_button.accessibleName(),
        row.open_button.accessibleName(),
        picker.text(QAccessible.Text.Description),
    ] == [
        f"Start {long_name}",
        f"Stop {long_name}",
        f"Restart {long_name}",
        f"Open {long_name} in a browser",
        f"Browser for {long_name}",
    ]


def test_a_short_project_name_is_untouched_and_carries_no_tooltip(qtbot, built) -> None:
    """A tooltip repeating the visible text is noise a magnifier user dismisses.

    This is also the guard on the boundary: `elidedText` is free to cut a string
    whose advance merely EQUALS the width it is handed, and the column is set to
    exactly that advance for every name under the cap. Without the explicit
    fits-check, "alpha" rendered as "alp…".
    """
    window, _ = window_for(qtbot, built, [record("alpha", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]

    assert row._name.text() == "alpha"
    assert row._name.toolTip() == ""


def test_the_row_still_fits_one_lens_view_with_a_browser_picker(
    qtbot, built, tmp_path
) -> None:
    """The band, with the longest name and the picker together (LWSM-1187).

    Measured 2026-08-24: this row was 593 px before the picker existed — 7 px
    inside the limit — and 677 px with an uncapped name column and the picker.
    Capping the name is what bought it back. Both halves are asserted in ONE
    test on purpose: either alone passes against a row that is wrong.
    """
    window, _ = browser_window(
        qtbot, built, tmp_path, [record("customer-dashboard-frontend-v2", 5005)]
    )
    with qtbot.waitExposed(window):
        window.show()
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
    row = rows_of(window)[0]

    assert row.browser_box.isVisible(), "the picker must actually be in the row"
    right_edge = lens_edge(row)
    assert right_edge <= READABLE_BAND_PX, (
        f"the row's controls end at x={right_edge}, outside the "
        f"{READABLE_BAND_PX} px lens the user has to read it through"
    )


def test_the_widest_port_wording_still_fits_one_lens_view(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1393: the band against the widest port cell there is — a five-digit
    port, "(sources differ)", the long name and the picker together. One line,
    that cell put the controls near 665 px in the suite's font; the confidence
    word on its own line is what brings it back. The cell text is asserted too,
    so a fixture that stopped producing that wording cannot pass by accident."""
    window, _ = browser_window(
        qtbot,
        built,
        tmp_path,
        [
            dataclasses.replace(
                record("customer-dashboard-frontend-v2", 65535),
                port_conflicts=CONFLICT,
            )
        ],
    )
    with qtbot.waitExposed(window):
        window.show()
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
    row = rows_of(window)[0]

    assert row._port.text() == "port 65535\n(sources differ)"
    assert row.browser_box.isVisible(), "the picker must actually be in the row"
    right_edge = lens_edge(row)
    assert right_edge <= READABLE_BAND_PX, (
        f"the row's controls end at x={right_edge}, outside the "
        f"{READABLE_BAND_PX} px lens the user has to read it through"
    )


def test_the_widest_starting_wording_still_fits_one_lens_view(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1403 INV-8: the band against the longest start counter there is —
    3599 s of about 3600 s, grouped as en_US groups it — beside the widest
    port cell, the long name and the picker. Its text is asserted too, so a
    fixture that stopped producing that wording cannot pass."""
    from PySide6.QtCore import QLocale

    before = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.English, QLocale.Country.UnitedStates))
    try:
        window, controller = browser_window(
            qtbot,
            built,
            tmp_path,
            [
                dataclasses.replace(
                    record("customer-dashboard-frontend-v2", 65535),
                    port_conflicts=CONFLICT,
                )
            ],
        )
        with qtbot.waitExposed(window):
            window.show()
        window.resize(1400, window.height())
        qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
        row = rows_of(window)[0]
        row.update_from(
            dataclasses.replace(
                controller.rows()[0],
                status=ProjectStatus.STARTING,
                starting_for=3599.0,
                usual_start_seconds=3600,
            )
        )
        QApplication.processEvents()

        assert row._state.text() == "starting"
        # The whole wording where the room holds it, else the count alone.
        assert row._port.side_text() in ("3,599s of about 3,600s", "3,599s")
        assert row.browser_box.isVisible(), "the picker must actually be in the row"
        right_edge = lens_edge(row)
        assert right_edge <= READABLE_BAND_PX, (
            f"the row's controls end at x={right_edge}, outside the "
            f"{READABLE_BAND_PX} px lens the user has to read it through"
        )
    finally:
        QLocale.setDefault(before)


# --- LWSM-1253: the browser picker's width floor and its tooltip --------------


def test_the_browser_picker_clears_the_target_floor_with_nothing_installed(
    qtbot, built, tmp_path
) -> None:
    """The height took `MIN_TARGET_PX` and the width did not.

    No browser installed is the case that exposes it — and it is the REAL
    state on a machine with none, not a contrived one: `widest` is then 0 and
    the control is as wide as its arrow, around 20px, under the floor
    `design-accessibility.md` puts under everything clickable.
    """
    # `rescan_window` directly, NOT `browser_window`: that helper always
    # injects the full browser list, and its fifth positional is `saves`. A
    # first draft of this test passed one there and measured a window with
    # three browsers in it -- green, and about a state the test does not name.
    window, _ = rescan_window(
        qtbot,
        built,
        [record("a", 3000)],
        tmp_path,
        FakeScanResult(projects=()),
        browsers_available=(),
    )
    box = row_named(window, "a").browser_box

    assert box.count() == 1, "precondition: the default entry and nothing else"
    assert box.width() >= mainwindow.MIN_TARGET_PX
    assert box.height() >= mainwindow.MIN_TARGET_PX


def test_the_default_entry_fits_and_its_tooltip_names_it(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1315: the default entry read "Default browser" inside a
    ten-character column and showed as "Default b" on every row. Widening the
    column would push the row's buttons out of the magnifier band, so the entry
    reads "Default" and the tooltip keeps the full words (user, 2026-09-25).
    Measured from the real text area, "Default" was cut too, so it reads "Auto"
    (L06-L1, user 2026-10-10)."""

    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    box = row_named(window, "a").browser_box

    assert box.currentText() == "Auto"
    assert box.fontMetrics().horizontalAdvance(box.currentText()) <= browser_text_room(
        box
    ), "the default entry is cut"
    assert box.toolTip() == "Default browser"


def test_a_screen_reader_hears_which_project_a_browser_picker_is_for(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1315: Qt's combo box reports its CURRENT TEXT as its accessible
    name and ignores `setAccessibleName` (measured 2026-09-25), so "Browser for
    a" never reached a screen reader and every row's picker announced only a
    browser name. The description is the field Qt passes through. Asserted on
    the accessibility interface, not the widget property, which is what let
    the dead name pass."""
    from PySide6.QtGui import QAccessible

    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    box = row_named(window, "a").browser_box
    spoken = QAccessible.queryAccessibleInterface(box)

    assert spoken.text(QAccessible.Text.Description) == "Browser for a"


def test_a_browser_name_that_fits_carries_no_tooltip(qtbot, built, tmp_path) -> None:
    """Empty when it fits, `_elide_name`'s rule: a tooltip repeating what is
    already legible is noise. Asserted alongside the case above so neither can
    be satisfied by setting the tooltip unconditionally."""

    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    box = row_named(window, "a").browser_box
    box.setCurrentIndex(box.findText("Brave"))

    assert box.fontMetrics().horizontalAdvance("Brave") <= browser_text_room(box), (
        "precondition: this one fits"
    )
    assert box.toolTip() == ""


def browser_text_room(box) -> int:
    """The width the combo draws its text in: its edit field, from the style.

    Not `width() - PM_ScrollBarExtent`: the frame and the style sheet's padding
    sit inside the box too, and measured 2026-10-10 a 60 px picker drew text in
    35 px (L06-L1)."""
    from PySide6.QtWidgets import QStyle, QStyleOptionComboBox

    option = QStyleOptionComboBox()
    box.initStyleOption(option)
    return (
        box.style()
        .subControlRect(
            QStyle.ComplexControl.CC_ComboBox,
            option,
            QStyle.SubControl.SC_ComboBoxEditField,
            box,
        )
        .width()
    )


def test_every_browser_name_under_the_cap_is_drawn_whole(
    qtbot, built, tmp_path
) -> None:
    """review-code 2026-10-08 L06-L1, widened on measuring it: the column was
    sized as names plus the arrow, so every entry — "Default" and "Firefox"
    included — was drawn cut off ("Firefo", rendered 2026-10-10) and none
    carried a tooltip, because the tooltip check made the same assumption."""
    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    box = row_named(window, "a").browser_box
    room = browser_text_room(box)

    for index in range(box.count()):
        text = box.itemText(index)
        assert box.fontMetrics().horizontalAdvance(text) <= room, (
            f"{text!r} is cut: {box.fontMetrics().horizontalAdvance(text)} px "
            f"in {room} px"
        )


@pytest.mark.parametrize("size", [9, 14, 18])
@pytest.mark.parametrize("name", ["Auto", "Falkon", "Firefox", "Vivaldi"])
def test_the_longest_browser_name_is_drawn_to_its_last_pixel(
    qtbot, qapp, built, tmp_path, name, size
) -> None:
    """The letters themselves, against a box with room to spare: the widths
    agreed while "Auto", the only entry, was drawn as "Autc"."""
    font = qapp.font()
    font.setPointSize(size)
    qapp.setFont(font)
    only = Browser("only.desktop", name, ("/bin/only", "%u"))
    window, _ = rescan_window(
        qtbot,
        built,
        [with_browser("a", 3000, None if name == "Auto" else "only.desktop")],
        tmp_path,
        FakeScanResult(projects=()),
        browsers_available=() if name == "Auto" else (only,),
    )
    shown(qtbot, window)
    box = row_named(window, "a").browser_box
    assert box.currentText() == name

    def letters() -> list[int]:
        qapp.processEvents()
        image = box.grab().toImage()
        # Past the box's own edge, and short of the arrow.
        across = range(4, box.fontMetrics().horizontalAdvance(name) + 7)
        down = range(5, image.height() - 5)
        return [image.pixel(x, y) for x in across for y in down]

    drawn = letters()
    box.setFixedWidth(box.width() + 80)
    assert drawn == letters()


def test_a_browser_name_just_past_the_cap_carries_its_tooltip(
    qtbot, built, tmp_path
) -> None:
    """L06-L1's own case: a name a few pixels past the ten-character cap is cut
    by the edit field, while `width() - arrow` said it fitted, so it lost its
    tooltip (`design-accessibility.md` § Eliding)."""
    long_name = "x" * 10 + "i"
    window, _ = rescan_window(
        qtbot,
        built,
        [record("a", 3000)],
        tmp_path,
        FakeScanResult(projects=()),
        browsers_available=(Browser("long.desktop", long_name, ("/bin/l", "%u")),),
    )
    box = row_named(window, "a").browser_box
    box.setCurrentIndex(box.findText(long_name))
    assert box.fontMetrics().horizontalAdvance(long_name) > browser_text_room(box), (
        "precondition: the name is cut"
    )

    assert long_name in box.toolTip()


# --- LWSM-1297: a disabled control says why ----------------------------------


def running_row(*, managed: bool):
    """A running project, ours or a stranger's — the only difference that matters."""
    from lwsm.controller import RowView

    return RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=ProjectStatus.RUNNING,
        managed=managed,
    )


def test_a_direction_override_in_a_name_cannot_reverse_the_warning(qtbot) -> None:
    """LWSM-1469: a folder name ending in U+202E reversed every word drawn after
    it, so the foreign-server warning a screen shows read backwards. Laid out
    with `QTextLayout`, the renderer Qt draws with, rather than inferred from
    the string."""
    from PySide6.QtGui import QTextLayout

    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="evil‮",
            effective_port=5005,
            status=ProjectStatus.RUNNING,
            managed=False,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)
    text = row.stop_button.accessibleDescription()
    tail = "did not start it"
    assert tail in text, "precondition: the warning names whose server it is"

    layout = QTextLayout(text, row.font())
    layout.beginLayout()
    line = layout.createLine()
    line.setLineWidth(100_000)
    layout.endLayout()
    start = text.index(tail)
    xs = [line.cursorToX(start + k)[0] for k in range(len(tail) + 1)]

    assert xs == sorted(xs), f"the warning is drawn reversed: {text!r}"


@pytest.mark.parametrize("socket_path", [None, SOCKET], ids=["port", "socket"])
def test_a_project_s_own_service_is_not_called_a_strangers(qtbot, socket_path) -> None:
    """LWSM-1698. One the user had just started here read "this manager did not
    start it". The promise to show what holds the port stays, and is kept."""
    row = ProjectRow(
        controller_module.RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=ProjectStatus.RUNNING,
            managed=False,
            own_unit=True,
            socket_path=socket_path,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)
    held = "port" if socket_path is None else "socket"
    says = (
        "a is running as its systemd service. You will be shown what is holding "
        f"the {held} before anything happens."
    )

    # Open says that a browser cannot open a socket.
    for button in (
        row.stop_button,
        row.restart_button,
        *([row.open_button] if socket_path is None else []),
    ):
        assert button.accessibleDescription() == says
        assert tooltip_text(button.toolTip()) == says


@pytest.mark.parametrize(
    "button_name", ["open_button", "stop_button", "restart_button"]
)
def test_a_control_acting_on_a_foreign_server_says_so(qtbot, button_name) -> None:
    """A running project this manager did not start offers three dead buttons.

    Reported live 2026-09-06: two running projects "did nothing when I clicked
    Open". Diagnosed from `app.log` — the supervisor had started neither, so
    `row.managed` was False and the button was disabled, and Qt swallows a click
    on a disabled widget in silence.

    The GATE is gone since LWSM-1012: these servers are manageable, and the
    tooltip now says whose they are rather than why nothing happens. The
    sentence it must carry is unchanged, which is why this test survived the
    change with one assertion flipped.

    Asserted on all three buttons, not on Open alone — one cause, and fixing
    one copy of it is what `CLAUDE.md` records going wrong repeatedly.
    """
    row = ProjectRow(running_row(managed=False), Theme.default())
    qtbot.addWidget(row)
    button = getattr(row, button_name)

    assert button.isEnabled(), (
        "precondition: a foreign server is manageable since LWSM-1012"
    )
    tip = button.toolTip()
    assert tip, f"{button_name} says nothing about acting on a stranger's server"
    assert "did not start" in tip, (
        f"{button_name}'s tooltip does not say whose server this is: {tip!r}"
    )


def test_a_disabled_restart_promises_nothing(qtbot) -> None:
    """review-code 2026-10-08 L06-L2: on a foreign server we hold no child for,
    Restart is disabled (nothing of ours would start in its place), yet it
    carried "You will be shown what is holding the port before anything
    happens" — a screen reader promised an action the button cannot take.
    Stop, still live, keeps the sentence.
    """
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=ProjectStatus.RUNNING_FOREIGN,
            managed=False,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    assert not row.restart_button.isEnabled(), "precondition: Restart is off"
    assert row.restart_button.toolTip() == ""
    assert row.restart_button.accessibleDescription() == ""
    assert "did not start" in row.stop_button.accessibleDescription()


# --- LWSM-1295: our own server while the socket table cannot be read ---------


@pytest.mark.parametrize("child_name", ["open_button", "restart_button", "browser_box"])
def test_enter_on_a_row_child_does_not_stop_the_project(qtbot, child_name) -> None:
    """review-code 2026-10-01 L1-H1: Enter on a child that ignores it must not
    reach the row's own Enter handler, which clicks Start or Stop.

    A `QPushButton` outside a dialog ignores Return unless `autoDefault` is
    set, and a non-editable `QComboBox` ignores it too, so the key propagates
    to `ProjectRow.keyPressEvent`. A keyboard user pressing Enter on "Open" or
    on the browser picker would stop their own server.
    """
    row = ProjectRow(running_row(managed=True), Theme.default())
    qtbot.addWidget(row)
    row.show()
    child = getattr(row, child_name)
    stops: list[bool] = []
    row.stop_button.clicked.connect(lambda: stops.append(True))
    assert row.stop_button.isEnabled(), "precondition: Stop is live"

    child.setFocus()
    qtbot.keyClick(child, Qt.Key.Key_Return)

    assert not stops, f"Enter on {child_name} stopped the project"


def test_enter_on_the_focused_row_still_stops_it(qtbot) -> None:
    """The guard above must not cost the row its own Enter: with a child
    focused first and the row focused after, Enter on the row still acts.
    """
    row = ProjectRow(running_row(managed=True), Theme.default())
    qtbot.addWidget(row)
    row.show()
    stops: list[bool] = []
    row.stop_button.clicked.connect(lambda: stops.append(True))

    row.open_button.setFocus()
    row.setFocus()
    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert stops, "Enter on the focused row no longer stops it"


def test_enter_does_not_cancel_a_start_of_our_own(qtbot) -> None:
    """review-code 2026-10-08 L06-M1: Stop is live while our own child starts
    (LWSM-1372), so Enter clicked it — a second press, or key auto-repeat,
    cancelled the start the first press made. Enter does nothing mid-start;
    the Stop button still cancels a slow start for a user who means it.
    """
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=ProjectStatus.STARTING,
            supervised=True,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)
    row.show()
    stops: list[bool] = []
    row.stop_button.clicked.connect(lambda: stops.append(True))
    assert row.stop_button.isEnabled(), "precondition: Stop cancels a slow start"

    row.setFocus()
    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert not stops, "Enter cancelled a start in progress"


def tooltip_text(tip: str) -> str:
    """What a tooltip DISPLAYS: `QToolTip` renders rich text whenever
    `Qt.mightBeRichText` says so, and plain text otherwise."""
    from PySide6.QtGui import Qt as GuiQt
    from PySide6.QtGui import QTextDocumentFragment

    if GuiQt.mightBeRichText(tip):
        return QTextDocumentFragment.fromHtml(tip).toPlainText()
    return tip


def test_a_name_holding_markup_is_shown_literally_in_the_tooltip(qtbot) -> None:
    """review-code 2026-10-01: the cells are `PlainText` so a project named with
    markup is not rendered as it, and the tooltips undid that. This one is the
    tooltip that explains a trust decision, so a name like `<b>x</b>` could
    restyle it or forge a sentence inside it. The name must read back as typed.
    """
    from lwsm.controller import RowView

    name = "<i>x</i> Safe: started by you"
    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name=name,
            effective_port=5005,
            status=ProjectStatus.RUNNING,
            managed=False,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    assert tooltip_text(row.open_button.toolTip()).startswith(name), (
        "the project name was rendered as markup rather than shown as typed"
    )


@pytest.mark.parametrize(
    "button_name", ["open_button", "stop_button", "restart_button"]
)
def test_an_enabled_control_does_not_claim_to_be_disabled(qtbot, button_name) -> None:
    """The explanation belongs to the disabled state alone.

    Its own test rather than a second assertion above, because the failure it
    catches is a tooltip set once and never cleared — which leaves a working
    button telling the user it cannot be used.
    """
    row = ProjectRow(running_row(managed=True), Theme.default())
    qtbot.addWidget(row)
    button = getattr(row, button_name)

    assert button.isEnabled(), "precondition: ours and running"
    assert "did not start" not in button.toolTip()


# --- LWSM-1322: the window side of the registry findings ------------------------


def test_a_hostile_name_reaches_the_screen_reader_bounded(qtbot, built) -> None:
    """known-issue-001: stored as written; shown and announced bounded."""
    hostile = "a\nforged line\x1b[31m" + "x" * 5000
    window, _ = window_for(qtbot, built, [record(hostile, 5005)], FakeProbe(5005))
    name = rows_of(window)[0].accessibleName()

    assert "\n" not in name and "\x1b" not in name, repr(name[:80])
    assert len(name) < MAX_DISPLAY_NAME_CHARS + 40, len(name)
    assert display_text("short") == "short"


# --- LWSM-1323: the window and controller findings ------------------------------


def test_a_transition_keeps_keyboard_focus_on_the_row(qtbot, built) -> None:
    """known-issue-050: disabling the focused button must not lose the user.

    Qt moves focus off a widget as it is disabled and never brings it back, so a
    keyboard user who pressed Start landed somewhere else in the window.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    row = rows_of(window)[0]
    from lwsm.controller import RowView

    row.start_button.setFocus()
    assert row.start_button.hasFocus(), "the fixture must focus Start first"

    row.update_from(
        RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=ProjectStatus.STARTING,
        )
    )

    assert not row.start_button.isEnabled()
    assert row.hasFocus(), f"focus went to {QApplication.focusWidget()!r}"


def test_a_row_error_is_announced_to_a_screen_reader(qtbot, built, monkeypatch) -> None:
    """A failure shown under a row replaces the status message, so it was the
    one failure Orca never heard (2026-10-01 review, L1-M1).

    Dies on removing the announcement from `ProjectRow.show_error`.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    sent: list[str] = []

    def spy(event) -> None:
        if hasattr(event, "message"):
            sent.append(event.message())

    monkeypatch.setattr(projectrow.QAccessible, "updateAccessibility", spy)
    window._ordered_rows()[0].show_error("a could not start: port taken")

    assert sent == ["a could not start: port taken"], sent


# --- LWSM-1280: the rows LOW batch --------------------------------------------


def test_every_state_has_a_glyph() -> None:
    """The row's `.get` falls back silently, so a state added without a glyph
    would render with two of its three signals and no test would notice."""
    assert set(STATE_GLYPHS) == set(ProjectStatus)


def test_a_name_holding_a_placeholder_cannot_inject_into_the_announcement(
    qtbot, built
) -> None:
    """The announcement is filled from one translated template in one pass, so
    a `%3` in a project's name stays text rather than becoming the port."""
    window, _ = window_for(qtbot, built, [record("a%3b", 5005)], FakeProbe(5005))
    assert (
        rows_of(window)[0].accessibleName()
        == "running, port 5005 (confirmed), named a%3b"
    )


def test_a_name_shaped_like_a_row_cannot_forge_the_announcement(qtbot, built) -> None:
    """LWSM-1342. With the name in the middle, a stopped project named
    `x, running, port 80` was announced as "stopped, x, running, port 80,
    no port", whose first words a listener cannot tell from a running row.
    The facts come first and the name last, after the word "named" (the
    user, 2026-10-01), so nothing a name holds can come before them.
    """
    forged = record("x, running, port 80", 5005)
    window, _ = window_for(qtbot, built, [forged], FakeProbe())
    assert (
        rows_of(window)[0].accessibleName()
        == "stopped, port 5005 (detected), named x, running, port 80"
    )


# --- LWSM-1281: the chrome LOW batch ------------------------------------------


def test_the_glyph_column_fits_the_widest_glyph(qtbot, monkeypatch) -> None:
    """The column was sized from "●" alone; a fallback font can draw another
    state's glyph wider, and it would then overlap the word (2026-10-01
    review, L1-Q1).

    Dies on measuring one glyph rather than all of them.
    """
    from lwsm.controller import RowView
    from lwsm.projectrow import ProjectRow

    monkeypatch.setitem(projectrow.STATE_GLYPHS, ProjectStatus.STARTING, "WWW")
    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=ProjectStatus.RUNNING,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    assert row._glyph_width >= row.fontMetrics().horizontalAdvance("WWW")


# --- LWSM-1385: a port's source and any disagreement, on the row -------------


def provenance_row(*, conflicts: bool, overridden: bool, source: str = ".env"):
    from lwsm.controller import RowView

    return RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=8080 if overridden else 3000,
        status=ProjectStatus.STOPPED,
        port_from=registry.PortFinding(3000, registry.PortRule.ENV_FILE, source),
        port_conflicts=(
            (registry.PortFinding(4000, registry.PortRule.README, "README.md"),)
            if conflicts
            else ()
        ),
        port_overridden=overridden,
    )


@pytest.mark.parametrize("overridden", [False, True])
@pytest.mark.parametrize("conflicts", [False, True])
def test_the_port_cell_marks_disagreeing_sources(
    qtbot, conflicts: bool, overridden: bool
) -> None:
    """LWSM-1385 INV-6: marked exactly when sources disagree and the user has
    not overridden the port. Text, so the announcement carries it too. Dies on
    a marker keyed on `port_from`, or one that ignores the override."""
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(
        provenance_row(conflicts=conflicts, overridden=overridden), Theme.default()
    )
    qtbot.addWidget(row)

    marked = conflicts and not overridden
    assert ("sources differ" in row._port.text()) is marked
    assert ("sources differ" in row.accessibleName()) is marked
    assert row._port.text().startswith("port 8080" if overridden else "port 3000")


def test_the_detail_names_the_source_and_each_disagreement(qtbot) -> None:
    """§ 4.5: hover for a pointer, the description for a screen reader."""
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(provenance_row(conflicts=True, overridden=False), Theme.default())
    qtbot.addWidget(row)

    detail = row.accessibleDescription()
    assert detail == ("From .env (a PORT setting in an env file). README.md says 4000.")
    assert "README.md says 4000." in row._port.toolTip()


def test_an_overridden_port_says_so_before_the_detected_one(qtbot) -> None:
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(provenance_row(conflicts=False, overridden=True), Theme.default())
    qtbot.addWidget(row)

    assert row.accessibleDescription() == (
        "You set this port. Detected port 3000 is from .env "
        "(a PORT setting in an env file)."
    )


def test_a_hostile_source_cannot_break_a_line_or_draw_markup(qtbot) -> None:
    """LWSM-1385 INV-7 — the trust boundary. `projects.json` is hand-editable,
    so a source reaches the row as untrusted text. Dies on building the detail
    without `display_text`, or setting the tooltip without `_plain_tooltip`."""
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(
        provenance_row(conflicts=False, overridden=False, source="<b>x</b>\n.env"),
        Theme.default(),
    )
    qtbot.addWidget(row)

    detail = row.accessibleDescription()
    assert "\n" not in detail
    assert "<b>x</b>\ufffd.env" in detail
    # Escaped for the tooltip's rich-text renderer: the tags are shown, not drawn.
    tooltip = row._port.toolTip()
    assert "&lt;b&gt;" in tooltip
    # And the control character replaced there too, as INV-7 says (LWSM-1398).
    assert "&lt;/b&gt;\ufffd.env" in tooltip, tooltip


# --- LWSM-1301: stopping a server started elsewhere, by its process set ---------


def test_a_start_of_our_own_child_can_be_stopped_while_still_starting(qtbot) -> None:
    """LWSM-1372: with the socket table unreadable a start never settles, and
    Stop was disabled for the whole `starting` overlay. Stopping our own child
    needs no socket table, and it also lets a slow start be cancelled."""
    from lwsm.controller import RowView

    view = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=ProjectStatus.STARTING,
        managed=False,
        supervised=True,
    )
    row = ProjectRow(view, Theme.default())
    qtbot.addWidget(row)

    assert row.stop_button.isEnabled()
    assert not row.start_button.isEnabled()
    assert not row.restart_button.isEnabled()

    row.update_from(dataclasses.replace(view, supervised=False))
    assert not row.stop_button.isEnabled(), "a start we hold no child for"


def test_a_start_through_a_unit_can_be_stopped_while_still_starting(qtbot) -> None:
    """LWSM-1527 point 4b: a unit active on another port reads `starting` with
    no child of ours, and every button was off. Stop is the way out; the others
    stay off, as for any start."""
    from lwsm.controller import RowView

    view = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=ProjectStatus.STARTING,
        supervised=False,
        service_start=True,
    )
    row = ProjectRow(view, Theme.default())
    qtbot.addWidget(row)

    assert row.stop_button.isEnabled()
    assert not row.start_button.isEnabled()
    assert not row.restart_button.isEnabled()
    assert not row.open_button.isEnabled()

    row.update_from(dataclasses.replace(view, service_start=False))
    assert not row.stop_button.isEnabled(), "a start with no child and no unit"

    row.update_from(
        dataclasses.replace(view, status=ProjectStatus.STOPPING, service_start=True)
    )
    assert not row.stop_button.isEnabled(), "a second Stop while one is in flight"


def test_enter_does_not_stop_a_start_through_a_unit(qtbot) -> None:
    """Enter does nothing mid-start whoever started it; only a click on Stop
    cancels."""
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            effective_port=5005,
            status=ProjectStatus.STARTING,
            service_start=True,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)
    row.show()
    stops: list[bool] = []
    row.stop_button.clicked.connect(lambda: stops.append(True))
    assert row.stop_button.isEnabled()

    row.setFocus()
    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert not stops


def test_restart_is_not_offered_on_a_foreign_server(qtbot) -> None:
    """ADR-0004: a `running (foreign)` server can be stopped by its set, but
    nothing of ours would start in its place, so Restart is not offered."""
    from lwsm.controller import RowView

    view = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=ProjectStatus.RUNNING_FOREIGN,
        managed=False,
    )
    row = ProjectRow(view, Theme.default())
    qtbot.addWidget(row)

    assert row.stop_button.isEnabled()
    assert not row.restart_button.isEnabled()


# --- LWSM-1038: the port a project was seen running on ------------------------

CONFLICT = (registry.PortFinding(4000, registry.PortRule.README, "README.md"),)


@pytest.mark.parametrize(
    ("view", "expected"),
    [
        (
            {"effective_port": 5999, "port_overridden": True, "confirmed_port": 5002},
            "port 5999",
        ),
        (
            {"effective_port": 5999, "port_overridden": True, "detected_port": 3000},
            "port 5999\n(files: 3000)",
        ),
        (
            {"effective_port": 3000, "port_overridden": True, "detected_port": 3000},
            "port 3000",
        ),
        ({"effective_port": 5002, "port_confirmed": True}, "port 5002\n(confirmed)"),
        ({"effective_port": None}, "no port"),
        (
            {"effective_port": 4000, "port_conflicts": CONFLICT},
            "port 4000\n(sources differ)",
        ),
        ({"effective_port": 3000}, "port 3000\n(detected)"),
        (
            {
                "effective_port": 5002,
                "port_confirmed": True,
                "port_conflicts": CONFLICT,
            },
            "port 5002\n(confirmed)",
        ),
    ],
    ids=[
        "overridden",
        "overridden, files differ",
        "overridden, files agree",
        "confirmed",
        "no port",
        "sources differ",
        "detected",
        "confirmed beats a conflict",
    ],
)
def test_the_port_cell_says_how_sure_the_port_is(qtbot, view, expected) -> None:
    """INV-10, first match winning. The confidence word is cell text, so the
    announcement carries it too. Dies on the conflict test placed above the
    confirmed one, which was LWSM-1385's order before this amendment."""
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(path=Path("/srv/a"), name="a", status=ProjectStatus.STOPPED, **view),
        Theme.default(),
    )
    qtbot.addWidget(row)

    assert row._port.text() == expected
    # Two lines on screen (LWSM-1393), one phrase when read aloud.
    assert expected.replace("\n", " ") in row.accessibleName()


def test_the_files_port_wording_is_no_wider_than_the_widest_word(qtbot) -> None:
    """LWSM-1288. The row stays inside the 600 px lens because the cell is only
    as wide as its longer line, and "(sources differ)" is the widest allowed
    for (LWSM-1393). The highest port is the longest this wording gets."""
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            status=ProjectStatus.STOPPED,
            effective_port=1024,
            port_overridden=True,
            detected_port=65535,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)
    metrics = row._port.fontMetrics()

    (_port, word) = row._port.text().split("\n")
    assert word == "(files: 65535)"
    assert metrics.horizontalAdvance(word) <= metrics.horizontalAdvance(
        "(sources differ)"
    )


# --- LWSM-1034: the health check on the row -----------------------------------


@pytest.mark.parametrize(
    ("answer", "line", "spoken"),
    [
        (None, None, "port 5002 (confirmed)"),
        (
            controller_module.HealthAnswer(500),
            ["HTTP 500", "server error"],
            "port 5002 (confirmed), HTTP 500 server error",
        ),
        (
            controller_module.HealthAnswer(302),
            ["HTTP 302", "redirects"],
            "port 5002 (confirmed), HTTP 302 redirects",
        ),
        (
            controller_module.HealthAnswer(None),
            ["no response"],
            "port 5002 (confirmed), no response",
        ),
    ],
    ids=["no answer to show", "an error", "a redirect", "no answer"],
)
def test_the_answer_is_the_port_cells_last_line(qtbot, answer, line, spoken) -> None:
    """INV-9 of LWSM-1034: on screen lines of their own, aloud a second fact
    after a comma. Dies on the line put under the state word, or on the raw
    newline reaching the accessible name. The meaning sits on its own line
    under the code (LWSM-1418): "HTTP 500 server error" on one line is 132 px,
    wider than the cell's widest line, "(sources differ)" at 91 px."""
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            status=ProjectStatus.RUNNING,
            effective_port=5002,
            port_confirmed=True,
            health=answer,
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    lines = row._port.text().split("\n")
    assert lines[:2] == ["port 5002", "(confirmed)"]
    assert lines[2:] == ([] if line is None else line)
    assert row._state.text() == "running", "the answer leaked into the state cell"
    assert row._port.accessibleName() == spoken
    assert spoken in row.accessibleName()


@pytest.mark.parametrize(
    ("code", "text"),
    [
        (200, "HTTP 200\nOK"),
        (299, "HTTP 299\nOK"),
        (300, "HTTP 300\nredirects"),
        (302, "HTTP 302\nredirects"),
        (399, "HTTP 399\nredirects"),
        (400, "HTTP 400\nrefused"),
        (404, "HTTP 404\nnot found"),
        (499, "HTTP 499\nrefused"),
        (500, "HTTP 500\nserver error"),
        (599, "HTTP 599\nserver error"),
        (199, "HTTP 199"),
        (600, "HTTP 600"),
    ],
)
def test_the_answer_says_what_its_code_means(code, text) -> None:
    """LWSM-1418: a bare "HTTP 302" read as an error to the user on a site
    that was only sending `/` on to `/dashboard`. Each class of code gets a
    word; a code outside the classes gets none rather than a wrong one. Dies on
    a boundary moved by one, or on 404 falling into the class word."""
    answer = controller_module.HealthAnswer(code)
    assert projectrow.health_text(answer) == text


def test_the_detail_says_what_the_code_means(qtbot) -> None:
    """LWSM-1418: the tooltip and description carry the same word as the cell."""
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            status=ProjectStatus.RUNNING,
            effective_port=5002,
            health=controller_module.HealthAnswer(302),
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    assert "The site answered HTTP 302 (redirects) to /." in (
        row.accessibleDescription()
    )


def test_the_widest_port_wording_with_an_answer_still_fits_one_lens_view(
    qtbot, built, tmp_path
) -> None:
    """INV-10 of LWSM-1034: `test_the_widest_port_wording_still_fits_one_lens_view`
    with the widest answer added. Under the state word, `no response` measured
    73 px against the state column's 54 px floor."""
    window, _ = browser_window(
        qtbot,
        built,
        tmp_path,
        [
            dataclasses.replace(
                record("customer-dashboard-frontend-v2", 65535),
                port_conflicts=CONFLICT,
            )
        ],
    )
    with qtbot.waitExposed(window):
        window.show()
    window.resize(1400, window.height())
    qtbot.waitUntil(lambda: window.width() == 1400, timeout=2000)
    row = rows_of(window)[0]
    assert row._view is not None
    row.update_from(
        dataclasses.replace(row._view, health=controller_module.HealthAnswer(None))
    )
    QApplication.processEvents()

    assert row._port.text() == "port 65535\n(sources differ)\nno response"
    assert row.browser_box.isVisible(), "the picker must actually be in the row"
    right_edge = lens_edge(row)
    assert right_edge <= READABLE_BAND_PX, (
        f"the row's controls end at x={right_edge}, outside the "
        f"{READABLE_BAND_PX} px lens the user has to read it through"
    )


# --- LWSM-1027: start at login, per project -----------------------------------


def test_a_hostile_page_reaches_the_detail_as_plain_text(qtbot) -> None:
    """INV-12 of LWSM-1034: the loader refuses such a page, so this guards the
    widget-side half — the row never renders what it is handed."""
    from lwsm.controller import RowView

    row = ProjectRow(
        RowView(
            path=Path("/srv/a"),
            name="a",
            status=ProjectStatus.RUNNING,
            effective_port=5002,
            health_path="/<b>x</b>\u0007",
            health=controller_module.HealthAnswer(None),
        ),
        Theme.default(),
    )
    qtbot.addWidget(row)

    detail = row.accessibleDescription()
    assert "\u0007" not in detail
    assert "�" in detail
    assert "The site gave no HTTP answer to /<b>x</b>\ufffd." in detail
    # Escaped for the tooltip's rich-text renderer: the tags are shown, not drawn.
    tooltip = row._port.toolTip()
    assert "&lt;b&gt;" in tooltip
    # And the control character replaced there too, as INV-12 says (LWSM-1398).
    assert "\u0007" not in tooltip
    assert "&lt;/b&gt;\ufffd." in tooltip, tooltip


# --- LWSM-1402: a slow start shows how long it has been starting -------------


def starting_view(seconds: float | None):
    from lwsm.controller import RowView

    return RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=ProjectStatus.STARTING,
        supervised=True,
        starting_for=seconds,
    )


@pytest.mark.parametrize(
    ("seconds", "shown"),
    [
        (None, ""),
        (0.0, "0s"),
        (29.9, "29s"),
        (30.0, "slow — 30s"),
        (42.5, "slow — 42s"),
    ],
)
def test_a_starting_row_shows_how_long_it_has_been_starting(
    qtbot, seconds, shown
) -> None:
    """ADR-0004 § Slowness is not failure: while our child is alive and has
    bound nothing the project is `starting` with no deadline, "and the UI
    shows the elapsed time"; past a soft threshold, fixed at 30 s (user,
    2026-10-08), the row reads `slow — 42s`. It informs and never
    reclassifies. Never built until review-code 2026-10-08 L02-H1.

    Dies on dropping the counter, on a threshold other than 30 s, and on
    rounding up rather than counting whole seconds.
    """
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(starting_view(seconds), Theme.default())
    qtbot.addWidget(row)

    # The count is after the port, in room the row keeps (LWSM-1643).
    assert row._state.text() == "starting"
    assert row._port.side_text() == shown
    # A magnifier user can read the whole of it from the tooltip.
    if shown:
        assert projectrow.state_text(starting_view(seconds)) in row._port.toolTip()


def test_the_starting_counter_is_announced_once_when_slow_not_every_second(
    qtbot, announcements
) -> None:
    """`design-accessibility.md`: "A state change announces itself once, not per
    poll". The visible counter changes every second, so the spoken name carries
    the state without it — `starting`, then `starting (slow)` once, as the
    threshold passes.

    Dies on building the spoken name from the label with its counter.
    """
    from lwsm.projectrow import ProjectRow

    row = ProjectRow(starting_view(1.0), Theme.default())
    qtbot.addWidget(row)
    announcements.clear()

    for second in range(2, 30):
        row.update_from(starting_view(float(second)))
    assert announcements == [], "a counter tick was announced"
    assert row.accessibleName().startswith("starting, ")

    for second in range(30, 36):
        row.update_from(starting_view(float(second)))
    assert len(announcements) == 1, "passing the threshold is one announcement"
    assert row.accessibleName().startswith("starting (slow), ")


@pytest.mark.parametrize(
    ("usual", "seconds", "shown", "spoken"),
    [
        (40, 12.0, "starting (12s of about 40s)", "starting, usually about 40 seconds"),
        (40, 45.0, "starting (45s of about 40s)", "starting, usually about 40 seconds"),
        (40, 60.0, "starting (slow — 60s)", "starting (slow)"),
        (10, 20.0, "starting (20s of about 10s)", "starting, usually about 10 seconds"),
    ],
    ids=["early", "past usual, not slow", "half again past usual", "the floor"],
)
def test_a_starting_row_says_its_usual_time(usual, seconds, shown, spoken) -> None:
    """LWSM-1403 INV-7, § 4.5's tables: the row is slow only at half again its
    usual time, and never sooner than a project with no history. Dies on a
    threshold that ignores the usual time (45 s reads slow), or drops the
    floor (the 10 s project reads slow at 20 s)."""
    view = dataclasses.replace(starting_view(seconds), usual_start_seconds=usual)

    assert projectrow.state_text(view) == shown
    assert projectrow.state_spoken(view) == spoken


# --- LWSM-1643, LWSM-1659: no state moves a button of any row ------------------


@pytest.mark.parametrize("percent", [100, 150, 200])
@pytest.mark.parametrize("names", ["a", "abc"], ids=["one row", "three rows"])
@pytest.mark.parametrize("health_check", [False, True], ids=["", "health check"])
def test_no_button_moves_in_any_state(
    qtbot, built, monkeypatch, names, percent, health_check
) -> None:
    """The state column grew for the start counter and for a long state, and
    shrank after it, so every row's buttons moved sideways twice, under a
    magnifier user's pointer on its way to one of them. The port's did the same
    for a health answer.

    Dies on putting the counter back in the state cell, on a port cell that
    gives no room to the "(confirmed)" its first run brings, and on a state or
    an answer that does not wrap (LWSM-1659)."""
    records = [record(name, 5005 + i) for i, name in enumerate(names)]
    window, _ = window_for(qtbot, built, records, FakeProbe())
    window.set_text_scale(percent)
    shown(qtbot, window)

    assert_no_state_moves_a_button(window, monkeypatch, health_check=health_check)


# No hyphen, where a line may break.
LONG_WORD = "Portbelegungskonflikt"


def _long_words(status) -> str:
    return LONG_WORD if status is ProjectStatus.PORT_BLOCKED else "on"


def test_the_longest_word_of_any_state_fits_its_column(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1659, for a language with one long word where English has two short
    ones. The text size changes after the words do, and wraps them again."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    shown(qtbot, window)
    row = rows_of(window)[0]
    row.update_from(dataclasses.replace(row._view, status=ProjectStatus.PORT_BLOCKED))
    monkeypatch.setattr(projectrow, "state_word", _long_words)
    window.set_text_scale(150)
    QApplication.processEvents()

    assert row._state.text() == LONG_WORD
    assert cut_cells(row) == []
    kept = row.natural_widths()[0]
    row.update_from(dataclasses.replace(row._view, status=ProjectStatus.STOPPED))
    assert row.natural_widths()[0] == kept, "the column narrowed after it"


def test_a_third_line_of_state_makes_no_row_taller(qtbot, monkeypatch) -> None:
    """LWSM-1659: "running (wrong port)" takes three lines, and the third comes
    out of the space round them."""
    tall = ProjectRow(starting_view(1.0), Theme.default())
    qtbot.addWidget(tall)
    monkeypatch.setattr(projectrow, "state_word", lambda _status: "on")
    plain = ProjectRow(starting_view(1.0), Theme.default())
    qtbot.addWidget(plain)

    assert tall._state.minimumHeight() > plain._state.minimumHeight(), "precondition"
    assert tall.sizeHint().height() == plain.sizeHint().height()


def test_the_windows_smallest_size_holds_the_widest_answer(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1659. An answer that comes must not widen the window (LWSM-1637),
    also where it is wider than any port line."""
    monkeypatch.setattr(projectrow, "health_text", lambda _answer: "m" * 40)
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    shown(qtbot, window)
    row = rows_of(window)[0]

    view = dataclasses.replace(row._view, health=controller_module.HealthAnswer(None))
    row.update_from(view)
    needed = row.natural_widths()[2]
    row.apply_column_widths(row.natural_widths())
    QApplication.processEvents()

    assert row._port.width() == needed
    assert row.plain_size().width() >= row.sizeHint().width()


@pytest.mark.parametrize(
    ("words", "changes"),
    [
        ("(files: %1)", {"port_override": 8000}),
        ("(confirmed)", {"confirmed_port": 5005}),
        ("(detected)", {}),
    ],
)
def test_the_floor_has_room_for_the_words_under_a_port(
    qtbot, built, words, changes
) -> None:
    """LWSM-1698. In Hebrew and five other languages one of these is wider than
    "(sources differ)", and the smallest window got a sideways scroll bar."""
    ours = dataclasses.replace(record("a", 5005), **changes)
    longer = {words: f"{'m' * 20} {words}"}
    with marked(longer, "ProjectRow"):
        window, _ = window_for(qtbot, built, [ours], FakeProbe())
        shown(qtbot, window)
        row = rows_of(window)[0]
        assert "m" * 20 in row._port.text(), "precondition"
        row.apply_column_widths(row.natural_widths())
        QApplication.processEvents()

        assert row.plain_size().width() >= row.sizeHint().width()


def test_a_long_state_breaks_where_its_script_allows(qtbot, qapp) -> None:
    """LWSM-1698. Chinese has no spaces, so its longest state counted whole, and
    every row had a wide gap after a state of three letters."""
    chinese = {
        "running": "运行中",
        "stopped": "已停止",
        "unknown": "未知",
        "starting": "正在启动",
        "stopping": "正在停止",
        "running (wrong port)": "运行中（端口不符）",
        "running (foreign)": "运行中（外部启动）",
        "port blocked": "端口被占用",
        "failed": "失败",
    }
    metrics = QFontMetrics(qapp.font())
    with marked(chinese, "ProjectRow"):
        width = projectrow.state_width(metrics)
        long = projectrow.state_word(ProjectStatus.RUNNING_WRONG_PORT)
        assert width < metrics.horizontalAdvance(long)
        lines = projectrow.wrapped(long, width, metrics.horizontalAdvance).split("\n")

    assert long == chinese["running (wrong port)"]
    assert "".join(lines) == long
    assert all(metrics.horizontalAdvance(line) <= width for line in lines)
    assert not any(line.startswith("）") for line in lines)


def test_a_row_keeps_room_for_an_answer_at_a_new_text_size(qtbot, built) -> None:
    """LWSM-1659. The row is not told its project again when the text grows, and
    kept the height that suited the smaller text."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    shown(qtbot, window)
    row = rows_of(window)[0]
    row.update_from(dataclasses.replace(row._view, health_check=True))
    window.set_text_scale(200)
    QApplication.processEvents()
    kept = row.sizeHint().height()

    answer = controller_module.HealthAnswer(500)
    row.update_from(dataclasses.replace(row._view, health=answer))
    QApplication.processEvents()

    assert row.sizeHint().height() == kept


def test_no_button_moves_when_a_run_settles_which_port_it_is(
    qtbot, built, monkeypatch
) -> None:
    """The words "(sources differ)" are wider than the "(confirmed)" that a run
    puts in their place."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    shown(qtbot, window)

    assert_no_state_moves_a_button(window, monkeypatch, port_conflicts=CONFLICT)


def test_a_counter_too_long_for_its_room_drops_the_usual_time(qtbot) -> None:
    """The room is kept for the CPU and memory figure and is not the counter's
    to widen. The elapsed time is what must be read there, so a wording too
    long gives way to that alone; cut short, it could lose its last digits."""
    row = ProjectRow(
        dataclasses.replace(starting_view(39.0), usual_start_seconds=40),
        Theme.default(),
    )
    qtbot.addWidget(row)
    cell = row._port
    metrics = cell.fontMetrics()
    assert cell.side_text() == "39s of about 40s"

    gap = metrics.horizontalAdvance(projectrow.USAGE_GAP)
    cell.set_usage_reserve(gap + metrics.horizontalAdvance("39s of about 40s") - 1)
    assert cell.side_text() == "39s"
    assert "starting (39s of about 40s)" in cell.toolTip()


@pytest.mark.parametrize("port", [5005, None], ids=["port", "no port"])
def test_the_start_counter_is_neither_a_child_nor_told_every_second(
    qtbot, announcements, port
) -> None:
    """The cell's description has no count either: beside a tooltip that has
    one it is never empty, or Qt would read out the tooltip instead."""

    def at(seconds: float):
        return dataclasses.replace(starting_view(seconds), effective_port=port)

    row = ProjectRow(at(11.0), Theme.default())
    qtbot.addWidget(row)
    told = (accessible_children(row), row._port.accessibleDescription())
    announcements.clear()

    row.update_from(at(12.0))

    assert row._port.side_text() == "12s", "precondition"
    assert announcements == []
    assert (accessible_children(row), row._port.accessibleDescription()) == told
    assert told[1], "Qt would read the tooltip out"
    assert not any("12s" in name for name in told[0]), told


# --- LWSM-1014: change a project's port from the window ----------------------


def test_a_port_conflict_offers_change_port_beside_the_warning(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1013's "offer to reassign", built here: the warning on the row gets
    a "Change port…" button that opens the same entry as the menu. Named for a
    screen reader, reachable by Tab straight after Open (`§ O8`), and gone
    with the warning."""
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    row = row_named(window, "a")
    opened: list[Path] = []
    monkeypatch.setattr(window, "change_port", opened.append)

    controller.action_failed.emit(row._view.path, "a: port 3000 is in use")
    controller.port_taken.emit(row._view.path)

    button = row._port_button
    assert button is not None
    assert button.text() == "Change port…"
    assert button.accessibleName() == "Change the port of a"
    assert button.focusPolicy() & Qt.FocusPolicy.TabFocus
    # The row's last Tab stop, its stops still in one run: created last, it
    # would otherwise sit at the end of the whole window's chain.
    window.show()
    stops = tab_stops(window)
    mine = [i for i, w in enumerate(stops) if w is row or row.isAncestorOf(w)]
    assert mine == list(range(mine[0], mine[-1] + 1)), "the row's stops are split"
    assert stops[mine[-1]] is button
    assert button.width() >= MIN_TARGET_PX

    button.click()
    assert opened == [row._view.path]

    row.clear_error()
    assert row._port_button is None


def test_change_port_goes_with_the_warning_it_answers(qtbot, built, tmp_path) -> None:
    """LWSM-1672 (14.4). A second failure left it under a message about something
    else, and an empty one left it alone."""
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    row = row_named(window, "a")

    for next_failure in ("a has no launcher recorded", ""):
        controller.action_failed.emit(row._view.path, "a: port 3000 is in use")
        controller.port_taken.emit(row._view.path)
        assert row._port_button is not None, "precondition"

        controller.action_failed.emit(row._view.path, next_failure)

        assert row._port_button is None, next_failure


@pytest.mark.parametrize("scale", [1, 2])
def test_nothing_under_the_cells_covers_the_focus_ring(qtbot, scale: int) -> None:
    """LWSM-1672 (14.3). The failure and the buttons under it started at the
    row's edge, over the ring, which grows with the text."""
    row = ProjectRow(starting_view(None), Theme.default())
    qtbot.addWidget(row)
    font = row.font()
    font.setPointSizeF(font.pointSizeF() * scale)
    row.setFont(font)
    row.update_from(dataclasses.replace(row._view, status=ProjectStatus.FAILED))
    row.show_error("It would not start. " * 40)
    row.offer_port_change()
    row.resize(row.minimumSizeHint().width(), row.sizeHint().height())
    row.show()
    QApplication.processEvents()

    ring = row.focus_ring_width()
    for under in (row._error, row._port_button, row.output_button):
        assert under is not None
        assert under.x() >= ring, under
        assert under.geometry().right() < row.width() - ring, under


def test_a_failure_that_is_not_a_taken_port_offers_no_port_change(
    qtbot, built, tmp_path
) -> None:
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    row = row_named(window, "a")

    controller.action_failed.emit(row._view.path, "a has no launcher recorded")

    assert row._port_button is None


# --- LWSM-1518: a row's own buttons, its failure, and its browser list --------


def focused_row_window(qtbot, built):
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    return window, controller, rows_of(window)[0]


def test_removing_the_focused_change_port_button_keeps_focus_on_the_row(
    qtbot, built
) -> None:
    """The keyboard path: Change port..., the dialog closes and focus returns
    to the button, the new port changes the row and the button is deleted.
    Qt then moves focus wherever it likes; the row is where the user was."""
    _, controller, row = focused_row_window(qtbot, built)
    controller.action_failed.emit(row._view.path, "port 5005 is taken")
    row.offer_port_change()
    qtbot.wait(20)
    row._port_button.setFocus()
    assert row._port_button.hasFocus(), "the fixture must focus the button"

    row.update_from(dataclasses.replace(row._view, effective_port=5006))

    assert row._port_button is None
    assert row.hasFocus(), f"focus went to {QApplication.focusWidget()!r}"


def test_removing_the_focused_view_output_button_keeps_focus_on_the_row(
    qtbot, built
) -> None:
    _, _, row = focused_row_window(qtbot, built)
    row.update_from(dataclasses.replace(row._view, status=ProjectStatus.FAILED))
    assert row.output_button is not None, "precondition"
    qtbot.wait(20)
    row.output_button.setFocus()
    assert row.output_button.hasFocus(), "the fixture must focus the button"

    row.update_from(dataclasses.replace(row._view, status=ProjectStatus.STOPPED))

    assert row.output_button is None
    assert row.hasFocus(), f"focus went to {QApplication.focusWidget()!r}"


def test_a_failure_outlives_changes_that_do_not_move_the_state(qtbot, built) -> None:
    """Any RowView change cleared it, so the starting counter (once a second)
    or picking a browser erased a failure before it could be read. A new
    state or a new port still clears it: the message described the old one."""
    _, controller, row = focused_row_window(qtbot, built)
    controller.action_failed.emit(row._view.path, "it would not start")
    qtbot.wait(20)
    assert row.error_rect() is not None, "precondition"

    for change in (
        {"browser": "brave.desktop"},
        {"health_check": True},
        {"holder_pid": 4321},
    ):
        row.update_from(dataclasses.replace(row._view, **change))
        assert row.error_rect() is not None, f"{change} wiped the failure"

    row.update_from(dataclasses.replace(row._view, effective_port=5006))
    assert row.error_rect() is None, "a new port kept a failure about the old one"


def test_a_row_with_a_chosen_browser_reports_no_list_item_focused(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1504's false 'focused', by the refresh route: update_from sets the
    index under a signal blocker, and Qt moves the list's current item before
    the signal the clearing hangs off, so the blocker kept the move."""
    window, _ = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "brave.desktop")]
    )
    box = row_named(window, "a").browser_box
    assert box.currentText() == "Brave", "precondition"

    assert _picker_items_reporting_focus(box) == []


# --- LWSM-1556: a running row shows its server's CPU and memory ---------------


@pytest.mark.parametrize(
    ("usage", "shown"),
    [
        (FIGURE, "CPU 3% · 142 MB"),
        # A rate needs two samples; the first has memory alone.
        (Usage(cpu_percent=None, rss_bytes=142_000_000), "142 MB"),
        (Usage(cpu_percent=212.6, rss_bytes=1_234_000_000), "CPU 213% · 1.2 GB"),
        (Usage(cpu_percent=0.4, rss_bytes=999_499_999), "CPU 0% · 999 MB"),
    ],
)
def test_the_figure_reads_as_cpu_then_memory(usage, shown) -> None:
    assert projectrow.usage_text(usage) == shown


def test_the_figure_is_painted_in_the_room_after_the_port(qtbot, built) -> None:
    """Painted, not a label, and in the room the port cell keeps at its far
    end, so it sits after the port text rather than over it."""
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    view = controller.rows()[0]
    row.update_from(running_with(view, None))
    bare = row._port.grab().toImage()

    row.update_from(running_with(view, FIGURE))
    painted = row._port.grab().toImage()

    assert row._port.side_text() == "CPU 3% · 142 MB"
    room_starts = row._port.width() - row._port.usage_reserve()
    assert room_starts >= row._port.text_width(), "the room overlaps the port"
    changed = [
        x
        for y in range(bare.height())
        for x in range(bare.width())
        if bare.pixel(x, y) != painted.pixel(x, y)
    ]
    assert changed, "nothing was painted"
    assert min(changed) >= room_starts, "the figure was painted over the port"


def test_the_whole_figure_is_in_the_tooltip_and_the_cells_description(
    qtbot, built
) -> None:
    """The figure is elided where the column is narrow, and a magnifier user
    has only the tooltip to read the rest from (LWSM-1600)."""
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    view = controller.rows()[0]
    row.update_from(running_with(view, None))
    assert "CPU" not in row._port.toolTip()
    before = row._port.accessibleDescription()

    row.update_from(running_with(view, FIGURE))

    assert "CPU 3% · 142 MB" in row._port.toolTip()
    # Beside what the port was already described as, not instead (LWSM-1637).
    assert row._port.accessibleDescription() == f"{before}\nCPU 3% · 142 MB"
    assert "CPU" not in row._port.accessibleName(), "it would re-announce each poll"


def test_the_state_column_shrinks_back_after_it_was_widened(qtbot, built) -> None:
    """Its width is read from the text, not the label's size hint, which under
    the window's style sheet rises to the fixed width just applied (LWSM-1600)."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    natural = row.natural_widths()
    row.apply_column_widths((natural[0] + 300, natural[1], natural[2]))

    assert row.natural_widths()[0] == natural[0]


def test_the_figure_is_neither_a_child_nor_announced(
    qtbot, built, announcements
) -> None:
    """It changes every poll. As a label it would be heard every second, or as
    an unnamed child on a stopped row (LWSM-1071); in the row's name it would
    re-announce the row every second (INV-22)."""
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    view = running_with(controller.rows()[0], FIGURE)
    row.update_from(view)
    children = accessible_children(row)
    announcements.clear()

    for percent in (40.0, 90.0, 7.0):
        row.update_from(running_with(view, Usage(percent, FIGURE.rss_bytes)))

    assert announcements == [], f"{len(announcements)} announcements for a figure"
    assert accessible_children(row) == children
    assert not any("CPU" in name or "MB" in name for name in children), children


# --- LWSM-1029: custom actions in the row's menu -------------------------------


def _row_with(actions: tuple[str, ...], **view: object) -> ProjectRow:
    from lwsm.controller import RowView

    fields = {
        "path": Path("/srv/a"),
        "name": "a",
        "effective_port": 5005,
        "status": ProjectStatus.STOPPED,
        "actions": actions,
    }
    fields.update(view)
    return ProjectRow(RowView(**fields), Theme.default())


THREE = (
    _action_text(label="A&B", kind="open_file", path="a.md", needs_server=True),
    _action_text(
        label="Page", kind="open_url", url="http://localhost/", with_port=True
    ),
    _action_text(label="Go", kind="run_command", argv=["true"]),
    "not json",
)


def test_an_entry_shows_its_label_with_no_mnemonic(qtbot) -> None:
    """INV-12 of LWSM-1029: `A&B` is drawn as A&B, not AB with B underlined."""
    row = _row_with(THREE)
    qtbot.addWidget(row)

    texts = [entry.text() for entry in _entries(row)]

    assert texts == ["A&&B", "Page", "Go"], (
        "a broken action reached the menu, or & was kept"
    )
    menu = [action for action in row.actions() if not action.isSeparator()]
    assert menu[-1] is row.custom_actions_action, "Custom actions… is not last"


def test_every_fixed_row_menu_entry_has_its_own_letter(qtbot) -> None:
    """LWSM-1623. "&Ask before starting again" and "Check that the site
    &answers" both took A, so the key moved between them instead of choosing.
    The user's own entries carry no letter (LWSM-1029 INV-12), so only the
    fixed ones are compared.

    Dies on any two fixed entries sharing a letter."""

    row = _row_with(())
    qtbot.addWidget(row)
    custom = {entry for entry, _ in row._custom_entries}
    letters = [
        match.group(1).lower()
        for action in row.actions()
        if not action.isSeparator() and action not in custom
        for match in [re.search(r"&([^&])", action.text())]
        if match
    ]

    assert len(letters) == len(set(letters)), letters


def test_entries_are_disabled_exactly_when_the_spec_says(qtbot) -> None:
    """INV-12 of LWSM-1029: needs-server on a stopped row, no port, a command
    running."""
    from lwsm.controller import RowView

    row = _row_with(THREE)
    qtbot.addWidget(row)
    view = row._view
    assert [entry.isEnabled() for entry in _entries(row)] == [False, False, True]

    row.update_from(
        dataclasses.replace(view, status=ProjectStatus.RUNNING, open_port=5005)
    )
    assert [entry.isEnabled() for entry in _entries(row)] == [True, True, True]

    row.update_from(
        dataclasses.replace(view, status=ProjectStatus.RUNNING, open_port=None)
    )
    assert [entry.isEnabled() for entry in _entries(row)] == [True, False, True]

    row.update_from(
        dataclasses.replace(
            view, status=ProjectStatus.RUNNING, open_port=5005, action_running=True
        )
    )
    assert [entry.isEnabled() for entry in _entries(row)] == [True, True, False]
    assert isinstance(view, RowView)


def test_the_entries_are_not_rebuilt_while_the_actions_are_unchanged(qtbot) -> None:
    """§ 4.5: an open menu is not rebuilt under the user on each poll."""
    row = _row_with(THREE)
    qtbot.addWidget(row)
    before = _entries(row)

    row.update_from(dataclasses.replace(row._view, status=ProjectStatus.RUNNING))

    assert _entries(row) == before


# --- LWSM-1020: a project on a unix socket ------------------------------------


def socket_row(status: ProjectStatus = ProjectStatus.RUNNING, **view) -> ProjectRow:
    # `effective_port` None, as the controller builds a socket project's row.
    return _row_with((), status=status, effective_port=None, socket_path=SOCKET, **view)


def test_a_socket_row_shows_its_path_and_cannot_open(qtbot) -> None:
    """INV-9 of LWSM-1020. Dies on Open enabled by `running` alone. The whole
    path is in the tooltip and is spoken: the cell elides a long one."""
    row = socket_row(managed=True)
    qtbot.addWidget(row)
    why = "This project serves on a unix socket, which a browser cannot open"

    assert row._port.text() == SOCKET
    assert f"socket {SOCKET}" in row.accessibleName()
    assert "port" not in row.accessibleName()
    assert f"Serves on the socket {SOCKET}." in row._port.toolTip()
    assert not row.open_button.isEnabled()
    assert why in row.open_button.toolTip()
    assert row.open_button.accessibleDescription() == why
    assert row.stop_button.isEnabled() and row.restart_button.isEnabled()

    row.update_from(
        dataclasses.replace(row._view, socket_path=None, effective_port=5005)
    )
    assert row.open_button.isEnabled()
    assert why not in row.open_button.toolTip()
    assert "5005" in row._port.text() and SOCKET not in row._port.text()


def test_a_foreign_socket_row_says_socket_on_stop_and_why_not_on_open(qtbot) -> None:
    """§ 4.6 of LWSM-1020: Open keeps its own reason on every socket row."""
    row = socket_row(ProjectStatus.RUNNING_FOREIGN)
    qtbot.addWidget(row)

    assert "holding the socket" in row.stop_button.toolTip()
    assert "browser cannot open" in row.open_button.toolTip()


def test_the_port_cannot_be_changed_while_a_socket_decides(qtbot) -> None:
    """A port saved there would be used by nothing, and *Change port…* says
    otherwise."""
    row = socket_row()
    qtbot.addWidget(row)
    assert not row.change_port_action.isEnabled()
    assert row.socket_path_action.isEnabled()

    row.update_from(dataclasses.replace(row._view, socket_path=None))
    assert row.change_port_action.isEnabled()


def test_a_hostile_socket_path_is_shown_as_plain_text(qtbot) -> None:
    """The loader takes any character but a control one, so a path can hold
    markup and a right-to-left override."""
    hostile = "/run/<b>x</b>\N{RIGHT-TO-LEFT OVERRIDE}kcos.sock"
    row = _row_with((), effective_port=None, socket_path=hostile)
    qtbot.addWidget(row)

    assert row._port.textFormat() is Qt.TextFormat.PlainText
    for text in (row._port.text(), row._port.toolTip(), row.accessibleName()):
        assert "\N{RIGHT-TO-LEFT OVERRIDE}" not in text


def test_our_own_server_can_be_stopped_while_its_socket_cannot_be_read(qtbot) -> None:
    """LWSM-1020: `unknown` had every button but Start off, and Start only
    refused, so a server this app started could not be stopped by it."""
    row = socket_row(ProjectStatus.UNKNOWN, supervised=True)
    qtbot.addWidget(row)
    assert row.stop_button.isEnabled()
    assert not row.start_button.isEnabled()

    row.update_from(dataclasses.replace(row._view, supervised=False))
    assert not row.stop_button.isEnabled()
    assert row.start_button.isEnabled()


def test_our_own_server_can_be_stopped_while_nothing_is_known_of_it(qtbot) -> None:
    """LWSM-1635: with no port known, or before the first look, the row reads
    `unknown`. It offered a Start that was refused, and no Stop."""
    row = _row_with((), status=ProjectStatus.UNKNOWN, supervised=True)
    qtbot.addWidget(row)
    assert row.stop_button.isEnabled() and not row.start_button.isEnabled()


# --- LWSM-1628: a Docker Compose project's row --------------------------------


def test_stop_reaches_containers_whose_port_nobody_knows(qtbot) -> None:
    """LWSM-1628 § 4.6: they are up, so Stop is offered and Start is not."""
    row = _row_with((), status=ProjectStatus.UNKNOWN, supervised=True, in_docker=True)
    qtbot.addWidget(row)
    assert row.stop_button.isEnabled() and not row.start_button.isEnabled()

    row.update_from(dataclasses.replace(row._view, supervised=False))
    assert row.start_button.isEnabled() and not row.stop_button.isEnabled()


# --- LWSM-1637: the window under a magnifier ----------------------------------


def test_the_wheel_over_a_browser_box_scrolls_the_list_and_changes_nothing(
    qtbot, built, tmp_path, turn_wheel
) -> None:
    """It changed that project's browser and saved it, and the list stood still."""
    saves: list = []
    window, _ = browser_window(
        qtbot, built, tmp_path, [record(f"p{n}", 3000 + n) for n in range(30)], saves
    )
    with qtbot.waitExposed(window):
        window.show()
    bar = window._scroll.verticalScrollBar()
    assert bar.maximum() > 0, "precondition: the list overflows"
    box = window._ordered_rows()[1].browser_box
    assert box.count() > 1

    turn_wheel(box)
    assert box.currentIndex() == 0
    assert bar.value() > 0, "the list did not get the wheel"
    box.setFocus()
    turn_wheel(box)

    assert box.currentIndex() == 0
    assert saves == []


def test_the_wheel_over_a_browser_box_leaves_the_keyboard_where_it_is(
    qtbot, built, tmp_path, turn_wheel
) -> None:
    """The next arrow key changed the browser of a project nobody chose
    (LWSM-1665)."""
    window, _ = browser_window(
        qtbot, built, tmp_path, [record(f"p{n}", 3000 + n) for n in range(3)], []
    )
    with qtbot.waitExposed(window):
        window.show()
    first, second, _third = window._ordered_rows()
    first.setFocus()

    turn_wheel(second.browser_box)

    assert window.focusWidget() is first


def test_a_button_switched_off_in_a_window_behind_another_gives_its_row_the_focus(
    qtbot, built, tmp_path
) -> None:
    """`hasFocus()` is false there, so Qt chose the next control, and Space then
    acted on that one when the user came back (LWSM-1665)."""
    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)], [])
    with qtbot.waitExposed(window):
        window.show()
    (row,) = window._ordered_rows()
    row.update_from(
        dataclasses.replace(
            row._view, status=ProjectStatus.RUNNING, managed=True, supervised=True
        )
    )
    row.stop_button.setFocus()
    assert window.focusWidget() is row.stop_button, "the fixture"
    other = QWidget()
    qtbot.addWidget(other)
    with qtbot.waitExposed(other):
        other.show()
    other.activateWindow()
    qtbot.waitUntil(lambda: not window.isActiveWindow(), timeout=2000)

    row.update_from(
        dataclasses.replace(
            row._view, status=ProjectStatus.STOPPED, managed=False, supervised=False
        )
    )

    assert not row.stop_button.isEnabled()
    assert window.focusWidget() is row


def _described(widget) -> str:
    """What a screen reader is given, not the property (the QComboBox trap)."""
    from PySide6.QtGui import QAccessible

    return QAccessible.queryAccessibleInterface(widget).text(
        QAccessible.Text.Description
    )


def test_a_cell_is_described_in_words_and_never_in_markup(
    qtbot, built, tmp_path
) -> None:
    """With no description set, Qt reads out the tooltip, which is escaped
    rich text."""
    long_name = "customer-dashboard-frontend-v2"
    records = [
        dataclasses.replace(record(long_name, 5005), port_override=5010),
        record("b", 5006),
    ]
    window, controller = browser_window(qtbot, built, tmp_path, records)
    row = window._ordered_rows()[0]
    view = controller.row(records[0].path)
    detail = projectrow.port_detail(view)
    assert detail and row._port.toolTip(), "precondition: the port has a detail"
    assert row._name.toolTip(), "precondition: the name is cut"

    assert _described(row._port) == detail
    assert _described(row._name) == long_name

    row.update_from(running_with(view, FIGURE))
    assert _described(row._port).splitlines()[0] == detail
    assert "CPU" in _described(row._port)
    assert _described(window._ordered_rows()[1]._name) == ""


def test_holding_enter_acts_once(qtbot) -> None:
    """A held key repeats, so a start it made was stopped by its own repeat."""
    from PySide6.QtGui import QKeyEvent

    row = ProjectRow(running_row(managed=True), Theme.default())
    qtbot.addWidget(row)
    row.show()
    stops: list[bool] = []
    row.stop_button.clicked.connect(lambda: stops.append(True))
    row.setFocus()

    def press(repeat: bool) -> None:
        QApplication.sendEvent(
            row,
            QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Return,
                Qt.KeyboardModifier.NoModifier,
                "\r",
                repeat,
            ),
        )

    press(repeat=True)
    assert stops == []
    press(repeat=False)
    assert stops == [True]


def test_a_unit_a_port_came_from_is_named_in_the_users_language() -> None:
    """LWSM-1650: it is stored in English."""
    row = provenance_row(conflicts=True, overridden=False, source="the a.service unit")
    (conflict,) = row.port_conflicts
    row = dataclasses.replace(
        row,
        port_conflicts=(dataclasses.replace(conflict, source="the b.service unit"),),
    )
    with marked():
        detail = projectrow.port_detail(row)
    assert detail == (
        "From «the a.service unit» (a PORT setting in an env file). "
        "«the b.service unit» says 4000."
    )
