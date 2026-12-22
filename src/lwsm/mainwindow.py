"""The window: one row per project, each stating its status as a word.

UI layer. Contract: `docs/specs/LWSM-1005-vertical-slice.md § 4.4`.

Two rules this file exists to obey. `docs/standards/coding-overrides.md § O7`: no colour
literal, no font family, no pixel constant — colours come from `Theme` tokens
and sizes from the text metric. `§ O8`: every row lands with an accessible
name, keyboard reachability, its state as text, and a layout that reflows.
"""

from __future__ import annotations

import itertools
import os
import re
import shlex
import time
import unicodedata
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, NamedTuple

from PySide6.QtCore import (
    QT_TRANSLATE_NOOP,
    QCoreApplication,
    QEvent,
    QKeyCombination,
    QLocale,
    QObject,
    QPoint,
    QRect,
    QRectF,
    QRunnable,
    QSignalBlocker,
    QSize,
    QSocketNotifier,
    QStandardPaths,
    Qt,
    QThreadPool,
    QTimer,
    QUrl,
    Signal,
)
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QAction,
    QActionGroup,
    QCloseEvent,
    QDesktopServices,
    QFontInfo,
    QFontMetrics,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QMoveEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
    QResizeEvent,
    QScreen,
    QShowEvent,
)
from PySide6.QtGui import Qt as GuiQt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QAccessibleWidget,
    QApplication,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QFrame,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStyle,
    QStyleOptionComboBox,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)

from lwsm import (
    __version__,
    appearance,
    applog,
    browsers,
    openlink,
    placement,
    profile,
    registry,
    scanner,
    update,
)
from lwsm import actions as project_actions
from lwsm.actionsdialog import ActionsDialog
from lwsm.configfile import (
    ConfigFileError,
    ConfigFileNotDurable,
    display_text,
    quoted,
)
from lwsm.contrast import shortfalls
from lwsm.controller import (
    RUNNING_STATES,
    HealthAnswer,
    ProjectController,
    ProjectStatus,
    RowView,
    abandon_pool,
)
from lwsm.controls import (
    MIN_TARGET_PX,
    WheelProofComboBox,
    announce,
    is_held_enter,
)
from lwsm.foreign import HolderIdentity, Tree, TreeRefused, enumerate_tree
from lwsm.logpanel import LogPanel
from lwsm.message import Message, why
from lwsm.message import filled as _filled
from lwsm.message import shown as _shown
from lwsm.outline import focus_ring_width, install_outline_style
from lwsm.placement import Rect, centre_in
from lwsm.registry import (
    USUAL_START_RANGE,
    LoadResult,
    MergeResult,
    PortRule,
    ProjectRecord,
    RegistryError,
    RegistryMissing,
    RegistryNotDurable,
)
from lwsm.service import describe_holder
from lwsm.settings import (
    DEFAULT_ERROR_MARKERS,
    MIN_TEXT_SCALE,
    TEXT_SIZE_STEPS,
    SettingsNotDurable,
)
from lwsm.startcommanddialog import StartCommandDialog
from lwsm.stores import TrustNotWithdrawn
from lwsm.supervisor import ActionOutcome
from lwsm.theme import (
    DEFAULT_THEME,
    FOLLOW_SYSTEM,
    THEMES,
    Theme,
    imported_themes,
    is_builtin_name,
    resolve_theme_id,
    theme_file,
    theme_for_id,
)
from lwsm.themefile import (
    MAX_STORED_THEMES,
    Replaced,
    ThemeFile,
    ThemeRefused,
    ThemeStore,
    read_theme,
    write_theme,
)
from lwsm.trust import LauncherRefused
from lwsm.usage import Usage

if TYPE_CHECKING:
    # Type-checking only: that module imports this one, so the methods that
    # use it import it when they run.
    from lwsm.themedialog import Question

log = applog.get_logger(__name__)

# `place_window`'s signature is keyword-heavy on purpose, and a test
# substitutes it with a `functools.partial` of itself, so the alias says what
# comes BACK — the rectangle actually asked for, or `None` where placement is
# unavailable — and leaves the arguments to the function's own definition.
PlaceWindow = Callable[..., "Rect | None"]

# How long to wait for a rescan worker at teardown. The same bounded shape
# `controller.stop()` uses, and for the same reason: an unbounded wait turns a
# slow scan into an app that cannot be quit.
RESCAN_STOP_WAIT_MS = 5000
# How long a rescan or an import may run before the window gives up on its
# worker. The scan's own budget (`scanner.SCAN_BUDGET_SECONDS`) is checked
# between steps, so a call stuck on a dead network mount never reaches the next
# check (LWSM-1589).
MERGE_GIVE_UP_MS = 60_000

# The most of a foreign command line the disclosure box shows, counted as shown.
# Longer than a display name's bound: its arguments are what the user judges the
# process by.
MAX_COMMAND_CHARS = 500
# The most of a project's name the questions before a start show.
MAX_NAME_IN_QUESTION = 80

# After this many changes under the foreign-stop dialog, a yes stops the set as
# shown rather than asking again: a server whose children come and go changes
# on every read (LWSM-1498, user decision 2026-11-05).
KEEPS_CHANGING = 2

# The page that explains a theme file (LWSM-1630), read in the browser.
THEME_GUIDE_URL = (
    "https://github.com/milnet01/LocalWebServerManager/blob/main/docs/making-a-theme.md"
)

# How many rows the window shows before the list starts scrolling, and the
# fewest it stays legible at (LWSM-1149). Counts of rows, not pixels: the
# height each implies is measured off a real row at the current text size.
DEFAULT_VISIBLE_ROWS = 8
MIN_VISIBLE_ROWS = 3
# The largest fraction of a screen this window opens at BY DEFAULT — that is,
# when no size was remembered. Not a pixel size (`§ O7`): the point is that it
# is relative to whatever display is attached now, which is the one thing a size
# recorded on a different monitor is not.
#
# **It is deliberately NOT applied to a size the user chose** (LWSM-1283). It
# was, and a window dragged out to fill the screen came back a tenth smaller on
# every launch, compounding nothing but annoying reliably. ADR-0007 asks for a
# restored geometry "clamped to the available area", and the available area is
# the whole of it — this margin is a taste judgement about a FIRST run, which
# has no business overriding a size the user set on purpose. Maximising was
# never affected, because that is stored as a flag and restored as one.
SCREEN_FRACTION = 0.9

# How long to wait before placing a window whose `QWindow` handle does not exist
# yet, so no `Expose` can be watched for (LWSM-1283). The shortest delay
# MEASURED to work against real KWin on 2026-08-21: 0 ms fails, 50 / 150 / 400
# all work. `showEvent`'s docstring carries the full measurement. Not reached
# today — a top-level widget has a handle by then — so this is the value that
# would be used rather than one that has been.
PLACEMENT_FALLBACK_MS = 50

# How long after a contrast read that TIMED OUT the window asks once more
# (review-code 2026-11-04 L10-M2). The first read has already waited its 3 s
# bound by then, and the portal's on-demand start measured 1.4 to 2.2 s at
# login on the author's desktop, so it has normally started.
CONTRAST_RETRY_MS = 2000
# The same wait, for the KWin check the spent startup budget left unasked
# (LWSM-1520): the same login, the same bus.
KWIN_RETRY_MS = CONTRAST_RETRY_MS

# The characters that jump to a row, and the modifiers that must NOT be held
# (LWSM-1282). Matched against `QKeyEvent.text()` rather than a key code, so a
# layout where digits are shifted still reaches the feature. Shift is absent
# from the blocked set deliberately — it is the modifier those layouts require.
# A frozenset, never the string "123456789": `"" in "123456789"` is True,
# because the empty string is a substring of every string — so every key that
# produces no text (Tab, an arrow, a bare modifier) entered the jump branch and
# `int("")` raised straight out of `keyPressEvent`. Caught by this item's own
# test on the first run.
_JUMP_KEYS = frozenset("123456789")
_JUMP_BLOCKED_MODIFIERS = (
    Qt.KeyboardModifier.ControlModifier
    | Qt.KeyboardModifier.AltModifier
    | Qt.KeyboardModifier.MetaModifier
)

# The browser column is capped at the WIDTH of this many "x" characters: the
# same on-screen width in every script, so a wide script such as Chinese fits
# about half as many characters (LWSM-1343, the user 2026-10-01). A cap rather
# than a natural width because LWSM-1174 is open and says a long project name
# already pushes the buttons out of reach unrecoverably -- so a column that grew
# with its content would make a live defect worse. Resolved through the font
# metric, never in pixels (`§ O7`), so the 100-200 % text-size control still
# reaches it.
BROWSER_COLUMN_CHARS = 10

# The name column is capped at the WIDTH of this many "x" characters and
# elided past it (LWSM-1174, needed by LWSM-1187). A width, not a character
# count, so a wide script fits fewer characters (LWSM-1343). Uncapped, a long
# project name pushed the whole row's controls out of the ~600 px lens a
# magnifier user reads through, with no way to recover -- measured 2026-08-24
# at 593 px for a 30-character name, 7 px inside the limit before a browser
# column existed at all.
# `design-accessibility.md` derives that band from who this app is for, so it
# is the name that gives way, not the controls. 15 since LWSM-1393: the widest
# port cell, with the suite's DejaVu Sans, ended the controls at 601 px on 16.
NAME_COLUMN_CHARS = 15

# Decorative only. One of the three signals design.md § Accessibility requires,
# and excluded from the accessible name — a screen reader announcing "black
# circle, running" is noise wearing the costume of redundancy.
STATE_GLYPHS = {
    ProjectStatus.RUNNING: "●",
    ProjectStatus.STOPPED: "○",
    ProjectStatus.UNKNOWN: "?",
    # The two overlay states. Distinct from each other and from the three
    # derived ones, because `design.md § Accessibility` asks for three
    # independent signals — word, colour and glyph — and a shared glyph would
    # quietly reduce that to two for exactly the states that change fastest.
    ProjectStatus.STARTING: "◌",
    ProjectStatus.STOPPING: "◑",
    # ADR-0004's other four (LWSM-1011). Solid shapes, so each stays distinct
    # in greyscale and at large text sizes; same font coverage as ● and ○.
    ProjectStatus.RUNNING_WRONG_PORT: "▲",
    ProjectStatus.RUNNING_FOREIGN: "◆",
    ProjectStatus.PORT_BLOCKED: "■",
    ProjectStatus.FAILED: "✖",
}


# Every user-visible string in this file goes through the one context
# "ProjectRow", so a future translator has one place to look (LWSM-1081,
# `~/.claude/standards/languages/qt.md` § Idioms). Deliberately NOT applied to log
# messages, which are read
# by whoever is debugging and want to match the source, nor to the argparse text
# in __main__ — translating that needs Qt imported before argparse runs, which
# INV-14 forbids.
#
# The context is REPEATED as a literal rather than held in a `_TR_CONTEXT`
# constant, which is what it was until LWSM-1304. `pyside6-lupdate` skips any
# call whose context is not a string literal, so the constant made every string
# in this file invisible to the extractor — measured at "Found 0 source
# text(s)". Naming it once was worth less than the strings being extractable at
# all, and `test_every_translated_string_uses_one_context` holds the one-context
# rule the constant used to hold by construction.


def _default_browser_label() -> str:
    """The browser picker's first entry: the desktop's own default browser.

    Short, because the column is capped and every row shows it. "Default
    browser" showed as "Default b" (LWSM-1315, user 2026-09-25), and once the
    column was measured from the combo's real text area "Default" was cut as
    well, while widening it put the row past the magnifier band, so it reads
    "Auto" (L06-L1, user 2026-10-10). The tooltip carries the full words.
    """
    return QCoreApplication.translate("ProjectRow", "Auto")


def _answered(dialog: QDialog) -> int:
    """Run a modal prompt and let it go once it has been answered.

    Each prompt is parented to the window, so without this every Start, Open
    or Stop that asked left a dialog alive for the window's lifetime
    (review-code 2026-10-08 L07-L5). `deleteLater` for `open_settings`'
    reason (LWSM-1276): it is deferred to the event loop, so nothing the
    caller reads after `exec()` is gone yet.
    """
    try:
        return dialog.exec()
    finally:
        dialog.deleteLater()


def _json_name(chosen: str) -> str:
    """`chosen` as a name the Import dialogs, which list `*.json`, will show.

    Appended, never swapped for what follows the last dot: in `profile-2026.12`
    that is part of the name (LWSM-1637).
    """
    return chosen if Path(chosen).suffix.lower() == ".json" else f"{chosen}.json"


def _suggestion_note(current: int | None, suggested: int | None) -> str:
    """What the port entry says about its starting number (LWSM-1037).

    Empty with no suggestion. With one it names the current port too, because
    the field no longer shows it.
    """
    if suggested is None:
        return ""
    if current is None:
        return _filled(
            QCoreApplication.translate(
                "ProjectRow", "Suggested: %1, free and used by no other project."
            ),
            str(suggested),
        )
    return _filled(
        QCoreApplication.translate(
            "ProjectRow",
            "Now port %1. Suggested: %2, free and used by no other project.",
        ),
        str(current),
        str(suggested),
    )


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


def _plain_tooltip(text: str) -> str:
    """A tooltip carrying a name someone else chose, shown exactly as typed.

    `QToolTip` renders rich text whenever `Qt.mightBeRichText` matches, so a
    project called `<b>x</b>` — or a browser whose `.desktop` `Name` is one —
    would be drawn as markup, and could forge a sentence inside the one tooltip
    that explains a trust decision (review-code 2026-10-01). The cells are
    `PlainText` for this reason; converting to escaped rich text here is the
    tooltip's equivalent, since a tooltip has no text-format switch. Empty
    stays empty, because an empty tooltip is how one is cleared.
    """
    # `WhiteSpaceNormal`: the default, `WhiteSpacePre`, turns every space into a
    # no-break space, so a long tooltip could no longer wrap.
    if not text:
        return ""
    return GuiQt.convertFromPlainText(text, GuiQt.WhiteSpaceMode.WhiteSpaceNormal)


def _code_point_escape(char: str) -> str:
    """`\\uXXXX` for the BMP, `\\UXXXXXXXX` above it, so the digits never run on."""
    code = ord(char)
    return f"\\u{code:04x}" if code <= 0xFFFF else f"\\U{code:08x}"


# An escape `_no_layout_forgery` emits, so a cut can avoid landing inside one.
_ESCAPE_TOKEN = re.compile(r"\\(?:u[0-9a-f]{4}|U[0-9a-f]{8}|s\{\d+\}|[rnt])")


def login_missed_text(names: tuple[str, ...]) -> str:
    """The one sentence naming what a login launch did not start (LWSM-1027);
    the banner and the tray both say it."""
    return QCoreApplication.translate(
        "ProjectRow", "Not started when you logged in: %1. Each one's row says why."
    ).replace("%1", ", ".join(display_text(name) for name in names))


def stopped_text(names: tuple[str, ...]) -> str:
    """The one sentence naming what stopped on its own (LWSM-1555); the
    banner and the tray both say it."""
    return QCoreApplication.translate(
        "ProjectRow", "Stopped on its own: %1. Its log says why."
    ).replace("%1", ", ".join(display_text(name) for name in names))


def _short_name(name: str) -> str:
    """`name` cut in the middle where it is long, so that its end, which may be
    all that tells two apart, still shows. Cut before it is escaped."""
    if len(name) <= MAX_NAME_IN_QUESTION:
        return name
    half = MAX_NAME_IN_QUESTION // 2
    return f"{name[:half]}\N{HORIZONTAL ELLIPSIS}{name[-half:]}"


def _name_lines(names: list[str]) -> str:
    """Project names, one per line and indented, each unable to forge a line."""
    return "\n".join(f"  {_no_layout_forgery(name)}" for name in names)


def _no_layout_forgery(value: str) -> str:
    """A value from someone else's tree, rendered so it cannot forge layout.

    `_confirm_dialog` is one plain-text block whose headings are its only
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


def _shown_command(cmdline: str) -> str:
    """A foreign command line as the disclosure shows it: escaped, then clipped.

    Clipped after the escape so the bound counts what is drawn, and the cut is
    marked with an ellipsis so it reads as cut.
    """
    shown = _no_layout_forgery(cmdline)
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


def state_word(status: ProjectStatus) -> str:
    """The UI's word for a status.

    A display map rather than `str(status)`. The words come from a core
    `StrEnum`, so translating them by wrapping the enum would put user-visible
    UI text in a core module — this is the seam LWSM-1081 records rather than
    the wrapper it looked like it needed. An unmapped state falls back to its
    own value (LWSM-1082).
    """
    return {
        ProjectStatus.RUNNING: QCoreApplication.translate("ProjectRow", "running"),
        ProjectStatus.STOPPED: QCoreApplication.translate("ProjectRow", "stopped"),
        ProjectStatus.UNKNOWN: QCoreApplication.translate("ProjectRow", "unknown"),
        ProjectStatus.STARTING: QCoreApplication.translate("ProjectRow", "starting"),
        ProjectStatus.STOPPING: QCoreApplication.translate("ProjectRow", "stopping"),
        ProjectStatus.RUNNING_WRONG_PORT: QCoreApplication.translate(
            "ProjectRow", "running (wrong port)"
        ),
        ProjectStatus.RUNNING_FOREIGN: QCoreApplication.translate(
            "ProjectRow", "running (foreign)"
        ),
        ProjectStatus.PORT_BLOCKED: QCoreApplication.translate(
            "ProjectRow", "port blocked"
        ),
        ProjectStatus.FAILED: QCoreApplication.translate("ProjectRow", "failed"),
    }.get(status, str(status))


# ADR-0004 § Slowness is not failure: past this, a starting row's label says it
# is slow. It informs and never reclassifies. Fixed, not a setting (user,
# 2026-10-08, LWSM-1402).
SLOW_START_SECONDS = 30


def _starting_seconds(row: RowView) -> int | None:
    """Whole seconds a starting row has been starting, or None."""
    if row.status is not ProjectStatus.STARTING or row.starting_for is None:
        return None
    return max(0, int(row.starting_for))


def _slow_after(row: RowView) -> int:
    """When this row's start counts as slow: half again its usual time, never
    sooner than a project with no history (LWSM-1403 § 4.5)."""
    usual = row.usual_start_seconds
    if usual is None:
        return SLOW_START_SECONDS
    return max(SLOW_START_SECONDS, usual + usual // 2)


def state_text(row: RowView) -> str:
    """The state cell as shown: a starting row carries its elapsed time and,
    once learned, its usual one (LWSM-1403); past `_slow_after` it says it is
    slow (LWSM-1402).

    Qt's %1 and %2 filled by `_filled`, for `port_text`'s reason: a
    translation is data from outside the program and must not be able to
    raise here.
    """
    elapsed = _starting_seconds(row)
    if elapsed is None:
        return state_word(row.status)
    usual = row.usual_start_seconds
    if elapsed >= _slow_after(row):
        template = QCoreApplication.translate("ProjectRow", "starting (slow — %1s)")
    elif usual is not None:
        template = QCoreApplication.translate(
            "ProjectRow", "starting (%1s of about %2s)"
        )
    else:
        template = QCoreApplication.translate("ProjectRow", "starting (%1s)")
    return _filled(
        template,
        QLocale().toString(elapsed),
        "" if usual is None else QLocale().toString(usual),
    )


def widest_state_text(metrics: QFontMetrics) -> int:
    """The room the state cell needs for any text `state_text` can give it.

    The window's size floor counts it from the start, so a project that starts
    does not move the edge of the window (LWSM-1637). The counted wordings are
    measured at the longest usual time the registry keeps.

    The column itself does not keep it: at rest that puts the row's buttons
    past the one lens view `design-accessibility.md` holds a row to.
    """
    longest = USUAL_START_RANGE[1]
    counted = [
        _filled(template, QLocale().toString(longest - 1), QLocale().toString(longest))
        for template in (
            QCoreApplication.translate("ProjectRow", "starting (slow — %1s)"),
            QCoreApplication.translate("ProjectRow", "starting (%1s of about %2s)"),
            QCoreApplication.translate("ProjectRow", "starting (%1s)"),
        )
    ]
    return max(
        metrics.horizontalAdvance(text)
        for text in (*map(state_word, ProjectStatus), *counted)
    )


def state_spoken(row: RowView) -> str:
    """The state cell as a screen reader hears it: without the counter.

    The counter changes every second, and `design-accessibility.md` promises "a
    state change announces itself once, not per poll". So the spoken state
    changes once, to `starting (slow)`, as the threshold passes.
    """
    elapsed = _starting_seconds(row)
    if elapsed is None:
        return state_word(row.status)
    if elapsed >= _slow_after(row):
        return QCoreApplication.translate("ProjectRow", "starting (slow)")
    if row.usual_start_seconds is not None:
        return QCoreApplication.translate(
            "ProjectRow",
            "starting, usually about %1 seconds",
            None,
            row.usual_start_seconds,
        ).replace("%1", QLocale().toString(row.usual_start_seconds))
    return state_word(row.status)


def port_text(effective_port: int | None) -> str:
    """The word and the number, never a bare number.

    design.md § Accessibility gives the announcement as "…, port 5005"; a bare
    number leaves a listener with something unlabelled.
    """
    if effective_port is None:
        return QCoreApplication.translate("ProjectRow", "no port")
    # Qt's own %1 placeholder, substituted with str.replace rather than
    # str.format. A translation is data from outside the program: one that
    # dropped or misspelled a `{port}` field would raise KeyError or IndexError
    # here, inside a signal handler, which is the LWSM-1082 crash class
    # arriving by a new route. `replace` cannot raise whatever comes back — a
    # bad translation loses the number instead of taking the window down.
    #
    # `str`, not `QLocale().toString` as the counts use (known-issue-056): a
    # port is an identifier the user types into a URL, which takes ASCII digits
    # and no group separator, and `toString(8000)` gives "8,000".
    return QCoreApplication.translate("ProjectRow", "port %1").replace(
        "%1", str(effective_port)
    )


def port_cell_text(row: RowView) -> str:
    """The port cell: the number, and how sure the app is of it.

    LWSM-1038 § 4.5, first match winning. A port the user set says nothing
    more; a port the project was seen on says *confirmed*, above LWSM-1385's
    *sources differ*, which only a guess can carry. Text, not a colour or an
    icon: the row's accessible name is built from the rendered cells, so the
    word reaches a screen reader with no extra code.

    The word sits on a second line under the port (LWSM-1393, the user
    2026-10-07). On one line, "port 65535 (sources differ)" pushed a row's
    controls past the 600 px a magnifier user reads through; stacked, the cell
    is only as wide as its longer line. `ProjectRow` joins the lines with a
    space wherever the text is read aloud.
    """
    lines = _port_lines(row)
    if row.health is not None:
        lines = f"{lines}\n{health_text(row.health)}"
    return lines


def port_cell_spoken(row: RowView) -> str:
    """The port cell as a screen reader hears it: one phrase, then the answer.

    The confidence word joins with a space (LWSM-1393), the health answer with
    a comma, so it is heard as a second fact: "port 5005 (confirmed), HTTP 500
    server error" (LWSM-1034 § 4.4, LWSM-1418).
    """
    if row.socket_path is not None:
        # The word is spoken and not drawn: the path fills the cell.
        spoken = _filled(
            QCoreApplication.translate("ProjectRow", "socket %1"), _port_lines(row)
        )
    else:
        spoken = _port_lines(row).replace("\n", " ")
    if row.health is not None:
        answer = health_text(row.health).replace("\n", " ")
        spoken = f"{spoken}, {answer}"
    return spoken


def _port_lines(row: RowView) -> str:
    if row.socket_path is not None:
        # In place of the port, which is kept but not used (LWSM-1020 § 4.6).
        return display_text(row.socket_path)
    port = row.effective_port
    if port is None:
        return port_text(port)
    if row.port_overridden:
        # Always shown, not once at a rescan: a stale override is otherwise
        # invisible, and one set on purpose is not worth repeating there
        # (LWSM-1288).
        detected = row.detected_port
        if detected is None or detected == port:
            return port_text(port)
        word = _filled(
            QCoreApplication.translate("ProjectRow", "(files: %1)"), str(detected)
        )
    elif row.port_confirmed:
        word = QCoreApplication.translate("ProjectRow", "(confirmed)")
    elif row.port_conflicts:
        word = QCoreApplication.translate("ProjectRow", "(sources differ)")
    else:
        word = QCoreApplication.translate("ProjectRow", "(detected)")
    return f"{port_text(port)}\n{word}"


def health_text(answer: HealthAnswer) -> str:
    """The health check's answer as the port cell's last line (LWSM-1034).

    In the PORT cell, not under the state word: measured in the suite's font,
    `no response` is 73 px against the state column's 54 px floor, which pushed
    the widest row past the 600 px lens, while the port cell's widest line,
    `(sources differ)`, is 91 px (the user, 2026-10-07).

    The code's meaning goes on a line of its own under it (LWSM-1418): a bare
    "HTTP 302" read as an error on a site that was only redirecting, and
    "HTTP 500 server error" on one line is 132 px.
    """
    if answer.code is None:
        return QCoreApplication.translate("ProjectRow", "no response")
    code = QCoreApplication.translate("ProjectRow", "HTTP %1").replace(
        "%1", str(answer.code)
    )
    meaning = code_meaning(answer.code)
    return code if meaning is None else f"{code}\n{meaning}"


def usage_text(usage: Usage) -> str:
    """A running server's CPU and memory, as the row shows it (LWSM-1556).

    "CPU 3% · 142 MB", or the memory alone on the first sample, when no CPU
    rate exists yet. Decimal units: a megabyte here is 1,000,000 bytes, so
    the label is what the number means.
    """
    megabytes = usage.rss_bytes / 1_000_000
    if megabytes < 1000:
        memory = QCoreApplication.translate("ProjectRow", "%1 MB").replace(
            "%1", QLocale().toString(round(megabytes))
        )
    else:
        memory = QCoreApplication.translate("ProjectRow", "%1 GB").replace(
            "%1", QLocale().toString(megabytes / 1000, "f", 1)
        )
    if usage.cpu_percent is None:
        return memory
    cpu = QCoreApplication.translate("ProjectRow", "CPU %1%").replace(
        "%1", QLocale().toString(round(usage.cpu_percent))
    )
    # One pass, as the row's announcement fills its template (LWSM-1280).
    parts = {"1": cpu, "2": memory}
    return re.sub(
        r"%([12])",
        lambda match: parts[match.group(1)],
        QCoreApplication.translate("ProjectRow", "%1 · %2"),
    )


# The figure the usage reserve is measured for: three digits of each. Wider
# figures are elided rather than widening every row (LWSM-1556).
WIDEST_USAGE = Usage(cpu_percent=100.0, rss_bytes=999_000_000)
# Between the port and the figure: two spaces of the current font.
USAGE_GAP = "  "


def usage_reserve(metrics: QFontMetrics) -> int:
    """The room the figure keeps after the port, in `metrics`' font."""
    return metrics.horizontalAdvance(USAGE_GAP + usage_text(WIDEST_USAGE))


def code_meaning(code: int) -> str | None:
    """A plain word for an HTTP status code, by class (LWSM-1418).

    None outside 200–599: a code with no class is shown bare rather than
    given a word that may be wrong.
    """
    if code == 404:
        return QCoreApplication.translate("ProjectRow", "not found")
    if 200 <= code < 300:
        return QCoreApplication.translate("ProjectRow", "OK")
    if 300 <= code < 400:
        return QCoreApplication.translate("ProjectRow", "redirects")
    if 400 <= code < 500:
        return QCoreApplication.translate("ProjectRow", "refused")
    if 500 <= code < 600:
        return QCoreApplication.translate("ProjectRow", "server error")
    return None


def rule_words(rule: PortRule) -> str:
    """The UI's words for a port rule — `state_word`'s seam, for its reason:
    `PortRule`'s values live in a core module and are not translated."""
    return {
        PortRule.EXPLICIT: QCoreApplication.translate(
            "ProjectRow", "an explicit port setting"
        ),
        PortRule.ASSIGNMENT: QCoreApplication.translate(
            "ProjectRow", "a port assignment"
        ),
        PortRule.FRAMEWORK_DEFAULT: QCoreApplication.translate(
            "ProjectRow", "a framework default"
        ),
        PortRule.ENV_FILE: QCoreApplication.translate(
            "ProjectRow", "a PORT setting in an env file"
        ),
        PortRule.COMPOSE: QCoreApplication.translate(
            "ProjectRow", "a docker-compose port mapping"
        ),
        PortRule.README: QCoreApplication.translate(
            "ProjectRow", "a local address in the README"
        ),
    }.get(rule, rule.value)


def port_detail(row: RowView) -> str:
    """Where the row's port came from, and which sources disagreed.

    LWSM-1385 § 4.5: the port cell's tooltip and the row's accessible
    description. Every source goes through `display_text` here, because
    `projects.json` is hand-editable and the loader checks only its length and
    encoding. Empty when there is nothing to say.
    """
    sentences: list[str] = []
    found = row.port_from
    if row.socket_path is not None:
        # The whole path: the cell elides a long one.
        found = None
        sentences.append(
            _filled(
                QCoreApplication.translate("ProjectRow", "Serves on the socket %1."),
                display_text(row.socket_path),
            )
        )
    elif row.port_overridden:
        sentences.append(QCoreApplication.translate("ProjectRow", "You set this port."))
        seen = row.confirmed_port
        if seen is not None and seen != row.effective_port:
            sentences.append(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "Last seen running on port %1."
                    ),
                    str(seen),
                )
            )
    elif row.port_confirmed:
        sentences.append(
            QCoreApplication.translate("ProjectRow", "Seen running on this port.")
        )
    if found is not None:
        source = display_text(found.source)
        words = rule_words(found.rule)
        if row.port_overridden or row.port_confirmed:
            template = QCoreApplication.translate(
                "ProjectRow", "Detected port %1 is from %2 (%3)."
            )
            sentences.append(_filled(template, str(found.port), source, words))
        else:
            template = QCoreApplication.translate("ProjectRow", "From %1 (%2).")
            sentences.append(_filled(template, source, words))
        for conflict in row.port_conflicts:
            sentences.append(
                _filled(
                    QCoreApplication.translate("ProjectRow", "%1 says %2."),
                    display_text(conflict.source),
                    str(conflict.port),
                )
            )
    if row.health is not None:
        # The page through `display_text`, as every source above is: the
        # loader refuses a page that is not path-shaped, and this is the
        # widget-side half of that boundary (LWSM-1034 INV-12).
        page = display_text(row.health_path)
        if row.health.code is None:
            sentences.append(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "The site gave no HTTP answer to %1."
                    ),
                    page,
                )
            )
        elif (meaning := code_meaning(row.health.code)) is None:
            sentences.append(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "The site answered HTTP %1 to %2."
                    ),
                    str(row.health.code),
                    page,
                )
            )
        else:
            sentences.append(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "The site answered HTTP %1 (%2) to %3."
                    ),
                    str(row.health.code),
                    meaning,
                    page,
                )
            )
    return " ".join(sentences)


def hidden_name(name: str) -> str:
    """A hidden project's name, as it reads while the toggle is showing them.

    Translated at call time like every other cell, so a language change reaches
    a row that already exists (LWSM-1107).
    """
    return QCoreApplication.translate("ProjectRow", "%1 (hidden)").replace("%1", name)


def project_url(port: int, *, https: bool = False) -> QUrl:
    """`http://localhost:<port>/`, or `https://`, built rather than concatenated.

    `QUrl.setPort` with an integer rather than an f-string, following the rule
    `design.md § Custom project actions` states for user-authored URLs —
    substituting a value into a string before parsing is how
    `http://localhost:0@evil.example/` gets made.

    **On this call site that is consistency, not a hole being closed, and the
    mutation says so:** `port` here is an `int` validated by the registry's
    1-65535 range, so `QUrl(f"http://localhost:{port}/")` produces the identical
    URL and the mutant survives every test. Recorded rather than dressed up as a
    security fix — the live version of this rule is LWSM-1121's `open_url`
    action, where the value is user-authored text.

    **The caller passes the port observed BOUND, not the one requested**:
    `RowView.open_port`. The two differ when a project did not bind the port it
    was given, or its port was changed while it ran. Both read `running (wrong
    port)`, the case Open got wrong every time until LWSM-1519.
    """
    url = QUrl()
    url.setScheme("https" if https else "http")
    url.setHost("localhost")
    url.setPort(port)
    url.setPath("/")
    return url


def utc_stamp() -> str:
    """`added` in the one spelling LWSM-1131 § 4.3 pins.

    Not `datetime.now().isoformat()`: that is **naive**, the loader drops any
    `added` whose parsed `tzinfo` is `None`, and every record this app created
    would lose its timestamp on the next load — leaving the duplicate-port
    tie-break with nothing to compare on exactly the records the app made
    itself.
    """
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class RescanContext:
    """Everything a Rescan needs that the window does not already hold.

    Where the registry is written is NOT here: that is `registry.ProjectsFile`,
    which every other writer shares (LWSM-1358).

    `roots` is passed in rather than read from a settings file: settings
    persistence is LWSM-1018, and a window that read the real config could not
    satisfy `testing-overrides.md § T1`. `scan` and `now` are injected for the same
    reason — the tests supply fakes rather than walking a real tree.
    """

    roots: tuple[Path, ...]
    # Late-bound (LWSM-1280): a default of `scanner.scan` itself is captured
    # when the class is DEFINED, so a `monkeypatch.setattr(scanner, "scan", ...)`
    # never reaches it — CLAUDE.md's default-argument trap in a second costume.
    scan: Callable[[Sequence[Path]], scanner.ScanResult] = field(
        default=lambda roots, **kwargs: scanner.scan(roots, **kwargs)
    )
    now: Callable[[], str] = field(default=lambda: utc_stamp())


@dataclass(frozen=True)
class UpdateContext:
    """What the window needs to offer a running AppImage an update (LWSM-1548).

    `None` in its place means a checkout, which is never offered one and makes
    no request (spec § 3 item 7).
    """

    appimage: str
    # `parse_version(__version__)`; `None` for a version that does not parse,
    # which is then offered nothing.
    installed: update.Version | None
    check_on_start: bool
    skipped: update.Version | None
    # Stores "X.Y.Z" as `Settings.update_skip`; raises as `save_theme` does.
    save_skip: Callable[[str], None]
    # The Update window's remembered (width, height), and its saver
    # (LWSM-1582). `None` opens it at a share of this window's size.
    window_size: tuple[int, int] | None = None
    save_window_size: Callable[[tuple[int, int]], None] | None = None


def _merge_parts(counts: dict[str, int]) -> list[str]:
    """The rendered outcome fragments, in a fixed order, omitting zeroes.

    Split out of `summarise_merge` by LWSM-1148 so an import can render the
    same counts under its own leading word. Both leading words stay literals
    at their own call site rather than becoming an argument, because `lupdate`
    extracts literals and an interpolated one is a string no translator sees.
    """

    new = counts.get(registry.NEW, 0)
    changed = counts.get(registry.CHANGED, 0)
    lost_port = counts.get(registry.NOT_REOBSERVED, 0)
    differs = counts.get(registry.OVERRIDE_DIFFERS, 0)
    duplicate = counts.get(registry.DUPLICATE_IDENTITY, 0)
    missing = counts.get(registry.MISSING, 0)
    # The count goes to `translate` as well: `_notice_summary` says why.
    parts = [
        # The user's digits, not always ASCII ones (known-issue-056, LWSM-1323).
        text.replace("%1", QLocale().toString(count))
        for count, text in (
            (new, QCoreApplication.translate("ProjectRow", "%1 new", None, new)),
            (
                changed,
                QCoreApplication.translate("ProjectRow", "%1 changed", None, changed),
            ),
            (
                lost_port,
                QCoreApplication.translate(
                    "ProjectRow", "%1 port no longer detected", None, lost_port
                ),
            ),
            (
                differs,
                QCoreApplication.translate(
                    "ProjectRow", "%1 override differs", None, differs
                ),
            ),
            (
                duplicate,
                QCoreApplication.translate(
                    "ProjectRow", "%1 duplicate", None, duplicate
                ),
            ),
            (
                missing,
                QCoreApplication.translate("ProjectRow", "%1 missing", None, missing),
            ),
        )
        if count
    ]
    return parts


def _list_join(parts: list[str]) -> str:
    """Join a user-visible list with the translator's separator (L1-L3).

    Not every locale lists with ", " — the row announcement made the same
    separator translatable for that reason (LWSM-1280).
    """
    return QCoreApplication.translate("ProjectRow", ", ", "list separator").join(parts)


def summarise_merge(counts: dict[str, int]) -> str:
    """`MergeResult.counts` as one line, in a fixed order, omitting zeroes.

    Pinned because "a one-line summary" admits both `"Rescan complete"`, which
    satisfies no acceptance criterion, and `"; ".join(reasons)`, which is
    effectively unbounded — the report's cap bounds the entry *list*, not a line
    built by joining it.

    **`unchanged` is counted and never rendered** — it is the one outcome that
    is not news. The duplicate-port flag is likewise not rendered here: § 4.4's
    table has six rows and does not include it, and its entries still reach the
    application log with every other reason.
    """
    parts = _merge_parts(counts)
    if not parts:
        return QCoreApplication.translate("ProjectRow", "Rescan: no changes")
    return QCoreApplication.translate("ProjectRow", "Rescan: %1").replace(
        "%1", _list_join(parts)
    )


def summarise_import(counts: dict[str, int]) -> str:
    """The same counts under the import's leading word (LWSM-1148).

    An import produces only `new`, `changed`, `unchanged` and the duplicate
    flag, so the four remaining fragments are always zero and always omitted —
    `_merge_parts` needs no import-specific ordering.
    """
    parts = _merge_parts(counts)
    if not parts:
        return QCoreApplication.translate("ProjectRow", "Import: no changes")
    return QCoreApplication.translate("ProjectRow", "Import: %1").replace(
        "%1", _list_join(parts)
    )


class _RescanSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _MergeTask(QRunnable):
    """A merge on a pool thread; the write and the UI happen in the slot.

    Both merges resolve every stored and every incoming project path, and
    `Path.resolve()` on a project on a hard-mounted share whose server is down
    blocks in `lstat` for as long as the server stays down. Run inline, that
    froze the window (LWSM-1517). A rescan also scans first, which is slow by
    design.

    The signaller belongs to the **window**, not to this task, for the reason
    `controller._SnapshotTask` records: owning one per task forces
    `setAutoDelete(False)` and nothing on the Python side can then free it.
    """

    # Names the merge in the log.
    what = "merge"

    def __init__(self, signals: _RescanSignals) -> None:
        super().__init__()
        self.signals = signals

    def _merge(self) -> MergeResult | _Imported:
        raise NotImplementedError

    def run(self) -> None:
        # Two layers, exactly as `_SnapshotTask` has: PySide6 **swallows** an
        # exception escaping run() — verified against the pinned 6.11.1 — the
        # process survives at exit 0 and *no signal is emitted*, so the in-flight
        # flag would stay set and Rescan would never re-enable. The outer layer
        # covers the case where the signaller itself is already gone.
        try:
            try:
                merged = self._merge()
            except BaseException as exc:
                log.exception("the %s failed", self.what)
                # `quoted`, never an f-string (LWSM-1255). This lands in
                # `showMessage`, which neither escapes nor clips, and `exc`
                # interpolates a path or launcher name from somebody else's
                # tree — so a newline in one forged a second line of output and
                # a huge name produced a huge status string. `repr` already
                # names the exception type, so the old prefix was redundant as
                # well as unsafe. LWSM-1131 INV-10 is the same rule one surface
                # over, and LWSM-1078, 1102 and 1114 closed this class one call
                # site at a time; the twin below is fixed with it.
                self.signals.failed.emit(quoted(exc))
            else:
                self.signals.done.emit(merged)
        except RuntimeError:
            # The expected case: `shutdown()` abandons a pool whose task then
            # emits into a destroyed signaller. Nobody is left to report to, and
            # a warning class that fires on a normal quit is one people read
            # past — so this one stays below the shipped level.
            log.debug("%s ended with no live signaller", self.what, exc_info=True)
        except BaseException:
            # Anything else is the residual failure both layers exist to
            # prevent: the in-flight flag stays set and Rescan never re-enables
            # (LWSM-1131 § 6). `design.md` sets the app log to INFO, so at DEBUG
            # the one outcome nothing else can catch had no record (LWSM-1251).
            log.warning("the %s ended without reporting", self.what, exc_info=True)


class _RescanTask(_MergeTask):
    """Scan the roots, then merge what was found into the stored records."""

    what = "rescan"

    def __init__(
        self,
        context: RescanContext,
        stored: list[ProjectRecord],
        signals: _RescanSignals,
    ) -> None:
        super().__init__(signals)
        self._context = context
        self._stored = stored

    def _merge(self) -> MergeResult:
        result = self._context.scan(self._context.roots)
        # What the scanner looked at and refused. It bounds and quotes these
        # for an operator, and nothing read them (review-code 2026-10-01
        # L4-H1). The log only: one stray folder in a scan root is a skip, so a
        # banner message would fire on every rescan of every populated machine.
        for reason in result.skipped:
            log.info("rescan: skipped %s", reason)
        merged = registry.merge(
            self._stored, result, self._context.roots, self._context.now
        )
        return replace(merged, skipped=tuple(result.skipped))


class _Imported(NamedTuple):
    """What an import's worker hands the window."""

    merged: MergeResult
    # `profile.folders_on_disk`, of the current folders and the profile's.
    folders: Mapping[str, tuple[str, bool]]


class _ImportTask(_MergeTask):
    """Fold a loaded profile into the stored records (LWSM-1517), and look at
    its scan folders, which a sleeping disk can hold up as long."""

    what = "import"

    def __init__(
        self,
        stored: list[ProjectRecord],
        imported: list[ProjectRecord],
        folders: tuple[Path, ...],
        signals: _RescanSignals,
    ) -> None:
        super().__init__(signals)
        self._stored = stored
        self._imported = imported
        self._folders = folders

    def _merge(self) -> _Imported:
        merged = registry.merge_imported(self._stored, self._imported)
        return _Imported(merged, profile.folders_on_disk(self._folders))


class BrowserPicker(WheelProofComboBox):
    """The row's browser choice, minus a false "focused" on its closed list.

    Qt's accessible list item reports FOCUSED when it is its view's current
    item, whether or not that view has the focus — and a combo box keeps its
    hidden popup list's current item on the chosen entry. So every row's
    closed picker told the accessibility bus that "Auto" had the focus, beside
    the widget that really did (LWSM-1504, measured on a private AT-SPI bus;
    a bare `QComboBox` does the same). The closed list's current item is
    cleared instead. Nothing reads it while the list is closed: the box shows
    its own current text, and `showPopup` puts the list's current item back
    on the chosen entry, so keyboard navigation in the open list starts there.
    Qt's own `showPopup` does not: with the item cleared, the open list
    started at "Auto" whatever was chosen (measured, and pinned by a test).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        # Qt moves the list's current item BEFORE it emits this (measured), so
        # a direct connection clears what the change just set.
        self.currentIndexChanged.connect(self._forget_list_position)

    def showPopup(self) -> None:
        chosen = self.model().index(self.currentIndex(), self.modelColumn())
        self.view().setCurrentIndex(chosen)
        super().showPopup()

    def hidePopup(self) -> None:
        super().hidePopup()
        # A turn later, never here (LWSM-1549). On a pick Qt calls this FIRST
        # and only then reads the list's current item to learn what was picked;
        # cleared here, every pick read as "nothing", the box went blank and
        # the project's saved browser was wiped (0.5.0 and 0.5.1).
        QTimer.singleShot(0, self, self._forget_list_position)

    def _forget_list_position(self) -> None:
        view = self.view()
        if not view.isVisible():
            view.selectionModel().clearCurrentIndex()


class PortCell(QLabel):
    """The port cell, with the server's CPU and memory painted after it.

    The figure is painted in room this label reserves at its far end
    (LWSM-1556), the way the row paints its state glyph, so it is never a
    child of the accessibility tree: as a label it would change every poll,
    and an empty one on a stopped row is an unnamed child (LWSM-1071). The
    row's announcement does not carry it either, so it never re-announces.

    The room is reserved on every row, running or not, so the buttons do not
    move as servers start and stop. The row measures it, from its own font
    as it does every floor (`ProjectRow._apply_text_metrics`), and adds it to
    the port column in `natural_widths`, so the window's minimum width takes
    it in. Not a contents margin, which the window's style sheet resets, and
    not the size hint, which under that sheet rises to the label's minimum
    width and so counted the room twice (both measured 2026-11-30).
    """

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._usage = ""
        self._reserve = 0
        # The cell as it should read, before `fit` elides a socket path.
        self._full = ""
        self._path_first = False

    def usage(self) -> str:
        """The figure painted, or "" for none."""
        return self._usage

    def usage_reserve(self) -> int:
        """The width kept for the figure, in pixels."""
        return self._reserve

    def set_usage_reserve(self, width: int) -> None:
        if width != self._reserve:
            self._reserve = width
            self.update()

    def set_cell_text(self, text: str, *, path_first: bool) -> None:
        """Show `text`; `path_first` says its first line is a socket path,
        which `fit` may elide (LWSM-1020)."""
        self._full = text
        self._path_first = path_first
        self.setText(text)

    def text_width(self) -> int:
        """The widest line the text asks for, without the figure's room.

        From the full text, never the elided one, for `natural_widths`' reason.
        A socket path asks for no more than the widest port line does, so one
        long path cannot push every row past the 600 px lens.
        """
        metrics = self.fontMetrics()
        first, *rest = (
            metrics.horizontalAdvance(line) for line in self._full.split("\n")
        )
        if self._path_first:
            first = min(first, self.widest_port_line())
        return max([first, *rest])

    def widest_port_line(self) -> int:
        """The widest a port line gets, which no socket path may exceed."""
        metrics = self.fontMetrics()
        return max(
            metrics.horizontalAdvance(line)
            for line in (
                port_text(65535),
                QCoreApplication.translate("ProjectRow", "(sources differ)"),
            )
        )

    def fit(self, width: int) -> None:
        """Elide a socket path to a cell `width` wide, keeping its end, which
        names the file. The tooltip and the spoken text carry the whole path."""
        if not self._path_first:
            return
        path, *rest = self._full.split("\n")
        metrics = self.fontMetrics()
        room = width - self._reserve
        # The guard is `ProjectRow._elide_name`'s.
        if metrics.horizontalAdvance(path) > room:
            path = metrics.elidedText(path, Qt.TextElideMode.ElideLeft, room)
        self.setText("\n".join((path, *rest)))

    def set_usage(self, text: str) -> None:
        if text != self._usage:
            self._usage = text
            self.update()

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        if not self._usage:
            return
        metrics = self.fontMetrics()
        gap = metrics.horizontalAdvance(USAGE_GAP)
        room = self.usage_reserve() - gap
        text = metrics.elidedText(self._usage, Qt.TextElideMode.ElideRight, room)
        # Level with the port's own line, the first of the cell's lines, which
        # the label centres as a block.
        inner = self.contentsRect()
        lines = self.text().count("\n") + 1
        block = lines * metrics.lineSpacing() - metrics.leading()
        top = inner.top() + max(0, (inner.height() - block) // 2)
        # The column's far end, which every row shares, so the figures line up.
        # A right-to-left layout mirrors the text to the right, so there the
        # room is at the left.
        if self.isRightToLeft():
            area = QRect(inner.left(), top, room, metrics.height())
            align = Qt.AlignmentFlag.AlignRight
        else:
            area = QRect(inner.right() + 1 - room, top, room, metrics.height())
            align = Qt.AlignmentFlag.AlignLeft
        painter = QPainter(self)
        # The label's own palette and role, so the figure is the port's colour
        # in every theme (INV-24).
        self.style().drawItemText(
            painter,
            area,
            int(align | Qt.AlignmentFlag.AlignVCenter),
            self.palette(),
            self.isEnabled(),
            text,
            QPalette.ColorRole.WindowText,
        )
        painter.end()


class ProjectRow(QFrame):
    """One project. Created once; `update_from` mutates it in place.

    Rebuilding the row on every signal would discard keyboard focus and
    re-announce every unchanged row — undoing at the widget level what the
    controller's change-detection achieves at the signal level.
    """

    # A custom menu entry was chosen: its index among the stored actions,
    # `Broken` ones counted (LWSM-1029 § 4.6).
    custom_action_triggered = Signal(int)

    def __init__(
        self,
        row: RowView,
        theme: Theme,
        parent: QWidget | None = None,
        available_browsers: tuple[browsers.Browser, ...] = (),
    ):
        super().__init__(parent)
        self._theme = theme
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setFrameShape(QFrame.Shape.StyledPanel)

        # Qt's own context menu, not a `contextMenuEvent` of ours (LWSM-1185).
        # `ActionsContextMenu` renders the widget's actions on right-click and
        # on the Menu key, so the row is menu-reachable from the keyboard with
        # nothing here saying so — and there is no `menu.exec()` of ours for a
        # test to have to avoid, which is what an untestable wiring looks like.
        # The log panel (LWSM-1015), first in the menu because reading why a
        # server failed is the commonest reason to open it. Ctrl+L while focus
        # is anywhere in this row: the row has no width left for a fifth
        # button (one lens view, 600 px, and the row measured 599), and a
        # failed row offers it as a button anyway (`_offer_output`).
        self.show_output_action = QAction(self)
        # A key combination, never the string "Ctrl+L": parsing a string
        # translates the modifier names under Qt's own "QShortcut" context.
        self.show_output_action.setShortcut(
            QKeySequence(
                QKeyCombination(Qt.KeyboardModifier.ControlModifier, Qt.Key.Key_L)
            )
        )
        self.show_output_action.setShortcutContext(
            Qt.ShortcutContext.WidgetWithChildrenShortcut
        )
        self.hide_action = QAction(self)
        self.setContextMenuPolicy(Qt.ContextMenuPolicy.ActionsContextMenu)
        self.addAction(self.show_output_action)
        self.addAction(self.hide_action)
        # Withdraws a "yes, run it" (LWSM-1319). Always offered: forgetting is
        # the safe direction, and knowing whether there is anything to forget
        # would mean hashing the launcher on every poll.
        self.forget_trust_action = QAction(self)
        self.addAction(self.forget_trust_action)
        # LWSM-1034 § 4.4: the health check is switched on here, the only
        # per-project control the row has room for. Checkable, so the menu
        # shows whether it is on.
        self.health_action = QAction(self)
        self.health_action.setCheckable(True)
        self.addAction(self.health_action)
        # LWSM-1027: started by a login launch. Checkable for the same reason.
        self.login_action = QAction(self)
        self.login_action.setCheckable(True)
        self.addAction(self.login_action)
        self.health_page_action = QAction(self)
        self.addAction(self.health_page_action)
        # LWSM-1014: the port the app passes as `PORT`. The conflict warning
        # offers the same action as a button (`offer_port_change`).
        self.change_port_action = QAction(self)
        self.addAction(self.change_port_action)
        # LWSM-1020: the unix socket that decides the state in place of a port.
        self.socket_path_action = QAction(self)
        self.addAction(self.socket_path_action)
        # LWSM-1314: the command a start runs, in place of the detected one.
        self.start_command_action = QAction(self)
        self.addAction(self.start_command_action)
        # LWSM-1029: the project's own entries, after a separator, then the
        # window that edits them. The entries are inserted before
        # `custom_actions_action` by `_sync_custom_entries`.
        separator = QAction(self)
        separator.setSeparator(True)
        self.addAction(separator)
        self.custom_actions_action = QAction(self)
        self.addAction(self.custom_actions_action)
        self._custom_entries: list[tuple[QAction, project_actions.Action]] = []

        # Two layouts, not one: the cells and controls across, and the failure
        # message under them (LWSM-1032). A message beside the controls would
        # be horizontal sprawl, which `design.md § Accessibility` rules out in
        # the same breath as it asks for the message to be here at all —
        # "vertical rhythm stays generous, horizontal sprawl does not".
        #
        # The outer layout keeps the widget's default margins so `_glyph_x` is
        # unchanged; the inner one carries the glyph column and no margins of
        # its own, or the two would add up.
        outer = QVBoxLayout(self)
        layout = QHBoxLayout()
        outer.addLayout(layout)

        # The glyph is PAINTED, not labelled (LWSM-1071). It was a QLabel with
        # setAccessibleName(""), which does not hide anything: QAccessibleDisplay
        # falls back to QLabel::text() when the name is empty, so a screen reader
        # walking the row's children found a child named '●'. There is no
        # "ignored" flag for a QWidget, so the only way to keep something out of
        # the tree is for it not to be a widget.
        self._glyph_text = ""
        # Set here as well as in `update_from`, so `paintEvent` can never meet a
        # row without it (LWSM-1280) whatever order construction takes later.
        self._glyph_color = self._theme.state_color(row.status)
        self._view: RowView | None = None
        # contentsMargins() -> QMargins, not getContentsMargins()'s tuple:
        # PySide6 types the latter as `object`, which a checker cannot unpack.
        margins = outer.contentsMargins()
        self._glyph_x = margins.left()
        outer.setContentsMargins(0, margins.top(), 0, margins.bottom())
        self._cells_layout = layout
        # Kept because _apply_text_metrics re-derives the left margin from it on
        # every font change: adding the glyph column to whatever the margin
        # currently is would compound it on each call.
        self._base_margins = margins
        self._glyph_width = 0
        # The name as it should READ, before elision fits it to the column.
        # Set before `_apply_text_metrics`, which measures it.
        self._name_display = display_text(row.name)
        # The column width `apply_column_widths` last handed down. Held rather
        # than read back from the label: `setFixedWidth` does not update
        # `width()` until Qt runs a layout pass, so eliding against `width()`
        # immediately after setting it measures the PREVIOUS width -- which
        # elided "alpha" to "alp…" in a 33 px column.
        self._name_width = 0
        # The port column's, held for the same reason.
        self._port_width = 0
        # Scanned once by MainWindow and handed down, never rescanned per row:
        # the scan reads every desktop entry on the machine (381 of them here),
        # and a row is rebuilt on every rescan.
        self._browsers = available_browsers

        self._state = QLabel(self)
        self._name = QLabel(self)
        self._port = PortCell(self)
        for label in (self._state, self._name, self._port):
            # PlainText explicitly: Qt's default AutoText sniffs for rich text,
            # so a project named with markup would otherwise be rendered as it.
            label.setTextFormat(Qt.TextFormat.PlainText)

        # State cell first — design.md § Accessibility: "the state word is
        # first in the row". Visual order is tab order.
        layout.addWidget(self._state)
        layout.addWidget(self._name)
        layout.addWidget(self._port)

        # Which browser Open uses for THIS project (LWSM-1187). A control among
        # the cells rather than a context-menu entry, on the user's own decision
        # -- it is a per-project setting they want to see at a glance, not one
        # to go hunting for.
        #
        # The first entry is the desktop default and is always present. A
        # project with no choice and a project whose chosen browser has since
        # been uninstalled both land on it, so an uninstalled browser degrades
        # to "the default" rather than to a phantom entry that cannot launch.
        # Its text is set in `update_from`, so a language change reaches it.
        self.browser_box = BrowserPicker(self)
        self.browser_box.addItem("", "")
        for browser in self._browsers:
            self.browser_box.addItem(browser.name, browser.entry_id)
        layout.addWidget(self.browser_box)
        # The buttons, after the cells so the state word is still first in tab
        # order (`design.md § Accessibility`). Created for every row and enabled
        # by status, rather than added and removed as the status changes:
        # rebuilding a row's controls would drop keyboard focus mid-transition,
        # which is exactly when a keyboard user is watching it.
        self.start_button = QPushButton(self)
        self.stop_button = QPushButton(self)
        self.restart_button = QPushButton(self)
        self.open_button = QPushButton(self)
        for button in (
            self.start_button,
            self.stop_button,
            self.restart_button,
            self.open_button,
        ):
            layout.addWidget(button)

        # Every pixel of slack goes here, after the last cell (LWSM-1074).
        # `stretch=1` on the name gave the slack to that label instead, and
        # QLabel aligns left by default — so the name's text stayed put while
        # the port was pinned to the right edge. Measured at 1400 px: name text
        # at x=84, port text at x=1333. design.md § Accessibility names that
        # exact shape ("never name on the far left and state on the far right,
        # which forces a pan and a memory test").
        layout.addStretch(1)

        # Created only when something fails, never kept hidden. A hidden
        # QLabel is still a child of the accessibility tree — measured: it
        # reports `invisible` but it is there, named `''` — and an unnamed
        # child is what LWSM-1071 spent an item removing. It also must not
        # reserve height while empty: a blank line under every row is the
        # horizontal-sprawl problem turned vertical, on a list read one row at
        # a time.
        self._error: QLabel | None = None
        self._error_said = ""
        # "Change port…" under a port-conflict warning (LWSM-1014). Created and
        # destroyed with that warning, for the reason the label is above.
        self._port_button: QPushButton | None = None
        # "View output" under a failed row (LWSM-1015), created and destroyed
        # with the failure for the label's reason above.
        self.output_button: QPushButton | None = None
        self._outer_layout = outer

        self._apply_text_metrics()
        self.update_from(row)

    def custom_entries(self) -> list[QAction]:
        """The project's own menu entries, in menu order (LWSM-1029)."""
        return [entry for entry, _action in self._custom_entries]

    def _sync_custom_entries(self, previous: RowView | None, row: RowView) -> None:
        """Rebuild the entries only when the stored actions changed, so a menu
        open under a poll is not rebuilt under the user; enable each by § 4.5.
        """
        if previous is None or previous.actions != row.actions:
            for entry, _action in self._custom_entries:
                self.removeAction(entry)
                entry.deleteLater()
            self._custom_entries = []
            for index, action in enumerate(project_actions.parse(row.actions)):
                if isinstance(action, project_actions.Broken):
                    continue
                # Doubled, so a label never creates a mnemonic (LWSM-1623).
                entry = QAction(action.label.replace("&", "&&"), self)
                entry.triggered.connect(
                    lambda _checked=False, i=index: self.custom_action_triggered.emit(i)
                )
                self.insertAction(self.custom_actions_action, entry)
                self._custom_entries.append((entry, action))
        running = row.status in RUNNING_STATES
        for entry, action in self._custom_entries:
            entry.setEnabled(
                not (
                    (project_actions.needs_server(action) and not running)
                    or (
                        isinstance(action, project_actions.OpenUrl)
                        and action.with_port
                        and row.open_port is None
                    )
                    or (
                        isinstance(action, project_actions.RunCommand)
                        and row.action_running
                    )
                )
            )

    def _apply_text_metrics(self) -> None:
        """Sizes from the text metric, never a pixel constant (`§ O7`).

        Re-applied on every font change rather than computed once, so
        LWSM-1032's 100-200 % text-size control does not leave these stale.

        That was true only of a font set on *this widget* until LWSM-1119. An
        application-level change — the route a text-size control actually takes
        — delivered no `FontChange` here at all, because the window's style
        sheet makes Qt resolve a font onto every descendant and so marks it
        explicitly set. `MainWindow.changeEvent` now pushes the window font down
        to close that; the sentence above is accurate again, and was the third
        comment in this file found stating an intention as a fact (after
        LWSM-1071 and LWSM-1101).

        The **glyph column is one of them**, and until LWSM-1101 it was not:
        it and the widened left margin were computed once in `__init__` while
        this docstring already claimed otherwise. `paintEvent` clips the glyph
        to that column, so 13 px stayed reserved against 14 px needed at 200 %
        and 22 px at 300 % — a state indicator sliced in half at exactly the
        text size the users who depend on it are running.
        """
        metrics = self.fontMetrics()
        # Held as attributes as well as pushed into the widgets: once
        # `apply_column_widths` has set a shared width, `minimumWidth()` reports
        # that width rather than this floor, so re-reading it to compute the
        # next natural width would make the column monotonic — it would grow
        # when a long-named project appeared and never shrink when it left
        # (LWSM-1145).
        self._state_floor = metrics.horizontalAdvance("stopped_")
        # With the room the CPU and memory figure keeps after it (LWSM-1556),
        # which the cell's size hint carries too, so floor and hint agree.
        self._port.set_usage_reserve(usage_reserve(metrics))
        self._port_floor = (
            metrics.horizontalAdvance("no port_") + self._port.usage_reserve()
        )
        self._name_cap = metrics.horizontalAdvance("x") * NAME_COLUMN_CHARS
        self._state.setMinimumWidth(self._state_floor)
        self._port.setMinimumWidth(self._port_floor)

        # The INNER layout: `self.layout()` is the vertical one that holds it
        # and the failure line, and widening its left margin would indent the
        # message as well as the cells.
        layout = self._cells_layout
        # The widest of every state's glyph, not "●" alone: equal in the fonts
        # measured, but a fallback font for one of them may not be (L1-Q1).
        self._glyph_width = (
            max(metrics.horizontalAdvance(g) for g in STATE_GLYPHS.values())
            + layout.spacing()
        )
        # On the state word's side, which a right-to-left layout mirrors to
        # the right. Qt mirrors the cells but not these margins (measured
        # 2026-11-05, LWSM-1476), so the side is chosen here.
        glyph_left = 0 if self.isRightToLeft() else self._glyph_width
        layout.setContentsMargins(
            self._base_margins.left() + glyph_left,
            self._base_margins.top(),
            self._base_margins.right() + self._glyph_width - glyph_left,
            self._base_margins.bottom(),
        )
        # The browser column is FIXED and capped -- see `BROWSER_COLUMN_CHARS`.
        # It therefore does NOT join `natural_widths`' tuple: every row gets the
        # same width from the same font, so the column is aligned by
        # construction and there is nothing for `_align_columns` to reconcile.
        # The default entry's label counts: it is on every row, and it was the
        # one left out (L06-L1).
        widest = max(
            metrics.horizontalAdvance(text)
            for text in (
                _default_browser_label(),
                *(b.name for b in self._browsers),
            )
        )
        cap = metrics.horizontalAdvance("x") * BROWSER_COLUMN_CHARS
        # Everything in the box that is not text -- arrow, frame, the style
        # sheet's padding -- measured from the style rather than guessed. The
        # arrow alone was 14 px of a 39 px difference, so every name was drawn
        # cut ("Firefo", review-code 2026-10-08 L06-L1).
        furniture = self.browser_box.width() - self._browser_text_room()
        # Floored like `_fit_buttons` does, and for the same reason: the
        # 24px target floor `design-accessibility.md` puts under every
        # clickable thing. The height already took the floor and the width
        # did not (LWSM-1253).
        self.browser_box.setFixedWidth(max(min(widest, cap) + furniture, MIN_TARGET_PX))
        self.browser_box.setMinimumHeight(MIN_TARGET_PX)
        self._apply_browser_tooltip()

        # The buttons are sized from the same metric and so go stale with it.
        # No `hasattr` guard: both callers — the end of `__init__` and a later
        # `FontChange` — run after every widget exists (LWSM-1280).
        self._fit_buttons()

    def show_error(self, message: str, *, say: bool = True) -> None:
        """Put a failure under this row's controls, and announce it.

        Not a separate focusable control: it is not interactive, and a
        screen-reader user reaching it by Tab would have found a stop with
        nothing to do. So it is announced instead, the way `set_status_message`
        is — a row failure replaces the status message, and without this it
        reached a screen reader as nothing at all (L1-M1).
        """
        self._error_said = message
        message = _shown(message)
        if not message:
            # An empty label would sit in the accessibility tree unnamed
            # (LWSM-1071); no message means no label.
            self._drop_error_label()
            return
        if self._error is None:
            self._error = QLabel(self)
            # PlainText for the reason the cells are: a failure interpolates a
            # project's own name and a launcher's own error string.
            self._error.setTextFormat(Qt.TextFormat.PlainText)
            self._error.setWordWrap(True)
            self._error.setFont(self.font())
            self._outer_layout.addWidget(self._error)
        self._error.setText(message)
        self._error.show()
        if say:
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, message))

    def clear_error(self) -> None:
        """Destroy the label rather than blanking it — see `__init__` on why an
        empty one may not be left in the accessibility tree."""
        if self._port_button is not None:
            self._remove_button(self._port_button)
            self._port_button = None
        self._drop_error_label()

    def _drop_error_label(self) -> None:
        if self._error is None:
            return
        self._outer_layout.removeWidget(self._error)
        self._error.deleteLater()
        self._error = None

    def offer_port_change(self) -> None:
        """Put "Change port…" under the warning `show_error` just showed.

        The warning says the port is taken; this is the way out, next to it
        rather than in a menu (LWSM-1014). Left-aligned, so it sits under the
        warning it answers. `_add_button` places it in the tab order, straight
        after this row's other stops.
        """
        if self._port_button is None:
            self._port_button = self._add_button(self.change_port_action)
            self._label_port_button()
            self._fit_buttons()
        self._port_button.show()

    def _offer_output(self, failed: bool) -> None:
        """A "View output" button under the row while it reads `failed`.

        Criterion 5: a server that dies on startup is diagnosable without a
        terminal, and the way to read why sits next to the word saying it
        failed, visible at rest — not only in the context menu, which a
        magnifier user has no reason to look in. Kept apart from
        `clear_error`, which a poll runs on every state change: this follows
        the state itself.
        """
        if failed and self.output_button is None:
            self.output_button = self._add_button(self.show_output_action)
            self._label_output_button()
            self._fit_buttons()
        elif not failed and self.output_button is not None:
            self._remove_button(self.output_button)
            self.output_button = None

    def _add_button(self, action: QAction) -> QPushButton:
        """A button under the row that triggers `action`, left-aligned.

        The other half of `_remove_button`; the caller labels and fits it.
        """
        button = QPushButton(self)
        button.clicked.connect(action.trigger)
        self._outer_layout.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
        # Qt appends a new widget to the END of the window's focus chain: past
        # every later row, the log panel and the notice strip (LWSM-1579). Tab
        # must reach it straight after this row's other stops (`§ O8`): the end
        # of the run of this row's widgets that follows the row in the chain.
        # Not the row's last widget anywhere in the chain: one the row made
        # after the window was built sits out there too, and placing after it
        # left this button past the strip (measured 2026-11-18).
        last: QWidget = self
        widget = self.nextInFocusChain()
        # None is PySide's typing, not a case Qt makes: the chain is a ring.
        while widget is not None and widget is not button and self.isAncestorOf(widget):
            last = widget
            widget = widget.nextInFocusChain()
        QWidget.setTabOrder(last, button)
        return button

    @staticmethod
    def _label_button(button: QPushButton, text: str, accessible: str) -> None:
        """Set a button's text and its accessible name."""
        button.setText(text)
        button.setAccessibleName(accessible)

    def _remove_button(self, button: QPushButton) -> None:
        """Take one of the buttons under the row away, keeping the user's place.

        A keyboard user can be on it when it goes: focus returns to Change
        port... when its dialog closes, and the new port is what removes it.
        Qt would move focus wherever it likes, so it goes to the row, as
        `_apply_button_state` does for a button it disables (LWSM-1518).
        """
        if button.hasFocus():
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._outer_layout.removeWidget(button)
        button.deleteLater()

    def _label_output_button(self) -> None:
        if self.output_button is None:
            return
        self._label_button(
            self.output_button,
            QCoreApplication.translate("ProjectRow", "View output"),
            _filled(
                QCoreApplication.translate("ProjectRow", "View the output of %1"),
                self._name_display,
            ),
        )

    def _label_port_button(self) -> None:
        if self._port_button is None:
            return
        self._label_button(
            self._port_button,
            QCoreApplication.translate("ProjectRow", "Change port…"),
            _filled(
                QCoreApplication.translate("ProjectRow", "Change the port of %1"),
                self._name_display,
            ),
        )

    def error_rect(self) -> QRect | None:
        """Where the failure is on SCREEN, or None if none is shown.

        In global coordinates because that is the only frame in which "next to
        the row that raised it" can be checked — a widget can be inside the
        right parent and painted nowhere near it.
        """
        if self._error is None:
            return None
        return QRect(self._error.mapToGlobal(QPoint(0, 0)), self._error.size())

    def _browser_text_room(self) -> int:
        """The width the browser picker draws its text in: its edit field.

        The one measure both the column's width and the tooltip's "is it cut?"
        read, so they cannot disagree about what fits (L06-L1).
        """
        option = QStyleOptionComboBox()
        self.browser_box.initStyleOption(option)
        return (
            self.browser_box.style()
            .subControlRect(
                QStyle.ComplexControl.CC_ComboBox,
                option,
                QStyle.SubControl.SC_ComboBoxEditField,
                self.browser_box,
            )
            .width()
        )

    def _apply_browser_tooltip(self) -> None:
        """The full browser name in a tooltip whenever the combo cuts it.

        `_elide_name`'s rule applied to the one other control that elides, as
        the name label beside it has done all along (LWSM-1253). A browser name
        longer than the ten-character column is cut, and its tooltip carries it.

        Empty when the text fits, because a tooltip repeating what is already
        on screen is noise — and on a `QWidget`, unlike a `QAction`, an empty
        string really does remove it. The one exception is the default entry,
        shortened to "Auto" so it fits, whose tooltip always says "Default
        browser" (LWSM-1315).

        The combo elides when it PAINTS and its item text stays whole, so a
        screen reader already reads the full name. This is for the sighted
        user, who otherwise cannot read it at all.
        """
        text = self.browser_box.currentText()
        fits = (
            self.browser_box.fontMetrics().horizontalAdvance(text)
            <= self._browser_text_room()
        )
        if self.browser_box.currentIndex() == 0:
            # The default entry is shortened to "Auto" to fit, so its tooltip
            # always carries the words it gave up (LWSM-1315).
            self.browser_box.setToolTip(
                QCoreApplication.translate("ProjectRow", "Default browser")
            )
            return
        self.browser_box.setToolTip("" if fits else _plain_tooltip(text))

    def _fit_buttons(self) -> None:
        """Each button as wide as its own label, not the style's default.

        `design.md § Accessibility` budgets the whole row — name, state, port
        AND controls — to one 600 px lens view at 100 % text, and Fusion's
        `QPushButton` has a minimum width of 80 px whatever it says. Four of
        them spent 344 px of that budget on four words needing about half,
        which put a real sibling's row (`Ants_Projects_Hub_Website`) at 641 px
        — outside the lens, so reading one row meant panning (LWSM-1032).

        From the text metric and re-run on every render, never a pixel
        constant (`§ O7`): the label changes with the language and its width
        changes with the text-size control, and a width settled once would be
        wrong after either. `MIN_TARGET_PX` is a floor rather than a size, so a
        translation that returns an empty string cannot produce a target too
        small to hit.
        """
        metrics = self.fontMetrics()
        # Breathing room derived from the font as well, so it grows with the
        # label rather than pinching it at 200 %.
        padding = metrics.horizontalAdvance("MM")
        for button in (
            self.start_button,
            self.stop_button,
            self.restart_button,
            self.open_button,
            *([self._port_button] if self._port_button is not None else []),
            *([self.output_button] if self.output_button is not None else []),
        ):
            button.setFixedWidth(
                max(metrics.horizontalAdvance(button.text()) + padding, MIN_TARGET_PX)
            )
            # The HEIGHT needs the same floor, and CI is what proved it. The
            # style derives a button's height from the font, so on this
            # developer's machine they came out 25 px and cleared 24 by one
            # pixel — while the runner, whose default font is smaller, made
            # them **22**. That is not a test artefact: it is the promise
            # failing on any machine with a small system font, which is a
            # machine a magnifier user may well be on. A minimum rather than a
            # fixed height, so it still grows with the text-size control.
            button.setMinimumHeight(MIN_TARGET_PX)

    def _starting_width(self) -> int:
        """The widest this start's own counted texts get, 0 when not starting.

        Taken for the whole start, so the buttons move once as it begins and
        once as it ends, and not each time the count gains a digit (LWSM-1637).
        """
        row = self._view
        if row is None or _starting_seconds(row) is None:
            return 0
        slow = _slow_after(row)
        metrics = self.fontMetrics()
        return max(
            metrics.horizontalAdvance(state_text(replace(row, starting_for=seconds)))
            for seconds in (slow - 1, max(slow, 999))
        )

    def _widest_line(self, label: QLabel) -> int:
        """The widest line of `label`'s text, in this row's font."""
        metrics = self.fontMetrics()
        return max(metrics.horizontalAdvance(line) for line in label.text().split("\n"))

    def natural_widths(self) -> tuple[int, int, int]:
        """What this row's three cells would each need on their own.

        Derived from the text currently rendered, never from the width already
        applied — see `_apply_text_metrics` on why reading the floor back would
        ratchet the column.
        """
        return (
            # From the text, never the label's size hint, for the port cell's
            # reason below: once `apply_column_widths` has fixed the width, the
            # hint reports that width back and the column could never shrink
            # (LWSM-1600).
            max(
                self._state_floor,
                self._widest_line(self._state),
                self._starting_width(),
            ),
            # From the FULL name, never from the label: the label holds the
            # elided string, so reading its size hint back would shrink the
            # column, which would elide harder, which would shrink it again --
            # the ratchet this method's docstring warns about, running the other
            # way. Capped per LWSM-1174.
            min(
                self.fontMetrics().horizontalAdvance(self._name_display),
                self._name_cap,
            ),
            # From the text, never the label's size hint: under the window's
            # style sheet that rises to the label's minimum width, which holds
            # the figure's room already (LWSM-1556).
            max(
                self._port_floor,
                self._port.text_width() + self._port.usage_reserve(),
            ),
        )

    def plain_size(self) -> QSize:
        """The room this row takes with a plain port cell and nothing under it.

        What the window's size floor is measured from (LWSM-1637). An error, a
        button or a health answer under the row makes it taller for a while,
        and a state or a port line can widen its cell, and none of them may
        move the window. So those two cells count at the widest they get, and
        at the two lines of a port and where it was found.
        """
        outer = self._outer_layout.contentsMargins()
        margins = self._cells_layout.contentsMargins()
        # The cells whose text never changes with a poll.
        fixed = [
            item.sizeHint()
            for index in range(self._cells_layout.count())
            if (item := self._cells_layout.itemAt(index)) is not None
            and item.widget() not in (None, self._state, self._port)
        ]
        widest_port = max(
            self._port_floor,
            self._port.widest_port_line() + self._port.usage_reserve(),
        )
        frame = 2 * self.frameWidth()
        # Each of the two has the layout's spacing after it, as the others do
        # but the last.
        gaps = (len(fixed) + 1) * self._cells_layout.spacing()
        return QSize(
            widest_state_text(self.fontMetrics())
            + widest_port
            + sum(size.width() for size in fixed)
            + gaps
            + margins.left()
            + margins.right()
            + outer.left()
            + outer.right()
            + frame,
            max(
                2 * self._name.sizeHint().height(),
                *(size.height() for size in fixed),
            )
            + margins.top()
            + margins.bottom()
            + outer.top()
            + outer.bottom()
            + frame,
        )

    def shown_name(self) -> str:
        """The name as it should read, before it is cut to the column."""
        return self._name_display

    def apply_column_widths(self, widths: tuple[int, int, int]) -> None:
        """Adopt the shared column geometry `MainWindow` computed (LWSM-1145).

        Rows are created once and updated in place (LWSM-1131), so this is
        re-applied after every update rather than settled at construction.
        """
        for label, width in zip(
            (self._state, self._name, self._port), widths, strict=True
        ):
            label.setFixedWidth(width)
        self._name_width = widths[1]
        self._port_width = widths[2]
        # Last, because they fit the text to the columns this method has just set.
        self._elide_name()
        self._port.fit(widths[2])

    def _elide_name(self) -> None:
        """Fit the displayed name to the name column, keeping the full one.

        The label carries an elided string; `_name_display` keeps the whole one,
        and it is `_name_display` that the announcement and the tooltip read.
        That does not breach `update_from`'s cell-strings rule: what that rule
        forbids is an accessibility string DRIFTING from what is on screen, and
        elision cannot drift, because the shown string is a pure function of
        this one. The filter is untouched -- `matches` reads `RowView.name`.
        """
        metrics = self.fontMetrics()
        width = self._name_width
        # A guard, not an optimisation: `elidedText` is free to cut a string
        # whose advance merely EQUALS the width it is given, and the column is
        # set to exactly that advance for any name under the cap -- which is
        # every short name in the list.
        if not width or metrics.horizontalAdvance(self._name_display) <= width:
            elided = self._name_display
        else:
            elided = metrics.elidedText(
                self._name_display, Qt.TextElideMode.ElideRight, width
            )
        self._name.setText(elided)
        # Only when something was actually cut. A tooltip repeating the visible
        # text is noise a magnifier user has to read and dismiss.
        hidden = "" if elided == self._name_display else self._name_display
        self._name.setToolTip(_plain_tooltip(hidden))
        # In words as well: with no description set, Qt reads out the tooltip,
        # which is escaped rich text (LWSM-1637).
        self._name.setAccessibleDescription(hidden)

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() in (
            QEvent.Type.FontChange,
            QEvent.Type.LayoutDirectionChange,
        ):
            self._apply_text_metrics()

    def hidden_by_user(self) -> bool:
        """Whether the USER hid this project — never `QWidget.isHidden`.

        The two are one letter apart and answer opposite questions: this one is
        a stored preference, that one is whether the filter has this row off
        screen right now. A row hidden by the filter is not hidden by the user,
        and the toggle that shows hidden projects must not resurrect it.
        """
        return self._view is not None and self._view.hidden

    def matches(self, needle: str) -> bool:
        """Whether this row survives the filter (LWSM-1040).

        `casefold`, not `lower`: a project name is a directory name, and the
        case the filesystem holds is not always the case the user types.

        Name only, deliberately. Filtering on the port as well would make a row
        appear and disappear as its port is detected or lost, which is a list
        that moves under a magnifier for reasons the user did not cause.
        """
        if not needle:
            return True
        view = self._view
        return view is not None and needle in view.name.casefold()

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """Enter starts or stops this project (LWSM-1040).

        It CLICKS the button rather than calling the controller, so which
        action is legal in which state stays stated once, in
        `_apply_button_state`. A second copy of that rule here would be free to
        drift from the buttons this key press stands in for.

        **Except while starting, where Enter does nothing at all.** Stop stays
        live while our own child starts, so a slow start can be cancelled
        (LWSM-1372) — and clicking it from here let a second press, or key
        auto-repeat, cancel the start the first press made (review-code
        2026-10-08 L06-M1). Cancelling is a click on Stop, never a key press
        that also means "start".

        **A held key acts once**: its repeats outlast the start and would then
        stop the server they had just started (LWSM-1637).

        Start is offered before Stop because they are mutually exclusive:
        `_apply_button_state` enables Start only when not running, not in
        transition and not failed with our child alive, and Stop (`can_stop`)
        only when running, failed with our child alive, or our own child is
        starting, the case handled above. The order is what happens when
        neither is enabled, not a precedence between two live actions.

        Only when the row ITSELF has focus. A button outside a dialog and a
        non-editable combo box both ignore Return, so the key bubbles up here
        from Open, Restart or the browser picker — and clicking Stop for it
        stopped the server the user was trying to open (review-code
        2026-10-01).
        """
        # `focusWidget()` names the child that last took focus inside this
        # row, which `QApplication.focusWidget()` does not do for a window that
        # is not active.
        focus = self.focusWidget()
        from_child = focus is not None and focus is not self
        # STARTING alone: while stopping, `_apply_button_state` disables both
        # buttons already, so naming it here would be a dead condition.
        starting = (
            self._view is not None and self._view.status is ProjectStatus.STARTING
        )
        if (
            not from_child
            and not starting
            and event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
        ):
            if is_held_enter(event):
                event.accept()
                return
            for button in (self.start_button, self.stop_button):
                if button.isEnabled():
                    button.click()
                    event.accept()
                    return
        super().keyPressEvent(event)

    def focus_ring_width(self) -> int:
        """Derived from the text metric, never a pixel constant (`§ O7`).

        The formula is `outline.focus_ring_width`'s, shared with every Fusion
        control's ring so the two cannot drift apart (LWSM-1349).
        """
        return focus_ring_width(self.fontMetrics())

    def mousePressEvent(self, event: QMouseEvent) -> None:
        """A click on a row that already has focus drops its ring.

        Qt clears the window's `WA_KeyboardFocusChange` when a click MOVES
        focus, and leaves it set when the clicked widget already had it
        (measured 2026-10-22), so the row clears it and repaints itself.
        """
        super().mousePressEvent(event)
        self.window().setAttribute(Qt.WidgetAttribute.WA_KeyboardFocusChange, False)
        self.update()

    def _glyph_left(self) -> int:
        """The glyph column's left edge, beside the state word (LWSM-1476)."""
        if self.isRightToLeft():
            return self.width() - self._base_margins.right() - self._glyph_width
        return self._glyph_x

    def paintEvent(self, event: QPaintEvent) -> None:
        """Paint the state glyph, and the focus ring `QFrame` does not.

        The glyph is painted rather than put in a `QLabel` so it stays out of
        the accessibility tree entirely (LWSM-1071).

        `QFrame` renders only its frame and `StyledPanel` never consults
        `State_HasFocus`, so before this the focused and unfocused renders were
        byte-identical and Tab moved an invisible caret (LWSM-1070).
        `coding-overrides.md § O8` requires a visible focus ring, `design.md
        § Accessibility` calls it the thing a magnifier user's "where am I?"
        depends on entirely, and WCAG 2.4.7 requires it outright.

        Only when the keyboard moved focus here, as Fusion decides for every
        other control: a click focuses the row and draws no ring (user,
        LWSM-1425).
        """
        super().paintEvent(event)

        glyph_painter = QPainter(self)
        glyph_painter.setPen(self._glyph_color)
        glyph_painter.drawText(
            # Centred on the STATE CELL rather than on the row, which are the
            # same rectangle until a failure line is shown and are not
            # afterwards — the glyph would drift down the taller row and sit
            # beside nothing (LWSM-1032).
            QRect(
                self._glyph_left(),
                self._state.y(),
                self._glyph_width,
                self._state.height(),
            ),
            Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignHCenter,
            self._glyph_text,
        )
        glyph_painter.end()

        # Qt sets the window's flag when Tab, Backtab or a shortcut moves focus
        # and clears it on any mouse press, so it says how focus arrived.
        keyboard = self.window().testAttribute(
            Qt.WidgetAttribute.WA_KeyboardFocusChange
        )
        if not (self.hasFocus() and keyboard):
            return

        width = self.focus_ring_width()
        painter = QPainter(self)
        painter.setPen(QPen(self._theme.focus_ring_color(), width))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        # Inset by half the pen, which straddles the path it is given: a
        # rectangle on the widget edge would lose its outer half to clipping and
        # render at half the width this method promises.
        inset = width / 2
        painter.drawRect(QRectF(self.rect()).adjusted(inset, inset, -inset, -inset))
        # Ended explicitly, as the glyph painter above is, rather than left to
        # the object's destruction (known-issue-056, LWSM-1323).
        painter.end()

    def _apply_button_state(self, row: RowView) -> None:
        """Labels and enablement, both derived from the one status.

        **Both overlay states disable Start and Restart, and stopping disables
        Stop too.** A second Stop while one is in flight would signal a group
        whose leader may already be reaped, and a Start during a stop is the
        race the pre-flight check exists to refuse — so the disable is
        correctness rather than politeness. Stop stays live while our own child
        or a unit's start is pending, which is how a slow start is cancelled
        (LWSM-1372).

        `unknown` means nobody has looked yet, so Start is offered and Stop is
        not: starting something that turns out to be running is refused by the
        pre-flight check with a reason, while stopping something nobody has
        observed has nothing to signal.
        """
        self.start_button.setText(QCoreApplication.translate("ProjectRow", "Start"))
        self.stop_button.setText(QCoreApplication.translate("ProjectRow", "Stop"))
        self.restart_button.setText(QCoreApplication.translate("ProjectRow", "Restart"))
        self.open_button.setText(QCoreApplication.translate("ProjectRow", "Open"))
        status = row.status
        in_transition = status in (ProjectStatus.STARTING, ProjectStatus.STOPPING)
        running = status in RUNNING_STATES
        # ADR-0004's `failed` with our child still alive: the port was taken
        # after the pre-flight. The child is ours to stop, and a Start would
        # only be refused as already running (LWSM-1011).
        failed_ours = status is ProjectStatus.FAILED and row.supervised
        # Not on a foreign server we hold no child for: its set can be
        # stopped, but nothing of ours would start in its place (ADR-0004).
        foreign_only = status is ProjectStatus.RUNNING_FOREIGN and not row.supervised
        can_restart = (running and not foreign_only) or failed_ours
        # Our own child or containers, with nothing to find a server by: no port
        # known, or a socket nobody can look at (LWSM-1020, LWSM-1628). A Start
        # would only be refused as already running.
        ours_unseen = status is ProjectStatus.UNKNOWN and row.supervised
        # A start of our own child can be stopped before it binds: that needs
        # no socket table, so it is the way out when none can be read, and it
        # cancels a slow start (LWSM-1372). So can a start through a unit: it
        # holds no child and ends only on evidence, so Stop is its way out.
        can_stop = (
            running
            or failed_ours
            or ours_unseen
            or (
                status is ProjectStatus.STARTING
                and (row.supervised or row.service_start)
            )
        )
        # `not in_transition` appears once, on Start, and that is not an
        # oversight on the other three. The overlay REPLACES the status, so
        # `running` and `in_transition` are mutually exclusive — a guard on
        # Stop, Restart or Open would be dead code, and a mutation removing it
        # survived every test, which is what a redundant condition looks like
        # from the outside. Start is the one that needs it: `not running` is
        # true while starting, so without the guard a second click would spawn
        # a second server (`coding.md § 1.1`).
        # `row.stopping` is the third condition and not a fourth spelling of
        # the first: the overlay is gone by the time it matters (LWSM-1191).
        start_ok = (
            not in_transition
            and not running
            and not row.stopping
            and not failed_ours
            and not ours_unseen
        )
        # Never on a unix socket: there is no address to give a browser (the
        # user, 2026-12-07; LWSM-1020).
        on_socket = row.socket_path is not None
        can_open = running and not on_socket
        # Focus first, then disable. Qt moves focus off a widget as it is
        # disabled and does not bring it back, so a keyboard user who pressed
        # Start lost their place in the list. The row is focusable and is the
        # project they were acting on (known-issue-050, LWSM-1323;
        # `design-accessibility.md`: the app never steals focus).
        if any(
            button.hasFocus() and not ok
            for button, ok in (
                (self.start_button, start_ok),
                (self.stop_button, can_stop),
                (self.restart_button, can_restart),
                (self.open_button, can_open),
            )
        ):
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self.start_button.setEnabled(start_ok)
        # Running is the whole condition, ours or not (LWSM-1012). The
        # `row.managed` gate that used to sit here was an INTERIM: ADR-0004 asks
        # for disclosure before acting on a foreign server, never for the action
        # to be withheld, and the app exists to manage servers started at logon
        # as much as ones it launched (user decision, 2026-09-06). The dialog is
        # `MainWindow._may_act_on`, which every one of these three goes through.
        self.stop_button.setEnabled(can_stop)
        self.restart_button.setEnabled(can_restart)
        # Running is the whole condition here too. ADR-0004 carries the threat
        # model: `chdir()` is free, so any local process can bind a project's
        # port, and opening a browser on it is localhost phishing with this
        # app's credibility behind it. Its mitigation is the disclosure dialog
        # naming the holder, which `_open_project` goes through
        # (`MainWindow._may_act_on`); the old managed-only gate was its interim.
        #
        # **Not** enabled while starting: there is no bound port yet, so the
        # browser would open on nothing and the user would blame the app rather
        # than the wait.
        self.open_button.setEnabled(can_open)
        # A foreign server is the one case the row cannot explain by itself:
        # these three act on it only after a disclosure dialog, and the user
        # should know that before the click (LWSM-1297).
        #
        # Narrow to that case on purpose. A tooltip on every state is noise
        # that teaches the user to ignore the one that carries a reason.
        #
        # Each control says what `MainWindow._may_act_on` will do for it. Stop
        # and Restart act on our own child whenever the supervisor holds one,
        # and then ask nothing; Open must know who holds the port, which only
        # `managed` answers, so a server of ours whose port we cannot confirm
        # still asks — and must not be called a stranger's (LWSM-1295).
        foreign = running and not row.managed and not row.supervised
        unconfirmed = running and not row.managed and row.supervised
        if not foreign:
            stranger_text = ""
        elif on_socket:
            stranger_text = QCoreApplication.translate(
                "ProjectRow",
                "%1 is running, but this manager did not start it. You will "
                "be shown what is holding the socket before anything happens.",
            ).replace("%1", self._name_display)
        else:
            stranger_text = QCoreApplication.translate(
                "ProjectRow",
                "%1 is running, but this manager did not start it. You will "
                "be shown what is holding the port before anything happens.",
            ).replace("%1", self._name_display)
        unconfirmed_text = (
            QCoreApplication.translate(
                "ProjectRow",
                "This manager started %1, but cannot confirm it is what holds "
                "the port. You will be shown what holds it before anything opens.",
            ).replace("%1", self._name_display)
            if unconfirmed
            else ""
        )
        open_text = (
            QCoreApplication.translate(
                "ProjectRow",
                "This project serves on a unix socket, which a browser cannot open",
            )
            if on_socket
            else stranger_text or unconfirmed_text
        )
        for gated, explanation in (
            (self.stop_button, stranger_text),
            # Only a Restart that can act says what acting will show: a
            # disabled one promising a dialog is a promise a screen reader
            # reads aloud and the button cannot keep (L06-L2).
            (self.restart_button, stranger_text if can_restart else ""),
            (self.open_button, open_text),
        ):
            gated.setToolTip(_plain_tooltip(explanation) if explanation else "")
            # A tooltip never appears on keyboard focus, and nothing important
            # may be hover-only (`design-accessibility.md`; L1-L4). The
            # description is what a screen reader reads after the name.
            gated.setAccessibleDescription(explanation)
        # An accessible name of its own on each, because the label alone reads
        # as "Start" three times over in a list of three projects (`§ O8`).
        for button, accessible in (
            (self.start_button, QCoreApplication.translate("ProjectRow", "Start %1")),
            (self.stop_button, QCoreApplication.translate("ProjectRow", "Stop %1")),
            (
                self.restart_button,
                QCoreApplication.translate("ProjectRow", "Restart %1"),
            ),
            (
                self.open_button,
                QCoreApplication.translate("ProjectRow", "Open %1 in a browser"),
            ),
        ):
            # `_name_display`, never the label: since LWSM-1174 the label holds
            # an ELIDED name, and "Start customer-dash…" is not a control
            # anybody can identify by ear.
            button.setAccessibleName(accessible.replace("%1", self._name_display))
        # Last, because it measures the labels this method has just set.
        self._fit_buttons()

    def apply_theme(self, theme: Theme) -> None:
        """Adopt a new palette and re-render (LWSM-1031).

        The `update_from` short-circuit caches `_glyph_color`, and LWSM-1111
        named this as the live edge the day the palette could change: a theme
        swap with an unchanged `RowView` would leave the glyph painted in the
        old palette while the *word* follows the new one, because the word is
        restyled by the sheet and the glyph is painted from that cached value.
        Going through `_rerender` is the fix that comment predicted.

        The focus ring needs no separate step: `paintEvent` reads
        `self._theme.focus_ring_color()`, and `_rerender` requests the repaint.
        """
        self._theme = theme
        self._rerender()

    def retranslate(self) -> None:
        """Re-render every cell from the `RowView` already held.

        `update_from` short-circuits on an unchanged view (LWSM-1076), which is
        right for a poll tick and wrong for a language change: the data did not
        change, the words for it did. Without this a translator installed
        *after* the window was built never reached an existing row, while a row
        built afterwards rendered translated — so § 4.4's stated reason for
        translating at call time was untrue as written (LWSM-1107).

        The metrics first: the room kept for the CPU and memory figure is
        measured from translated words (LWSM-1556).
        """
        self._apply_text_metrics()
        self._rerender()
        if self._error is not None:
            self._error.setText(_shown(self._error_said))

    def _rerender(self) -> None:
        """Re-run `update_from` past its own equality guard.

        Shared by `retranslate` and `apply_theme` because both change how the
        held `RowView` should be *rendered* without changing the view itself,
        which is exactly the case the guard is wrong for. `update()` runs even
        with no view held, so a row that has never been populated still
        repaints its ring in the new palette.

        Says what it is rather than nulling `_view` to sneak past the guard
        (LWSM-1175). That trick worked on the guard and had collateral one line
        below it: `update_from` also clears the row's failure message, on the
        grounds that the state has moved on — which is true of a poll tick and
        false of a re-render. Both keys are the same question, so one flag
        answers both.
        """
        if self._view is not None:
            self.update_from(self._view, rerendering=True)
        self.update()

    def update_from(self, row: RowView, *, rerendering: bool = False) -> None:
        if row == self._view and not rerendering:
            # `_sync_rows` calls this on EVERY row on every signal, and only
            # `QLabel::setText` short-circuits — `setStyleSheet` and
            # `setAccessibleName` do not, and the announcement below certainly
            # does not. Without this guard the announcement turns a
            # once-a-second no-op into a once-a-second re-announcement of every
            # unchanged row: the failure INV-13 exists to prevent, arriving by
            # another route. `RowView` is frozen, so the comparison is free.
            #
            # It also caches `_glyph_color`, and that is a live edge the moment
            # the palette can change: a theme swap with an unchanged RowView
            # would leave the glyph in the old palette while the *word* follows
            # the new one, because the word is restyled by the sheet and the
            # glyph is painted from this cached value. `apply_theme` handles it
            # through `_rerender` (LWSM-1031).
            return
        previous, self._view = self._view, row
        # The state has moved on, so a failure describing the old one is now a
        # lie — and a magnifier user reading one row at a time has nothing else
        # on screen to contradict it (LWSM-1032). Cleared here rather than on a
        # timer: what makes the message stale is the state changing. The state
        # is the status and the port or socket, not the whole view: the starting counter
        # changes it once a second, and a browser choice or a health answer
        # says nothing about a failure, so either one erased it unread
        # (LWSM-1518).
        #
        # Not on a re-render, which reaches this line with the SAME view: a
        # theme or language change invalidates nothing (LWSM-1175). The user it
        # hurt is the one switching to a high-contrast theme in order to read
        # the message they were then shown losing.
        if not rerendering and (
            previous is None
            or (previous.status, previous.effective_port, previous.socket_path)
            != (row.status, row.effective_port, row.socket_path)
        ):
            self.clear_error()

        # .get, not [...]: this runs inside a signal handler, so an unmapped
        # state would be a UI crash rather than a missing glyph — and LWSM-1011
        # adds four states. The word still carries the state either way.
        self._glyph_text = STATE_GLYPHS.get(row.status, "")
        self._glyph_color = self._theme.state_color(row.status)
        # The glyph is painted, so unlike the labels below it needs an explicit
        # repaint request — nothing else marks the row dirty.
        self.update()

        self._state.setText(state_text(row))
        # Named for `port_cell_spoken`'s reason: what a screen reader hears.
        # A label with a name of its own also stops Qt announcing every change
        # of its text, which here is the counter, once a second (LWSM-1402).
        self._state.setAccessibleName(state_spoken(row))
        # The marker is rendered TEXT, not a colour and not an accessibility-only
        # string. Colour alone carries no meaning to a screen reader, and the
        # announcement below is built from the rendered cells precisely so no
        # accessibility string can drift from what is on screen.
        name = display_text(row.name)
        self._name_display = hidden_name(name) if row.hidden else name
        self._elide_name()
        self.hide_action.setText(
            QCoreApplication.translate("ProjectRow", "&Show this project")
            if row.hidden
            else QCoreApplication.translate("ProjectRow", "&Hide this project")
        )
        self.forget_trust_action.setText(
            QCoreApplication.translate("ProjectRow", "Ask &before starting again")
        )
        self.health_action.setText(
            QCoreApplication.translate("ProjectRow", "Check that the site &answers")
        )
        # `setChecked` emits `toggled`, never `triggered`, which is the one the
        # window connects: a poll cannot write the registry through this.
        self.health_action.setChecked(row.health_check)
        self.login_action.setText(
            QCoreApplication.translate("ProjectRow", "Start when I &log in")
        )
        self.login_action.setChecked(row.start_at_login)
        self.health_page_action.setText(
            QCoreApplication.translate("ProjectRow", "Change the page it &checks…")
        )
        self.change_port_action.setText(
            QCoreApplication.translate("ProjectRow", "Change the &port…")
        )
        # A port typed here would do nothing while the socket decides.
        self.change_port_action.setEnabled(row.socket_path is None)
        self.socket_path_action.setText(
            QCoreApplication.translate("ProjectRow", "&Unix socket…")
        )
        self.start_command_action.setText(
            QCoreApplication.translate("ProjectRow", "Start co&mmand…")
        )
        self.custom_actions_action.setText(
            QCoreApplication.translate("ProjectRow", "Custom ac&tions…")
        )
        self._sync_custom_entries(previous, row)
        self._label_port_button()
        self.show_output_action.setText(
            QCoreApplication.translate("ProjectRow", "View &output")
        )
        self._offer_output(row.status is ProjectStatus.FAILED)
        self._label_output_button()
        self._port.set_cell_text(
            port_cell_text(row), path_first=row.socket_path is not None
        )
        if self._port_width:
            self._port.fit(self._port_width)
        # One phrase when spoken: a line break read aloud is a pause in the
        # middle of "port 5005 (confirmed)", or nothing at all (LWSM-1393).
        self._port.setAccessibleName(port_cell_spoken(row))
        # Hover for a pointer, the description for a screen reader; the
        # disagreement itself is in the cell text above (LWSM-1385 § 4.5).
        detail = port_detail(row)
        usage = "" if row.usage is None else usage_text(row.usage)
        # The figure is painted elided where the column is narrow, so the whole
        # of it is here for a pointer and for a magnifier user (LWSM-1600). In
        # the cell's description, not its name or the row's announcement: it
        # changes every poll and must not re-announce (`PortCell`).
        # The description is the tooltip's own words, never left empty beside
        # it: Qt then reads out the tooltip, which is escaped rich text
        # (LWSM-1637).
        whole = f"{detail}\n{usage}" if detail and usage else detail or usage
        self._port.setToolTip(_plain_tooltip(whole))
        self._port.setAccessibleDescription(whole)
        self.setAccessibleDescription(detail)
        self._port.set_usage(usage)

        # Signals blocked: this runs once a second from the poll, and the user's
        # own `currentIndexChanged` handler writes projects.json. Without the
        # blocker every tick would rewrite the registry with the value it just
        # read -- a write loop that would look like nothing at all until the
        # disk activity was noticed.
        with QSignalBlocker(self.browser_box):
            self.browser_box.setItemText(0, _default_browser_label())
            index = self.browser_box.findData(row.browser or "")
            # -1 means the stored browser is not installed any more. Fall back to
            # the default entry; the id stays in the file, so reinstalling the
            # browser restores the choice (`browsers.by_id` takes the same view).
            self.browser_box.setCurrentIndex(index if index >= 0 else 0)
        # The blocker also stopped the signal that clears the closed list's
        # current item, and Qt had already moved it, so a row with a chosen
        # browser reported it focused (LWSM-1504, by this route LWSM-1518).
        self.browser_box._forget_list_position()
        # Which project this picker is for, for the same reason each button
        # names its project: the visible label reads as "Firefox" three times
        # over in a list of three projects (`§ O8`). Not folded into the row's
        # announcement below, which is built from the CELL strings -- a control
        # announces itself when it takes focus.
        #
        # The DESCRIPTION, not the name (LWSM-1315): Qt's combo box reports its
        # current text as its accessible name and ignores `setAccessibleName`,
        # measured 2026-09-25, so this never reached a screen reader while it
        # was set as the name.
        self.browser_box.setAccessibleDescription(
            # The full name, for the buttons' reason above.
            QCoreApplication.translate("ProjectRow", "Browser for %1").replace(
                "%1", self._name_display
            )
        )
        self._apply_browser_tooltip()

        self._apply_button_state(row)

        # A property, not composed CSS: the rule lives in the theme's generated
        # style sheet (LWSM-1077). Qt does not re-evaluate a style-sheet selector
        # when the dynamic property it matches on changes, so the widget has to
        # be re-polished or it keeps the colour it was last polished with.
        #
        # Deleting these three lines was tried, on the strength of two tests
        # that stayed green without them — both were insensitive to it.
        # `test_the_state_word_takes_its_colour_from_the_status` is the one that
        # can see it, and it goes red immediately.
        self._state.setProperty(Theme.STATE_PROPERTY, row.status.value)
        style = self._state.style()
        style.unpolish(self._state)
        style.polish(self._state)

        # Built from the rendered cell strings, glyph excluded, so there is no
        # accessibility-only string that can drift from what is on screen.
        # The separator is the translator's (LWSM-1280): not every locale lists
        # with ", ". Filled in ONE pass, so a name holding "%3" cannot inject.
        # The name goes LAST, after "named" (LWSM-1342, the user 2026-10-01):
        # in the middle, a project named "x, running, port 80" read as a
        # running row, and the facts must come before anything a name holds.
        parts = {
            "1": self._state.accessibleName(),
            "2": self._name_display,
            "3": self._port.accessibleName(),
        }
        announced = re.sub(
            r"%([123])",
            lambda match: parts[match.group(1)],
            QCoreApplication.translate("ProjectRow", "%1, %3, named %2"),
        )
        # `setAccessibleName` itself tells AT-SPI, once per changed name and not
        # at all for an equal one: measured on the bus 2026-11-05 (LWSM-1477),
        # PySide6 6.12. A `NameChanged` raised here as well, on LWSM-1076's
        # belief that Qt sent none, made every state change announce twice.
        # The equal-name silence is also what keeps a view change no screen
        # reader can hear, such as `managed` (LWSM-1141), from re-announcing.
        self.setAccessibleName(announced)


def _tree_intro(changes: int, *, on_socket: bool) -> str:
    """The foreign-stop dialog's first line; `_confirm_tree_dialog` says what
    `changes` counts. Each is a whole sentence, so a translation can inflect it.
    """
    if changes >= KEEPS_CHANGING:
        if on_socket:
            return QCoreApplication.translate(
                "ProjectRow",
                "The processes keep changing while you decide. %1's socket is "
                "held by these right now. Stop the ones listed? A process "
                "that starts after this is not stopped.",
            )
        return QCoreApplication.translate(
            "ProjectRow",
            "The processes keep changing while you decide. %1's port is "
            "held by these right now. Stop the ones listed? A process "
            "that starts after this is not stopped.",
        )
    if changes:
        if on_socket:
            return QCoreApplication.translate(
                "ProjectRow",
                "The processes changed while you were deciding. %1's socket is "
                "now held by these. Stop all of them?",
            )
        return QCoreApplication.translate(
            "ProjectRow",
            "The processes changed while you were deciding. %1's port is "
            "now held by these. Stop all of them?",
        )
    if on_socket:
        return QCoreApplication.translate(
            "ProjectRow",
            "%1's socket is held by a server this manager did not start. "
            "Stopping it stops all of these processes:",
        )
    return QCoreApplication.translate(
        "ProjectRow",
        "%1's port is held by a server this manager did not start. "
        "Stopping it stops all of these processes:",
    )


def _application() -> QApplication | None:
    """The running `QApplication`, or None.

    `QApplication.instance()` is typed as returning the `QCoreApplication` base,
    which has no palette, font or style hints, so every caller here would read
    as calling methods that do not exist (LWSM-1066). Checking the type once
    makes that true instead of assumed.
    """
    app = QApplication.instance()
    return app if isinstance(app, QApplication) else None


def _desktop_is_dark() -> bool | None:
    """Whether the desktop asks for a dark palette, or None if it did not say.

    Qt tracks this itself and updates it live, so no D-Bus and no portal.
    `Unknown` is reported as None rather than as light: not knowing and being
    told light are different answers, and only one of them should fall through
    to the documented dark default.
    """
    app = _application()
    if app is None:
        return None
    scheme = app.styleHints().colorScheme()
    if scheme == Qt.ColorScheme.Unknown:
        return None
    return scheme == Qt.ColorScheme.Dark


class _UseWatch(QObject):
    """Notes a click or a key press on the window it filters (LWSM-1616)."""

    _INPUT = frozenset(
        {
            QEvent.Type.MouseButtonPress,
            QEvent.Type.NonClientAreaMouseButtonPress,
            QEvent.Type.KeyPress,
            QEvent.Type.TouchBegin,
        }
    )

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self.used = False

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        if event.type() in self._INPUT:
            self.used = True
        return False


def _known_theme_id(theme_id: str, imported: Mapping[str, Theme]) -> str:
    """`theme_id`, or the default for an id no palette has, which
    `theme_for_id` shows anyway: the menu ticks the id, so an unknown one
    ticked nothing (LWSM-1613). `imported` holds the user's own themes."""
    known = theme_id in THEMES or theme_id in imported or theme_id == FOLLOW_SYSTEM
    return theme_id if known else DEFAULT_THEME


def _default_save_path(file_name: str) -> str:
    """Where a Save dialog suggests saving: Documents, or home. Never the
    working folder, which may be a scanned project the app must not write into
    (`coding-overrides.md` § O3, LWSM-1613)."""
    folder = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.DocumentsLocation
    )
    if not folder or not Path(folder).is_absolute():
        folder = str(Path.home())
    return str(Path(folder) / file_name)


def _menu_text(name: str) -> str:
    """A name someone else chose, as a menu entry: every `&` doubled, so it is
    shown and never makes a keyboard letter."""
    return display_text(name).replace("&", "&&")


def _id_of_theme(theme: Theme) -> str:
    """The id naming `theme`, for a caller that passed a palette and no id.

    Identity rather than equality: what is wanted is the entry this object came
    from, and two palettes holding equal values would still be two entries. A
    `Theme` built outside `THEMES` — which several tests do — names none of
    them and gets the default, because the picker's checkmark has to land
    somewhere and the default is where it landed before ids existed here.
    """
    for name, candidate in THEMES.items():
        if candidate is theme:
            return name
    return DEFAULT_THEME


class _RowScroller(QScrollArea):
    """The scrolled list. Moving to a row shows where the row starts.

    Where the rows are wider than the window, which only a screen too narrow
    for the text size makes them, the list scrolls sideways (LWSM-1637). Qt
    scrolls a row too wide to fit to its far end, past its state and name.
    """

    def show_row(self, row: QWidget) -> None:
        self.ensureWidgetVisible(row)
        self.show_start()

    def show_start(self) -> None:
        bar = self.horizontalScrollBar()
        bar.setValue(bar.minimum())

    def focusNextPrevChild(self, following: bool) -> bool:
        """Tab; Qt has scrolled to what it reached by the time it returns."""
        moved = super().focusNextPrevChild(following)
        if isinstance(self.window().focusWidget(), ProjectRow):
            self.show_start()
        return moved


class _RowList(QWidget):
    """The widget holding the rows. A class of its own so that
    `_accessible_for` can tell assistive technology it is a list."""


def _accessible_for(_class_name: str, obj: QObject) -> QAccessibleWidget | None:
    """Give a row and its container the roles of a list (LWSM-1348).

    A row is a `QFrame`, which Qt presents as a Border and AT-SPI as a panel,
    and the container as a filler (read off the accessibility bus,
    2026-10-01), so nothing told a screen reader these were items of a list.
    `QAccessibleWidget` keeps the widget's accessible name, so the row's
    announcement is unchanged. Anything else returns None and gets Qt's own
    interface.

    Not held on the Python side: Qt's accessibility cache owns what this
    returns and deletes it with the widget. A stress run creating and
    destroying 50 rounds of 20 rows, then exiting, was clean (measured
    2026-10-01).
    """
    if isinstance(obj, ProjectRow):
        return QAccessibleWidget(obj, QAccessible.Role.ListItem)
    if isinstance(obj, _RowList):
        return QAccessibleWidget(obj, QAccessible.Role.List)
    return None


_accessible_factory_installed = False


def _install_accessible_factory() -> None:
    """Once per process: Qt keeps every factory installed, so a second would
    run alongside the first."""
    global _accessible_factory_installed
    if not _accessible_factory_installed:
        QAccessible.installFactory(_accessible_for)
        _accessible_factory_installed = True


def _notice_row(parent: QWidget) -> tuple[QWidget, QLabel, QPushButton, QHBoxLayout]:
    """One notice in the strip: its text and its button, hidden until used,
    and the layout holding them, whose margins the strip measures by."""
    row = QWidget(parent)
    layout = QHBoxLayout(row)
    text = QLabel(row)
    # Wrapped, never elided: the whole message is the point of showing it.
    text.setWordWrap(True)
    # PlainText for the cells' reason: a message carries names from
    # hand-edited files and scanned folders, and `AutoText` would render their
    # markup. The status bar this replaced drew it literally.
    text.setTextFormat(Qt.TextFormat.PlainText)
    layout.addWidget(text, 1)
    button = QPushButton(row)
    button.setMinimumSize(MIN_TARGET_PX, MIN_TARGET_PX)
    layout.addWidget(button)
    row.hide()
    return row, text, button, layout


# What `_confirm_dialog` takes after the project, in its order, then the
# fingerprint a yes binds to.
_TrustQuestion = tuple[
    tuple[
        str,
        tuple[str, ...],
        tuple[tuple[str, str], ...],
        int | None,
        tuple[str, ...],
        bool,
    ],
    str,
]


class MainWindow(QMainWindow):
    # The window has closed for good and the app should end (LWSM-1017). With
    # a tray, closing the last window no longer ends the app on its own.
    quit_requested = Signal()
    # The first close that hid the window in the tray, ever: the tray says the
    # app is still running (LWSM-1017).
    first_hidden_to_tray = Signal()

    def __init__(
        self,
        controller: ProjectController,
        theme: Theme,
        notices: list[str],
        parent: QWidget | None = None,
        *,
        rescan: RescanContext | None = None,
        projects_file: registry.ProjectsFile | None = None,
        load: LoadResult | RegistryError | None = None,
        confirm: Callable[
            [
                Path,
                str,
                tuple[str, ...],
                tuple[tuple[str, str], ...],
                int | None,
                tuple[str, ...],
                bool,
            ],
            bool,
        ]
        | None = None,
        disclose: Callable[[Path, object], bool] | None = None,
        confirm_tree: Callable[[Path, Tree, int], bool] | None = None,
        confirm_first_run: Callable[
            [list[ProjectRecord], tuple[str, ...]], list[ProjectRecord] | None
        ]
        | None = None,
        open_url: Callable[[QUrl], bool] | None = None,
        list_browsers: Callable[[], browsers.LoadResult] | None = None,
        open_settings: Callable[[], None] | None = None,
        save_scan_roots: Callable[[Sequence[Path]], None] | None = None,
        save_theme: Callable[[str], None] | None = None,
        theme_id: str | None = None,
        read_high_contrast: Callable[[], bool | None] | None = None,
        read_dark: Callable[[], bool | None] | None = None,
        text_scale: int = MIN_TEXT_SCALE,
        save_text_scale: Callable[[int], None] | None = None,
        choose_profile_to_save: Callable[[], str | None] | None = None,
        choose_profile_to_open: Callable[[], str | None] | None = None,
        profile_extras: Callable[[], tuple[tuple[str, str], ...]] | None = None,
        apply_profile_extras: Callable[
            [profile.ProfileExtras, bool, Mapping[str, tuple[str, bool]]], str
        ]
        | None = None,
        confirm_profile_preferences: Callable[[profile.ProfileExtras], bool]
        | None = None,
        position: tuple[int, int] | None = None,
        size: tuple[int, int] | None = None,
        maximized: bool = False,
        save_geometry: Callable[[Rect | None, bool, bool], None] | None = None,
        place: PlaceWindow | None = None,
        single_key_shortcuts: bool = True,
        error_markers: tuple[str, ...] = DEFAULT_ERROR_MARKERS,
        updates: UpdateContext | None = None,
        tray_notice_shown: bool = False,
        save_tray_notice_shown: Callable[[bool], None] | None = None,
        ask_restore: Callable[[list[str]], bool] | None = None,
        confirm_stop_all: Callable[[list[str], list[str]], bool] | None = None,
        confirm_command: Callable[[Path, tuple[str, ...]], bool] | None = None,
        edit_actions: Callable[
            [Path, str, tuple[project_actions.Action | project_actions.Broken, ...]],
            tuple[project_actions.Action | project_actions.Broken, ...] | None,
        ]
        | None = None,
        theme_store: ThemeStore | None = None,
        choose_theme_to_open: Callable[[], str | None] | None = None,
        choose_theme_to_save: Callable[[], str | None] | None = None,
        ask_theme: Callable[[Question], bool] | None = None,
    ) -> None:
        super().__init__(parent)
        self._controller = controller
        self._theme = theme
        # Both optional so a window can still be built with nothing to rescan —
        # which is what every pre-LWSM-1131 test does, and what a session with
        # no scan roots configured would do. No context, no button: an enabled
        # control that cannot work is worse than an absent one.
        # Rescan needs both; every other writer needs only the file (LWSM-1358).
        self._rescan = rescan if projects_file is not None else None
        self._projects_file = projects_file
        self._load = load
        self._rescan_in_flight = False
        # The records the merge in flight started from, so the edits made while
        # it runs can be told apart from what it changed (LWSM-1597).
        self._merge_base: list[ProjectRecord] = []
        # What `start_rescan`'s caller asked to keep in front of the result.
        self._rescan_note = ""
        self._show_hidden = False
        # `ProjectController._stopped`, on the window's own worker. Set by
        # `shutdown()` and checked in the rescan slots, because a merge that
        # finishes after teardown would otherwise run `save()` and
        # `set_records()` against an already-torn-down window and controller —
        # INV-16's race, one pool along (LWSM-1139). Cutting the connections
        # instead cannot close it: a `QMetaCallEvent` already posted is
        # dispatched regardless of any later disconnect (LWSM-1098).
        self._stopped = False
        # Injected so the tests never open a real modal: a dialog's `exec()`
        # in a test blocks the event loop with nothing to click it, which is a
        # hang rather than a failure.
        self._confirm = confirm if confirm is not None else self._confirm_dialog
        # LWSM-1029's two modals, injected for `confirm`'s reason: the question
        # before an unconfirmed command, and the Custom actions window.
        self._confirm_command = (
            confirm_command
            if confirm_command is not None
            else self._confirm_command_dialog
        )
        self._edit_actions = (
            edit_actions if edit_actions is not None else self._edit_actions_dialog
        )
        # ADR-0004's disclosure, injected for `confirm`'s reason. A separate
        # seam rather than a second use of that one: the trust gate asks "may
        # this launcher run?" about a file in the project, and this asks "is
        # this really your server?" about a process the app did not start.
        self._disclose = disclose if disclose is not None else self._disclose_dialog
        # ADR-0004's foreign-stop confirmation (LWSM-1301), injected for
        # `confirm`'s reason. It names a whole process set, not one holder.
        self._confirm_tree = (
            confirm_tree if confirm_tree is not None else self._confirm_tree_dialog
        )
        # Set by `_apply_rescan` just before it asks, for the real dialog.
        self._first_run_units_unavailable = False
        # LWSM-1008's confirmation, injected for `confirm`'s reason.
        self._confirm_first_run = (
            confirm_first_run
            if confirm_first_run is not None
            else self._first_run_dialog
        )
        # Injected for the same reason as `confirm`: a test that reached
        # `QDesktopServices.openUrl` would launch the developer's browser.
        self._open_url = open_url if open_url is not None else QDesktopServices.openUrl
        # Resolved in the body, never as a default argument: a default bound to
        # the function object is captured when `def` runs and can never be
        # monkeypatched, which cost LWSM-1033 a cycle and nearly cost a second.
        #
        # Scanned ONCE, here. It reads every desktop entry on the machine (381
        # of them as measured 2026-08-24), so doing it per row or per poll would
        # put a directory walk on the once-a-second path.
        found = (browsers.installed if list_browsers is None else list_browsers)()
        self._browsers = found.browsers
        # A start hands the project its chosen browser too (LWSM-1586).
        controller.set_browsers(found.browsers)
        # The ids whose entry could not be parsed (LWSM-1250). `by_id` answers
        # `None` for those and for an id that was never on the machine, and
        # `_open_project` has to tell the user which — "not installed" about a
        # browser that IS installed sends them to reinstall it.
        self._browsers_refused = found.refused
        # False when the scan stopped at its time or entry bound (LWSM-1340):
        # an id it never reached is a third reason `by_id` answers `None`, and
        # "not installed" is as wrong for it as for a refused one.
        self._browsers_complete = found.complete
        # An injected seam, and the reason LWSM-1146 could land without
        # LWSM-1018: this item owns the BAR, not the dialog. The dialog arrives
        # as an argument rather than as an edit to `_build_menus`.
        self._save_scan_roots = save_scan_roots
        self._open_settings = (
            open_settings if open_settings is not None else self._settings_unavailable
        )
        # LWSM-1548. Set before `_build_menus`, which adds "Check for updates"
        # only for an AppImage.
        self._updates = updates
        self._update_skipped = updates.skipped if updates is not None else None
        self._update_releases: list[update.Release] = []
        # Set while an installed update's waiter has not yet said it runs.
        self._relaunch: tuple[update.Relaunch, QSocketNotifier, QTimer] | None = None
        self._update_offer: update.Release | None = None
        self._update_check: QObject | None = None
        self._update_dialog: QDialog | None = None
        # LWSM-1017: whether closing hides to the tray, whether this close is a
        # quit, which it never hides, and whether the window is hidden there.
        self._hides_to_tray = False
        self._quitting = False
        self._hidden_in_tray = False
        self._tray_notice_shown = tray_notice_shown
        self._save_tray_notice_shown = save_tray_notice_shown
        # How a hidden window is brought back before it asks something; the
        # entry point hands in the routine a second launch uses (LWSM-1035).
        self._bring_forward: Callable[[], None] = self.show
        # LWSM-1035's two questions, injected for `confirm`'s reason.
        self._ask_restore = (
            ask_restore if ask_restore is not None else self._ask_restore_dialog
        )
        self._confirm_stop_all = (
            confirm_stop_all
            if confirm_stop_all is not None
            else self._confirm_stop_all_dialog
        )
        # A seam, and the one that defaults to doing NOTHING rather
        # than to the real thing. `confirm` and `open_url` can default to the
        # real behaviour because a test that never triggers them never reaches
        # it; this one would write to the developer's own
        # ~/.config/localwebservermanager/settings.json the moment a test
        # exercised the picker. `build_window` injects the real saver, the way
        # it already injects `rescan` and `load`.
        self._save_theme = save_theme
        # LWSM-1630. The user's own themes and, by id, how each looks. None on a
        # machine with nowhere to keep them, and then none can be imported.
        self._theme_store = theme_store
        self._own_themes: dict[str, Theme] = (
            imported_themes(theme_store.themes) if theme_store is not None else {}
        )
        # Its choosers and its question, injected for `confirm`'s reason.
        self._choose_theme_to_open = (
            choose_theme_to_open
            if choose_theme_to_open is not None
            else self._pick_theme_to_open
        )
        self._choose_theme_to_save = (
            choose_theme_to_save
            if choose_theme_to_save is not None
            else self._pick_theme_to_save
        )
        self._ask_theme = ask_theme if ask_theme is not None else self._ask_dialog
        # LWSM-1244. The window has always been handed a resolved `Theme` and
        # never the id that chose it, which is fine while every id names a
        # palette and is not once `follow-system` names a rule instead: the
        # checkmark, the re-resolve on a desktop change and what gets saved all
        # need the id the user picked, not the palette it currently resolves to.
        # Defaulted rather than required, so every caller that predates this —
        # which is every test that builds a window from a `Theme` alone — keeps
        # working and gets the id whose palette it passed.
        self._theme_id = (
            _known_theme_id(theme_id, self._own_themes)
            if theme_id is not None
            else _id_of_theme(theme)
        )
        # The id the settings hold when it names nothing here, until a theme is
        # chosen: removing that theme's own file then saves the default.
        self._unusable_theme_id = theme_id if theme_id != self._theme_id else None
        # A seam, defaulting to the real reader for `place`'s reason
        # rather than `save_theme`'s: reading a preference writes nothing, so a
        # test that never switches to follow-system never reaches it. What a
        # test must not do is let it RUN — it spawns `dbus-send`, so an
        # unsubstituted one makes the suite depend on whether the machine it
        # runs on happens to have a settings portal, which is the ambient-state
        # dependency `conftest.py` pins `XDG_SESSION_TYPE` to avoid.
        self._read_high_contrast = (
            appearance.high_contrast
            if read_high_contrast is None
            else read_high_contrast
        )
        # A seam, and it is injected for a reason the others are
        # not: the offscreen platform the suite runs under IGNORES
        # `QStyleHints.setColorScheme` outright — measured, the value stays
        # `Unknown` and `colorSchemeChanged` never fires — so there is no way to
        # drive Qt's own answer from a test. Without this seam the whole
        # light/dark half of follow-system would be unverifiable, which is the
        # same shape as `QIcon.fromTheme` returning null under offscreen.
        self._read_dark = _desktop_is_dark if read_dark is None else read_dark
        # Read on the first follow-system resolution and kept — see
        # `_resolved_theme_id` for why it is not re-read.
        self._high_contrast: bool | None = None
        # True while the one retry after a timed-out read is scheduled.
        self._contrast_retry_pending = False
        # Seconds the build has spent waiting on the session bus (LWSM-1484).
        # The contrast read and the KWin check share `placement.DBUS_TIMEOUT_S`
        # between them rather than taking it each, so a wedged bus costs the
        # window one bound and not one per question.
        self._startup_bus_spent = 0.0
        # Resolved HERE rather than by the caller, and that is the whole reason
        # the id is passed alongside the palette. `build_window` holds the id
        # but cannot resolve it: Qt's colour scheme is only readable once a
        # `QApplication` exists, and the palette below is applied to that
        # application. So the caller passes what it has — the id, and the
        # palette that id names when it names one — and the window does the one
        # step only it is in a position to do.
        if self._theme_id == FOLLOW_SYSTEM:
            theme = theme_for_id(self._resolved_theme_id(FOLLOW_SYSTEM))
            self._theme = theme
        # A seam, same shape and same reason as `save_theme`: a test
        # that exercises the picker must not write to the developer's own
        # settings.json. Kept separate from `save_theme` rather than widened
        # into one `save(Settings)` because this window does not hold a
        # `Settings` — it is given a `Theme`, which carries no id — and the
        # merge that stops one field overwriting the other belongs where the
        # file is read, which is `__main__`.
        self._save_text_scale = save_text_scale
        # Two seams (LWSM-1148), and they default to the real
        # thing for `confirm`'s reason rather than `save_theme`'s: a file dialog
        # writes nothing by itself, and a test that never triggers one never
        # reaches it. What a test must not do is OPEN one — a real
        # `QFileDialog.getSaveFileName` in a test blocks the event loop with
        # nobody to click it, which is a hang rather than a failure. That is the
        # same hazard `SettingsDialog.choose_directory` is injected for.
        self._choose_profile_to_save = (
            choose_profile_to_save
            if choose_profile_to_save is not None
            else self._pick_profile_to_save
        )
        # LWSM-1033 / ADR-0007. Position and size arrive SEPARATELY, because
        # they are separately knowable: a Wayland session can record a size and
        # cannot record a position at all (`placement.position_is_readable`
        # carries the measurement). Joined into one rectangle, a Wayland
        # session would forget the size it does know. `maximized` is separate
        # again, because a maximised window still has a normal size to come
        # back to.
        self._remembered_pos = position
        self._remembered_size = size
        self._remembered_maximized = maximized
        self._geometry_restored = False
        # Set once the deferred placement has had its turn, and then by any
        # move: a late KWin answer restores the position only while False.
        self._placement_tick_done = False
        self._moved_since_placement_tick = False
        # Any click or key press after it, for the same guard (LWSM-1616).
        self._use_watch = _UseWatch(self)
        self._single_key_shortcuts = single_key_shortcuts
        # A seam, and it defaults to doing nothing for `save_theme`'s
        # reason rather than `confirm`'s: this one fires on every close, so a
        # test that closed a window would write that window's geometry into the
        # developer's own settings.json — and unlike the theme picker, closing
        # is something a test does by accident.
        self._save_geometry = save_geometry
        # `place` defaults to the REAL function while still being injected. ADR-0007
        # requires the verification to be behavioural — the window ends up at the
        # coordinates, never that a call was made — so a test must run the real
        # arithmetic and the real script generation. What it substitutes is one argument
        # further down: `functools.partial(place_window, environ=..., run=...)` drives
        # the Wayland branch with a stand-in for KWin and leaves everything this project
        # wrote in the path.
        #
        # `None` rather than `placement.place_window` as the default, for the reason
        # `placement_available` carries: a default argument is bound when the function
        # is DEFINED, so a `monkeypatch.setattr` on the module never reaches one. That
        # cost a cycle once in `placement.py` already, and here it decides whether a
        # `build_window` test can keep its hands off the real compositor at all.
        self._place = placement.place_window if place is None else place
        self._choose_profile_to_open = (
            choose_profile_to_open
            if choose_profile_to_open is not None
            else self._pick_profile_to_open
        )
        # LWSM-1558. The preferences and scan folders a profile carries live in
        # `__main__`, beside the controller and supervisor they apply to, so
        # both halves are seams. Without them, export writes projects only and
        # import leaves a profile's extras alone and asks nothing.
        self._profile_extras = profile_extras
        self._apply_profile_extras = apply_profile_extras
        # Injected for `confirm`'s reason: a real modal in a test is a hang.
        self._confirm_profile_preferences = (
            confirm_profile_preferences
            if confirm_profile_preferences is not None
            else self._confirm_profile_preferences_dialog
        )
        # The extras of the import in flight and the user's answer, held from
        # the question until the merge has been written (spec § 4.5 step 5).
        self._import_extras: tuple[profile.ProfileExtras, bool] | None = None
        # The size the DESKTOP asked for, captured before we scale anything, so
        # every later step multiplies it rather than the size now on screen —
        # otherwise 150 % then 200 % lands at 300 % and 100 % never returns.
        # It assumes the application font is still the desktop's when the
        # window is built, which holds because `build_window` runs once per
        # process and applies the stored scale through this window.
        app = _application()
        # Through `QFontInfo`, never `QFont.pointSizeF()` (LWSM-1256): a font set
        # with `setPixelSize` — an ordinary desktop configuration — answers -1
        # there, which made the guard in `set_text_scale` false and the whole
        # control a silent no-op. `QFontInfo` resolves the font as it will
        # actually be rendered and converts pixels to points. Measured against
        # the pinned PySide6: -1.0 against 12.0 for one font.
        self._base_point_size = (
            QFontInfo(app.font()).pointSizeF() if app is not None else 0.0
        )
        self._text_scale = MIN_TEXT_SCALE
        # QCoreApplication.translate under the file's one context, not
        # `self.tr(...)` — tr resolves under the *class*, so this string landed
        # in "MainWindow" (and Qt then walked QMainWindow, QWidget, QObject and
        # QPaintDevice looking for it) while every other string in this file is
        # in `"ProjectRow"`. § 4.4 asks for one place for a translator to look.
        self.setWindowTitle(self._window_title())
        # On the APPLICATION, not on `self`. `setStyleSheet` below installs
        # QStyleSheetStyle, and that re-resolves every descendant's palette from
        # the application palette — so a `self.setPalette(...)` themed the window
        # frame and nothing inside it. Verified on live widgets: `window` carried
        # WindowText=#1b1b1f while the central widget, the row and all three
        # cell labels carried Fusion's #000000. The light default hid it,
        # because Fusion's black is *darker* than the `text` token so contrast
        # was accidentally better; a dark theme rendered the name and port at
        # 1.25:1 and 1.27:1 against § T8's 4.5:1 floor (LWSM-1118).
        #
        # Application-wide is also the right scope rather than a workaround:
        # the theme governs P05's dialogs and P09's tray as much as this window,
        # and LWSM-1031's switcher will re-apply it here. The window inherits it
        # like every other widget, so the `self.setPalette` that used to sit here
        # became redundant and was removed with it — a line no test could redden
        # is the LWSM-1113 defect this pass exists to close.
        if app is not None:
            # The style first: `setStyle` re-polishes, and the palette goes on
            # after it (LWSM-1337, LWSM-1349).
            install_outline_style(app)
            app.setPalette(theme.to_palette())
        # Set once for the whole window; rows carry a state property the rules
        # in it select on.
        self.setStyleSheet(theme.style_sheet())
        # Before the central widget, because `_apply_default_geometry` measures
        # the bar as chrome the list does not get.
        self._build_menus()
        # Connected AFTER the menus, deliberately: the slot re-enters
        # `set_theme`, which ticks an entry in `_theme_actions`, and a slot that
        # raised would do it silently — PySide swallows an exception out of a
        # slot Qt invoked, prints it, and carries on (measured, LWSM-1176).
        if app is not None:
            app.styleHints().colorSchemeChanged.connect(self._on_color_scheme_changed)

        central = QWidget(self)
        outer = QVBoxLayout(central)
        # Kept, because `_apply_window_metrics` re-derives the margin and the
        # spacing from the font on every change and a local would be gone by
        # then (LWSM-1257), and so the geometry code need not ask Qt for a layout
        # it types as possibly absent (LWSM-1066).
        self._outer = outer
        self._apply_window_metrics()
        # ONE strip carrying both controls (LWSM-1040), not one strip each.
        # Every row of chrome is a row the list does not get, and this window
        # is read through a magnifier — so the filter box joins the strip
        # LWSM-1149 already built rather than taking a second one.
        # `_apply_default_geometry` measures the strip whole for that reason.
        #
        # Created before the scroll area and after the menu bar, because Qt's
        # default tab order follows construction order among siblings and
        # `design.md § Accessibility` requires tab order to follow visual
        # order.
        self._filter = QLineEdit(central)
        # Same floor as the row's buttons, for the same reason and found by the
        # same CI run: the runner rendered this box 22 px high.
        self._filter.setMinimumHeight(MIN_TARGET_PX)
        self._filter.textChanged.connect(self._apply_filter)
        # LWSM-1156. `returnPressed` rather than a branch in the window's
        # `keyPressEvent`: a `QLineEdit` consumes Return and emits this, so the
        # key never reaches the window at all, and `ProjectRow`'s own Return —
        # which clicks that row's enabled button — keeps its meaning without
        # anything here naming it. That is Qt's propagation doing the
        # separating, the same way it already stops a digit typed into this box
        # from jumping to a project.
        self._filter.returnPressed.connect(self._focus_first_match)
        strip = QHBoxLayout()
        strip.addWidget(self._filter)
        # Between the two controls, so the filter keeps its natural width at
        # the left and Rescan stays pinned right.
        strip.addStretch(1)
        # LWSM-1035. Beside Rescan, at the floor its comment gives; enabled
        # only while something it would stop is running.
        self.stop_all_button = QPushButton(central)
        self.stop_all_button.setMinimumSize(MIN_TARGET_PX, MIN_TARGET_PX)
        self.stop_all_button.clicked.connect(self.stop_all)
        strip.addWidget(self.stop_all_button)
        self._rescan_button: QPushButton | None = None
        self._rescan_pool: QThreadPool | None = None
        self._rescan_signals: _RescanSignals | None = None
        if self._rescan is not None:
            # Unlabelled here: `_retranslate_strip` below sets the text, so one
            # place owns it and the two cannot drift (LWSM-1177).
            self._rescan_button = QPushButton(central)
            # The filter box's floor, for its reason: a small system font drew
            # this 19 px high (L2-M3).
            self._rescan_button.setMinimumSize(MIN_TARGET_PX, MIN_TARGET_PX)
            # Visual order is tab order, and the button is a real QPushButton so
            # it is focusable and carries its own accessible name from its text
            # (`§ O8`).
            # Pushed to the right rather than a control stretched across the
            # whole window (LWSM-1149). A full-width button reads as the
            # window's primary purpose, and rescanning is not what the user
            # came here to do.
            strip.addWidget(self._rescan_button)
            self._rescan_button.clicked.connect(self._start_rescan)
        # An import merges on the same worker (LWSM-1517), and profiles need no
        # rescan context (LWSM-1358), so the pool is built for either. A
        # private pool, not the global instance: teardown must wait for this
        # window's own worker and nothing else, which is `ProjectController`'s
        # reasoning on its poll. One thread, and `_rescan_in_flight` covers
        # both merges, so one runs at a time.
        self._import_signals: _RescanSignals | None = None
        self._make_merge_worker()
        # Which merge is in flight, for the give-up message.
        self._merge_kind = ""
        self._merge_watchdog = QTimer(self)
        self._merge_watchdog.setSingleShot(True)
        self._merge_watchdog.timeout.connect(self._give_up_on_merge)
        # After the branch: the strip is added whether or not it got a button,
        # because the filter box is in it either way.
        outer.addLayout(strip)
        self._strip = strip
        # The list scrolls (LWSM-1149). Without this the window's minimum
        # height is every row it holds, so a user with twenty projects gets a
        # window taller than the screen that cannot be shrunk — the opposite
        # failure to the one this item was filed for, and worse.
        _install_accessible_factory()
        self._rows_host = _RowList()
        self._rows_layout = QVBoxLayout(self._rows_host)
        self._rows_layout.setContentsMargins(0, 0, 0, 0)
        self._rows_layout.addStretch(1)
        self._scroll = _RowScroller(central)
        self._scroll.setWidgetResizable(True)
        # No frame: the rows are already framed, and a box round the box is the
        # chrome this item exists to remove.
        self._scroll.setFrameShape(QFrame.Shape.NoFrame)
        # No tab stop either: frameless, it showed no ring, so focus seemed to
        # vanish. Each row is a stop, and Tab scrolls it into view (LWSM-1581).
        self._scroll.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self._scroll.setWidget(self._rows_host)
        outer.addWidget(self._scroll, 1)
        # The log panel (LWSM-1015), under the list and hidden until a row
        # asks for it: after the list in visual order, so after it in tab
        # order too. `logpanel.py` says why it is not a window of its own.
        self._log_panel = LogPanel(central, min_target=MIN_TARGET_PX)
        self._log_panel.closed.connect(self._on_log_closed)
        self._log_panel.set_error_markers(error_markers)
        outer.addWidget(self._log_panel, 1)
        # Window-level feedback (LWSM-1345), in one strip at the foot of the
        # window that is always there at one height (LWSM-1579, the user
        # 2026-11-18). The banners it replaced sat above the list and showed and
        # hid, so every row jumped whenever a notice came or went, and the user
        # asked that nothing move unless the window's size changes. Below the
        # log panel, so opening the panel moves the strip with the window's
        # edge rather than moving the rows. A notice stays until dismissed or
        # replaced: one that timed out could expire while the magnifier was
        # elsewhere. Never a status bar: `statusBar()` builds one.
        self._notices = QFrame(central)
        notices_layout = QVBoxLayout(self._notices)
        notices_layout.setContentsMargins(0, 0, 0, 0)
        self._notice_scroll = QScrollArea(self._notices)
        self._notice_scroll.setWidgetResizable(True)
        # The frame is the scroller's, not the strip's: the scroller is a tab
        # stop, and the outline style draws the focus ring on a frame
        # (review-code 2026-11-18 L01-M1).
        self._notice_scroll.setFrameShape(QFrame.Shape.StyledPanel)
        self._notice_scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff
        )
        notices_layout.addWidget(self._notice_scroll)
        notice_host = QWidget()
        self._notice_list = QVBoxLayout(notice_host)
        self._notice_list.setContentsMargins(0, 0, 0, 0)
        self._notice_list.setSpacing(0)
        self._banner, self._banner_text, self._banner_dismiss, self._notice_cells = (
            _notice_row(notice_host)
        )
        self._banner_dismiss.clicked.connect(lambda: self.set_status_message(""))
        # The update offer's own row, so a message never replaces it (LWSM-1548
        # § 4.5). Built for every window, shown only with an offer.
        self._update_banner, self._update_banner_text, self._update_banner_open, _ = (
            _notice_row(notice_host)
        )
        self._update_banner_open.clicked.connect(self.open_update_window)
        self._no_notices = QLabel(notice_host)
        self._no_notices.setObjectName(Theme.QUIET_LABEL_NAME)
        # Indented like a notice's text, so the two read as the same place.
        self._no_notices.setContentsMargins(self._notice_cells.contentsMargins())
        for widget in (self._banner, self._update_banner, self._no_notices):
            self._notice_list.addWidget(widget)
        self._notice_list.addStretch(1)
        self._notice_scroll.setWidget(notice_host)
        outer.addWidget(self._notices)
        self._retranslate_strip()
        self._fit_notice_strip()
        # Which project the panel shows, so a poll can keep its notice true
        # and Escape can go back to that row.
        self._log_path: Path | None = None
        self.setCentralWidget(central)

        self._rows: dict[Path, ProjectRow] = {}
        self._load_error: QLabel | None = None
        self._load_error_said = ""
        # What writes the banner's text, asked again in a new language.
        self._banner_says: Callable[[], str] = str
        self._geometry_applied = False
        # The size the user had, and the size the app then made of it. A side
        # still at the second is not one the user has changed since. No window
        # is -1 wide, so at first neither side matches.
        self._size_before_growth = QSize(-1, -1)
        self._size_grown_to = QSize(-1, -1)
        # The height the open log panel has the window grown by.
        self._panel_room = 0
        # Lets go of the last screen's `availableGeometryChanged`.
        self._leave_screen: Callable[[], object] | None = None
        # What the floor was last measured for: each row's name.
        self._floor_names: dict[Path, str] = {}
        # Whether a floor waits for the window to stop being tiled.
        self._floor_held_back = False
        # Before `_sync_rows`, and the order is load-bearing at both ends. The
        # menu must already exist, because a scale restored from settings.json
        # arrives with no action triggered and has to set its own checkmark.
        # And the geometry must NOT have been applied yet: `_sync_rows` sizes
        # the window to its rows, so scaling afterwards leaves a window
        # measured for 100 % text holding 175 % text. `changeEvent` reaches
        # `_align_columns` from here with no rows yet, which returns early.
        # The notices go in the strip, whose height is fixed and already
        # counted in the opening height (LWSM-1579), so their place here is
        # free.
        if notices:
            self.set_status_message(lambda: self._notice_summary(notices))
        self.set_text_scale(text_scale, remember=False)
        self._sync_rows()
        controller.projects_changed.connect(self._sync_rows)
        controller.projects_changed.connect(self._sync_stop_all)
        self._sync_stop_all()
        # Queued: the offer is emitted inside the poll's slot, and a modal
        # dialog there would run the next poll inside this one.
        controller.restore_offered.connect(
            self._offer_restore, Qt.ConnectionType.QueuedConnection
        )
        # Opens waiting to hear whether their server speaks https: the row as it
        # was at the click, and the server it named (LWSM-1632).
        self._opening: dict[Path, tuple[RowView, HolderIdentity | None]] = {}
        controller.scheme_found.connect(self._finish_open)
        controller.action_failed.connect(self._report_failure)
        controller.port_taken.connect(self._offer_port_change)
        controller.action_done.connect(self._report_done)
        controller.confirmation_required.connect(self._ask_to_trust)
        controller.command_confirmation_required.connect(self._ask_to_run_command)
        controller.command_finished.connect(self._report_command)
        controller.confirmed_ports_changed.connect(self._save_confirmed_ports)
        controller.login_start_missed.connect(self._say_login_missed)
        controller.stopped_on_its_own.connect(self._say_stopped)

    def _say_login_missed(self, names: object) -> None:
        """Name in the banner what a login launch did not start (LWSM-1027)."""
        if isinstance(names, tuple) and names:
            self.set_status_message(lambda: login_missed_text(names))

    def _say_stopped(self, names: object) -> None:
        """Name in the banner what stopped on its own (LWSM-1555)."""
        if isinstance(names, tuple) and names:
            self.set_status_message(lambda: stopped_text(names))

    def _build_menus(self) -> None:
        """The bar every later item hangs off (LWSM-1146).

        The window had one Rescan button and nowhere else to put anything, so
        this exists to be attached to: themes (LWSM-1031), Centre on screen
        (LWSM-1033), logs (P08), quit-to-tray (P09). It owns the bar only —
        the settings dialog is LWSM-1018's, and reaches this through
        `_open_settings` rather than through an edit to this method.

        Every label carries an `&` mnemonic, so the bar is keyboard-reachable
        as it stands (`§ O8` clause 2); LWSM-1040 owns keyboard access proper
        and this must not foreclose it. A `QAction`'s accessible name comes
        from its text, which is clause 1, and the text is the state, which is
        clause 3. The labels are set in `_retranslate_menus` rather than here
        so that one method is the whole answer to LanguageChange.
        """
        bar = self.menuBar()
        self._file_menu = bar.addMenu("")
        # No rescan context, no entry — the same rule the button follows, and
        # for the same reason: an enabled control that cannot work is worse
        # than an absent one.
        self._rescan_action: QAction | None = None
        if self._rescan is not None:
            self._rescan_action = self._file_menu.addAction("")
            self._rescan_action.triggered.connect(self._start_rescan)
            self._file_menu.addSeparator()
        # Profile export and import (LWSM-1148). Both entries or neither:
        # exporting needs the `LoadResult` its gate reads, importing needs the
        # registry path to write back to, and a window holding one without the
        # other cannot be built by `build_window`. Gating each on its own half
        # would put two conditions in front of one feature and state nothing
        # extra that is true.
        self._export_action: QAction | None = None
        self._import_action: QAction | None = None
        if self._projects_file is not None and self._load is not None:
            # No separator of its own when the Rescan entry's already sits
            # above (LWSM-1281). Profiles need only the registry file, not a
            # rescan context (LWSM-1358), so the two can now differ.
            if self._rescan_action is None:
                self._file_menu.addSeparator()
            self._export_action = self._file_menu.addAction("")
            self._export_action.triggered.connect(self._export_profile)
            self._import_action = self._file_menu.addAction("")
            self._import_action.triggered.connect(self._import_profile)
        self._file_menu.addSeparator()
        self._quit_action = self._file_menu.addAction("")
        # The platform's own quit sequence rather than a literal, so it is
        # whatever the desktop already taught the user.
        self._quit_action.setShortcut(QKeySequence.StandardKey.Quit)
        self._quit_action.triggered.connect(self.request_quit)

        # A third top-level menu for one action, rather than folding it into
        # Settings. "Centre on screen" is something you DO, and every entry in
        # Settings is something you CHOOSE and that then stays chosen; a menu
        # whose title promises preferences should not contain a verb. It is
        # also where P08's log viewer goes.
        self._view_menu = bar.addMenu("")
        # A menu draws no tooltips unless asked: `toolTipsVisible()` is False
        # by default (measured 2026-09-02), so the explanation ADR-0007
        # promises was written and never rendered (LWSM-1198).
        self._view_menu.setToolTipsVisible(True)
        self._centre_action = self._view_menu.addAction("")
        self._centre_action.triggered.connect(self.centre_on_screen)
        # Disabled here rather than left to fail on trigger: under a Wayland
        # session with no `dbus-send` the compositor owns placement and we
        # cannot ask it, so the honest answer is an action that says why
        # (ADR-0007). The tooltip is set in `_retranslate_menus` with the label.
        #
        # Asked once and kept: `_restore_position` reads the same answer, so a
        # no here spares the startup restore a D-Bus wait of its own, and the
        # check gets only what the contrast read left of the startup budget
        # (LWSM-1484). `placement.kwin_on_bus` is looked up at call time so a
        # test's monkeypatch reaches it.
        #
        # None is "not asked": the budget was spent, normally by a contrast read
        # timing out at login. Centre stays offered and asks when used, and
        # the check is asked once more a little later (LWSM-1520).
        budget = placement.DBUS_TIMEOUT_S - self._startup_bus_spent
        self._can_place: bool | None = placement.placement_available(
            has_kwin=lambda: placement.kwin_on_bus(timeout=budget)
        )
        self._centre_action.setEnabled(self._can_place is not False)
        if self._can_place is None:
            QTimer.singleShot(KWIN_RETRY_MS, self, self._retry_kwin)
        # Checkable, and unchecked at build: hiding is only reversible because
        # this exists, so it is offered whether or not there is a writer — a
        # project can be hidden in the file on a window that cannot save one.
        self._show_hidden_action = self._view_menu.addAction("")
        self._show_hidden_action.setCheckable(True)
        self._show_hidden_action.toggled.connect(self._set_show_hidden)
        self._view_menu.addSeparator()
        self._port_lookup_action = self._view_menu.addAction("")
        self._port_lookup_action.triggered.connect(self._open_port_lookup)
        self._port_lookup: QDialog | None = None

        self._settings_menu = bar.addMenu("")
        self._build_theme_menu(self._settings_menu)
        self._build_text_size_menu(self._settings_menu)
        self._settings_menu.addSeparator()
        self._settings_action = self._settings_menu.addAction("")
        self._settings_action.triggered.connect(self._open_settings)
        # An AppImage only: a checkout is updated by git and uv (LWSM-1548).
        self._check_updates_action: QAction | None = None
        if self._updates is not None:
            self._check_updates_action = self._settings_menu.addAction("")
            self._check_updates_action.triggered.connect(
                lambda: self.check_for_updates(manual=True)
            )
        self._retranslate_menus()

    def _open_port_lookup(self) -> None:
        """Show the port lookup (LWSM-1041), one copy, raised if already open.

        Imported here because `portlookup` imports this module for its size
        floor, the way `__main__` imports the settings dialog.
        """
        if self._port_lookup is None:
            from lwsm.portlookup import PortLookupDialog

            self._port_lookup = PortLookupDialog(
                lookup=self._controller.port_lookup, parent=self
            )
            self._carry_back_to_default(self._port_lookup)
        self._port_lookup.show()
        self._port_lookup.raise_()
        self._port_lookup.activateWindow()

    def _carry_back_to_default(self, dialog: QDialog) -> None:
        """Give a non-modal window the shortcut that brings a readable theme back.

        It can be open while this window is hidden in the tray, and Qt ignores a
        shortcut whose widgets are all hidden.
        """
        dialog.addAction(self._back_to_default_action)

    def _build_theme_menu(self, parent: QMenu) -> None:
        """The theme picker (LWSM-1031), a submenu of Settings.

        A submenu rather than a top-level menu of its own: the bar has File,
        View and Settings, and which palette is on screen is a setting. It sits
        ABOVE Preferences, with the text-size submenu.

        Grouped by `is_dark` and then `high_contrast`, with a separator between
        — which is what those two flags are for. The assistive palettes come
        last and together, because they are a tool rather than a taste.

        One exclusive `QActionGroup`, so the checkmark is the stored choice
        rather than something that has to be cleared by hand. Labels come from
        the theme's own `label`, which is data and deliberately not translated
        (finbreak's INV-13): a palette name is not a sentence.
        """
        self._theme_menu = parent.addMenu("")
        self._theme_group = QActionGroup(self)
        self._theme_group.setExclusive(True)
        self._theme_actions: dict[str, QAction] = {}

        # LWSM-1244. First, alone, above a separator: `follow-system` is a rule
        # for choosing a palette rather than a palette, so it belongs to none of
        # the three groups below and `rank` never sees it. Its label IS
        # translated, unlike the palette names beside it — "Follow system" is a
        # sentence about behaviour, where "Midnight" is a name (finbreak INV-13).
        # It joins the same exclusive group, so choosing it clears whichever
        # palette was ticked without anything having to clear it by hand.
        follow = self._theme_menu.addAction("")
        follow.setCheckable(True)
        follow.setChecked(self._theme_id == FOLLOW_SYSTEM)
        follow.triggered.connect(lambda _checked=False: self.set_theme(FOLLOW_SYSTEM))
        self._theme_group.addAction(follow)
        self._theme_actions[FOLLOW_SYSTEM] = follow
        self._theme_menu.addSeparator()

        def rank(item: tuple[str, Theme]) -> tuple[int, int]:
            """Three groups: light, dark, assistive. Not four.

            The two assistive palettes are a light one and a dark one, so
            ranking on `high_contrast` and `is_dark` independently puts a
            separator between them — and they belong together, because what
            they have in common (a 7:1 floor, an assistive purpose) matters
            more here than which of them is dark.
            """
            _name, theme = item
            if theme.high_contrast:
                return (2, 0)
            return (0, 1 if theme.is_dark else 0)

        previous: tuple[int, int] | None = None
        for name, theme in sorted(THEMES.items(), key=rank):
            group = rank((name, theme))
            if previous is not None and group != previous:
                self._theme_menu.addSeparator()
            previous = group
            # Its text is set in `_retranslate_menus`.
            self._make_theme_entry(self._theme_menu.addAction(""), name)
        self._build_own_theme_entries()

    def _make_theme_entry(self, action: QAction, theme_id: str) -> None:
        """Make `action` choose the theme `theme_id`, and tick it when chosen."""
        action.setCheckable(True)
        # The stored ID, not the resolved palette: under `follow-system` the
        # palette on screen IS one of these, and ticking it would say the user
        # picked it directly and hide the rule that did.
        action.setChecked(theme_id == self._theme_id)
        action.triggered.connect(lambda _checked=False: self.set_theme(theme_id))
        self._theme_group.addAction(action)
        self._theme_actions[theme_id] = action

    def _build_own_theme_entries(self) -> None:
        """The entries for the user's own themes, and the way back (LWSM-1630).

        Import and Remove need somewhere to keep a theme, so a window without a
        store does not offer them. The texts are set in `_retranslate_menus`.
        """
        menu = self._theme_menu
        # The imported themes, and the entries that remove one: the two lists
        # that change while the app runs.
        self._own_theme_entries: list[QAction] = []
        self._remove_theme_entries: list[QAction] = []
        self._after_own_themes = menu.addSeparator()
        self._import_theme_action: QAction | None = None
        self._remove_theme_menu: QMenu | None = None
        if self._theme_store is not None:
            self._import_theme_action = menu.addAction("")
            self._import_theme_action.triggered.connect(self._import_theme)
        self._save_theme_action = menu.addAction("")
        self._save_theme_action.triggered.connect(self._save_theme_file)
        if self._theme_store is not None:
            self._remove_theme_menu = menu.addMenu("")
        self._theme_guide_action = menu.addAction("")
        self._theme_guide_action.triggered.connect(self._open_theme_guide)
        menu.addSeparator()
        self._back_to_default_action = menu.addAction("")
        self._back_to_default_action.triggered.connect(
            lambda _checked=False: self.set_theme(DEFAULT_THEME)
        )
        # From every window of the app, with no menu open: the theme that made
        # this one unreadable made the others so too. On the window as well as
        # the menu, so it does not hang on the menu bar being shown.
        self._back_to_default_action.setShortcut(
            QKeyCombination(
                Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier,
                Qt.Key.Key_T,
            )
        )
        self._back_to_default_action.setShortcutContext(
            Qt.ShortcutContext.ApplicationShortcut
        )
        self.addAction(self._back_to_default_action)
        self._list_own_themes()

    def _list_own_themes(self) -> None:
        """Put what the store holds now in the Theme menu and *Remove a theme*."""
        store, remove_menu = self._theme_store, self._remove_theme_menu
        if store is None or remove_menu is None:
            return
        for theme_id in self._own_themes:
            self._theme_actions.pop(theme_id, None)
        self._own_themes = imported_themes(store.themes)
        # `deleteLater`: one of these may be the entry whose click led here.
        for action in self._own_theme_entries:
            self._theme_group.removeAction(action)
            self._theme_menu.removeAction(action)
            action.deleteLater()
        for action in self._remove_theme_entries:
            remove_menu.removeAction(action)
            action.deleteLater()

        by_name = sorted(
            store.themes.values(), key=lambda theme: (theme.name.casefold(), theme.name)
        )
        entries: list[QAction] = []
        # Light before dark, as the built-in ones are.
        for theme in sorted(by_name, key=lambda theme: theme.is_dark):
            entry = QAction(_menu_text(theme.name), self._theme_menu)
            self._make_theme_entry(entry, theme.theme_id)
            entries.append(entry)
        if entries:
            separator = QAction(self._theme_menu)
            separator.setSeparator(True)
            entries.insert(0, separator)
        self._theme_menu.insertActions(self._after_own_themes, entries)
        self._own_theme_entries = entries

        self._remove_theme_entries = [
            self._removal_entry(remove_menu, theme.name, theme.file_name)
            for theme in by_name
        ] + [
            self._removal_entry(
                remove_menu, refused.file_name, refused.file_name, refused.reason
            )
            # Held to a number the menu can show; removing some lists the rest.
            for refused in (*store.refused, *store.not_read[:MAX_STORED_THEMES])
        ]
        remove_menu.menuAction().setEnabled(bool(self._remove_theme_entries))

    def _removal_entry(
        self, menu: QMenu, shown: str, file_name: str, reason: str = ""
    ) -> QAction:
        action = menu.addAction(_menu_text(shown))
        action.triggered.connect(
            lambda _checked=False: self._remove_theme(shown, file_name, reason)
        )
        return action

    def _build_text_size_menu(self, parent: QMenu) -> None:
        """The in-app text-size control (LWSM-1032), beside the theme picker.

        `design.md § Accessibility` makes this a non-negotiable rather than a
        convenience: desktop-wide scaling is a blunt instrument when only one
        window needs to be bigger, and the magnifier user this app is for is
        the one who needs it. A submenu of Settings for the same reason the
        themes are one — how big the text is, is a setting.

        Five steps rather than a spin box or a slider: every step is a target a
        keyboard reaches with one key and a magnifier does not have to aim at,
        and a continuous control offers sizes nobody needs at the cost of one
        nobody can hit. `TEXT_SIZE_STEPS` spans the full 100-200 % the standard
        names — a control offering only the two ends is not a text-size
        control.

        One exclusive `QActionGroup`, so the checkmark is the stored choice
        rather than something cleared by hand — the theme picker's rule, and
        the reason `set_text_scale` can be called with no action triggered.
        A stored value between the steps (the settings file accepts any whole
        percent from 100 to 200) is applied as stored and ticks nothing (L2-L3).
        """
        self._text_size_menu = parent.addMenu("")
        self._text_size_group = QActionGroup(self)
        self._text_size_group.setExclusive(True)
        self._text_size_actions: dict[int, QAction] = {}
        for percent in TEXT_SIZE_STEPS:
            action = self._text_size_menu.addAction("")
            action.setCheckable(True)
            self._text_size_group.addAction(action)
            # `percent=percent`, not a closure over the loop variable: every
            # entry would otherwise set the last step. That exact bug shipped
            # once in this file, on the row buttons (LWSM-1016).
            action.triggered.connect(
                lambda _checked=False, percent=percent: self.set_text_scale(percent)
            )
            self._text_size_actions[percent] = action

    def set_text_scale(self, percent: int, *, remember: bool = True) -> None:
        """Scale the application font to `percent` of the desktop's own size.

        On the **APPLICATION**, like the palette and for the same reason: the
        style sheet's QStyleSheetStyle re-resolves every descendant from the
        application, so setting it on the window alone reaches the frame and
        nothing inside it. `changeEvent` then pushes the new font down to every
        descendant by hand, which is the hop the style sheet breaks.

        Multiplied against `_base_point_size` rather than the current font, so
        the steps replace each other instead of compounding.

        `remember=False` is construction restoring a stored choice: there is
        nothing new to write, and writing it would turn a read into a write on
        every start. Persisting is last and its failure is reported rather than
        raised — a settings file that cannot be written must not undo a change
        the user can already see.
        """
        app = _application()
        if app is None or self._base_point_size <= 0:
            # Nothing was scaled, so nothing below may claim it was: ticking the
            # menu and writing the choice to disk is how the user came to be
            # told a silent no-op had worked. `design-accessibility.md` makes
            # the text-size control a non-negotiable, so an honest refusal beats
            # a tick over an unchanged window.
            #
            # Reported only for a user action: construction restores a stored
            # choice with `remember=False`, and a startup message about a
            # control nobody touched is noise.
            if remember:
                self.set_status_message(
                    QCoreApplication.translate(
                        "ProjectRow",
                        "The text size cannot be changed on this desktop",
                    )
                )
            # From the menu, the exclusive group ticked the refused entry
            # before this ran, so the tick goes back to the size in force
            # (review-code 2026-10-08 L07-M2).
            self._tick_text_size()
            return
        self._text_scale = percent
        font = app.font()
        font.setPointSizeF(self._base_point_size * percent / 100)
        app.setFont(font)
        self._tick_text_size()
        if not remember or self._save_text_scale is None:
            return
        self._save_setting(
            self._save_text_scale,
            percent,
            "text size",
            QCoreApplication.translate(
                "ProjectRow", "The text size could not be saved: %1"
            ),
            QCoreApplication.translate(
                "ProjectRow", "The text size was saved, but may not survive a crash: %1"
            ),
        )

    def _tick_text_size(self) -> None:
        """Tick the size in force; one between the steps, which a profile or a
        hand edit can set, ticks nothing (LWSM-1529, LWSM-1637)."""
        current = self._text_size_actions.get(self._text_scale)
        if current is not None:
            current.setChecked(True)
            return
        checked = self._text_size_group.checkedAction()
        if checked is not None:
            checked.setChecked(False)

    def _save_setting[T](
        self,
        save: Callable[[T], None],
        value: T,
        what: str,
        failed: str,
        not_durable: str,
    ) -> bool:
        """Hand one setting to its saver and say what became of it.

        False when there was something to say, which the banner then holds.

        One copy for the text size and the theme. `design.md § Observability`:
        every config write reaches the log, failures included (L2-L4).

        The expected failures are caught by name: `except Exception` alone
        reported a bug in the saver as a full disk (review-code 2026-10-08
        L07-L7). And `SettingsNotDurable` first, because the file WAS written
        and only its survival of a crash is in doubt (known-issue-047; L07-M1's
        mechanism).

        Anything else is a bug, and it still gets the last clause: this runs in
        a menu slot, where an escaping exception is printed and dropped by Qt,
        so the choice stayed on screen unsaved with no banner and no log record
        (review-code 2026-11-04 L07-L1). The traceback goes to the log, and the
        banner says the cause was internal rather than quoting it.
        """
        try:
            save(value)
        except SettingsNotDurable as exc:
            log.warning("the %s was saved but not made durable: %s", what, exc)
            self.set_status_message(not_durable.replace("%1", _shown(why(exc))))
        except (ConfigFileError, OSError) as exc:
            log.warning("the %s could not be saved: %s", what, exc)
            self.set_status_message(failed.replace("%1", _shown(why(exc))))
        except Exception:
            log.exception("the %s could not be saved: an internal error", what)
            self.set_status_message(
                failed.replace(
                    "%1",
                    QCoreApplication.translate(
                        "ProjectRow", "an internal error, recorded in the log"
                    ),
                )
            )
        else:
            log.info("the %s was saved", what)
            return True
        return False

    def _retranslate_menus(self) -> None:
        """`QCoreApplication.translate` under the file's one context, never
        `self.tr(...)`, which resolves under the *class* (LWSM-1107). The `&`
        stays inside the translated string so a translator can move the
        mnemonic to a letter that exists in their language."""
        self._file_menu.setTitle(QCoreApplication.translate("ProjectRow", "&File"))
        if self._rescan_action is not None:
            self._rescan_action.setText(
                QCoreApplication.translate("ProjectRow", "&Rescan projects")
            )
        if self._export_action is not None:
            self._export_action.setText(
                QCoreApplication.translate("ProjectRow", "&Export profile...")
            )
        if self._import_action is not None:
            self._import_action.setText(
                QCoreApplication.translate("ProjectRow", "&Import profile...")
            )
        self._quit_action.setText(QCoreApplication.translate("ProjectRow", "&Quit"))
        self._view_menu.setTitle(QCoreApplication.translate("ProjectRow", "&View"))
        # The disabled entry says so in its own label, not only in the tooltip
        # below it: `design-accessibility.md` puts nothing important behind a
        # hover, which cannot be discovered by keyboard and is easy to miss at
        # magnification. The label carries the fact, the tooltip the detail.
        self._centre_action.setText(
            QCoreApplication.translate("ProjectRow", "&Centre on screen")
            if self._centre_action.isEnabled()
            else QCoreApplication.translate(
                "ProjectRow", "&Centre on screen (unavailable on this desktop)"
            )
        )
        # Only the disabled case gets an explanation — the whole point of it is
        # that the action says why rather than appearing to work.
        #
        # **`setToolTip("")` does not remove a tooltip**, in the same way
        # `setAccessibleName("")` does not hide a widget from the
        # accessibility tree: a `QAction` with an empty tooltip falls back to
        # its own TEXT, so the enabled entry reports "Centre on screen" here
        # whatever is set. Measured 2026-08-21. So the enabled branch is
        # written as the label rather than as an empty string, because that is
        # what it actually is, and the test asserts the same thing.
        self._centre_action.setToolTip(
            self._centre_action.text().replace("&", "")
            if self._centre_action.isEnabled()
            else QCoreApplication.translate(
                "ProjectRow",
                "This desktop does not let an application place its own "
                "window, and KDE's window manager could not be reached.",
            )
        )
        self._show_hidden_action.setText(
            QCoreApplication.translate("ProjectRow", "Show &hidden projects")
        )
        self._port_lookup_action.setText(
            QCoreApplication.translate("ProjectRow", "What's using a &port...")
        )
        self._settings_menu.setTitle(
            QCoreApplication.translate("ProjectRow", "&Settings")
        )
        # A palette's name (Midnight) is the same in every language and comes back
        # unchanged; the high-contrast ones say what they are, and are translated.
        self._theme_menu.setTitle(QCoreApplication.translate("ProjectRow", "&Theme"))
        for name, theme in THEMES.items():
            self._theme_actions[name].setText(_shown(theme.label))
        # Set here rather than at construction, so `LanguageChange` has one
        # place to go — the rule every other menu label in this method follows.
        # Translated, where the palette names below it are not: this one names
        # a behaviour, not a palette.
        self._theme_actions[FOLLOW_SYSTEM].setText(
            QCoreApplication.translate("ProjectRow", "&Follow system")
        )
        # A letter each, none of them Follow system's; an imported theme's
        # entry has none (LWSM-1630 INV-15).
        if self._import_theme_action is not None:
            self._import_theme_action.setText(
                QCoreApplication.translate("ProjectRow", "&Import a theme...")
            )
        self._save_theme_action.setText(
            QCoreApplication.translate("ProjectRow", "&Save this theme as a file...")
        )
        if self._remove_theme_menu is not None:
            self._remove_theme_menu.setTitle(
                QCoreApplication.translate("ProjectRow", "&Remove a theme")
            )
        self._theme_guide_action.setText(
            QCoreApplication.translate("ProjectRow", "&How to make a theme")
        )
        self._back_to_default_action.setText(
            _filled(
                QCoreApplication.translate("ProjectRow", "&Back to %1"),
                THEMES[DEFAULT_THEME].label,
            )
        )
        # These entries ARE translated, unlike most theme labels beside them:
        # a percentage is written differently in different locales, and the
        # placeholder is what lets a translator move the sign to the other side
        # of the number.
        self._text_size_menu.setTitle(
            QCoreApplication.translate("ProjectRow", "Te&xt size")
        )
        for percent, action in self._text_size_actions.items():
            # Qt's own %1 with `str.replace`, never `str.format` — `port_text`
            # carries the reasoning. Written here as `.format` first, and the
            # existing hostile-translation test caught it within the hour: a
            # translator returning some other string's text raised KeyError
            # out of `changeEvent`, which left every window in the process
            # half-retranslated. The rule is the file's, not that function's.
            action.setText(
                QCoreApplication.translate("ProjectRow", "%1 %").replace(
                    "%1", QLocale().toString(percent)
                )
            )
        self._settings_action.setText(
            QCoreApplication.translate("ProjectRow", "&Preferences...")
        )
        if self._check_updates_action is not None:
            self._check_updates_action.setText(
                QCoreApplication.translate("ProjectRow", "Check for &updates")
            )

    def _resolved_theme_id(self, theme_id: str) -> str:
        """The palette id to render for a stored id (LWSM-1244).

        Returns anything but `follow-system` untouched, and the early return is
        load-bearing rather than an optimisation: reading the contrast
        preference spawns `dbus-send`, and a user who picked a palette by hand
        must never pay a subprocess for it.

        Light/dark comes from Qt, which tracks it live and needs no D-Bus.
        `Unknown` is passed through as `None` — the desktop did not say — and
        `resolve_theme_id` turns that into dark, which is the documented
        default.
        """
        if theme_id != FOLLOW_SYSTEM:
            return theme_id
        dark = self._read_dark()
        if self._high_contrast is None and not self._contrast_retry_pending:
            # Read once and kept for the window's life. Light/dark is free and
            # live; this one costs a subprocess with a three-second bound, so
            # re-reading it on every resolution would put that bound on the GUI
            # thread each time the desktop toggled dark mode. A user who turns
            # high contrast on mid-session gets it at the next launch, and can
            # pick the palette directly now — which is the trade LWSM-1240
            # says to make rather than block the window.
            #
            # A TIMEOUT is not kept (review-code 2026-11-04 L10-M2): it is
            # the portal still starting at login, and keeping False would
            # deny the assistive palette for the session to the user who
            # asked their desktop for it. One retry, scheduled; until it
            # runs, resolutions read as no preference and ask nothing.
            started = time.monotonic()
            answer = self._read_high_contrast()
            self._startup_bus_spent += time.monotonic() - started
            if answer is None:
                self._contrast_retry_pending = True
                QTimer.singleShot(CONTRAST_RETRY_MS, self, self._retry_high_contrast)
            else:
                self._high_contrast = answer
        return resolve_theme_id(
            theme_id, dark=dark, high_contrast=bool(self._high_contrast)
        )

    def _ask_kwin_again(self) -> bool:
        """Ask the KWin check the startup budget left unasked, and keep it.

        The full timeout: the startup is over, and the caller is a retry or the
        user's own Centre. Asked once; a second answer is never sought. A timeout
        here is None from `kwin_on_bus`, and it counts as "no" for the rest of
        the session, on purpose: the full timeout has been spent.
        """
        if self._can_place is None and not self._stopped:
            self._can_place = bool(
                placement.placement_available(
                    has_kwin=lambda: placement.kwin_on_bus(
                        timeout=placement.DBUS_TIMEOUT_S
                    )
                )
            )
            self._centre_action.setEnabled(self._can_place)
            # The entry's label says whether it is available.
            self._retranslate_menus()
        return bool(self._can_place)

    def _retry_kwin(self) -> None:
        """The scheduled ask; a yes restores the remembered position after all."""
        # Not for a window moved since the first placement tick: a late yes
        # must not pull it back from where the user put it. Nor for one never
        # shown, as a start in the tray leaves it: KWin has no window to move,
        # and the first show places it with the answer kept here (LWSM-1595).
        used = self._use_watch.used
        if self.windowHandle() is not None:
            self.windowHandle().removeEventFilter(self._use_watch)
        if (
            self._can_place is None
            and self._ask_kwin_again()
            and self._geometry_restored
            and not self._moved_since_placement_tick
            and not used
        ):
            self._restore_position()

    def _retry_high_contrast(self) -> None:
        """The one retry after a timed-out contrast read; its answer is kept.

        A second timeout is kept as False: the portal has had well over its
        measured start time, and asking on would put the bound on the GUI
        thread again and again.
        """
        self._contrast_retry_pending = False
        if self._stopped:
            return
        self._high_contrast = bool(self._read_high_contrast())
        if self._high_contrast and self._theme_id == FOLLOW_SYSTEM:
            self.set_theme(FOLLOW_SYSTEM, save=False)

    def _on_color_scheme_changed(self) -> None:
        """Re-resolve when the desktop flips light/dark, and only then.

        Guarded on the stored id, not on whether the palette would change: a
        user who chose `Midnight` outright asked for dark and keeps it when the
        desktop goes light. `set_theme` is re-entered rather than the palette
        applied here, so the live swap stays stated in exactly one place. The
        save is skipped: the stored `follow-system` has not changed, and a
        settings file with a bad field would otherwise raise a "theme could not
        be saved" banner on every desktop flip, for a choice nobody made.
        """
        if self._theme_id == FOLLOW_SYSTEM:
            self.set_theme(FOLLOW_SYSTEM, save=False)

    def _paint_theme(self, theme: Theme) -> None:
        """Draw the whole app in `theme`, changing no choice.

        Applied in the same three places `__init__` applies it, and for the
        same reasons: the palette on the **APPLICATION** (a `self.setPalette`
        themes the window frame and nothing inside it — LWSM-1118), the style
        sheet on the window, and then every row, because a row caches its own
        theme and its glyph colour.
        """
        self._theme = theme
        app = _application()
        if app is not None:
            app.setPalette(theme.to_palette())
        self.setStyleSheet(theme.style_sheet())
        for row in self._rows.values():
            row.apply_theme(theme)

    def set_theme(self, theme_id: str, *, save: bool = True) -> bool:
        """Swap the palette on the live window, then remember the choice.

        Persisting is last and its failure is reported rather than raised: a
        settings file that cannot be written must not undo a switch the user
        can already see happen. False when there was such a failure to report.
        """
        self._theme_id = theme_id = _known_theme_id(theme_id, self._own_themes)
        self._unusable_theme_id = None
        self._paint_theme(
            theme_for_id(self._resolved_theme_id(theme_id), self._own_themes)
        )
        action = self._theme_actions.get(theme_id)
        if action is not None:
            # The menu is not always what asked: a theme restored from
            # settings.json arrives here with no action having been triggered.
            action.setChecked(True)
        if self._save_theme is None or not save:
            return True
        return self._save_setting(
            self._save_theme,
            theme_id,
            "theme",
            QCoreApplication.translate(
                "ProjectRow", "The theme could not be saved: %1"
            ),
            QCoreApplication.translate(
                "ProjectRow", "The theme was saved, but may not survive a crash: %1"
            ),
        )

    # --- LWSM-1630: the user's own themes ------------------------------------

    @contextmanager
    def _in_readable_theme(self) -> Iterator[None]:
        """Draw the app in Midnight while a question is up, if it is in one of
        the user's own themes, then in the chosen theme again.

        A question must be readable to someone who is about to leave a theme
        that is not. It paints the whole app because a dialog cannot be themed
        alone here (`docs/claude/traps.md`). Entered again inside itself it
        does nothing, so the first one out does not undo the outer one.
        """
        readable = THEMES[DEFAULT_THEME]
        if self._theme_id not in self._own_themes or self._theme is readable:
            yield
            return
        self._paint_theme(readable)
        try:
            yield
        finally:
            self._paint_theme(
                theme_for_id(self._resolved_theme_id(self._theme_id), self._own_themes)
            )

    def _ask_dialog(self, question: Question) -> bool:
        """The real dialog. Injected past in every test."""
        from lwsm.themedialog import QuestionDialog

        return _answered(QuestionDialog(question, self)) == QDialog.DialogCode.Accepted

    def _guarded(
        self, run: Callable[[], None], failed: Callable[[str], Question]
    ) -> None:
        """Run a menu action, and say so if a bug escapes it: Qt prints an
        exception that leaves a slot and drops it (as `_import_profile`).

        `failed` makes the failure to show from its reason."""
        try:
            run()
        except Exception:
            log.exception("a theme action failed: an internal error")
            reason = QCoreApplication.translate(
                "ProjectRow", "an internal error, recorded in the log"
            )
            try:
                self._show_theme_failure(failed(reason))
            except Exception:
                # The dialog is what is broken, so the banner has to do.
                log.exception("a theme failure could not be shown")
                self.set_status_message(
                    QCoreApplication.translate(
                        "ProjectRow", "The theme action failed: %1"
                    ).replace("%1", reason)
                )

    def _show_theme_failure(self, question: Question) -> None:
        """Say that a theme action failed, in a dialog: the banner is drawn in
        the theme in use, which may be one nobody can read."""
        if self._stopped:
            return
        with self._in_readable_theme():
            self._ask_theme(question)

    def _import_theme(self) -> None:
        """Load a theme file, keep a copy, and switch to it (LWSM-1630 § 4.8)."""
        from lwsm.themedialog import not_imported

        self._guarded(self._choose_and_import_theme, not_imported)

    def _choose_and_import_theme(self) -> None:
        from lwsm import themedialog

        with self._in_readable_theme():
            chosen = self._choose_theme_to_open()
            if not chosen:
                return
            try:
                theme, notes = read_theme(Path(chosen))
                if is_builtin_name(theme.name):
                    raise ThemeRefused([themedialog.builtin_name_reason(theme.name)])
            except ThemeRefused as exc:
                for reason in exc.reasons:
                    log.info("theme import: %s", reason)
                self._ask_theme(themedialog.refusal([_shown(r) for r in exc.reasons]))
                return
            problems = shortfalls(theme.colours)
            replaces = self._replaced_by(theme)
            if (problems or replaces is not None) and not self._ask_theme(
                themedialog.import_question(theme, problems, replaces)
            ):
                return
            # The app may have been quit from the tray while it asked.
            if self._stopped:
                return
            try:
                doubt = self.add_theme(theme)
            except ConfigFileError as exc:
                log.warning("the theme could not be imported: %s", exc)
                self._show_theme_failure(themedialog.not_imported(_shown(why(exc))))
                return
        log.info("a theme was imported")
        self._switch_theme(
            theme.theme_id,
            _filled(
                QCoreApplication.translate(
                    "ProjectRow",
                    "The theme “%1” is now in use. Ctrl+Shift+T goes back to %2.",
                ),
                display_text(theme.name),
                THEMES[DEFAULT_THEME].label,
            ),
            doubt,
            *notes,
        )

    def _switch_theme(self, theme_id: str, *said: str) -> None:
        """Switch to a theme and say `said`, then anything that went wrong
        saving the choice: its own message would otherwise be replaced."""
        saved = self.set_theme(theme_id)
        parts = said if saved else (*said, self._banner_text.text())
        self.set_status_message(" ".join(_shown(part) for part in parts if part))

    def _replaced_by(self, theme: ThemeFile) -> Replaced | None:
        """What keeping `theme` would write over, or None."""
        return self._theme_store.replaced_by(theme) if self._theme_store else None

    def add_theme(self, theme: ThemeFile) -> str:
        """Keep `theme` and list it, without switching to it.

        Returns what to warn of, or "". Raises `ConfigFileError` when it was
        not kept. An import and a profile both come here.
        """
        from lwsm.themedialog import builtin_name_reason

        if self._theme_store is None:
            raise ConfigFileError(
                Message(QT_TRANSLATE_NOOP("Core", "there is no folder to keep it in"))
            )
        if is_builtin_name(theme.name):
            raise ConfigFileError(builtin_name_reason(theme.name))
        doubt = ""
        try:
            self._theme_store.save(theme)
        except ConfigFileNotDurable as exc:
            # Written: only its survival across a crash is in doubt.
            log.warning("the theme was saved but not made durable: %s", exc)
            doubt = QCoreApplication.translate(
                "ProjectRow", "Its file was saved, but may not survive a crash: %1"
            ).replace("%1", _shown(why(exc)))
        self._list_own_themes()
        return doubt

    def own_theme(self) -> ThemeFile | None:
        """The imported theme that is chosen, or None for a built-in one."""
        if self._theme_store is None:
            return None
        return self._theme_store.themes.get(self._theme_id)

    def _remove_theme(self, shown: str, file_name: str, reason: str) -> None:
        """Ask, then delete one file of the themes folder (LWSM-1630 § 4.11).

        `shown` is what the menu calls it, and `reason` why it is not used, or
        "" for a theme that is.
        """
        from lwsm.themedialog import not_removed

        self._guarded(
            lambda: self._ask_and_remove_theme(shown, file_name, reason), not_removed
        )

    def _ask_and_remove_theme(self, shown: str, file_name: str, reason: str) -> None:
        from lwsm import themedialog

        store = self._theme_store
        if store is None:
            return
        chosen = self.own_theme()
        in_use = chosen is not None and chosen.file_name == file_name
        # The settings still name it, so it would be missed at every start.
        unusable = self._unusable_theme_id
        still_named = unusable is not None and file_name == f"{unusable}.json"
        question = themedialog.remove_question(
            shown,
            _shown(reason),
            in_use=in_use,
            only_copy=store.may_be_only_copy(file_name),
        )
        with self._in_readable_theme():
            if not self._ask_theme(question) or self._stopped:
                return
            try:
                store.remove(file_name)
            except ConfigFileError as exc:
                log.warning("the theme could not be removed: %s", exc)
                self._show_theme_failure(themedialog.not_removed(_shown(why(exc))))
                return
        log.info("a theme was removed")
        self._list_own_themes()
        removed = _filled(
            QCoreApplication.translate("ProjectRow", "“%1” was removed."),
            display_text(shown),
        )
        if in_use or still_named:
            self._switch_theme(DEFAULT_THEME, removed)
        else:
            self.set_status_message(removed)

    def _save_theme_file(self) -> None:
        """Write the theme on screen to a file to edit (LWSM-1630 § 4.12)."""
        from lwsm.themedialog import not_saved

        self._guarded(self._choose_and_save_theme_file, not_saved)

    def _choose_and_save_theme_file(self) -> None:
        from lwsm.themedialog import not_saved

        # Before the chooser, which may be drawn in Midnight instead.
        theme = theme_file(self._theme)
        with self._in_readable_theme():
            chosen = self._choose_theme_to_save()
        if not chosen:
            return
        # As `_export_profile`: Import lists `*.json` only.
        chosen = _json_name(chosen)
        template = QCoreApplication.translate("ProjectRow", "Theme saved to %1")
        try:
            write_theme(Path(chosen), theme, sweep_stale=False)
        except ConfigFileNotDurable as exc:
            log.warning("the theme file was saved but not made durable: %s", exc)
            template = QCoreApplication.translate(
                "ProjectRow", "Theme saved to %1, but may not survive a crash: %2"
            )
            self.set_status_message(_filled(template, chosen, _shown(why(exc))))
            return
        except ConfigFileError as exc:
            log.warning("the theme file could not be saved: %s", exc)
            self._show_theme_failure(not_saved(_shown(why(exc))))
            return
        log.info("the theme was saved to a file")
        self.set_status_message(_filled(template, chosen))

    def _open_theme_guide(self) -> None:
        """Open the page that explains a theme file, or say where it is."""
        from lwsm.themedialog import guide_not_opened

        if not self._open_url(QUrl(THEME_GUIDE_URL)):
            self._show_theme_failure(guide_not_opened(THEME_GUIDE_URL))

    def _pick_theme_to_open(self) -> str | None:
        """The real Open dialog. Injected past in every test."""
        return self._pick_json_to_open(
            QCoreApplication.translate("ProjectRow", "Import a theme"),
            QCoreApplication.translate("ProjectRow", "Themes (*.json)"),
        )

    def _pick_theme_to_save(self) -> str | None:
        """The real Save dialog. Injected past in every test."""
        return self._pick_json_to_save(
            QCoreApplication.translate("ProjectRow", "Save this theme as a file"),
            _default_save_path("lwsm-theme.json"),
            QCoreApplication.translate("ProjectRow", "Themes (*.json)"),
        )

    def _settings_unavailable(self) -> None:
        """What Preferences does when no opener was injected.

        LWSM-1018 landed the dialog, so the real application never reaches
        this — `build_window` always passes `open_settings`. It remains the
        default because a window built without one still has the menu entry,
        which is every `MainWindow` test that does not care about settings.

        Chosen over a disabled entry: an entry that does nothing when chosen
        is indistinguishable from a broken one, and a greyed one says nothing
        about why. The message banner is already this window's notice channel.
        """
        self.set_status_message(
            QCoreApplication.translate("ProjectRow", "Settings are not available yet.")
        )

    def _profile_default_path(self) -> str:
        return _default_save_path("lwsm-profile.json")

    def _pick_profile_to_save(self) -> str | None:
        """The real Save dialog. Injected past in every test."""
        return self._pick_json_to_save(
            QCoreApplication.translate("ProjectRow", "Export profile"),
            self._profile_default_path(),
            QCoreApplication.translate("ProjectRow", "Profiles (*.json)"),
        )

    def _pick_json_to_save(self, title: str, suggested: str, kinds: str) -> str | None:
        """Ask where to save a `.json` file.

        The dialog adds `.json` to a bare name itself, so its overwrite prompt
        asks about the file that is then written. It takes the end of a dotted
        name such as `profile-2026.12` for a suffix and adds nothing, so there
        the suffix is added here, and with it the question (LWSM-1637). A No
        opens the dialog again on that name."""
        while True:
            dialog = QFileDialog(self, title, suggested, kinds)
            dialog.setAcceptMode(QFileDialog.AcceptMode.AcceptSave)
            dialog.setDefaultSuffix("json")
            if dialog.exec() != QFileDialog.DialogCode.Accepted:
                return None
            files = dialog.selectedFiles()
            if not files:
                return None
            named = _json_name(files[0])
            if (
                named == files[0]
                or not Path(named).exists()
                or self._may_replace(named)
            ):
                return named
            suggested = named

    def _may_replace(self, path: str) -> bool:
        """Whether the user agrees to write over the file at `path`."""
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(QCoreApplication.translate("ProjectRow", "Replace file?"))
        box.setText(
            _filled(
                QCoreApplication.translate(
                    "ProjectRow", "%1 already exists.\n\nReplace it?"
                ),
                _no_layout_forgery(path),
            )
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return _answered(box) == QMessageBox.StandardButton.Yes

    def _pick_profile_to_open(self) -> str | None:
        """The real Open dialog. Injected past in every test."""
        return self._pick_json_to_open(
            QCoreApplication.translate("ProjectRow", "Import profile"),
            QCoreApplication.translate("ProjectRow", "Profiles (*.json)"),
        )

    def _pick_json_to_open(self, title: str, kinds: str) -> str | None:
        chosen, _filter = QFileDialog.getOpenFileName(self, title, "", kinds)
        return chosen or None

    def _export_profile(self) -> None:
        """Write the current registry to a file the user names (LWSM-1148)."""
        if self._load is None:
            return
        chosen = self._choose_profile_to_save()
        if not chosen:
            return
        # The Import dialog lists `*.json` only, so another name would save a
        # profile its own Import then hides (LWSM-1569). The real Save dialog
        # has added the suffix already; this covers any other chooser.
        chosen = _json_name(chosen)
        try:
            extras = self._profile_extras() if self._profile_extras is not None else ()
            registry.export_profile(
                Path(chosen), self._controller.records(), load=self._load, extras=extras
            )
        except RegistryNotDurable as exc:
            # Written: only its survival across a crash is in doubt, so it is
            # not called unsaved, as `_write_records` words the same case
            # (known-issue-047; review-code 2026-10-08 L07-M1).
            log.warning("the profile was exported but not made durable: %s", exc)
            self.set_status_message(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow",
                        "Profile saved to %1, but may not survive a crash: %2",
                    ),
                    chosen,
                    _shown(why(exc)),
                )
            )
            return
        except RegistryError as exc:
            log.warning("the profile could not be exported: %s", exc)
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow", "Profile not saved: %1"
                ).replace("%1", _shown(why(exc)))
            )
            return
        except Exception:
            # A bug, not a refusal: this runs in a menu slot, where Qt prints
            # an escaping exception and drops it (LWSM-1529; as `_save_setting`).
            log.exception("the profile could not be exported: an internal error")
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow", "Profile not saved: %1"
                ).replace(
                    "%1",
                    QCoreApplication.translate(
                        "ProjectRow", "an internal error, recorded in the log"
                    ),
                )
            )
            return
        log.info("the profile was exported")
        self.set_status_message(
            QCoreApplication.translate("ProjectRow", "Profile saved to %1").replace(
                "%1", chosen
            )
        )

    def _import_profile(self) -> None:
        """Merge a saved profile back into the registry (LWSM-1148).

        **Any refusal at load refuses the whole import**, where the registry's
        own loader deliberately keeps a row whose field was dropped. The
        asymmetry is about what each refusal costs. There, keying the gate on
        `reasons` would let one hand-typed `"port": "3000"` disable persistence
        for a whole session (LWSM-1007 § 4.3). Here the cost is one refused
        button press with a reason the user can act on — and the alternative is
        writing a silently partial user half over a good one, which is the same
        shape as the merge writing `None` over a stored port. That guarantee is
        what lets `user_half_applied` take the user half whole, with no
        per-field qualifier.
        """
        if (
            self._rescan_in_flight
            or self._rescan_pool is None
            or self._import_signals is None
        ):
            return
        chosen = self._choose_profile_to_open()
        if not chosen:
            return
        try:
            loaded = registry.load_projects(Path(chosen))
            # The extras refuse the whole import the same way, before anything
            # is asked or written (LWSM-1558 INV-4). Read, and asked about,
            # inside this `try` for the reason below.
            extras = profile.read_extras(loaded.unknown)
            refused = (*loaded.reasons, *extras.reasons)
            use_preferences = (
                not refused
                and extras.preferences is not None
                and self._apply_profile_extras is not None
                and self._ask_about_preferences(extras)
            )
        except RegistryError as exc:
            self._refuse_import(why(exc))
            return
        except Exception:
            # As `_export_profile`: a menu slot drops what escapes it.
            log.exception("the profile could not be imported: an internal error")
            self._refuse_import(
                QCoreApplication.translate(
                    "ProjectRow", "an internal error, recorded in the log"
                )
            )
            return
        if refused:
            for reason in refused:
                log.info("import: %s", reason)
            self._refuse_import(refused[0])
            return
        # The window may have closed, or a merge begun, while it asked.
        if self._stopped:
            return
        if (
            self._rescan_in_flight
            or self._rescan_pool is None
            or self._import_signals is None
        ):
            self._refuse_import(
                QCoreApplication.translate(
                    "ProjectRow",
                    "a rescan began while the question was open; nothing was imported",
                )
            )
            return

        self._import_extras = (extras, use_preferences) if extras.held else None
        self._rescan_in_flight = True
        self._set_registry_writers_enabled(False)
        self._merge_base = self._controller.records()
        self._watch_merge("import")
        # The current folders too: the profile may spell one of them its own way.
        new = extras.scan_roots
        folders = (*self.scan_roots(), *new) if new else ()
        self._rescan_pool.start(
            _ImportTask(self._merge_base, loaded.records, folders, self._import_signals)
        )

    def _on_import_done(self, imported: _Imported) -> None:
        """Write the merge and show it; always end the merge, as
        `_on_rescan_done` does and for its reasons."""
        if self._stopped or self._from_abandoned_worker():
            return
        self._merge_arrived()
        message = ""
        pending, self._import_extras = self._import_extras, None
        try:
            # The counts are from the records the import started from, so a
            # field the user edited meanwhile, which `_apply_merge` keeps, may
            # still be counted as restored (LWSM-1597).
            message, saved = self._apply_merge(
                imported.merged, summarise_import(imported.merged.counts), "import"
            )
            # Only once the projects are in (LWSM-1558 INV-8): a refused save
            # applies no preference and adds no folder, and says so.
            if pending is not None and saved:
                message = self._with_profile_extras(message, *pending, imported.folders)
            elif pending is not None and self._apply_profile_extras is not None:
                message += " " + QCoreApplication.translate(
                    "ProjectRow",
                    "The profile's preferences and scan folders were not applied.",
                )
        except Exception as exc:
            log.exception("the import could not be applied")
            message = _filled(
                QCoreApplication.translate("ProjectRow", "Profile not loaded: %1"),
                quoted(exc),
            )
        finally:
            self._rescan_in_flight = False
            self._set_registry_writers_enabled(True)
            self.set_status_message(message)

    def _on_import_failed(self, detail: str) -> None:
        if self._stopped or self._from_abandoned_worker():
            return
        self._import_extras = None
        self._merge_watchdog.stop()
        self._rescan_in_flight = False
        self._set_registry_writers_enabled(True)
        self._refuse_import(detail)

    def _with_profile_extras(
        self,
        message: str,
        extras: profile.ProfileExtras,
        use_preferences: bool,
        folders: Mapping[str, tuple[str, bool]],
    ) -> str:
        """`message` with what the apply seam did with the profile's extras."""
        if self._apply_profile_extras is None:
            return message
        try:
            applied = self._apply_profile_extras(extras, use_preferences, folders)
        except Exception:
            # A bug, not a refusal: the projects are in, so say only this half
            # failed rather than that the profile was not loaded.
            log.exception("the profile's preferences could not be applied")
            applied = QCoreApplication.translate(
                "ProjectRow",
                "The profile's preferences and folders could not be applied: "
                "an internal error, recorded in the log",
            )
        return f"{message} {applied}" if message and applied else message or applied

    def _ask_about_preferences(self, extras: profile.ProfileExtras) -> bool:
        with self._in_readable_theme():
            return self._confirm_profile_preferences(extras)

    def _confirm_profile_preferences_dialog(
        self, extras: profile.ProfileExtras
    ) -> bool:
        """Ask before a profile's preferences replace the user's (LWSM-1558).

        No is the default and Escape, since saying no changes nothing. A theme
        that comes with them is named, with the warnings an import gives
        (LWSM-1630 § 4.13); one that cannot be kept, for its built-in name, is
        not mentioned."""
        title = QCoreApplication.translate(
            "ProjectRow", "Use the profile's preferences?"
        )
        text = QCoreApplication.translate(
            "ProjectRow",
            "This profile also holds preferences: theme, text size, refresh "
            "interval, log size, error words, shortcuts and update checks. "
            "Use them instead of yours?",
        )
        theme = extras.theme
        if theme is not None and not is_builtin_name(theme.name):
            from lwsm.themedialog import profile_question

            return self._ask_theme(
                profile_question(
                    title,
                    text,
                    theme,
                    shortfalls(theme.colours),
                    self._replaced_by(theme),
                )
            )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(title)
        box.setText(text)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        box.setEscapeButton(QMessageBox.StandardButton.No)
        return _answered(box) == QMessageBox.StandardButton.Yes

    def _refuse_import(self, detail: str) -> None:
        log.warning("the profile could not be imported: %s", detail)
        self.set_status_message(
            QCoreApplication.translate("ProjectRow", "Profile not loaded: %1").replace(
                "%1", _shown(detail)
            )
        )

    def theme_id(self) -> str:
        """The stored theme id: `follow-system` stays itself, never the
        palette it resolves to here (LWSM-1558)."""
        return self._theme_id

    def text_scale(self) -> int:
        """The text size in force, as a percentage of the desktop's."""
        return self._text_scale

    def scan_roots(self) -> tuple[Path, ...]:
        """The folders a Rescan walks, or none when there is nothing to rescan.

        An accessor naming the contract rather than exposure of `_rescan`:
        what the settings dialog needs is the list of folders, not the window's
        rescan plumbing (LWSM-1018).
        """
        return self._rescan.roots if self._rescan is not None else ()

    def set_scan_roots(self, roots: Sequence[Path]) -> None:
        """Point future rescans at a new list, without rebuilding the window.

        `RescanContext` is frozen, so this REPLACES it rather than mutating it
        — which is also what keeps the injected `scan`, `now` and `save` seams a
        test supplied.

        A window with no context stays without one. No roots is not the same as
        no way to rescan, and inventing a context here would put an enabled
        Rescan control in front of a window built deliberately without one —
        the rule `_build_menus` already follows.
        """
        if self._rescan is not None:
            self._rescan = replace(self._rescan, roots=tuple(roots))

    def save_scan_roots(self) -> None:
        """Write the folders in use to their file; raises what the save raises.

        The seam Preferences saves by, so a folder it could not write is tried
        again there (LWSM-1637).
        """
        if self._save_scan_roots is not None:
            self._save_scan_roots(self.scan_roots())

    def _set_registry_writers_enabled(self, enabled: bool) -> None:
        """Enable or disable every control that starts a merge into the registry.

        The Rescan button and its menu entry are one control with two faces.
        Import rides along, and that is not tidiness (LWSM-1148): a merge
        landing while a rescan is in flight is written by whichever finishes
        last, so the restored user half would be silently dropped by a rescan
        that started before it. Export does not — it only reads.
        """
        if self._rescan_button is not None:
            self._rescan_button.setEnabled(enabled)
        if self._rescan_action is not None:
            self._rescan_action.setEnabled(enabled)
        if self._import_action is not None:
            self._import_action.setEnabled(enabled)

    def _retranslate_strip(self) -> None:
        """The strip's user-visible strings — the filter box's two (LWSM-1040)
        and the Rescan button's label (LWSM-1177).

        Its own method, and set from here rather than at construction, for the
        reason `_retranslate_menus` gives: `LanguageChange` needs one place to
        go. The button was the exception and stayed in its construction
        language: `_set_registry_writers_enabled` treats it and the menu entry as one
        control with two faces, but only the entry was ever retranslated. Its
        accessible name is derived from this text (`§ O8`), so the announcement
        went stale with the label.

        It cannot be done in `_retranslate_menus` instead: `_build_menus` runs
        before the strip is built, so the button does not exist yet.

        The accessible name is not the placeholder. A placeholder is erased by
        the first keystroke, so a screen-reader user who returns to a box they
        have already typed in would find it unnamed — which is the
        `setAccessibleName("")` trap from the other direction.
        """
        self._filter.setPlaceholderText(
            QCoreApplication.translate("ProjectRow", "Filter…")
        )
        self._filter.setAccessibleName(
            QCoreApplication.translate("ProjectRow", "Filter projects by name")
        )
        self.stop_all_button.setText(
            QCoreApplication.translate("ProjectRow", "Stop &all")
        )
        self.stop_all_button.setAccessibleName(
            QCoreApplication.translate("ProjectRow", "Stop all running servers")
        )
        if self._rescan_button is not None:
            self._rescan_button.setText(self._rescan_label())
        # The notice strip's words live here for the same reason: it is built
        # after `_build_menus` (LWSM-1345).
        self._no_notices.setText(
            QCoreApplication.translate("ProjectRow", "No notifications.")
        )
        self._notice_scroll.setAccessibleName(
            QCoreApplication.translate("ProjectRow", "Notifications")
        )
        self._banner_dismiss.setText(
            QCoreApplication.translate("ProjectRow", "Dismiss")
        )
        self._banner_dismiss.setAccessibleName(
            QCoreApplication.translate("ProjectRow", "Dismiss message")
        )
        self._update_banner_open.setText(
            QCoreApplication.translate("ProjectRow", "What's &new")
        )
        self._update_banner_open.setAccessibleName(
            QCoreApplication.translate("ProjectRow", "What's new in the update")
        )
        self._show_update_offer()

    def _ordered_rows(self) -> list[ProjectRow]:
        """Every row in LAYOUT order — the order the user sees (LWSM-1040).

        The layout is what the user is looking at, so it is the authority on
        the order they see. `self._rows.values()` agrees with it today — both
        are insertion order, and `_sync_rows` appends to each together — but
        that is a coincidence of how rows are added rather than a property
        anything states, and no test tells the two apart. Reading the layout
        asks the question directly.

        By `indexOf`, never `itemAt` (LWSM-1395). PySide keeps the wrapper of
        every `QWidgetItem` that `itemAt` returns alive after Qt frees the item
        with its row, and later hands that stale wrapper back for whatever new
        object Qt puts at the same address — in CI, the Theme menu.
        """
        layout = self._rows_layout
        rows = self._rows_host.findChildren(
            ProjectRow, options=Qt.FindChildOption.FindDirectChildrenOnly
        )
        return sorted((r for r in rows if layout.indexOf(r) >= 0), key=layout.indexOf)

    def _visible_rows(self) -> list[ProjectRow]:
        """The rows the filter is currently showing, in the order they appear.

        `isHidden`, not `isVisible`. The question is "did the filter remove
        this row", and `isHidden` answers exactly that — it tracks the flag
        `_apply_filter` sets and nothing else. `isVisible` answers a wider one,
        folding in every ancestor's state, and returns False for every row
        while the window itself is unshown.

        Extracted by LWSM-1156, which needed the same list the number-key
        shortcut already builds. Two copies would be two places for that
        distinction to drift, and it is the kind that looks equivalent until a
        test runs against an unshown window.
        """
        return [row for row in self._ordered_rows() if not row.isHidden()]

    def _focus_first_match(self) -> None:
        """Enter in the filter box moves to the first row still showing.

        LWSM-1156, split out of LWSM-1040 rather than widening it: the app was
        already fully keyboard-operable without this, and what it saves is the
        Tab between typing a filter and reaching what the filter found.

        **An empty result set does nothing** — no focus move, no raise. Enter
        on a filter matching nothing has no row to go to, and moving focus
        somewhere arbitrary would be worse than leaving the caret where the
        user can keep typing.
        """
        shown = self._visible_rows()
        if shown:
            shown[0].setFocus(Qt.FocusReason.ShortcutFocusReason)
            self._reveal(shown[0])

    def _reveal(self, row: ProjectRow) -> None:
        """Scroll a row the keyboard just moved to into view (LWSM-1259).

        `QScrollArea` calls `ensureWidgetVisible` from its `focusNextPrevChild`
        override and nowhere else — so it scrolls for Tab, and a programmatic
        `setFocus` moves the caret while the view stays put. With a short window
        the user pressed a number, saw nothing move, and Enter then acted on a
        row they could not see. WCAG 2.4.7, and `design-accessibility.md`: "the
        magnifier user's 'where am I?' depends on it entirely".

        A helper rather than two call sites, because both jumps need it and one
        copy of a fix is how this project keeps finding the other half missing.
        """
        self._scroll.show_row(row)

    def _apply_filter(self) -> None:
        """Hide the rows the filter excludes (LWSM-1040).

        HIDDEN, never destroyed and rebuilt. INV-13 requires a row widget to be
        created once, and a filter that tore rows down would drop keyboard
        focus on every keystroke — in the one control where the user is
        certainly typing.

        Called from `_sync_rows` as well as on every keystroke, or a project
        arriving from a rescan would appear in a list the user has narrowed.
        """
        needle = self._filter.text().strip().casefold()
        rows = self._ordered_rows()
        # Two independent reasons to be off screen, and the same mechanism
        # for both: a hidden project is a stored preference and the needle
        # is a live one, so neither may resurrect a row the other excluded.
        wanted = {
            row: (self._show_hidden or not row.hidden_by_user()) and row.matches(needle)
            for row in rows
        }
        self._hand_focus_over(
            [row for row in rows if not wanted[row]], [r for r in rows if wanted[r]]
        )
        for row, visible in wanted.items():
            row.setVisible(visible)

    def _hand_focus_over(
        self, leaving: list[ProjectRow], staying: list[ProjectRow]
    ) -> None:
        """Move focus off a row that is about to go, before it goes.

        Qt would pick the next row, and past the last one wrap to the filter
        box at the top of the list, away from where a magnifier is looking. The
        next staying row takes it, else the previous one, else the filter box.
        """
        focused = self.focusWidget()
        if focused is None:
            return
        ordered = self._ordered_rows()
        holder = next(
            (r for r in leaving if r is focused or r.isAncestorOf(focused)), None
        )
        if holder is None:
            return
        at = ordered.index(holder)
        after = [r for r in ordered[at + 1 :] if r in staying]
        before = [r for r in reversed(ordered[:at]) if r in staying]
        target = (after or before or [self._filter])[0]
        target.setFocus(Qt.FocusReason.OtherFocusReason)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        """`/`, Escape and the number keys (LWSM-1040).

        This runs only when no focused child took the key first, and that is
        what makes the filter box safe rather than a special case: a QLineEdit
        consumes every digit and `/` it is given, so typing "1" while the caret
        is in the filter types a 1 instead of jumping to the first project. No
        guard here says so, and adding one would be dead code.

        Escape is the exception, and deliberately so — QLineEdit ignores it, so
        it arrives here from the filter box as well as from anywhere else, and
        clearing the filter is exactly what it should do in both.

        `/` and the number keys act only while `single_key_shortcuts` is on
        (LWSM-1475); Escape does not depend on it.
        """
        key = event.key()
        # LWSM-1475, WCAG 2.1.4: a single-character shortcut must be possible
        # to turn off, because speech input "types" a spoken "one" or "slash".
        # Escape is not a character key, so it stays.
        shortcuts = self._single_key_shortcuts
        if shortcuts and key == Qt.Key.Key_Slash:
            self._filter.setFocus(Qt.FocusReason.ShortcutFocusReason)
            # Selected, not appended to: `/` on an already-narrowed list means
            # "filter again", and the alternative is a user typing a second
            # term onto the end of the first and matching nothing.
            self._filter.selectAll()
            event.accept()
            return
        if key == Qt.Key.Key_Escape and self._filter.text():
            self._filter.clear()
            event.accept()
            return
        # The CHARACTER typed, not the key code plus NoModifier (LWSM-1282).
        # On AZERTY and several QWERTZ layouts a digit is the shifted position,
        # so `Key_1` always arrives with `ShiftModifier` and the requirement
        # made the whole feature silently unavailable to those users. Tab still
        # reaches every row, so it was never a `§ 2.1.1` failure — it was a
        # feature that did not exist for them.
        #
        # `text()` is what the layout actually produced, so it is right on every
        # layout without enumerating any. Ctrl, Alt and Meta are still excluded,
        # because those are real shortcut space and Qt does hand `text()` back
        # for some of those combinations; Shift is allowed, which is the point.
        typed = event.text()
        if (
            shortcuts
            and typed in _JUMP_KEYS
            and not (event.modifiers() & _JUMP_BLOCKED_MODIFIERS)
        ):
            shown = self._visible_rows()
            index = int(typed) - 1
            if index < len(shown):
                shown[index].setFocus(Qt.FocusReason.ShortcutFocusReason)
                self._reveal(shown[index])
                event.accept()
                return
        super().keyPressEvent(event)

    def single_key_shortcuts(self) -> bool:
        """Whether `/` and the number keys act (LWSM-1475)."""
        return self._single_key_shortcuts

    def set_single_key_shortcuts(self, on: bool) -> None:
        """Turn `/` and the number keys on or off; Preferences calls this."""
        self._single_key_shortcuts = on

    def error_markers(self) -> tuple[str, ...]:
        """The lines the log panel counts as errors (LWSM-1036)."""
        return self._log_panel.error_markers()

    def set_error_markers(self, markers: tuple[str, ...]) -> None:
        """Preferences calls this; an open panel uses the new set at once."""
        self._log_panel.set_error_markers(markers)

    @staticmethod
    def _window_title() -> str:
        """The app name and the running version (LWSM-1186).

        `%1` and `str.replace`, never an f-string, for the reason
        `port_label` states: a translation is data from outside the program,
        and a translator must be able to move the number rather than have it
        welded to the end. Rebuilt on `LanguageChange` like every other
        string, so the version survives a language switch.
        """
        return QCoreApplication.translate(
            "ProjectRow", "Local Web Server Manager %1"
        ).replace("%1", __version__)

    @staticmethod
    def _notice_summary(notices: list[str]) -> str:
        """The first notice, plus a count of the rest.

        The "(+N more)" half was an f-string and so never reached a translator,
        leaving it identical in every language against § 4.4's "**every**
        user-visible string in this file" (LWSM-1107). `%1` and `_filled`
        for the same reason as `port_text`: a translation is data from outside
        the program and must not be able to raise in here.

        One template holds the notice and the count (LWSM-1531), so a translator
        can reorder them. The count is `%2`, not `%n`: Qt writes `%n` in ASCII
        digits, and this window's numbers use the locale's. It is given to
        `translate` as well, which is what gives a translator a wording for each
        plural form of their language; English shows the one written here.
        """
        first = _shown(notices[0])
        if len(notices) == 1:
            return first
        return _filled(
            QCoreApplication.translate(
                "ProjectRow", "%1 (+%2 more)", None, len(notices) - 1
            ),
            first,
            QLocale().toString(len(notices) - 1),
        )

    def changeEvent(self, event: QEvent) -> None:
        super().changeEvent(event)
        if event.type() == QEvent.Type.LanguageChange:
            # Qt does pass LanguageChange on to children, but only AFTER this
            # handler has run (measured 2026-11-04 against the pinned PySide6).
            # So the rows are retranslated from here, the shape of a generated
            # `retranslateUi`, and the column alignment below then measures
            # every row's new text. `ProjectRow.changeEvent` handles only
            # FontChange, so no row is retranslated twice.
            self.setWindowTitle(self._window_title())
            self._retranslate_menus()
            self._retranslate_strip()
            # Not announced again: the user has heard it.
            self._banner_text.setText(self._banner_says())
            if self._load_error is not None:
                self._load_error.setText(_shown(self._load_error_said))
            for row in self._rows.values():
                row.retranslate()
            # A translated cell is a different width (LWSM-1145), and a wider
            # column needs a wider floor under it (LWSM-1200).
            self._align_columns()
            self._schedule_size_floor()
        elif event.type() == QEvent.Type.FontChange:
            # Same shape, same reason, and a second consequence of the style
            # sheet. QStyleSheetStyle resolves a font onto every descendant,
            # which marks it explicitly set — so an application font change
            # reaches this window and stops, delivering no `FontChange` to a row
            # and not updating its font either. Measured 2026-08-07:
            # `QApplication.setFont()` and `MainWindow.setFont()` each produced
            # **zero** calls to `ProjectRow._apply_text_metrics`, against 1 for
            # `row.setFont()`. Isolated against a bare QWidget tree, the same
            # change delivers 1 `FontChange` with no style sheet and 0 with one.
            #
            # That made `§ O8` clause 4's 100-200 % text-size path dead by the
            # only route a real control takes, while three tests reported it
            # covered because all three called `row.setFont` (LWSM-1119).
            #
            # Pushing `self.font()` rather than `QApplication.font()` so
            # `MainWindow.setFont()` works too — both raise this event here.
            #
            # **Every descendant, not the rows alone** (LWSM-1032). The loop
            # here read `self._rows.values()` until 2026-08-19, which closed the
            # window-to-row hop and left the row-to-cell hop failing for the
            # identical reason: the row's font reached 18 pt while every label
            # and button inside it stayed at 9 pt, so at 200 % the state column
            # widened from 53 px to 103 px around text that never changed size.
            # The same gap left the filter box — the first control a magnifier
            # user reaches (LWSM-1040) — at 9 pt, because it is not a row.
            #
            # It survived because three tests covering this path all assert a
            # width the row DERIVES from its own font, which grows either way.
            # `test_a_text_size_change_reaches_the_text_and_not_only_the_column`
            # asserts `fontMetrics()`, the metric the widget paints with.
            #
            # A row created LATER needs nothing here: it inherits from a parent
            # whose font is now explicitly set, measured at the same 33 px.
            for widget in self.findChildren(QWidget):
                widget.setFont(self.font())
            # The window's OWN margin and spacing are text metrics too, and
            # were computed once in `__init__` while the comment above them
            # claimed otherwise (LWSM-1257) — the same defect LWSM-1101 fixed
            # one layer down, where the glyph column and the widened left
            # margin were also computed once under a docstring saying they
            # were not.
            self._apply_window_metrics()
            self._fit_notice_strip()
            # `setFont` delivers FontChange to the row synchronously, so every
            # floor has already been re-derived by the time this runs.
            self._align_columns()
            # And the window's own floor follows the columns (LWSM-1200).
            self._schedule_size_floor()

    def _report_done(self, path: Path, verb: str) -> None:
        """Say that an action finished, in the message banner (LWSM-1302).

        The STATUS BAR and not the row, which is the opposite of where
        `_report_failure` puts a message, so the reason matters. A row message
        is cleared by that row's state changing and by nothing else — no timer,
        deliberately — and a restart leaves the state identical, so a note there
        would sit under the row for the rest of the session. A confirmation that
        never expires stops being read.

        One sentence per verb rather than a shared "done": after a Stop, "the
        action finished" tells the user less than the row already showed them.
        The verb arrives as a fact and the wording is composed here, so it stays
        translatable.
        """
        wording = {
            "start": QCoreApplication.translate("ProjectRow", "%1 started"),
            "stop": QCoreApplication.translate("ProjectRow", "%1 stopped"),
            "restart": QCoreApplication.translate("ProjectRow", "%1 restarted"),
        }
        template = wording.get(verb)
        if template is None:
            # Only start, stop and restart arrive today. A new verb gets a
            # sentence that names no verb rather than its internal spelling,
            # which no translator can reach, and the log names it.
            log.warning("no sentence for the finished verb %s", quoted(verb))
            template = QCoreApplication.translate("ProjectRow", "%1: action finished")
        self.set_status_message(template.replace("%1", display_text(path.name)))

    def _report_failure(self, path: Path, message: str) -> None:
        """A failure goes to the row it is about, and to the message banner
        if there is no such row on screen (LWSM-1032).

        `design.md § Accessibility`: feedback surfaces next to the row or
        control that caused it, because a message in a far-off status bar is
        invisible to someone whose lens is on a button.

        The fallback is not politeness — a path can name a project that has
        since been removed, and a failure nobody sees is the one failure mode
        worse than a badly placed one. A row the filter or the user has hidden
        is as unseen (LWSM-1637): the banner says it, naming the project since
        no row does, and the row keeps it for when it is back.
        """
        row = self._rows.get(path)
        if row is None:
            self.set_status_message(message)
            return
        # `isHidden`, not `isVisible`: with the window in the tray every row
        # is invisible, and the row is where the user will look.
        hidden = row.isHidden()
        row.show_error(message, say=not hidden)
        if hidden:
            name = self._name_at(path)

            def naming_it() -> str:
                # Looked for in what the user reads.
                text = _shown(message)
                named = re.search(rf"(?<!\w){re.escape(name)}(?!\w)", text)
                return text if named else f"{name}: {text}"

            self.set_status_message(naming_it)

    def _offer_port_change(self, path: Path) -> None:
        """Offer "Change port…" under the conflict warning `_report_failure` just
        put on the row (LWSM-1014). No row, no offer: the warning went to the
        banner, and a button there would not say which project it changes."""
        row = self._rows.get(path)
        if row is not None:
            row.offer_port_change()

    def show_load_error(self, text: str) -> None:
        """The project list could not be read: say so in the list, and below.

        `design-accessibility.md` puts feedback where the action happened, and
        here that is the list the user is looking at, which is empty because of
        this very error (known-issue-012, LWSM-1331). Plain text, because it
        carries a path; selectable, so the path can be copied. The banner
        message stays too (user decision, 2026-09-28).
        """
        if self._load_error is None:
            label = QLabel(self._rows_host)
            label.setTextFormat(Qt.TextFormat.PlainText)
            label.setWordWrap(True)
            label.setTextInteractionFlags(
                Qt.TextInteractionFlag.TextSelectableByMouse
                | Qt.TextInteractionFlag.TextSelectableByKeyboard
            )
            self._rows_layout.insertWidget(0, label)
            self._load_error = label
        self._load_error_said = text
        self._load_error.setText(_shown(text))
        self.set_status_message(text)

    def shows_load_error(self) -> bool:
        """Whether the list holds `show_load_error`'s text instead of projects."""
        return self._load_error is not None

    # --- LWSM-1548: the AppImage's self-update ---------------------------------

    def check_for_updates(self, manual: bool) -> None:
        """Ask GitHub for the release list; the answer arrives in a slot.

        A failed start-up check writes one log line and shows nothing; a manual
        one says what went wrong (spec § 4.4).
        """
        if self._updates is None:
            return
        from lwsm.update_fetch import UpdateCheck

        previous = self._update_check
        if previous is not None:
            # A second click while one is in flight: the old reply must not be
            # offered as well as the new one.
            previous.blockSignals(True)
            previous.deleteLater()
        check = UpdateCheck(self)
        self._update_check = check
        check.found.connect(lambda releases: self.on_update_releases(releases, manual))
        check.failed.connect(lambda why: self.on_update_check_failed(why, manual))
        check.start()

    def on_update_releases(self, releases: list[update.Release], manual: bool) -> None:
        """Offer the newest signed release, if any.

        A manual check offers a skipped version again (user, 2026-11-11).
        """
        self._update_check = None
        updates = self._updates
        offered = None
        if updates is not None and updates.installed is not None:
            skipped = None if manual else self._update_skipped
            offered = update.offer(releases, updates.installed, skipped)
        if offered is None:
            if manual:
                self.set_status_message(
                    QCoreApplication.translate(
                        "ProjectRow", "No update is ready to install."
                    )
                )
            return
        self._update_releases = list(releases)
        self._update_offer = offered
        self._show_update_offer()
        if manual:
            self.open_update_window()
        else:
            # Said here and not where it is shown, which a language change
            # repeats. A manual check's window says it instead (LWSM-1637).
            announce(self, self._update_banner_text.text())

    def on_update_check_failed(self, why: str, manual: bool) -> None:
        from lwsm.update_fetch import CHECK_UNREADABLE

        self._update_check = None
        log.info("update check failed (%s)", why)
        if not manual:
            return
        if why == CHECK_UNREADABLE:
            text = QCoreApplication.translate(
                "ProjectRow", "Couldn't read GitHub's reply."
            )
        else:
            text = QCoreApplication.translate(
                "ProjectRow", "Couldn't reach GitHub to check for updates."
            )
        self.set_status_message(text)

    def _show_update_offer(self) -> None:
        """The offer's notice shows the current offer, or hides with none."""
        offered = self._update_offer
        if offered is not None:
            self._update_banner_text.setText(
                QCoreApplication.translate(
                    "ProjectRow", "Version %1 is available."
                ).replace("%1", update.format_version(offered.version))
            )
        if offered is not None:
            self._update_banner.setVisible(True)
        else:
            self._hide_notice(self._update_banner)
        self._show_no_notices()

    def _hide_notice(self, notice: QWidget) -> None:
        """Hide one notice's row, keeping focus in the strip if it was there.

        Qt would move focus on through the chain, and the strip is last in it,
        so focus wrapped to the filter box at the top of the window, away from
        where a magnifier is looking (review-code 2026-11-18 L01-H1). The other
        notice's button takes it, else the strip itself.
        """
        focused = self.focusWidget()
        if focused is not None and notice.isAncestorOf(focused):
            other, button = (
                (self._update_banner, self._update_banner_open)
                if notice is self._banner
                else (self._banner, self._banner_dismiss)
            )
            target = self._notice_scroll if other.isHidden() else button
            target.setFocus(Qt.FocusReason.OtherFocusReason)
        notice.setVisible(False)

    def _show_no_notices(self) -> None:
        """Show "No notifications." exactly when neither notice shows."""
        self._no_notices.setVisible(
            self._banner.isHidden() and self._update_banner.isHidden()
        )

    def _fit_notice_strip(self) -> None:
        """Hold the strip at two one-line notices' height (LWSM-1579).

        Fixed, so a notice coming, going or wrapping moves nothing above it. A
        longer notice, or more of them, scrolls inside. Re-measured on a font
        change, since a text-size change is the user changing the window.
        """
        margins = self._notice_cells.contentsMargins()
        line = max(
            self._banner_text.fontMetrics().height(),
            *(
                button.sizeHint().expandedTo(button.minimumSize()).height()
                for button in (self._banner_dismiss, self._update_banner_open)
            ),
        )
        row = line + margins.top() + margins.bottom()
        frame = 2 * (self._notices.frameWidth() + self._notice_scroll.frameWidth())
        self._notices.setFixedHeight(2 * row + self._notice_list.spacing() + frame)

    def open_update_window(self) -> None:
        """The non-modal update window for the current offer, one copy."""
        updates, offered = self._updates, self._update_offer
        if updates is None or offered is None or updates.installed is None:
            return
        from lwsm.updatedialog import UpdateDialog

        dialog = self._update_dialog
        if isinstance(dialog, UpdateDialog) and dialog.offered == offered:
            dialog.show()
            dialog.raise_()
            dialog.activateWindow()
            return
        if isinstance(dialog, UpdateDialog):
            if dialog.is_downloading():
                dialog.raise_()
                return
            dialog.deleteLater()
        dialog = UpdateDialog(
            updates.installed,
            offered,
            update.changelog(self._update_releases, updates.installed, offered.version),
            updates.appimage,
            parent=self,
            size=updates.window_size,
            notes_complete=update.lists_back_to(
                self._update_releases, updates.installed
            ),
        )
        dialog.skip_requested.connect(self._skip_update)
        dialog.installed.connect(self._on_update_installed)
        dialog.resized.connect(self._save_update_window_size)
        self._update_dialog = dialog
        self._carry_back_to_default(dialog)
        dialog.show()

    def _skip_update(self, version: update.Version) -> None:
        """Remember the skip across launches; silence only this version."""
        updates = self._updates
        if updates is None:
            return
        self._update_skipped = version
        if self._update_offer is not None and self._update_offer.version == version:
            self._update_offer = None
            self._show_update_offer()
        self._save_setting(
            updates.save_skip,
            update.format_version(version),
            "skipped update",
            QCoreApplication.translate(
                "ProjectRow", "The skipped version could not be saved: %1"
            ),
            QCoreApplication.translate(
                "ProjectRow",
                "The skipped version was saved, but may not survive a crash: %1",
            ),
        )

    def _save_update_window_size(self, size: tuple[int, int]) -> None:
        """Remember the size the user gave the Update window (LWSM-1582).

        Held in the context too, so the next window this session opens, for a
        newer offer, opens at it without a re-read.
        """
        updates = self._updates
        if updates is None or updates.save_window_size is None:
            return
        self._updates = replace(updates, window_size=size)
        self._save_setting(
            updates.save_window_size,
            size,
            "update window size",
            QCoreApplication.translate(
                "ProjectRow", "The Update window's size could not be saved: %1"
            ),
            QCoreApplication.translate(
                "ProjectRow",
                "The Update window's size was saved, but may not survive a crash: %1",
            ),
        )

    def _on_update_installed(self, target: Path) -> None:
        """Start the waiter, and quit once it says it runs (`update.relaunch`).

        Not waited for here, on the window's own thread: a busy computer can
        take seconds to start it, and the window goes on working meanwhile.
        """
        self._forget_relaunch()
        self._update_offer = None
        self._show_update_offer()
        try:
            relaunch = update.relaunch(target)
        except OSError:
            log.exception("the updated app could not be relaunched")
            self._quit_for_update(reopens=False)
            return
        self.set_status_message(
            QCoreApplication.translate(
                "ProjectRow", "The update is installed. The app is about to reopen."
            )
        )
        heard = QSocketNotifier(relaunch.fileno(), QSocketNotifier.Type.Read, self)
        heard.activated.connect(self._on_relaunch_answered)
        limit = QTimer(self)
        limit.setSingleShot(True)
        limit.timeout.connect(self._on_relaunch_silent)
        limit.start(round(update.RELAUNCH_READY_SECONDS * 1000))
        self._relaunch = (relaunch, heard, limit)

    def _on_relaunch_answered(self) -> None:
        if self._relaunch is None:
            return
        reopens = self._relaunch[0].runs()
        if not reopens:
            log.warning("the relaunch ended before it began to wait")
        self._quit_for_update(reopens=reopens)

    def _on_relaunch_silent(self) -> None:
        if self._relaunch is None:
            return
        log.warning("the relaunch has not said it is waiting; quitting anyway")
        self._quit_for_update(reopens=False)

    def _forget_relaunch(self) -> None:
        """Stop listening for the waiter, which carries on by itself."""
        if self._relaunch is None:
            return
        (relaunch, heard, limit), self._relaunch = self._relaunch, None
        limit.stop()
        heard.setEnabled(False)
        relaunch.close()
        for child in (heard, limit):
            child.deleteLater()

    def _quit_for_update(self, *, reopens: bool) -> None:
        """Quit even where the app will not reopen: the file is already new, so
        the next launch runs it (spec § 6). The user is told so first, or the app
        would simply vanish (LWSM-1603)."""
        self._forget_relaunch()
        if not self._open_dialogs_close():
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow",
                    "The update is installed. The app uses it the next time it starts.",
                )
            )
            return
        if not reopens:
            self._tell_reopen_by_hand()
        # A quit, not a close: hidden in the tray, this copy would answer the
        # relaunch's single-instance check and the new one would exit.
        self.request_quit()

    def _tell_reopen_by_hand(self) -> None:
        """Say the update is installed but the app must be opened again by hand.

        Modal, because the window closes as soon as it is answered: the notice
        strip would go with it unread.
        """
        self._show_before_asking()
        dialog = self._update_dialog
        parent = dialog if dialog is not None and dialog.isVisible() else self
        box = QMessageBox(parent)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(QCoreApplication.translate("ProjectRow", "Update installed"))
        box.setText(
            QCoreApplication.translate(
                "ProjectRow",
                "The update is installed, but the app may not reopen by itself. "
                "It will close now. Open Local Web Server Manager again to use "
                "the new version.",
            )
        )
        box.setStandardButtons(QMessageBox.StandardButton.Ok)
        _answered(box)

    def set_status_message(self, said: str | Callable[[], str]) -> None:
        """Show `said` in the notice strip, or take it away when empty.

        The name is kept from when this was the status bar, so its callers
        did not change (LWSM-1345).

        A change of language draws it again. That translates a `Message`, and
        what a function returns; text already translated stays as it was said.
        """
        self._banner_says = said if callable(said) else lambda: _shown(said)
        text = self._banner_says()
        self._banner_text.setText(text)
        if text:
            self._banner.setVisible(True)
        else:
            self._hide_notice(self._banner)
        self._show_no_notices()
        # `showMessage` raises no accessibility event, so a screen-reader user
        # was never told any of it (known-issue-049, LWSM-1323). Announced
        # politely: it waits for whatever is being read out now. Not yet
        # checked against a running Orca.
        if text:
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, text))

    def _confirm_dialog(
        self,
        project: Path,
        resolved: str,
        argv: tuple[str, ...],
        npm_shown: tuple[tuple[str, str], ...] = (),
        port: int | None = None,
        compose_files: tuple[str, ...] = (),
        changed: bool = False,
    ) -> bool:
        """ADR-0003 § Trust, on screen.

        It shows the **resolved absolute path and the exact argv**, never a
        friendly summary: "the confirmation is not security theatre only if it
        shows what will actually run". In a plain-text view that scrolls: a long
        script must not push the buttons off the screen, and what it shows
        comes from a directory anybody could have written into.

        **Every field goes in on ONE pass, and anything that would move
        the layout is escaped** (LWSM-1181, widened by LWSM-1196). They were
        substituted in sequence, so the name
        landed in a template still holding `%2` and `%3` and a directory called
        `evil%2` had the launcher path pasted into its own name. And every one
        of them comes from someone else's tree, while the headings are
        this dialog's only structure — so a newline in any of them forged a
        second "This will execute:" naming a different launcher, above the real
        one. `re.sub` never rescans what it substituted, and an escaped break
        cannot pass for layout.

        A name holding a literal backslash-n is displayed the same as one
        holding a line break. That is a stated loss: distinguishing them costs
        escaping every backslash in every path, and neither can forge the
        dialog, which is what this is defending.

        **For `npm run`, the launcher is `npm`**, so the scripts it will run and
        the project's `.npmrc` lines are listed under a heading of their own,
        one `label: text` line each, each escaped like the other fields
        (LWSM-1365). They are what the confirmation is bound to.

        **`port` is the user's own port, where it changes the command.** The
        argv stays the one the confirmation is bound to, so a sentence says what
        differs when it runs (LWSM-1628 § 4.1).

        **`compose_files` are the files checked for a Compose project**, the main
        one first; the rest are named here, never shown: `.env` may hold
        passwords. What the check leaves out is said too (LWSM-1628 § 4.4).
        """
        # Each value escaped BEFORE substitution: the third joins its lines
        # with line breaks of ours, which escaping afterwards would take for
        # forged.
        fields = (
            _no_layout_forgery(resolved),
            # Quoted per argument, never `" ".join(argv)` (LWSM-1282). This is
            # the one dialog that must not misrepresent what is about to run,
            # and joining on a space renders `["./s.sh", "a b"]` and
            # `["./s.sh", "a", "b"]` identically. `repr` escapes as
            # `configfile.quoted` does, without its clip: ADR-0003 asks for
            # the exact argv, and a script name from a scanned `package.json`
            # can pass the clip (LWSM-1613).
            _no_layout_forgery(" ".join(repr(argument) for argument in argv)),
            "\n".join(
                f"{_no_layout_forgery(label)}: {_no_layout_forgery(_shown(text))}"
                for label, text in npm_shown
            ),
            "" if port is None else str(port),
            "\n".join(_no_layout_forgery(name) for name in compose_files[1:]),
            _no_layout_forgery(_short_name(project.name)),
            _no_layout_forgery(str(project)),
        )
        # What will run comes first, so that nothing pushes it down.
        template = QCoreApplication.translate(
            "ProjectRow", "This will execute:\n%1\n\nwith arguments:\n%2"
        )
        if npm_shown:
            template += QCoreApplication.translate(
                "ProjectRow", "\n\nwhich runs, from the project's own files:\n%3"
            )
        if port is not None:
            template += QCoreApplication.translate(
                "ProjectRow", "\n\nIt will use the port you chose, %4."
            )
        if len(compose_files) > 1:
            template += QCoreApplication.translate(
                "ProjectRow", "\n\nDocker also reads these files of the project:\n%5"
            )
        template += QCoreApplication.translate(
            "ProjectRow", "\n\nProject:\n%6\n\nin the folder:\n%7"
        )
        if compose_files:
            template += QCoreApplication.translate(
                "ProjectRow",
                "\n\nDocker will do what these files say. That can include "
                "downloading programs, building the project's Dockerfile, and "
                "giving containers access to your files. The app asks again if one "
                "of the files listed here changes. It does not check the "
                "Dockerfile, the downloaded images, or other files these ones "
                "point to.",
            )
        else:
            template += QCoreApplication.translate(
                "ProjectRow",
                "\n\nThe app asks again if what is shown here changes, or what "
                "the files named here say. It cannot know every file that a "
                "program reads.",
            )
        # Fixed words: a name in the heading could be long enough to push the
        # rest off the screen.
        heading = (
            QCoreApplication.translate(
                "ProjectRow",
                "What this project runs has changed since you last said yes.",
            )
            if changed
            else QCoreApplication.translate(
                "ProjectRow", "This project needs your yes before the app runs it."
            )
        )
        return self._ask_before_running(
            QCoreApplication.translate("ProjectRow", "Run this launcher?"),
            heading,
            _filled(template, *fields),
            accept=QCoreApplication.translate("ProjectRow", "&Yes"),
            reject=QCoreApplication.translate("ProjectRow", "&No"),
        )

    def _ask_before_running(
        self, title: str, heading: str, text: str, *, accept: str, reject: str
    ) -> bool:
        """A question whose text scrolls and whose buttons stay in view. Enter,
        Escape and closing it all answer `reject`: a confirmation whose default
        is yes is one that gets dismissed rather than read."""
        from lwsm.themedialog import Question

        return self._ask_dialog(Question(title, heading, (text,), accept, reject))

    def set_bring_forward(self, bring_forward: Callable[[], None]) -> None:
        """How a hidden or minimised window comes back before it asks."""
        self._bring_forward = bring_forward

    def _show_before_asking(self) -> None:
        """Bring a window hidden in the tray, or minimised, back first.

        A question asked with no window on screen is centred over nothing,
        and a dialog from the tray must land over the list
        (`design-accessibility.md`).
        """
        if self._hidden_in_tray or self.isMinimized():
            self._bring_forward()

    def _sync_stop_all(self) -> None:
        self.stop_all_button.setEnabled(self.can_stop_all())

    def can_stop_all(self) -> bool:
        """Whether Stop all has anything to stop."""
        return bool(self._controller.stop_all_split()[0])

    def stop_all(self) -> None:
        """Ask once, naming every server it stops and any it leaves (LWSM-1035)."""
        ours, left = self._controller.stop_all_split()
        if not ours:
            return
        self._show_before_asking()
        if self._confirm_stop_all(
            [row.name for row in ours], [row.name for row in left]
        ):
            self._controller.stop_all(row.path for row in ours)

    def _confirm_stop_all_dialog(self, names: list[str], left: list[str]) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(QCoreApplication.translate("ProjectRow", "Stop all?"))
        text = _filled(
            QCoreApplication.translate("ProjectRow", "This stops:\n%1"),
            _name_lines(names),
        )
        if left:
            text += _filled(
                QCoreApplication.translate(
                    "ProjectRow",
                    "\n\nThese keep running, because this app does not run "
                    "them itself; use each one's own Stop:\n%1",
                ),
                _name_lines(left),
            )
        box.setText(text)
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return _answered(box) == QMessageBox.StandardButton.Yes

    def _offer_restore(self, paths: object) -> None:
        """Ask whether to start what the last session left running."""
        if self._stopped or not isinstance(paths, tuple):
            return
        rows = [row for row in map(self._controller.row, paths) if row is not None]
        if not rows:
            return
        self._show_before_asking()
        if self._ask_restore([row.name for row in rows]):
            for row in rows:
                self._controller.start_project(row.path)

    def _ask_restore_dialog(self, names: list[str]) -> bool:
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Question)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(
            QCoreApplication.translate("ProjectRow", "Start last session's servers?")
        )
        box.setText(
            _filled(
                QCoreApplication.translate(
                    "ProjectRow",
                    "These were running when the app last closed, and are "
                    "stopped now:\n%1\n\nStart them again?",
                ),
                _name_lines(names),
            )
        )
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        # Yes by default: starting them is what the question is for, and each
        # launcher not yet confirmed still asks on its own.
        box.setDefaultButton(QMessageBox.StandardButton.Yes)
        return _answered(box) == QMessageBox.StandardButton.Yes

    def _trust_question(self, project: Path, refusal: object) -> _TrustQuestion | None:
        """What ADR-0003's confirmation shows for `refusal`, and the fingerprint
        a yes binds to.

        None when there is no launcher to show, which it says in the banner.
        """
        resolved = getattr(refusal, "resolved", None)
        argv = getattr(refusal, "argv", ())
        # Parenthesised, and that is the whole defect (LWSM-1261): a conditional
        # expression binds looser than `or`, so the unparenthesised form read
        # `(resolved or argv[0]) if argv else ""` and an empty argv threw away a
        # resolved path the app already had.
        launcher = str(resolved or (argv[0] if argv else ""))
        if not launcher:
            # ADR-0003: "the confirmation is not security theatre only if it
            # shows what will actually run". A prompt naming nothing cannot be
            # consented to, so it is refused rather than shown — answering yes
            # to it granted trust with the fingerprint defaulted to "".
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow",
                    "%1 was not started: there is no launcher to show you",
                ).replace("%1", display_text(project.name))
            )
            return None
        shown = (
            launcher,
            argv,
            getattr(refusal, "npm_shown", ()),
            getattr(refusal, "port", None),
            getattr(refusal, "compose_files", ()),
            getattr(refusal, "changed", False),
        )
        return shown, getattr(refusal, "fingerprint", "")

    def _ask_to_trust(self, project: Path, refusal: object) -> None:
        question = self._trust_question(project, refusal)
        if question is None:
            return
        shown, fingerprint = question
        self._show_before_asking()
        if self._confirm(project, *shown):
            problem = self._controller.confirm_and_start(project, fingerprint)
            if problem is not None:
                # In the banner: the row's line goes as soon as the start changes
                # the row's state.
                self.set_status_message(self._unsaved_yes(project, problem))
        else:
            self.set_status_message(
                QCoreApplication.translate("ProjectRow", "%1 was not started").replace(
                    "%1", display_text(project.name)
                )
            )

    def _first_run_dialog(
        self, records: list[ProjectRecord], skipped: tuple[str, ...]
    ) -> list[ProjectRecord] | None:
        """LWSM-1008's confirmation, on screen.

        Imported here rather than at the top: `firstrun` imports this module
        for its shared constants, as `settingsdialog` does.
        """
        from lwsm.firstrun import ask_first_run

        return ask_first_run(records, skipped, self, self._first_run_units_unavailable)

    def is_first_run(self) -> bool:
        """No `projects.json` yet, and a Rescan that can create one (LWSM-1008)."""
        return (
            not self._stopped
            and self._rescan is not None
            and isinstance(self._load, RegistryMissing)
        )

    def start_rescan(self, note: str = "") -> None:
        """Rescan now, as the button does. `__main__` starts the first run with it.

        `note` is kept in front of the banner message the scan finishes with,
        so something the caller learned first — a folder that could not be
        remembered — is not replaced by the scan's summary (review-code
        2026-11-04 L11-M3).
        """
        already_running = self._rescan_in_flight
        self._start_rescan()
        # Kept only while a scan is out, so a refused start carries no note
        # into the next one. A scan already running takes the note too, added
        # to any it holds (LWSM-1605). The result arrives through a queued
        # signal, so it cannot land before this line.
        if not self._rescan_in_flight:
            return
        if not already_running:
            self._rescan_note = note
        elif note and note not in self._rescan_note:
            self._rescan_note = " ".join(filter(None, (self._rescan_note, note)))

    def _disclose_dialog(self, project: Path, holder: object) -> bool:
        """ADR-0004's disclosure, on screen.

        "the holder's executable path, uid, cmdline and start time, shown
        before anything opens" — and before anything is stopped or restarted,
        which is the same requirement reached from the Stop path.

        Every field describes a process this app did not start, so all of them
        go through `_no_layout_forgery` and the box is `PlainText`, for the
        reasons `_confirm_dialog` records: a newline in a cmdline would
        otherwise forge a second heading naming a different program.
        """
        started = getattr(holder, "started", None)
        unit = getattr(holder, "unit", None)
        fields = (
            project.name,
            unit or QCoreApplication.translate("ProjectRow", "(not a service)"),
            str(getattr(holder, "exe", None) or "?"),
            # "?" for an unanswered uid as for every other field: a holder
            # owned by another user answers none without privileges (L07-L6).
            "?" if (uid := getattr(holder, "uid", None)) is None else str(uid),
            _shown_command(getattr(holder, "cmdline", "") or "?"),
            datetime.fromtimestamp(started).isoformat(" ", "seconds")
            if started
            else "?",
        )
        box = QMessageBox(self)
        box.setIcon(QMessageBox.Icon.Warning)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setWindowTitle(
            QCoreApplication.translate("ProjectRow", "This server was not started here")
        )
        # Whole sentences for a port and for a socket, never a noun spliced in:
        # a translation has to inflect it.
        if self._serves_on_socket(project):
            question = QCoreApplication.translate(
                "ProjectRow",
                "%1's socket is held by a server this manager did not start."
                "\n\nService:\n%2\n\nProgram:\n%3\n\nRunning as uid:\n%4"
                "\n\nCommand:\n%5\n\nStarted:\n%6\n\nContinue?",
            )
        else:
            question = QCoreApplication.translate(
                "ProjectRow",
                "%1's port is held by a server this manager did not start."
                "\n\nService:\n%2\n\nProgram:\n%3\n\nRunning as uid:\n%4"
                "\n\nCommand:\n%5\n\nStarted:\n%6\n\nContinue?",
            )
        box.setText(_filled(question, *(_no_layout_forgery(field) for field in fields)))
        box.setStandardButtons(
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No
        )
        box.setDefaultButton(QMessageBox.StandardButton.No)
        return _answered(box) == QMessageBox.StandardButton.Yes

    def _confirm_tree_dialog(self, project: Path, tree: Tree, changes: int) -> bool:
        """ADR-0004's foreign-stop confirmation, on screen.

        `changes` counts how often the set changed under an earlier dialog. At
        two the intro says the set keeps changing, and a yes stops this set as
        shown (LWSM-1498).

        PID, start time, program and command sit in separate cells, never one
        sentence: a process chooses its own name, and the dialog is the only
        guard on signalling something this app did not create. Each cell still
        goes through `_no_layout_forgery`. No is the default.
        """
        dialog = QDialog(self)
        dialog.setWindowTitle(
            QCoreApplication.translate("ProjectRow", "Stop a server started elsewhere")
        )
        intro = _filled(
            _tree_intro(changes, on_socket=self._serves_on_socket(project)),
            _no_layout_forgery(project.name),
        )
        label = QLabel(intro, dialog)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        headers = [
            QCoreApplication.translate("ProjectRow", "PID"),
            QCoreApplication.translate("ProjectRow", "Started"),
            QCoreApplication.translate("ProjectRow", "Program"),
            QCoreApplication.translate("ProjectRow", "Command"),
        ]
        table = QTableWidget(len(tree.members), len(headers), dialog)
        table.setHorizontalHeaderLabels(headers)
        table.setAccessibleName(
            QCoreApplication.translate("ProjectRow", "Processes that will be stopped")
        )
        table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        # Tab goes on to the buttons; the arrow keys move between cells. Left
        # on, Tab went round the cells for ever (LWSM-1637).
        table.setTabKeyNavigation(False)
        table.verticalHeader().setVisible(False)
        for row, member in enumerate(tree.members):
            cells = (
                str(member.pid),
                datetime.fromtimestamp(member.started).isoformat(" ", "seconds"),
                member.exe or "?",
                _shown_command(member.cmdline or "?"),
            )
            for column, text in enumerate(cells):
                table.setItem(row, column, QTableWidgetItem(_no_layout_forgery(text)))
        table.resizeColumnsToContents()
        table.horizontalHeader().setStretchLastSection(True)
        # Sized to show every cell without scrolling: a sideways scroll hides
        # the command, which is the column a user recognises a server by.
        # Capped by the screen, past which scrolling is the lesser harm.
        frame = 2 * table.frameWidth()
        wide = frame + sum(table.columnWidth(c) for c in range(len(headers)))
        tall = frame + table.horizontalHeader().sizeHint().height()
        tall += sum(table.rowHeight(r) for r in range(len(tree.members)))
        # `_bounded_to_screen`'s guard: with no screen there is nothing to cap
        # by, and raising here would end the Stop click in silence (LWSM-1473).
        screen = self.screen() or QApplication.primaryScreen()
        if screen is not None:
            room = screen.availableGeometry()
            wide = min(wide, int(room.width() * 0.9))
            tall = min(tall, int(room.height() * 0.6))
        table.setMinimumSize(wide, tall)
        buttons = QDialogButtonBox(dialog)
        stop = buttons.addButton(
            QCoreApplication.translate("ProjectRow", "Stop them"),
            QDialogButtonBox.ButtonRole.AcceptRole,
        )
        cancel = buttons.addButton(QDialogButtonBox.StandardButton.Cancel)
        stop.setAutoDefault(False)
        cancel.setDefault(True)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout = QVBoxLayout(dialog)
        layout.addWidget(label)
        layout.addWidget(table)
        layout.addWidget(buttons)
        cancel.setFocus()
        return _answered(dialog) == QDialog.DialogCode.Accepted

    def _serves_on_socket(self, path: Path) -> bool:
        """Whether a dialog about `path`'s holder says socket, not port."""
        view = self._controller.row(path)
        return view is not None and view.socket_path is not None

    def _may_act_on(self, path: Path, *, own_child_suffices: bool = False) -> bool:
        """True when the action may proceed: ours, or the user has been shown
        whose it is and said yes.

        A managed server never asks — this app started it, so there is nothing
        to disclose, and a dialog on every Stop is how a confirmation stops
        being read.

        `own_child_suffices` is for Stop and Restart, which act on our own
        child whenever the supervisor holds one and never touch the port's
        holder then. That needs no socket table, so it still holds while the
        table cannot be read and `managed` has been dropped (LWSM-1295). Open
        never passes it: it must know who holds the port (ADR-0004).
        """
        view = self._controller.row(path)
        if view is None or view.managed or (own_child_suffices and view.supervised):
            return True
        if view.status not in RUNNING_STATES:
            # Nothing holds the port, so there is no foreign server to describe.
            # ADR-0004's disclosure is about `running (foreign)`; firing it on an
            # idle row would be a dialog with every field empty.
            return True
        # A holder the kernel will not name still gets a dialog, carrying None.
        # Waving that case through would open a browser on, or signal, the one
        # holder we know least about — strictly worse than the interim refusal
        # this replaced, and the opposite of a disclosure.
        holder = (
            describe_holder(view.holder_pid) if view.holder_pid is not None else None
        )
        return bool(self._disclose(path, holder))

    def _shown_holder(self, path: Path) -> HolderIdentity | None:
        """The holder the disclosure is about to describe, read BEFORE it.

        Handed to the controller with the action, so a holder that changed
        while the dialog was open is refused rather than acted on — ADR-0004:
        a set that changed during the dialog is asked again (L6-L5). PID and
        start time, ADR-0004's identity, so a PID reissued during the wait is
        a change too (LWSM-1444).
        """
        return self._controller.holder_identity(path)

    def _holder_appeared_while_deciding(
        self,
        path: Path,
        before: RowView | None,
        shown: HolderIdentity | None,
        refusal: str,
    ) -> bool:
        """True, after saying so, when a disclosure that named no holder was
        followed by a row that names one.

        The controller reads `None` as "nothing was disclosed" and compares
        nothing, so Stop and Restart need this window-side check, as Open has
        (`_open_project`). `before` is the row at the click: only a foreign,
        running one asks first, so only that one can change under the dialog.
        """
        view = self._controller.row(path)
        if (
            shown is not None
            or before is None
            or before.managed
            or before.supervised
            or before.status not in RUNNING_STATES
            or view is None
            or view.holder_pid is None
        ):
            return False
        # `refusal` is a whole translated sentence: a verb spliced into one
        # could not be inflected.
        self.set_status_message(refusal.replace("%1", display_text(path.name)))
        return True

    def _stop_project(self, path: Path) -> None:
        before = self._controller.row(path)
        shown = self._shown_holder(path)
        if self._stop_foreign_tree(path):
            return
        if self._may_act_on(path, own_child_suffices=True):
            if self._holder_appeared_while_deciding(
                path,
                before,
                shown,
                QCoreApplication.translate(
                    "ProjectRow",
                    "The server for %1 changed while you were deciding — "
                    "nothing was stopped; look at its details again",
                ),
            ):
                return
            self._controller.stop_project(path, disclosed_holder=shown)

    def _stop_foreign_tree(self, path: Path) -> bool:
        """ADR-0004's foreign stop, for a `running (foreign)` row (LWSM-1301).

        True when this route took the click, whatever the answer. Ours, the
        project's own unit, and a holder the kernel will not name all return
        False and keep the existing path. Keyed on the state, not on whether
        the holder sits in a unit: terminals run as user services here, so a
        server started in one is in a unit that is not the project's.

        The set is enumerated, shown, and enumerated again after the yes. If
        it changed while the dialog was open, the user is asked again about
        the new set rather than shown a stale one. A server whose children
        come and go changes on every read, so after the second change a yes
        stops the set the dialog showed, read no further (LWSM-1498). Its
        handles carry each start time, so a member that has gone is skipped,
        never a stranger signalled.
        """
        view = self._controller.row(path)
        if (
            view is None
            or view.managed
            or view.supervised
            or view.status is not ProjectStatus.RUNNING_FOREIGN
            or view.holder_pid is None
        ):
            return False
        pid = view.holder_pid
        disclosed = self._shown_holder(path)
        changes = 0
        while True:
            try:
                shown = enumerate_tree(pid)
                if not self._confirm_tree(path, shown, changes):
                    return True
                if changes >= KEEPS_CHANGING:
                    self._controller.stop_foreign_tree(
                        path, shown, disclosed_holder=disclosed
                    )
                    return True
                current = enumerate_tree(pid)
            except TreeRefused as exc:
                self._report_failure(
                    path,
                    _filled(
                        QCoreApplication.translate("ProjectRow", "cannot stop %1: %2"),
                        display_text(path.name),
                        _shown(why(exc)),
                    ),
                )
                return True
            if current.identity() == shown.identity():
                self._controller.stop_foreign_tree(
                    path, current, disclosed_holder=disclosed
                )
                return True
            changes += 1

    def _restart_project(self, path: Path) -> None:
        before = self._controller.row(path)
        shown = self._shown_holder(path)
        if self._may_act_on(path, own_child_suffices=True):
            if self._holder_appeared_while_deciding(
                path,
                before,
                shown,
                QCoreApplication.translate(
                    "ProjectRow",
                    "The server for %1 changed while you were deciding — "
                    "nothing was restarted; look at its details again",
                ),
            ):
                return
            self._controller.restart_project(path, disclosed_holder=shown)

    def _open_project(self, path: Path) -> None:
        """Open the running server in the desktop's browser.

        The port comes from the row the controller currently reports, not from a
        value cached when the button was created: a rescan or an override can
        move it, and opening a stale port is the confidently-wrong failure
        ADR-0003 records a sibling project having shipped.

        A server not yet known to speak http or https is asked first, off this
        thread, and `_finish_open` opens the page (LWSM-1632).
        """
        if path in self._opening:
            return  # the click before this one is still being answered
        proceed, view = self._disclosed_row(path)
        if not proceed:
            return
        if view is None or view.open_port is None:
            wrong_port = (
                view is not None and view.status is ProjectStatus.RUNNING_WRONG_PORT
            )
            self.set_status_message(
                (
                    QCoreApplication.translate(
                        "ProjectRow",
                        "%1 is running but not listening on one port this app "
                        "can open; nothing was opened",
                    )
                    if wrong_port
                    else QCoreApplication.translate(
                        "ProjectRow", "%1 has no port to open"
                    )
                ).replace("%1", display_text(path.name))
            )
            return
        if view.managed or view.own_unit:
            # A token-guarded app keeps a fresh one-use link here (LWSM-1587,
            # LWSM-1619, ADR-0006); `read_link` accepts only a loopback URL on
            # this port.
            link = openlink.read_link(path, view.open_port)
            if link is not None:
                # The app wrote its own scheme, and the link may work only once.
                self._open_in_browser(path, view, QUrl(link))
                return
        https = self._controller.known_https(path, view.open_port)
        if https is None:
            self._opening[path] = (view, self._controller.holder_identity(path))
            self._controller.ask_https(path, view.open_port)
            return
        self._open_in_browser(path, view, project_url(view.open_port, https=https))

    def _finish_open(self, path: Path, port: int, https: bool | None) -> None:
        """Open the page once its server has said whether it speaks https.

        No clear answer opens http, as Open always did. Polls ran meanwhile, so
        the row must still be the one clicked, and disclosed where that was owed:
        running, on the same port, with the same holder, and still ours if it was
        (ADR-0004, as `_disclosed_row`).
        """
        asked = self._opening.pop(path, None)
        if asked is None or self._stopped:
            return
        before, holder = asked
        view = self._controller.row(path)
        if (
            view is None
            or view.status not in RUNNING_STATES
            or view.open_port != port
            or view.managed != before.managed
            or self._controller.holder_identity(path) != holder
        ):
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow",
                    "%1 changed before its page could open — nothing was "
                    "opened; try again",
                ).replace("%1", display_text(path.name))
            )
            return
        self._open_in_browser(path, view, project_url(port, https=https is True))

    def _disclosed_row(self, path: Path) -> tuple[bool, RowView | None]:
        """The row to open a page of the project's on, after ADR-0004's
        disclosure where one is owed. `(False, None)` when nothing may open,
        the user having been told why.

        After a disclosure the row must still be the one shown: running, on
        the same port, with the same holder. The dialog is modal and polls run
        under it, so otherwise the browser opened on whatever bound the port
        meanwhile, ADR-0004's localhost-phishing case (LWSM-1445). Open and a
        custom page on the project's port both ask it (LWSM-1029 § 4.3).
        """
        before = self._controller.row(path)
        disclosing = (
            before is not None
            and not before.managed
            and before.status in RUNNING_STATES
        )
        shown = self._shown_holder(path) if disclosing else None
        if not self._may_act_on(path):
            return False, None
        view = self._controller.row(path)
        if disclosing and before is not None:
            if self._controller.holder_changed(path, shown):
                return False, None  # the controller has said why, as for Stop
            if (
                view is None
                or view.status not in RUNNING_STATES
                or view.open_port != before.open_port
                or (shown is None and view.holder_pid is not None)
            ):
                self.set_status_message(
                    QCoreApplication.translate(
                        "ProjectRow",
                        "%1 changed while you were deciding — nothing was "
                        "opened; try again",
                    ).replace("%1", display_text(path.name))
                )
                return False, None
        return True, view

    def _open_in_browser(self, path: Path, view: RowView, url: QUrl) -> None:
        """Open `url` in the browser this project's Open uses (LWSM-1187)."""
        chosen = browsers.by_id(self._browsers, view.browser)
        if chosen is None:
            if view.browser is not None:
                # LWSM-1055's third acceptance criterion: an uninstalled browser
                # falls back to the default WITH a visible message. The picker
                # reading "Auto" is not that message -- it looks
                # identical to a project nobody ever set one for, which is the
                # silent failure the criterion names.
                #
                # Three reasons reach `by_id` returning None, and they need
                # different sentences: the browser is not on the machine, its
                # desktop entry is here and could not be read (LWSM-1250), or
                # the scan stopped before reaching it (LWSM-1340).
                # Telling the second user to reinstall sends them to fix
                # something that is not broken.
                if view.browser in self._browsers_refused:
                    text = QCoreApplication.translate(
                        "ProjectRow",
                        "%1's browser is installed but its desktop entry could "
                        "not be read - opening in the default",
                    )
                elif not self._browsers_complete:
                    text = QCoreApplication.translate(
                        "ProjectRow",
                        "%1's browser was not found, but the browser list was "
                        "cut short - opening in the default",
                    )
                else:
                    text = QCoreApplication.translate(
                        "ProjectRow",
                        "%1's chosen browser is not installed - opening in the default",
                    )
                self.set_status_message(text.replace("%1", display_text(view.name)))
            # openUrl returns False when the desktop has no handler. Silence
            # here would look identical to a browser that opened behind the
            # window.
            opened = self._open_url(url)
        else:
            # A chosen browser is launched directly, so the desktop's default
            # handler is never consulted. `by_id` returns None for an id whose
            # browser is no longer installed, so reaching here means the entry
            # was on disk when the list was scanned (LWSM-1187).
            try:
                browsers.open_url(chosen, url.toString())
                opened = True
            except browsers.BrowserError as exc:
                log.warning("open %s: %s", path, exc)
                opened = False
        if not opened:
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow", "Could not open a browser for %1"
                ).replace("%1", display_text(path.name))
            )

    def _set_show_hidden(self, showing: bool) -> None:
        """The View menu toggle (LWSM-1185)."""
        self._show_hidden = showing
        self._apply_filter()
        # No `_align_columns()` here, and that is a MEASURED answer rather than
        # an omission (LWSM-1282). The bullet asked for one on the grounds that
        # unhiding a row can introduce a wider cell and leave the columns stale.
        # It cannot: `_align_columns` reads `self._rows.values()`, every row,
        # visible or not — so a hidden row's cell is already in the maximum.
        # Measured 2026-09-21 across a hide and an unhide, with the long-named
        # row being the one hidden: the natural widths were identical at all
        # three points. Adding the call would recompute the same numbers on
        # every View-menu toggle.

    def set_project_hidden(self, path: Path, hidden: bool) -> None:
        """Hide or unhide one project, and remember the choice.

        The record is replaced rather than mutated: `ProjectRecord` is frozen,
        and every other writer here hands the controller a new list.
        """
        records = [
            replace(record, hidden=hidden) if record.path == path else record
            for record in self._controller.records()
        ]
        name = self._name_at(path)
        self.set_status_message(
            self._write_records(
                records,
                (
                    QCoreApplication.translate("ProjectRow", "%1 is hidden")
                    if hidden
                    else QCoreApplication.translate("ProjectRow", "%1 is shown again")
                ).replace("%1", name),
                "hide",
            )
        )

    def set_project_health_check(self, path: Path, on: bool) -> None:
        """Turn one project's health check on or off (LWSM-1034 § 4.4).

        `set_project_browser`'s shape, through the same `_write_records`.
        """
        records = [
            replace(record, health_check=on) if record.path == path else record
            for record in self._controller.records()
        ]
        name = self._name_at(path)
        message = (
            QCoreApplication.translate(
                "ProjectRow", "%1: the site is now checked every 10 seconds"
            )
            if on
            else QCoreApplication.translate("ProjectRow", "%1: the site is not checked")
        ).replace("%1", name)
        self.set_status_message(self._write_records(records, message, "health check"))

    def set_project_start_at_login(self, path: Path, on: bool) -> None:
        """Have one project start, or not, when the app starts at login
        (LWSM-1027).

        Turning it on asks ADR-0003's question first, if the launcher still
        needs it, so a login start never has to: nobody is there to answer
        it. A no, or a launcher that could never start, leaves it off.
        """
        name = self._name_at(path)
        if on:
            check = self._controller.launcher_check(path)
            if isinstance(check, str):
                self._untick_login(path)
                self._report_failure(path, check)
                return
            if check is not None:
                question = self._trust_question(path, check)
                if question is None:
                    self._untick_login(path)
                    return
                shown, fingerprint = question
                if not self._confirm(path, *shown):
                    self._untick_login(path)
                    self.set_status_message(
                        QCoreApplication.translate(
                            "ProjectRow", "%1 will not start when you log in"
                        ).replace("%1", name)
                    )
                    return
                problem = self._controller.confirm_trust(path, fingerprint)
                if problem is not None:
                    # A login start is a new copy of the app, which knows only
                    # the saved answer (LWSM-1605).
                    self._untick_login(path)
                    self._report_failure(
                        path,
                        QCoreApplication.translate(
                            "ProjectRow",
                            "%1 cannot start when you log in: your answer could "
                            "not be saved (%2)",
                        )
                        .replace("%1", name)
                        .replace("%2", display_text(_shown(problem))),
                    )
                    return
        records = [
            replace(record, start_at_login=on) if record.path == path else record
            for record in self._controller.records()
        ]
        message = (
            QCoreApplication.translate("ProjectRow", "%1 will start when you log in")
            if on
            else QCoreApplication.translate(
                "ProjectRow", "%1 will not start when you log in"
            )
        ).replace("%1", name)
        self.set_status_message(self._write_records(records, message, "start at login"))

    def _untick_login(self, path: Path) -> None:
        """Put the menu's tick back: `triggered` flipped it before we refused."""
        row = self._rows.get(path)
        if row is not None:
            row.login_action.setChecked(False)

    def change_health_page(self, path: Path) -> None:
        """Ask for the page the health check requests, and save it (§ 4.4).

        Cancelled changes nothing; empty means the front page. A page the
        loader would refuse is refused HERE too, by the same test: saving one
        would only have it dropped and reported on the next start.
        """
        record = self._record_at(path)
        if record is None:
            return
        answer = self._ask_health_page(record.name, record.health_path or "/")
        if answer is None:
            return
        page = answer.strip() or None
        if page is not None and not registry.health_path_ok(page):
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow", "A page starts with / and has no spaces"
                )
            )
            return
        records = [
            replace(r, health_path=page) if r.path == path else r
            for r in self._controller.records()
        ]
        message = _filled(
            QCoreApplication.translate("ProjectRow", "%1 checks %2"),
            display_text(record.name),
            display_text(page or "/"),
        )
        self.set_status_message(self._write_records(records, message, "health page"))

    def change_port(self, path: Path) -> None:
        """Ask for the port to pass as `PORT`, and save it (LWSM-1014).

        `change_health_page`'s shape. Empty removes the override, so the
        detected port is used again. A port the loader would refuse is refused
        here, by the same range. The confirmed port goes when the override
        changes (`registry.with_port_override`). The entry starts on a free
        port where one can be vouched for (LWSM-1037), which the user can
        overtype or cancel.
        """
        record = self._record_at(path)
        if record is None:
            return
        current = record.effective_port
        suggested = self._controller.suggested_port(path)
        entry = current if suggested is None else suggested
        answer = self._ask_port(
            record.name,
            "" if entry is None else str(entry),
            _suggestion_note(current, suggested),
        )
        if answer is None:
            return
        try:
            port = registry.override_from_text(answer)
        except ValueError:
            self.set_status_message(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "A port is a whole number from %1 to %2"
                    ),
                    *(str(bound) for bound in registry.OVERRIDE_PORT_RANGE),
                )
            )
            return
        records = [
            registry.with_port_override(r, port) if r.path == path else r
            for r in self._controller.records()
        ]
        if port is None:
            message = _filled(
                QCoreApplication.translate(
                    "ProjectRow", "%1 uses its detected port from its next start"
                ),
                display_text(record.name),
            )
        else:
            message = _filled(
                QCoreApplication.translate(
                    "ProjectRow", "%1 uses port %2 from its next start"
                ),
                display_text(record.name),
                str(port),
            )
        self.set_status_message(self._write_records(records, message, "port"))

    def _ask_port(self, name: str, entry: str, note: str) -> str | None:
        """The text the user typed, or None if they cancelled.

        A seam, as `_ask_health_page` is: the dialog is modal. `entry` starts
        in the field; `note`, if any, goes above the question.
        """
        low, high = registry.OVERRIDE_PORT_RANGE
        question = _filled(
            QCoreApplication.translate(
                "ProjectRow",
                "Port for %1, from %2 to %3. Leave it empty to use the "
                "port the project's own files give:",
            ),
            display_text(name),
            str(low),
            str(high),
        )
        return self._ask_text(
            QCoreApplication.translate("ProjectRow", "Change port"),
            f"{note}\n{question}" if note else question,
            entry,
        )

    def _ask_text(self, title: str, question: str, entry: str) -> str | None:
        """What the user typed, starting from `entry`, or None if cancelled.

        `QInputDialog.getText` with a plain-text question: the static function
        lets Qt draw a project's name as markup, so a folder could choose what
        the question appears to say (LWSM-1637).
        """
        dialog = QInputDialog(self)
        dialog.setWindowTitle(title)
        dialog.setLabelText(question)
        dialog.setTextValue(entry)
        for label in dialog.findChildren(QLabel):
            label.setTextFormat(Qt.TextFormat.PlainText)
        accepted = _answered(dialog) == QDialog.DialogCode.Accepted
        return dialog.textValue() if accepted else None

    def change_socket_path(self, path: Path) -> None:
        """Ask for the unix socket the project listens on, and save it
        (LWSM-1020).

        `change_health_page`'s shape. Empty clears it, so the port decides the
        state again. A path the loader would refuse is refused here, by the
        same test.
        """
        record = self._record_at(path)
        if record is None:
            return
        answer = self._ask_socket_path(record.name, record.socket_path or "")
        if answer is None:
            return
        socket_path = answer.strip() or None
        if socket_path is not None and not registry.socket_path_ok(socket_path):
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow", "A socket path starts with / and is at most %1 bytes"
                ).replace("%1", str(registry.MAX_SOCKET_PATH_BYTES))
            )
            return
        records = [
            replace(r, socket_path=socket_path) if r.path == path else r
            for r in self._controller.records()
        ]
        if socket_path is None:
            message = _filled(
                QCoreApplication.translate(
                    "ProjectRow", "%1 is tracked by its port again"
                ),
                display_text(record.name),
            )
        else:
            message = _filled(
                QCoreApplication.translate(
                    "ProjectRow", "%1 is tracked by its socket %2 from the next poll"
                ),
                display_text(record.name),
                display_text(socket_path),
            )
        self.set_status_message(self._write_records(records, message, "socket path"))

    def _ask_socket_path(self, name: str, current: str) -> str | None:
        """The text the user typed, or None if they cancelled.

        A seam, as `_ask_health_page` is: the dialog is modal.
        """
        return self._ask_text(
            QCoreApplication.translate("ProjectRow", "Unix socket"),
            _filled(
                QCoreApplication.translate(
                    "ProjectRow",
                    "Full path of the unix socket %1 listens on, such as\n"
                    "/run/user/1000/site.sock. Leave it empty to use the port:",
                ),
                display_text(name),
            ),
            current,
        )

    def change_start_command(self, path: Path) -> None:
        """Ask for the command that starts the project, and save it (LWSM-1314).

        `change_port`'s shape. An empty answer is the window's *Use the
        detected command*, which removes the override. Nothing is trusted
        here: the next Start asks about the new argv, as for any changed
        launcher (ADR-0003).
        """
        record = self._record_at(path)
        if record is None:
            return
        answer = self._ask_start_command(record)
        if answer is None:
            return
        command = answer or None
        records = [
            registry.with_launcher_override(r, command) if r.path == path else r
            for r in self._controller.records()
        ]
        template = (
            QCoreApplication.translate(
                "ProjectRow", "%1 uses its detected command from its next start"
            )
            if command is None
            else QCoreApplication.translate(
                "ProjectRow", "%1 uses your command from its next start"
            )
        )
        message = _filled(template, display_text(record.name))
        self.set_status_message(self._write_records(records, message, "start command"))

    def _ask_start_command(self, record: ProjectRecord) -> str | None:
        """The command chosen, "" for the detected one, or None if cancelled.

        A seam, as `_ask_port` is: the dialog is modal.
        """
        self._show_before_asking()
        dialog = StartCommandDialog(
            record.path,
            record.name,
            record.argv,
            record.launcher_override,
            record.unit,
            self,
        )
        accepted = _answered(dialog) == QDialog.DialogCode.Accepted
        return dialog.chosen() if accepted else None

    # -- custom actions (LWSM-1029) ----------------------------------------

    def run_custom_action(self, path: Path, index: int) -> None:
        """One of the project's own menu entries was chosen (§§ 4.3, 4.4, 4.6).

        `index` counts every stored element, `Broken` ones included.
        """
        record = self._record_at(path)
        action = None if record is None else project_actions.at(record.actions, index)
        if isinstance(action, project_actions.RunCommand):
            self._controller.run_action(path, index)
            return
        try:
            if isinstance(action, project_actions.OpenFile):
                # The resolved path is what opens, so a symlink swapped after
                # the check reaches nothing the check did not see (INV-4).
                target = project_actions.resolve_file(path, action)
                if not self._open_url(QUrl.fromLocalFile(str(target))):
                    self.set_status_message(
                        QCoreApplication.translate(
                            "ProjectRow", "Nothing on this desktop could open %1"
                        ).replace("%1", display_text(str(target)))
                    )
                return
            if isinstance(action, project_actions.OpenUrl):
                self._open_custom_page(path, action)
                return
        except project_actions.ActionRefused as refusal:
            self.set_status_message(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "%1: nothing was opened — %2"
                    ),
                    self._name_at(path),
                    display_text(_shown(why(refusal))),
                )
            )
            return
        self.set_status_message(
            QCoreApplication.translate(
                "ProjectRow", "%1: that menu entry has changed; open the menu again"
            ).replace("%1", self._name_at(path))
        )

    def _open_custom_page(self, path: Path, action: project_actions.OpenUrl) -> None:
        """A page entry. On the project's port it goes through Open's
        disclosure first, since it is the same server (§ 4.3)."""
        if action.with_port:
            proceed, view = self._disclosed_row(path)
            if not proceed:
                return
            port = None if view is None else view.open_port
        else:
            view, port = self._controller.row(path), None
        url = project_actions.build_url(action, port)
        if view is not None:
            self._open_in_browser(path, view, url)

    def _ask_to_run_command(self, path: Path, index: int, fingerprint: str) -> None:
        """A command not confirmed here: ask, and on Run confirm and run (§ 4.7)."""
        record = self._record_at(path)
        action = None if record is None else project_actions.at(record.actions, index)
        if not isinstance(action, project_actions.RunCommand):
            return
        self._show_before_asking()
        if not self._confirm_command(path, action.argv):
            self.set_status_message(
                QCoreApplication.translate("ProjectRow", "%1 was not run").replace(
                    "%1", display_text(action.label)
                )
            )
            return
        self._report_unsaved_yes(
            path, self._controller.confirm_command(path, fingerprint)
        )
        self._controller.run_action(path, index)

    def _report_unsaved_yes(self, path: Path, problem: str | None) -> None:
        """Say that a command will be asked about again, where `problem` is why
        its yes was not saved (§ 6). `_ask_to_trust` does it for a launcher."""
        if problem is not None:
            self._report_failure(path, self._unsaved_yes(path, problem))

    def _unsaved_yes(self, path: Path, problem: str) -> str:
        return _filled(
            QCoreApplication.translate(
                "ProjectRow",
                "%1 will ask again after the app restarts: your answer "
                "could not be saved (%2)",
            ),
            self._name_at(path),
            display_text(_shown(problem)),
        )

    def _confirm_command_dialog(self, path: Path, argv: tuple[str, ...]) -> bool:
        """The question before a command (INV-9). It cannot say whether this
        one is new or changed: a yes is kept per command, not per menu entry."""
        text = _filled(
            QCoreApplication.translate(
                "ProjectRow",
                "This will run:\n%1\n\nProject:\n%2\n\nin the folder:\n%3\n\n"
                "The app asks when a command is new or has changed, and when one "
                "of the project's files that the app knows it runs has changed. "
                "It cannot know every file that a program reads.",
            ),
            # `shlex.join`: two arguments never read as one (LWSM-1282).
            _no_layout_forgery(shlex.join(argv)),
            _no_layout_forgery(_short_name(path.name)),
            _no_layout_forgery(str(path)),
        )
        return self._ask_before_running(
            QCoreApplication.translate("ProjectRow", "Run this command?"),
            QCoreApplication.translate(
                "ProjectRow", "This command needs your yes before the app runs it."
            ),
            text,
            accept=QCoreApplication.translate("ProjectRow", "&Run"),
            reject=QCoreApplication.translate("ProjectRow", "&Cancel"),
        )

    def _report_command(self, path: Path, label: str, outcome: object) -> None:
        """Say how a command ended (§ 4.6). Its output is in the project's log."""
        if not isinstance(outcome, ActionOutcome) or outcome.closed:
            return
        shown = display_text(label)
        if outcome.timed_out:
            text = _filled(
                QCoreApplication.translate(
                    "ProjectRow",
                    "%1 was stopped after %2 seconds",
                    None,
                    int(project_actions.ACTION_TIMEOUT_SECONDS),
                ),
                shown,
                str(int(project_actions.ACTION_TIMEOUT_SECONDS)),
            )
        elif outcome.exit_code == 0:
            text = QCoreApplication.translate("ProjectRow", "%1 finished").replace(
                "%1", shown
            )
        else:
            text = _filled(
                QCoreApplication.translate("ProjectRow", "%1 failed (exit %2)"),
                shown,
                "?" if outcome.exit_code is None else str(outcome.exit_code),
            )
        self.set_status_message(text)

    def edit_custom_actions(self, path: Path) -> None:
        """Open the Custom actions window, save what it returns, and confirm
        each command added or changed in it (§§ 4.7, 4.8)."""
        record = self._record_at(path)
        if record is None:
            return
        name = self._name_at(path)
        chosen = self._edit_actions(path, name, project_actions.parse(record.actions))
        if chosen is None:
            return
        records = [
            replace(each, actions=project_actions.store(chosen))
            if each.path == path
            else each
            for each in self._controller.records()
        ]
        message = QCoreApplication.translate(
            "ProjectRow", "Custom actions for %1 saved"
        ).replace("%1", name)
        self.set_status_message(self._write_records(records, message, "custom actions"))
        # A command that was there before is not confirmed by a new label or
        # place: it may be a hand edit, or its script may have changed since.
        before = {
            action.argv
            for action in project_actions.parse(record.actions)
            if isinstance(action, project_actions.RunCommand)
        }
        problem = None
        for action in chosen:
            if (
                isinstance(action, project_actions.RunCommand)
                and action.argv not in before
            ):
                try:
                    fingerprint = project_actions.command_fingerprint(path, action.argv)
                except (LauncherRefused, OSError):
                    continue  # its click is refused and says why
                problem = self._controller.confirm_command(path, fingerprint)
        self._report_unsaved_yes(path, problem)

    def _edit_actions_dialog(
        self,
        path: Path,
        name: str,
        current: tuple[project_actions.Action | project_actions.Broken, ...],
    ) -> tuple[project_actions.Action | project_actions.Broken, ...] | None:
        self._show_before_asking()
        dialog = ActionsDialog(path, name, current, self)
        accepted = _answered(dialog) == QDialog.DialogCode.Accepted
        return dialog.edited_entries() if accepted else None

    def _record_at(self, path: Path) -> ProjectRecord | None:
        return next((r for r in self._controller.records() if r.path == path), None)

    def _name_at(self, path: Path) -> str:
        """The project's name as a message shows it, or the folder's name
        when no record holds `path`."""
        record = self._record_at(path)
        return display_text(path.name if record is None else record.name)

    def _ask_health_page(self, name: str, current: str) -> str | None:
        """The text the user typed, or None if they cancelled.

        A seam: the dialog is modal, so tests replace this rather than drive
        `QInputDialog` (LWSM-1034 INV-11).
        """
        return self._ask_text(
            QCoreApplication.translate("ProjectRow", "Health check"),
            _filled(
                QCoreApplication.translate(
                    "ProjectRow", "Page to ask %1 for, such as /health:"
                ),
                display_text(name),
            ),
            current,
        )

    def _save_confirmed_ports(self) -> None:
        """Save a port a poll saw a project running on (LWSM-1038 § 4.3).

        Silent: the row's *confirmed* is the feedback, and a banner once per
        project per run would be noise. A failed save is logged by
        `_write_records`, and the value holds in memory for this session.
        The one exception is a save that moved a hand edit aside: the user did
        nothing to cause it, so it is the save most in need of saying where the
        edit went (LWSM-1434).
        """
        self._write_records(
            self._controller.records(), "", "confirmed port", announce_set_aside=True
        )

    def forget_trust(self, path: Path) -> None:
        """Withdraw the user's "yes, run it" for one project (LWSM-1319).

        The next Start shows the confirmation again, with the resolved path and
        the exact command, as it did the first time; so does each custom command.

        Only a saved withdrawal is called lasting. An unsaved one holds until
        the app closes, and the next launch reads the old confirmation back and
        starts without asking, so the banner says it was not saved (LWSM-1474).
        """
        name = self._name_at(path)
        try:
            problem = self._controller.forget_trust(path)
        except TrustNotWithdrawn:
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow",
                    "%1 may still start without asking: its folder does not "
                    "answer, so the app cannot tell. Try again when it does.",
                ).replace("%1", name)
            )
            return
        if problem is not None:
            self.set_status_message(
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow",
                        "%1 will ask before it starts again only until the "
                        "app closes: the change could not be saved (%2)",
                    ),
                    name,
                    _shown(problem),
                )
            )
            return
        self.set_status_message(
            QCoreApplication.translate(
                "ProjectRow", "%1 will ask before it starts again"
            ).replace("%1", name)
        )

    def set_project_browser(self, path: Path, entry_id: str | None) -> None:
        """Remember which browser Open uses for one project (LWSM-1187).

        `set_project_hidden`'s shape exactly, and through the same
        `_write_records`: the write gate, the `RegistryError` report and the
        `self._load` refresh are the same three rules for this writer as for
        the others, and LWSM-1166 was that refresh being read from the wrong
        place.

        An empty choice is stored as `None` rather than `""`, so the file has
        one spelling of "no preference" and `browsers.by_id` has one case.
        """
        records = [
            replace(record, browser=entry_id) if record.path == path else record
            for record in self._controller.records()
        ]
        name = self._name_at(path)
        chosen = browsers.by_id(self._browsers, entry_id)
        message = (
            _filled(
                QCoreApplication.translate("ProjectRow", "%1 opens in %2"),
                name,
                chosen.name,
            )
            if chosen is not None
            else QCoreApplication.translate(
                "ProjectRow", "%1 opens in the default browser"
            ).replace("%1", name)
        )
        self.set_status_message(self._write_records(records, message, "browser"))

    @staticmethod
    def _rescan_label() -> str:
        return QCoreApplication.translate("ProjectRow", "Rescan")

    def shutdown(self) -> None:
        """Delivery refused, then a bounded wait for the rescan worker.

        Called beside `controller.stop()`, and deliberately the same shape.
        Without it a pool thread finishes into a window being torn down, which
        is the flake `testing-overrides.md § T5` exists to prevent — and `~QThreadPool`
        joins with **no** timeout, so the cost of not doing it is invisible to
        pytest's own number and shows up only as process wall time.

        Two halves, and until LWSM-1139 it had neither. **The wait was not
        bounded**: on timeout it logged the word "abandoning" and returned,
        leaving the pool parented to the window, so `~QThreadPool` ran the
        unbounded join anyway and `__main__`'s claim that this "gets the same
        bounded wait" was false. `abandon_pool` is what makes it true, and it is
        `stop()`'s own mechanism rather than a second copy of it. **And nothing
        refused delivery**: a rescan landing after teardown still ran `save()`
        and `set_records()`.

        Idempotent: the pool is taken here, so a second call has nothing left to
        wait for and `_start_rescan` refuses for the same reason.
        """
        self._stopped = True
        self._rescan_in_flight = False
        self._forget_relaunch()
        self._merge_watchdog.stop()
        self._log_panel.shutdown()
        pool, self._rescan_pool = self._rescan_pool, None
        if pool is None or pool.waitForDone(RESCAN_STOP_WAIT_MS):
            return
        log.warning(
            "a rescan was still running after %d ms; abandoning it so the app can quit",
            RESCAN_STOP_WAIT_MS,
        )
        # The signaller goes too: the abandoned task emits on it, and it is a
        # child of this window, whose destructor would otherwise destroy it
        # under that thread (LWSM-1233).
        abandon_pool(
            pool,
            *(s for s in (self._rescan_signals, self._import_signals) if s is not None),
        )

    def show_output(self, path: Path) -> None:
        """Open the log panel on `path`'s output and move focus into it.

        The focus move is the user's own request, so it is not the stolen
        focus `design-accessibility.md` forbids: a magnifier follows focus,
        and this is how the lens gets from the row to the output.

        The window grows to make room, once per opening and within the
        screen, rather than squeezing the list: a list crushed to one row
        would hide the row the output belongs to. `_on_log_closed` gives the
        room back.
        """
        source = self._controller.log_source(path)
        if source is None:
            return
        was_hidden = self._log_panel.isHidden()
        self._log_path = path
        self._log_panel.open_for(display_text(self._name_at(path)), source)
        if was_hidden:
            self._fit_window(
                self._log_panel.sizeHint().height() + self._outer.spacing()
            )
        self._place_bottom_in_tab_order()
        self._log_panel.view.setFocus(Qt.FocusReason.OtherFocusReason)

    def _place_bottom_in_tab_order(self) -> None:
        """Put the log panel's controls, then the notice strip's, after the
        last row's, as they are on screen.

        Qt appends a widget to the focus chain when it is parented, and rows
        are parented after the panel and the strip are built, so without this
        Tab reached both BEFORE the list they sit under —
        `design-accessibility.md` requires tab order to follow visual order.
        """
        last: QWidget | None = None
        start = self._filter
        widget = start.nextInFocusChain()
        # The chain is a ring; None is PySide's typing, not a case Qt makes.
        while widget is not None and widget is not start:
            if self._rows_host.isAncestorOf(widget):
                last = widget
            widget = widget.nextInFocusChain()
        # The panel names its own stops, so a control added there cannot be
        # left out here (LWSM-1557).
        stops = self._log_panel.tab_stops()
        if last is not None:
            QWidget.setTabOrder(last, stops[0])
        for before, after in itertools.pairwise(stops):
            QWidget.setTabOrder(before, after)
        # The strip's scroller is a stop, unlike the list's, so a long notice
        # can be scrolled from the keyboard: a notice's text has no stop.
        QWidget.setTabOrder(stops[-1], self._notice_scroll)
        QWidget.setTabOrder(self._notice_scroll, self._banner_dismiss)
        QWidget.setTabOrder(self._banner_dismiss, self._update_banner_open)

    def _on_log_closed(self) -> None:
        path, self._log_path = self._log_path, None
        self._fit_window(0)
        row = None if path is None else self._rows.get(path)
        if row is not None and row.isVisible():
            row.setFocus(Qt.FocusReason.OtherFocusReason)

    def _refresh_log_notice(self) -> None:
        """Keep the panel's "not available here" true as the row's state moves.

        And follow a Compose project from its start's own output to its
        containers' and back, and again when they next run: the one it no longer
        writes to would stand still and look like a server saying nothing
        (LWSM-1628 § 4.7). And a project between our log file and its unit's
        journal, for the same reason (LWSM-1637).
        """
        if self._log_path is None or self._log_panel.isHidden():
            return
        source = self._controller.log_source(self._log_path)
        if source is None:
            return
        row = self._controller.row(self._log_path)
        serving = row is not None and row.status in (
            RUNNING_STATES | {ProjectStatus.STARTING}
        )
        # Whose output it is follows from who holds the port. After a reading
        # that failed nobody is known to, and `source` is a guess: the panel
        # went to it and back, losing the reader's place.
        # A start through the project's unit is known, with no holder yet.
        known = row is not None and (
            row.supervised or row.service_start or row.holder_pid is not None
        )
        if serving and not known and not self._log_panel.shows(source):
            return
        if not self._log_panel.follows(source, serving=serving):
            name = display_text(self._name_at(self._log_path))
            self._log_panel.open_for(name, source)
            return
        self._log_panel.set_output_unavailable(source.output_unavailable)

    def _start_rescan(self) -> None:
        """One at a time: two overlapping merges could both write."""
        # The three are created together or not at all, so testing the pool
        # covers the set. `assert` would be the natural narrowing here and is
        # forbidden by `S101`: an assertion is removed under `python -O`, and
        # this one guards a `None` dereference in a slot.
        if (
            self._rescan is None
            or self._rescan_in_flight
            or self._rescan_pool is None
            or self._rescan_signals is None
        ):
            return
        self._rescan_in_flight = True
        self._set_registry_writers_enabled(False)
        self._controller.forget_unit_bindings()
        self._merge_base = self._controller.records()
        self._watch_merge("rescan")
        self._rescan_pool.start(
            _RescanTask(self._rescan, self._merge_base, self._rescan_signals)
        )

    def _make_merge_worker(self) -> None:
        """The one-thread pool and the signallers a rescan or import reports on.

        Built again after `_give_up_on_merge` abandons the old set, so a
        stuck worker does not hold the next Rescan in its queue.
        """
        if self._rescan is not None:
            self._rescan_signals = _RescanSignals(self)
            self._rescan_signals.done.connect(self._on_rescan_done)
            self._rescan_signals.failed.connect(self._on_rescan_failed)
        if self._projects_file is not None and self._load is not None:
            self._import_signals = _RescanSignals(self)
            self._import_signals.done.connect(self._on_import_done)
            self._import_signals.failed.connect(self._on_import_failed)
        if self._rescan_signals is not None or self._import_signals is not None:
            self._rescan_pool = QThreadPool(self)
            self._rescan_pool.setMaxThreadCount(1)

    def _watch_merge(self, kind: str) -> None:
        self._merge_kind = kind
        self._merge_watchdog.start(MERGE_GIVE_UP_MS)

    def _merge_arrived(self) -> None:
        """The worker answered, so there is nothing left to give up on.

        Before the result is applied, not after: applying it can ask the user
        something, and the timer ran on under an open first-run list and said a
        folder had stopped answering (LWSM-1637).
        """
        self._merge_watchdog.stop()

    def _from_abandoned_worker(self) -> bool:
        """A result from a worker `_give_up_on_merge` abandoned.

        It was merged from records the user may have edited since, so it is
        dropped. Disconnecting is not enough: a result already posted is
        delivered anyway (LWSM-1098). A direct call has no sender and counts.
        """
        sender = self.sender()
        return sender is not None and sender not in (
            self._rescan_signals,
            self._import_signals,
        )

    def _give_up_on_merge(self) -> None:
        """A rescan or import still running after `MERGE_GIVE_UP_MS` (LWSM-1589).

        Its worker is stuck in a call nothing can interrupt, typically on a
        network mount whose server is down. The pool and its signallers are
        abandoned as `shutdown` abandons them, a fresh set is built, and the
        user is told, so Rescan and Import work again. Each give-up leaves one
        stuck thread until its call returns or the app exits.
        """
        pool = self._rescan_pool
        if self._stopped or not self._rescan_in_flight or pool is None:
            return
        log.warning(
            "the %s was still running after %d ms; giving up on it",
            self._merge_kind,
            MERGE_GIVE_UP_MS,
        )
        old = [s for s in (self._rescan_signals, self._import_signals) if s is not None]
        for signals in old:
            signals.done.disconnect()
            signals.failed.disconnect()
        abandon_pool(pool, *old)
        self._rescan_signals = self._import_signals = None
        self._make_merge_worker()
        if self._merge_kind == "rescan":
            self._finish_rescan(
                QCoreApplication.translate(
                    "ProjectRow",
                    "Rescan gave up: a folder it reads stopped answering, "
                    "perhaps a network drive. Try again once it is back.",
                )
            )
            return
        self._rescan_in_flight = False
        self._set_registry_writers_enabled(True)
        self.set_status_message(
            QCoreApplication.translate(
                "ProjectRow",
                "Profile not loaded: a project folder stopped answering, "
                "perhaps a network drive. Try again once it is back.",
            )
        )

    def _finish_rescan(self, message: str) -> None:
        self._merge_watchdog.stop()
        self._rescan_in_flight = False
        self._set_registry_writers_enabled(True)
        note, self._rescan_note = self._rescan_note, ""
        self.set_status_message(" ".join(part for part in (note, message) if part))

    def _on_rescan_failed(self, detail: str) -> None:
        if self._stopped or self._from_abandoned_worker():
            # Torn down, or given up on: there is nobody left to tell.
            return
        log.warning("rescan failed: %s", detail)
        self._finish_rescan(
            QCoreApplication.translate("ProjectRow", "Rescan failed: %1").replace(
                "%1", detail
            )
        )

    def _on_rescan_done(self, merged: MergeResult) -> None:
        """The write and every UI update, on the GUI thread.

        The write gate is LWSM-1007's and it stays there: `merge()` is handed no
        `LoadResult` and calls no writer, because it runs on the pool thread.
        The load this window started from is the only thing that knows whether
        the session may write, and this slot is the only place both values are
        in scope.

        `_finish_rescan` runs in a `finally`, and the body carries a catch-all
        (LWSM-1135). It is the ONLY place `_set_registry_writers_enabled(True)` happens
        — which re-enables the button and the menu entry together since
        LWSM-1146 — and this slot is delivered from the pool thread — so PySide6
        swallows anything escaping it, emitting no signal and telling the user
        nothing. A raw `OSError` out of `save_projects` therefore discarded the
        merge silently AND left Rescan disabled for the rest of the session.
        `_RescanTask.run`'s guard, one thread along, and `BaseException` for
        its reason: reported here or nowhere.

        The `_stopped` guard comes first and is not tidiness: `_apply_rescan`
        writes `projects.json` and calls `set_records` on the controller, so a
        merge landing after `shutdown()` saved over the user's project list on
        the way out (LWSM-1139).
        """
        if self._stopped or self._from_abandoned_worker():
            return
        self._merge_arrived()
        message = ""
        try:
            message = self._apply_rescan(merged)
        except BaseException as exc:
            log.exception("the rescan could not be applied")
            message = _filled(
                QCoreApplication.translate("ProjectRow", "Rescan failed: %1"),
                quoted(exc),
            )
        finally:
            self._finish_rescan(message)

    def _apply_rescan(self, merged: MergeResult) -> str:
        """The write and the UI update, returning the banner message.

        Split out of `_on_rescan_done` so that slot is nothing but the
        always-finish guard above — a body and its own `finally` in one
        function is where the missing re-enable hid in the first place.

        Edits made while the merge ran are carried over in `_apply_merge`.
        """
        if self.is_first_run():
            # No file yet: nothing is written until the user has seen the list
            # (LWSM-1008). Not now leaves the session as it was, still a first
            # run, so the next Rescan or the next start asks again.
            self._first_run_units_unavailable = merged.units_unavailable
            chosen = self._confirm_first_run(list(merged.records), merged.skipped)
            if self._stopped:
                # Quit while the dialog was open; nothing left to save into.
                return ""
            if chosen is None:
                return QCoreApplication.translate(
                    "ProjectRow",
                    "Nothing saved. Press Rescan, or restart, to choose again.",
                )
            return self._apply_merge(
                replace(merged, records=chosen),
                _filled(
                    QCoreApplication.translate(
                        "ProjectRow",
                        "Saved %1 of %2 projects",
                        None,
                        len(merged.records),
                    ),
                    QLocale().toString(len(chosen)),
                    QLocale().toString(len(merged.records)),
                ),
                "rescan",
            )[0]
        return self._apply_merge(merged, summarise_merge(merged.counts), "rescan")[0]

    def _with_current_user_half(
        self, records: list[ProjectRecord], base: list[ProjectRecord]
    ) -> list[ProjectRecord]:
        """The merge's records, with every user field edited since `base` taken
        from right now.

        A rescan or an import merges on the pool thread against `base`, the
        records as they were when it STARTED, while the row controls stay live.
        So a hide or a browser choice made while it ran was merged against a
        stale copy of itself, and the write saved the old value back after the
        status bar had said the choice was stored (LWSM-1199 for a rescan,
        LWSM-1597 for an import). Blocking those controls for the length of a
        merge would also close it; it is the wrong trade, because hiding a
        project is a two-second action and a scan is not.

        Only the fields that changed since `base` come from now, so what an
        import restores still lands; a rescan changes no user field, so for it
        this is the whole user half from now. An edit made during an import
        wins over the profile, as the later of the two. Driven by `USER_FIELDS`
        (LWSM-1007's INV-1 keeps that set complete). A project the merge
        added, or one that has no current record, is left alone.
        """
        current = {record.path: record for record in self._controller.records()}
        before = {record.path: record for record in base}
        rebased = []
        for record in records:
            now, was = current.get(record.path), before.get(record.path)
            if now is None or was is None:
                rebased.append(record)
                continue
            edited = {
                name: getattr(now, name)
                for name in registry.USER_FIELDS
                if getattr(now, name) != getattr(was, name)
            }
            rebased.append(
                self._with_current_confirmation(replace(record, **edited), now)
            )
        return rebased

    @staticmethod
    def _with_current_confirmation(
        merged: ProjectRecord, now: ProjectRecord
    ) -> ProjectRecord:
        """`confirmed_port` is not a user field, but it has the same race: a
        poll can confirm a port while the merge runs, and the merge carried the
        stale copy over it (review-code 2026-10-08 L07-L2, LWSM-1597). Taken
        from now on the merges' own rule — while the declared port and the
        override are unchanged, since a changed one means the port the project
        is given is no longer the one it was seen on (LWSM-1038 § 4.4).

        `usual_start_seconds` has the same race, and its own rule: taken from
        now while the launcher is unchanged, whatever the port does (LWSM-1403
        § 4.4)."""
        if (merged.argv, merged.unit) == (now.argv, now.unit):
            merged = replace(merged, usual_start_seconds=now.usual_start_seconds)
        if merged.port != now.port or merged.port_override != now.port_override:
            return merged
        return replace(merged, confirmed_port=now.confirmed_port)

    def _apply_merge(
        self, merged: MergeResult, message: str, source: str
    ) -> tuple[str, bool]:
        """Write a merge and show it, whichever merge produced it; the message,
        and whether the save was not refused (`_saved_records`).

        Generalised out of `_apply_rescan` by LWSM-1148 rather than copied: the
        write gate, the `RegistryError` handling and the `self._load` refresh
        after a successful write are the same three rules for an import, and a
        second copy of them would be a second place for the refresh to be
        forgotten. Only the leading word and the log prefix differ.

        The edits saved while the merge ran are carried over here, for both
        (`_with_current_user_half`).
        """
        records = self._with_current_user_half(list(merged.records), self._merge_base)
        for reason in merged.reasons:
            # The full report goes to the log, one record each; the banner
            # gets the summary. INV-6's bound already applies to the entries.
            log.info("%s: %s", source, reason)

        return self._saved_records(records, message, source)

    def _write_records(
        self,
        records: list[ProjectRecord],
        message: str,
        source: str,
        *,
        announce_set_aside: bool = False,
    ) -> str:
        """`_saved_records`' message alone, for the writers that need no more."""
        return self._saved_records(
            records, message, source, announce_set_aside=announce_set_aside
        )[0]

    def _saved_records(
        self,
        records: list[ProjectRecord],
        message: str,
        source: str,
        *,
        announce_set_aside: bool = False,
    ) -> tuple[str, bool]:
        """Save a new project list and show it, whatever produced it; the
        message, and False only when the save was refused (LWSM-1558). No write
        needed, or a write not made durable, counts as saved.

        Every writer goes through here, because the three rules are the same
        each time and each is one somebody has already got wrong once: the
        write gate, the `RegistryError` report, and the `self._load` refresh on success.
        LWSM-1166 was that refresh being read from the wrong place, and a
        second copy of this would be a second place to make that mistake.

        A save that kept a hand edit aside adds where to the message
        (LWSM-1434). A caller that shows nothing passes `announce_set_aside`,
        and that notice alone is then shown here.
        """
        # The SAVE is what needs a rescan context, not the in-memory update
        # (LWSM-1282). This returned here, before `set_records` below, so on a
        # window built without one `set_project_hidden` and `set_project_browser`
        # changed nothing at all and still reported success — the shape this
        # project has now met several times, where a mechanism that did nothing
        # is indistinguishable from one that found nothing to do.
        saved = True
        if self._projects_file is not None and self._should_write(records):
            set_aside: Path | None = None
            # Where an exception's own text already names the set-aside file,
            # so the message must not name it twice (LWSM-1495).
            named_in_message = False
            try:
                set_aside = self._projects_file.save(
                    self._projects_file.path, records, load=self._load
                )
            except RegistryNotDurable as exc:
                # Written: only its survival across a crash is in doubt, so it
                # is neither called unsaved nor left out of the refresh below
                # (known-issue-047, LWSM-1322).
                log.warning("the %s was saved but not made durable: %s", source, exc)
                set_aside = exc.set_aside
                named_in_message = True
                message = _filled(
                    QCoreApplication.translate(
                        "ProjectRow", "%1 — saved, but may not survive a crash: %2"
                    ),
                    message,
                    _shown(why(exc)),
                )
            except RegistryError as exc:
                saved = False
                log.warning("the %s could not be saved: %s", source, exc)
                message = _filled(
                    QCoreApplication.translate("ProjectRow", "%1 — not saved: %2"),
                    message,
                    _shown(why(exc)),
                )
            if set_aside is not None:
                notice = _filled(
                    QCoreApplication.translate(
                        "ProjectRow",
                        "The project list was changed outside the app since it "
                        "was read; that version is kept as %1",
                    ),
                    str(set_aside),
                )
                if not named_in_message:
                    message = f"{message} — {notice}" if message else notice
                if announce_set_aside:
                    self.set_status_message(notice)
            if saved:
                # The next write, of any kind, compares against what is now on
                # disk. Without this, a first run stays `RegistryMissing` for
                # the life of the session and every later write is
                # unconditional. Built by the registry, which knows which
                # fields must carry to the next save (L02-H1).
                self._load = registry.load_after_save(
                    self._projects_file.path, records, self._load
                )

        self._controller.set_records(records)
        return message, saved

    def _should_write(self, records: list[ProjectRecord]) -> bool:
        """Exactly one trigger, plus first run.

        Record **content**, not report entries: three outcomes flag a row while
        leaving every field identical — *missing*, *not re-observed* and
        *duplicate identity* — and none of them writes. A no-op rewrite would
        churn the file's mtime and widen the only window in which a concurrent
        writer can lose an edit, for no gain.

        The comparison is against **the load**, never against the controller's
        in-memory set (LWSM-1166). `_apply_merge` calls `set_records`
        unconditionally, so after a refused write the in-memory set already
        holds the merge — a gate reading it finds no difference next time,
        writes nothing and reports "no changes" while nothing has ever reached
        the disk. `self._load` is refreshed only on the success branch, so it
        is the one value that still says what is actually stored.

        First run is the exception and is not an optimisation: with no file,
        "differs from the loaded one" is vacuous, and on a clean machine whose
        first scan finds **zero** projects both sets are empty, the difference
        test says no, and `projects.json` would never come into existence at
        all — every later run repeating the whole first-run path. A load that
        raised for any other reason is vacuous in the same way, and offering
        the write is safe because `save_projects`' own gate refuses it and the
        user is told why — every time, which is the point.
        """
        if isinstance(self._load, LoadResult):
            return records != self._load.records
        # No registry to write to at all: `build_window` always passes a load
        # beside a rescan context, so this is a hand-built window only.
        return self._load is not None

    def _sync_rows(self) -> None:
        views = self._controller.rows()
        added = False
        for view in views:
            existing = self._rows.get(view.path)
            if existing is None:
                added = True
                widget = ProjectRow(view, self._theme, self, self._browsers)
                # Bound with a default argument rather than a closure over
                # `view`: the loop variable is rebound on every iteration, so a
                # plain closure would leave every row's buttons driving the last
                # project in the list.
                path = view.path
                widget.start_button.clicked.connect(
                    lambda _checked=False, p=path: self._controller.start_project(p)
                )
                widget.stop_button.clicked.connect(
                    lambda _checked=False, p=path: self._stop_project(p)
                )
                widget.restart_button.clicked.connect(
                    lambda _checked=False, p=path: self._restart_project(p)
                )
                widget.open_button.clicked.connect(
                    lambda _checked=False, p=path: self._open_project(p)
                )
                # Bound the same way and for the same reason as the buttons
                # above: a plain closure over `view` drives the LAST project.
                widget.hide_action.triggered.connect(
                    lambda _checked=False, p=path, w=widget: self.set_project_hidden(
                        p, not w.hidden_by_user()
                    )
                )
                widget.forget_trust_action.triggered.connect(
                    lambda _checked=False, p=path: self.forget_trust(p)
                )
                widget.health_action.triggered.connect(
                    lambda checked=False, p=path: self.set_project_health_check(
                        p, checked
                    )
                )
                widget.health_page_action.triggered.connect(
                    lambda _checked=False, p=path: self.change_health_page(p)
                )
                widget.login_action.triggered.connect(
                    lambda checked=False, p=path: self.set_project_start_at_login(
                        p, checked
                    )
                )
                widget.change_port_action.triggered.connect(
                    lambda _checked=False, p=path: self.change_port(p)
                )
                widget.socket_path_action.triggered.connect(
                    lambda _checked=False, p=path: self.change_socket_path(p)
                )
                widget.start_command_action.triggered.connect(
                    lambda _checked=False, p=path: self.change_start_command(p)
                )
                widget.show_output_action.triggered.connect(
                    lambda _checked=False, p=path: self.show_output(p)
                )
                widget.custom_action_triggered.connect(
                    lambda index, p=path: self.run_custom_action(p, index)
                )
                widget.custom_actions_action.triggered.connect(
                    lambda _checked=False, p=path: self.edit_custom_actions(p)
                )
                # Same binding, same reason. `update_from` blocks this signal
                # while it sets the box from the poll, so reaching here means a
                # person changed it.
                widget.browser_box.currentIndexChanged.connect(
                    lambda _index=0, p=path, w=widget: self.set_project_browser(
                        p, w.browser_box.currentData() or None
                    )
                )
                self._rows[view.path] = widget
                # Before the trailing stretch, so rows stay top-aligned.
                self._rows_layout.insertWidget(self._rows_layout.count() - 1, widget)
            else:
                existing.update_from(view)

        # Rows are also REMOVED. Without this a project dropped from the list
        # lingers showing its last observed state, which `§ O5` forbids —
        # harmless in P02 where the list cannot change, but the signal is
        # already called projects_changed and LWSM-1008 will change it.
        live = {view.path for view in views}
        dropped = [known for known in self._rows if known not in live]
        self._hand_focus_over(
            [self._rows[path] for path in dropped],
            [
                row
                for path, row in self._rows.items()
                if path not in dropped and not row.isHidden()
            ],
        )
        for path in dropped:
            widget = self._rows.pop(path)
            # setParent(None), not removeWidget: removeWidget takes the widget
            # out of the LAYOUT and neither hides nor reparents it, so the row
            # stayed visible, stayed a child of the central widget, and kept
            # its rectangle — which the surviving row then moved into, leaving
            # the two overlapping. `deleteLater` only lands on a DeferredDelete
            # pass, so the object is still valid and still painted until then.
            # Sub-frame in production; an undocumented dependence on Qt's
            # delete ordering all the same (LWSM-1106).
            widget.setParent(None)
            widget.deleteLater()
            if path == self._log_path:
                self._log_panel.close_panel()

        self._refresh_log_notice()
        if added:
            # A new row joined the chain after the panel and the strip.
            self._place_bottom_in_tab_order()
        # Before the geometry: a row arriving under an active filter must not
        # show up in a list the user has already narrowed.
        self._apply_filter()
        self._align_columns()
        self._apply_default_geometry()
        # A rescan can bring a longer name, or take the longest away. Nothing
        # else a poll changes moves the floor: a state's text did, and the
        # window grew with it and stayed that wide (LWSM-1637).
        names = {path: row.shown_name() for path, row in self._rows.items()}
        if names != self._floor_names:
            self._floor_names = names
            self._schedule_size_floor()

    def _screen_area(self) -> Rect | None:
        """The usable area of the screen this window is on, panels excluded."""
        screen = self.screen() or QApplication.primaryScreen()
        if screen is None:
            return None
        room = screen.availableGeometry()
        return Rect(room.x(), room.y(), room.width(), room.height())

    def _screens(self) -> list[Rect]:
        """Every attached screen's usable area, for `clamp_to_screens`.

        `availableGeometry`, not `geometry`, so a remembered position is
        clamped to the area a window can actually occupy rather than to the
        raw display — restoring one under the panel is not much better than
        restoring it off-screen.
        """
        return [
            Rect(room.x(), room.y(), room.width(), room.height())
            for room in (
                screen.availableGeometry() for screen in QApplication.screens()
            )
        ]

    def _place_at(self, target: Rect, *, centre: bool = False) -> Rect | None:
        """Ask for `target` — a frame corner and a CLIENT size; `None` if the
        ask could not be made.

        The size is the client's throughout this window, because `resize()` is
        what consumes it and it has to round-trip exactly through
        `closeEvent`. KWin needs a frame size instead, and the conversion is
        `kwin_script`'s: the decoration is not known here at the moment
        placement runs, and it is known there.

        The state directory is resolved here and its failure is caught here,
        because `default_state_dir` raises on a machine with no home directory
        — the LWSM-1116 shape. A window that cannot be positioned is a
        nuisance; one that raises out of `showEvent` is not a window.
        """
        try:
            state_dir = applog.default_state_dir()
        except OSError as exc:
            log.warning("cannot place the window: no state directory (%s)", exc)
            return None
        # The decoration as it came out, for X11's frame clamp (LWSM-1354).
        # Placement runs after the first expose, so a window manager has
        # framed the window by now; with none, the margins are zero.
        frame = self.frameGeometry()
        asked = self._place(
            target,
            screens=self._screens(),
            pid=os.getpid(),
            move=self.move,
            state_dir=state_dir,
            centre=centre,
            frame_margins=(
                frame.width() - self.width(),
                frame.height() - self.height(),
            ),
        )
        # The size the position was computed for. `place_window` clamps to the
        # screens and hands the clamped CLIENT size back, but X11 only moves:
        # without this the window keeps its larger size at a corner chosen for
        # the smaller one. The Wayland script already resized, so there this is
        # a no-op.
        if asked is not None and (asked.width, asked.height) != (
            self.width(),
            self.height(),
        ):
            self.resize(asked.width, asked.height)
        return asked

    def centre_on_screen(self) -> None:
        """Put the window back in the middle of its screen (LWSM-1033).

        The same operation as restoring a remembered position, with the target
        computed differently — which is ADR-0007's observation and the reason
        both go through `place_window`.

        Sized from `frameGeometry`, not `geometry`: the title bar and border
        are part of what has to fit, and centring the client area leaves a
        window sitting low by the height of its own decoration.
        """
        # ONE report site for both ways this can fail (LWSM-1283). A missing
        # screen returned silently, so the menu action did nothing and said
        # nothing — reachable on a monitor hot-unplug, and ADR-0007 forbids the
        # action "being offered and doing nothing" in as many words. Merged
        # rather than given a second message: the user's question is whether the
        # window moved, and the answer is no either way. The cause goes to the
        # log, which is where a cause belongs.
        # `centre=True` so the WAYLAND branch asks KWin for the work area
        # rather than trusting the computed spot. `_screens()` is panel-aware
        # through `availableGeometry`, which is true on X11 and empty on
        # Wayland — that platform reports no work area at all, so the spot there
        # is a centre of the whole screen and puts the window half a panel too
        # low (LWSM-1241). It is still computed, still used on X11, and is the
        # fallback if KWin cannot answer.
        # A maximised window's position is the screen's: an X11 `move()` is
        # ignored and the KWin script would un-maximise it. Said, not asked.
        if self.isMaximized():
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow",
                    "A maximised window fills the screen. Restore it to centre it.",
                )
            )
            return
        placeable = (
            self._ask_kwin_again() if self._can_place is None else self._can_place
        )
        target = self._centre_target() if placeable else None
        if target is None or self._place_at(target, centre=True) is None:
            self.set_status_message(
                QCoreApplication.translate(
                    "ProjectRow", "This desktop would not let the window be moved."
                )
            )

    def _centre_target(self) -> Rect | None:
        """Where the window would go to be centred, or `None` if unanswerable.

        Split out of `centre_on_screen` by LWSM-1283 so the failure to compute
        a target and the failure to apply one reach the same report.

        Sized from `frameGeometry`, not `geometry`: the title bar and border are
        part of what has to fit, and centring the client area leaves a window
        sitting low by the height of its own decoration. Returned as the CLIENT
        size, which is the unit `place_window` takes and the decoration KWin
        adds back.
        """
        area = self._screen_area()
        if area is None:
            log.warning("cannot centre the window: no screen reports an area")
            return None
        frame = self.frameGeometry()
        spot = centre_in(area, frame.width(), frame.height())
        return Rect(spot.x, spot.y, self.width(), self.height())

    def showEvent(self, event: QShowEvent) -> None:
        """Arm the restore: first EXPOSE, then one event-loop tick.

        Deferred rather than done in `__init__`, because KWin can only move a
        window it already knows about and on Wayland the surface is not
        committed while `showEvent` is still running (ADR-0007). The cost is a
        brief jump from wherever the compositor first put it, which is the
        price of the compositor owning placement — a window that arrives in
        the right place a frame late beats one that never arrives there.

        **ADR-0007 says one tick after the SHOW, and that is measurably too
        early.** Against real KWin on this machine's Plasma 6 Wayland session
        (2026-08-21), a window shown with a remembered position at 305,255
        opened at 1570,793 — the script ran, matched our PID and set
        `frameGeometry`, and the compositor ignored it, which is exactly the
        silent shape the ADR exists to avoid. Measured: a 0 ms delay after
        `show` fails; 50, 150 and 400 ms all work; the first `Expose` ALONE
        still fails; `Expose` plus one tick worked 5 times out of 5. So the
        trigger is a condition rather than a chosen number — the surface has
        been presented, and the compositor has had one turn of our loop to
        finish with it.

        **No test in this suite can see that.** The Wayland tests substitute a
        stand-in for KWin, which honours whatever it is handed whenever it is
        handed it, so they were green against the version that did not work.
        Only running the app under the real compositor found it.
        """
        super().showEvent(event)
        self._hidden_in_tray = False
        if self._geometry_restored:
            return
        self._geometry_restored = True
        # Once, on the first show, like the restore (LWSM-1548 § 4.4). Queued,
        # so the window is on screen before the request goes out.
        if self._updates is not None and self._updates.check_on_start:
            QTimer.singleShot(0, self, lambda: self.check_for_updates(manual=False))
        # Size and maximised state go on NOW, not on the deferred path
        # (LWSM-1263). ADR-0007 divides the work: "Size and maximised state are
        # applied directly on every platform — `resize()` is honoured under
        # Wayland; only placement is refused." Only the KWin call needs the
        # surface to exist, so only the KWin call waits for it.
        self._restore_size_and_state()
        shown = self.windowHandle()
        if shown is not None:
            shown.screenChanged.connect(self._on_screen_changed)
            self._watch_screen_room(self.screen())
        # A maximised window is not placed at all — its position is the
        # screen's, and asking KWin for the stored coordinates would
        # un-maximise it to honour them. With nothing to place there is nothing
        # to wait for, so no filter is installed and no timer armed.
        if self._remembered_maximized or self._remembered_pos is None:
            # So the screen it is on bounds it, not the one its position names.
            self._placement_tick_done = True
            self._schedule_size_floor()
            return
        handle = self.windowHandle()
        # Two different cases, separated by LWSM-1283 — they were one branch
        # firing at 0 ms, and 0 ms is the delay this method's own docstring
        # records as MEASURED-FAILING under Wayland.
        if handle is None:
            # No handle to install a filter on, so the Expose cannot be
            # watched — but one is still coming, which is exactly the case 0 ms
            # was measured to be too early for. Falls back to the shortest
            # delay measured to work rather than to the one measured to fail.
            # Defensive: a top-level widget has a handle by the time `showEvent`
            # runs, so this is unreached today.
            QTimer.singleShot(PLACEMENT_FALLBACK_MS, self, self._restore_position)
            return
        if handle.isExposed():
            # Genuinely nothing to wait for: the Expose has already been and
            # gone, so waiting for another would mean never restoring at all.
            # `self` as the context, as in `_schedule_size_floor` (LWSM-1399).
            QTimer.singleShot(0, self, self._restore_position)
            return
        handle.installEventFilter(self)

    def moveEvent(self, event: QMoveEvent) -> None:
        """Note a move after the placement tick, for `_retry_kwin`'s guard."""
        if self._placement_tick_done:
            self._moved_since_placement_tick = True
        super().moveEvent(event)

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        """The other half of `showEvent`: the window's first presentation.

        Watching the `QWindow` rather than this widget, because `Expose` is
        delivered to the handle and never to the `QMainWindow`. The filter is
        removed as soon as it fires, so a window the user hides and reshows is
        not re-placed under them.
        """
        if (
            event.type() == QEvent.Type.Expose
            and watched is self.windowHandle()
            and self.windowHandle().isExposed()
        ):
            watched.removeEventFilter(self)
            QTimer.singleShot(0, self, self._restore_position)
        return super().eventFilter(watched, event)

    def _restore_size_and_state(self) -> None:
        """The half that needs no compositor: size, then maximised state.

        Applied directly from `showEvent` on every platform, per ADR-0007 —
        `resize()` is honoured under Wayland and only placement is refused. It
        rode along on the deferred placement path until LWSM-1263, which meant
        a remembered-maximised window opened at its normal size and jumped to
        maximised a tick later, on X11 too, where nothing needed deferring at
        all.

        `setWindowState` rather than `showMaximized()`, which is that call plus
        a `show()` — re-entering `show()` from inside `showEvent` is a recursion
        `_geometry_restored` would catch and should not have to.

        The size is applied here as well as in `_apply_default_geometry`, which
        is not a duplicate: that method returns early when there are no rows,
        and a user whose project list is empty still closed the window at a
        size they chose.

        A maximised window still gets its normal size applied first, so
        un-maximising later gives back the window they had.
        """
        if self._remembered_size is not None:
            # Bounded, because a size is restored on every platform while
            # placement can be refused — so this is the only guard ADR-0007's
            # "sized larger than the current display" case ever gets.
            users = QSize(*self._remembered_size)
            self.resize(self._bounded_to_screen(users))
            # The whole of it, or one start on a small screen shrank it for good.
            self._note_growth(users)
        elif not self._geometry_applied:
            self._note_growth(self.size())
        if self._remembered_maximized:
            self.setWindowState(self.windowState() | Qt.WindowState.WindowMaximized)

    def _restore_position(self) -> None:
        """The half the compositor owns: placement, and nothing else.

        Deferred behind Expose plus one event-loop tick, because KWin can only
        move a window it already knows about and on Wayland the surface is not
        committed while `showEvent` runs. Since LWSM-1263 this is the ONLY thing
        that waits — size and maximised state are applied directly, which is
        what ADR-0007 asks for.

        **The order is load-bearing, but not for the reason this said.** An
        early version of the KWin script preserved the window's current size by
        reading `c.frameGeometry.width` back as it ran, which raced a `resize()`
        the compositor had not applied yet. The shipped script is HANDED the
        size instead, so that race is not in the code any more;
        `placement.kwin_script` records what each measurement refuted, and the
        constraint that survived — KWin's geometry write is authoritative, so
        the script must carry the size — is stated there rather than here.

        What keeps the order today is LWSM-1172: the call below is given the
        window's OWN size rather than the remembered one, and that reads
        correctly only once `_restore_size_and_state` has run. It always has:
        `showEvent` calls it before arming this, on both routes.

        Whether any ordering hazard remains under a live compositor has not
        been re-measured since the script stopped reading the size back, and a
        green suite is not evidence for anything the compositor owns.

        A maximised window is never placed — its position is the screen's, so
        asking KWin for the stored coordinates would un-maximise it to honour
        them. `showEvent` does not arm this at all in that case; the guard
        below is kept because a caller could reach it by another route and the
        cost of being wrong is a window that un-maximises itself.
        """
        self._placement_tick_done = True
        if self._can_place is None and self.windowHandle() is not None:
            # A late yes is coming (`_retry_kwin`). It only happens on
            # Wayland, where a drag tells the program nothing, so any use of
            # the window from now on stops it instead (LWSM-1616).
            self.windowHandle().installEventFilter(self._use_watch)
        if self._remembered_maximized or self._remembered_pos is None:
            return
        if not self._can_place:
            # The build already found nothing to ask (LWSM-1484). Asking anyway
            # failed honestly, but on a wedged bus only after a wait of its own.
            return
        # The window's OWN size, not the remembered one: where a size was
        # remembered the resize above has already applied it bounded, and
        # sending the unbounded value would ask KWin for a rectangle the
        # window is not. A session that remembered a position without a size
        # still deserves the position, and this reads correctly there too.
        self._place_at(Rect(*self._remembered_pos, self.width(), self.height()))

    def closeEvent(self, event: QCloseEvent) -> None:
        """Remember where the window was, then let it close.

        `normalGeometry`, never `geometry`: a maximised window's geometry is
        the screen's, and storing that as the normal size gives a window that
        fills the display on the next run without being maximised — which the
        user cannot undo with the maximise button, because it is not maximised.

        **The position stored is the FRAME's corner and the size stored is the
        CLIENT's**, because those are what `move()` and `resize()` consume, and
        a value that does not round-trip through the call that restores it
        drifts by the size of the decoration on every launch. Measured on this
        machine: `move(137, 219)` leaves `geometry()` reporting `(139, 221)`,
        so storing `normalGeometry()`'s corner and restoring it with `move`
        walks the window two pixels down and right each time it is opened.

        `normalGeometry` has no frame counterpart, so the decoration offset is
        measured live off this window and added. While the window is not
        maximised the two agree exactly and the offset is what makes them; it
        is only an estimate for the maximised case, where the frame is the
        screen's and the normal frame no longer exists to be measured.

        **Under Wayland the position is not stored at all**, and that is the
        one thing this method cannot work around. A client there is never told
        where it is: measured 2026-08-21, KWin reported this window at 640,480
        while Qt reported 0,0 — and 0,0 is a real position, so it would be
        written as though it were true and reopen the window in the corner.
        The size is recorded normally, and the stored position is left exactly
        as it was rather than overwritten with a fiction.

        An open Update window is closed first, so a size the user gave it is
        saved: Update now ends here, with that window still open (LWSM-1582).

        **With a tray, a close hides the window instead** (LWSM-1017), after
        saving the geometry as above. Only `request_quit` closes it for good.
        A window hidden in the tray saves nothing: its geometry was saved when
        it was hidden, and a hidden window has no frame to measure the offset
        from.
        """
        if self._update_dialog is not None and self._update_dialog.isVisible():
            self._update_dialog.close()
        normal = self.normalGeometry()
        offset = self.pos() - self.geometry().topLeft()
        # The user's own size, not one the floor made bigger (LWSM-1637).
        size = self._users_size(normal.size())
        remembered = (
            Rect(
                normal.x() + offset.x(),
                normal.y() + offset.y(),
                size.width(),
                size.height(),
            )
            if normal.isValid()
            else None
        )
        if self._save_geometry is not None and not self._hidden_in_tray:
            try:
                self._save_geometry(
                    remembered,
                    self.isMaximized(),
                    placement.position_is_readable(),
                )
            except (ConfigFileError, OSError) as exc:
                # Logged, not shown: the window is going away, so a banner
                # message has nobody left to read it.
                log.warning("could not remember the window geometry: %s", exc)
        if self._hides_to_tray and not self._quitting:
            event.ignore()
            self.hide()
            self._hidden_in_tray = True
            if not self._tray_notice_shown:
                self._first_hide_to_tray()
            return
        self._forget_relaunch()
        super().closeEvent(event)

    def _first_hide_to_tray(self) -> None:
        """Have the tray say the app still runs, and remember it was said."""
        self._tray_notice_shown = True
        self.first_hidden_to_tray.emit()
        if self._save_tray_notice_shown is not None:
            self._save_setting(
                self._save_tray_notice_shown,
                True,
                "tray notice flag",
                QCoreApplication.translate(
                    "ProjectRow",
                    "Whether the tray notice was shown could not be saved: %1",
                ),
                QCoreApplication.translate(
                    "ProjectRow",
                    "Whether the tray notice was shown was saved, but may not "
                    "survive a crash: %1",
                ),
            )

    def set_hides_to_tray(self, hides: bool) -> None:
        """Make a close hide the window; set only once a tray icon is shown."""
        self._hides_to_tray = hides

    def start_in_tray(self) -> None:
        """Begin hidden in the tray, as the launch at login does (LWSM-1585).

        Marked hidden rather than merely never shown: a question then brings
        the window forward first, and Quit from the tray leaves the stored
        geometry alone, since a window never shown has none to save.
        """
        self._hidden_in_tray = True

    def request_quit(self) -> None:
        """Close the window for good, then ask the app to end.

        A hidden window still gets its close (measured: `close()` on a hidden
        window runs `closeEvent`), but saves nothing there: a window hidden in
        the tray saved its geometry when it was hidden, and one started in the
        tray has none to save.

        Not where the user keeps editing in an open dialog. `QApplication.quit`
        asks each to close too, but once this window has gone it ends the app
        whatever a dialog answers.
        """
        if not self._open_dialogs_close():
            return
        self._quitting = True
        self.close()
        self.quit_requested.emit()

    def _open_dialogs_close(self) -> bool:
        """Close the dialogs that hold the window, the one in front first. False
        when one stays open, as one with unsaved changes may (LWSM-1637)."""
        while (dialog := QApplication.activeModalWidget()) is not None:
            if not dialog.close():
                return False
        return True

    def _apply_default_geometry(self) -> None:
        """Open big enough to read (LWSM-1149), or at the remembered size.

        A first run has nothing remembered, so this is the only impression a
        new user gets, and Qt's own default was ~790x520 with the list crushed
        against the window chrome. Where LWSM-1033 DID remember a size, that
        size wins over the measured one and only the minimum is computed here
        — a floor still has to be applied, or a remembered size from a
        narrower font clips a column.

        **That preference decides something only when this runs AFTER
        `_restore_size_and_state`**, which is the reverse of the usual order:
        `_sync_rows` runs inside `__init__`, so a window built with records
        already sizes itself before it is ever shown. The order flips when the
        rows arrive later — an empty or unreadable `projects.json`, or a
        rescan finding the user's first project — and there the measured size
        would otherwise land on top of the one the user chose. A mutation
        proved this branch unobserved on 2026-08-21;
        `test_rows_arriving_after_the_restore_do_not_undo_the_remembered_size`
        is what reaches it.

        The remembered POSITION is not applied here. It is `_restore_position`'s,
        which runs off the first show rather than off the first scan.

        Measured from the content and clamped to the screen, never set from a
        pixel constant (`§ O7`): a size that fits this display truncates the
        next one, and one that fits 100 % text truncates 200 %. The two counts
        below are counts of rows, and the height they imply is measured off a
        real row.

        Applied once. It runs from `_sync_rows` rather than only from
        `__init__` because a first run has no records yet and the rows arrive
        with the first scan — but a second application would fight a window the
        user had already resized. So would the first, where the user sized or
        maximised the empty window: only the floor is applied to that one.
        """
        if self._geometry_applied:
            return
        rows = list(self._rows.values())
        if not rows:
            return
        self._geometry_applied = True
        if self._geometry_restored and self.size() != self._size_grown_to:
            return

        width, chrome, row_height = self._content_metrics(rows)
        # The two sizes are clamped differently, which is LWSM-1283: a size the
        # user chose is bounded only by ADR-0007's guard — the whole available
        # area — while the size WE choose keeps `SCREEN_FRACTION`'s margin, so a
        # first run does not open filling the screen.
        users = None
        if self._remembered_size is not None:
            users = QSize(*self._remembered_size)
            want = self._bounded_to_screen(users)
        else:
            want = self._bounded_to_screen(
                QSize(
                    width, chrome + min(len(rows), DEFAULT_VISIBLE_ROWS) * row_height
                ),
                fraction=SCREEN_FRACTION,
            )

        self._apply_size_floor()
        self.resize(want)
        # A size this app chose is the user's once it is on the screen.
        self._note_growth(self.size() if users is None else users)

    def _content_metrics(self, rows: list[ProjectRow]) -> tuple[int, int, int]:
        """The width the list needs, the height everything else takes, one row.

        Split out of `_apply_default_geometry` by LWSM-1200 so the floor can be
        re-measured without the resize beside it running a second time.
        """
        # Every row, those a filter hides too, or a name that changed under one
        # would leave the floor at nothing.
        plain = [row.plain_size() for row in rows]
        outer = self._outer
        margins = outer.contentsMargins()
        row_height = max(size.height() for size in plain) + max(
            self._rows_layout.spacing(), 0
        )
        # Everything that is not the list — the menu bar included (LWSM-1146),
        # or the window opens one bar too short and a list that fits scrolls.
        chrome = margins.top() + margins.bottom() + self.menuBar().sizeHint().height()
        # The notice strip, always shown at its fixed height (LWSM-1579).
        chrome += self._notices.minimumHeight() + outer.spacing()
        # The STRIP, not the button in it. The filter box is the taller of the
        # two on most styles, so measuring the button would under-count the
        # chrome by the difference and open the window that much short — the
        # LWSM-1146 menu-bar mistake, one control along. The strip is
        # unconditional now, so this is too.
        chrome += self._strip.sizeHint().height() + outer.spacing()
        # The scrollbar's width is reserved rather than discovered: it appears
        # the moment the list is longer than the window, and a width that did
        # not allow for it would take that room out of the last column.
        width = (
            max(size.width() for size in plain)
            + self._scroll.verticalScrollBar().sizeHint().width()
            + margins.left()
            + margins.right()
        )
        return width, chrome, row_height

    def _schedule_size_floor(self) -> None:
        """Re-measure the floor once Qt has finished re-laying the rows.

        `apply_column_widths` sets a fixed width on each cell, and the
        enclosing layout does not recompute its size hint until the posted
        `LayoutRequest` is delivered. Measured 2026-09-02: read synchronously
        after a translation the hint was still the old 422 px where the
        settled value was 937, so the floor was recomputed from a stale
        measurement and did not move at all. A zero-timer runs after that
        posted event.
        """
        # `self` as the context, so the call dies with the window: a bare
        # bound method is not cancelled at 0 ms and ran against a deleted
        # layout (LWSM-1399).
        QTimer.singleShot(0, self, self._apply_size_floor)

    def _apply_window_metrics(self) -> None:
        """The central layout's margin and spacing, from the text metric.

        Never a pixel constant (`§ O7`): the window that reads as comfortable
        at 100 % is cramped at 200 %, which is exactly the setting LWSM-1032's
        control offers.

        Re-applied from `changeEvent`'s `FontChange` branch rather than
        computed once, which is what `ProjectRow._apply_text_metrics` already
        does one layer down. Computed once, it behaved exactly like the pixel
        constant the comment said it was not (LWSM-1257): the text grew and the
        space around it did not, so 200 % was tighter than 100 % rather than
        proportional to it.

        Derived from the current font each time, never from the margin already
        set — `ProjectRow._apply_text_metrics` keeps `_base_margins` for that
        reason, and adding to the current value compounds on every call.
        """
        gap = self.fontMetrics().height()
        self._outer.setContentsMargins(gap, gap, gap, gap)
        self._outer.setSpacing(gap)

    def _apply_size_floor(self) -> None:
        """The smallest window that does not clip the list, within the screen.

        Re-measured when a project joins, leaves or changes its name, and when
        the text size or the language does. An explicit `setMinimumSize`
        overrides `minimumSizeHint`, so Qt does not correct the floor on our
        behalf. Measured once, the rows outgrew it (LWSM-1200). At 200 % the
        rows needed 801 px against a 461 px viewport.

        Not guarded by `_geometry_applied`: a floor is not a size. The columns
        are fixed-width, so the content itself is the floor, and only the
        height is negotiable.

        **Never bigger than the screen**, whose edge would put the rest of the
        window out of reach. Where the rows do not fit it, the list scrolls
        sideways; a floor bounded without that clipped them (LWSM-1262).

        **What the floor adds is given back** (LWSM-1637). A window it made
        bigger returns to the size the user had once the floor allows it, and a
        size the user chose since is left alone. A maximised or tiled window is
        never resized: its floor goes no higher than it already is, and the
        rest of it waits for `resizeEvent`.
        """
        rows = list(self._rows.values())
        if not rows:
            return
        width, chrome, row_height = self._content_metrics(rows)
        floor = self._bounded_to_screen(
            QSize(width, chrome + MIN_VISIBLE_ROWS * row_height)
        )
        self._fit_window(floor=floor)

    def _fit_window(
        self, panel_room: int | None = None, *, floor: QSize | None = None
    ) -> None:
        """Give the window the user's size, and what the app must add to it: the
        floor, and `panel_room` while the log panel is open (LWSM-1637).

        Within the screen, except where the user's own size is not. A maximised
        or tiled window waits for `resizeEvent`.
        """
        floor = self.minimumSize() if floor is None else floor
        # Before the new floor, which resizes a window smaller than itself.
        shown = self.size()
        if panel_room is not None:
            self._panel_room = panel_room
        elif shown.height() != self._size_grown_to.height():
            # The user has given it a height since, with the panel in it.
            self._panel_room = 0
        self._floor_held_back = self._size_is_the_desktops()
        if self._floor_held_back:
            self.setMinimumSize(floor.boundedTo(shown))
            return
        users = self._users_size(shown)
        self.setMinimumSize(floor)
        grown = users.expandedTo(floor)
        grown.setHeight(grown.height() + self._panel_room)
        self.resize(self._bounded_to_screen(grown).expandedTo(users.boundedTo(shown)))
        self._note_growth(users)

    def _on_screen_changed(self, screen: QScreen | None) -> None:
        """Measure the floor again: the screen bounds it."""
        self._watch_screen_room(screen)
        self._schedule_size_floor()

    def _watch_screen_room(self, screen: QScreen | None) -> None:
        """Have the floor follow `screen`, whose room a new resolution or a panel
        changes, and no longer the one before."""
        if self._leave_screen is not None:
            self._leave_screen()
            self._leave_screen = None
        if screen is not None:
            link = screen.availableGeometryChanged.connect(self._schedule_size_floor)
            self._leave_screen = lambda: QObject.disconnect(link)

    def _users_size(self, shown: QSize) -> QSize:
        """`shown` with each side the app changed put back.

        A side that is no longer the size the app made it is the user's own. Or a
        window manager's that gave less or more than was asked: Qt tells the two
        apart nowhere.
        """
        users, grown = self._size_before_growth, self._size_grown_to
        size = QSize(
            users.width() if shown.width() == grown.width() else shown.width(),
            users.height() if shown.height() == grown.height() else shown.height(),
        )
        # A size the screen cut short ends whole with either side resized.
        return size if shown == grown else size.boundedTo(shown)

    def _note_growth(self, users: QSize) -> None:
        """Remember that the window as it is now stands for the user's `users`."""
        self._size_before_growth = users
        self._size_grown_to = self.size()

    def _size_is_the_desktops(self) -> bool:
        """Whether the window is maximised, or as good as certainly tiled.

        Qt says when a window is maximised and never that it is tiled. So it is
        told by its size: the full height or width of the screen, or half of
        both. The title bar is not in a Wayland window's own size, so a height
        may be short by one.
        """
        if self.isMaximized() or self.isFullScreen():
            return True
        room = self._screen_room()
        if room is None:
            return False
        users = self._users_size(self.size())
        title_bar = 2 * self.fontMetrics().height()

        def is_all(side: int, whole: int) -> bool:
            return whole - title_bar <= side <= whole

        return (
            is_all(users.width(), room.width())
            or is_all(users.height(), room.height())
            or (
                is_all(users.width(), room.width() // 2)
                and is_all(users.height(), room.height() // 2)
            )
        )

    def resizeEvent(self, event: QResizeEvent) -> None:
        """Apply the floor that waited, once the window is no longer tiled."""
        super().resizeEvent(event)
        if self._floor_held_back and not self._size_is_the_desktops():
            self._schedule_size_floor()

    def _bounded_to_screen(self, size: QSize, *, fraction: float = 1.0) -> QSize:
        """`size`, never bigger than the screen this window is on.

        **`fraction` defaults to the WHOLE available area, and only the default
        size passes `SCREEN_FRACTION`** (LWSM-1283). One constant was serving
        two jobs: a taste judgement about how much of the screen to fill on a
        first run, and ADR-0007's guard against restoring a size recorded on a
        bigger monitor. The guard wants the whole available area — that is what
        the ADR says — and applying the taste judgement to a remembered size
        shrank a window the user had sized on purpose by a tenth, every launch.

        ADR-0007 requires a restored geometry to be validated against the
        CURRENT screens and names "sized larger than the current display" as
        the case: `"width": 3800` recorded on a 4K monitor otherwise opens off
        the edge of a 1920x1080 laptop, where the corner that would drag it
        back is unreachable.

        **One rule, called from both places that apply a remembered size**,
        this class's `_apply_default_geometry` and `_restore_size_and_state`.
        Two copies of the fraction is how the same stored file starts giving
        two windows.

        No screen at all is the headless case; there is nothing to bound
        against and the asked-for size stands.
        """
        room = self._screen_room()
        if room is None:
            return size
        return size.boundedTo(
            QSize(int(room.width() * fraction), int(room.height() * fraction))
        )

    def _screen_room(self) -> QRect | None:
        """The usable area of the screen this window is on, or will be.

        **The screen it will be placed on**, where a remembered position lies on
        one and placement is not refused: the screen it first appears on is
        the compositor's choice, normally the primary, and bounding by that
        shrank a window saved on a bigger second monitor for good (LWSM-1616).
        Once it has been placed, the one it is on: the user can move it.
        """
        screen = None
        if (
            self._remembered_pos is not None
            and self._can_place is not False
            and not self._placement_tick_done
        ):
            screen = QApplication.screenAt(QPoint(*self._remembered_pos))
        screen = screen or self.screen() or QApplication.primaryScreen()
        return None if screen is None else screen.availableGeometry()

    def _align_columns(self) -> None:
        """One width per column across every row, the widest cell winning.

        Each `ProjectRow` owns its own `QHBoxLayout` and Qt syncs nothing
        between sibling layouts, so with seven projects the four buttons landed
        at a different x on every row and the eye had nothing to track down
        (LWSM-1145). Shared geometry rather than a fixed pixel width per column,
        which breaks the moment a project has a long name or the font scales.

        Called after every `_sync_rows` and after a language or font change,
        because all three change what a cell needs.
        """
        rows = list(self._rows.values())
        if not rows:
            return
        natural = [row.natural_widths() for row in rows]
        widths = (
            max(cells[0] for cells in natural),
            max(cells[1] for cells in natural),
            max(cells[2] for cells in natural),
        )
        for row in rows:
            row.apply_column_widths(widths)
