"""One project's row: its state, port, buttons and menu, and the words they show.

UI layer. `mainwindow` builds the rows and decides what each button does; a row
only draws what a `RowView` holds and hands over its `QAction`s. Contract:
`docs/specs/LWSM-1005-vertical-slice.md § 4.4`.

`docs/standards/coding-overrides.md § O7` binds this file as it binds
`mainwindow`: no colour literal, no font family, no pixel constant. So does the
one translation context, "ProjectRow" (LWSM-1304, noted there).
"""

from __future__ import annotations

import re
from math import ceil

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QKeyCombination,
    QLocale,
    QPoint,
    QRect,
    QRectF,
    QSignalBlocker,
    QSize,
    Qt,
    QTimer,
    Signal,
)
from PySide6.QtGui import (
    QAccessible,
    QAccessibleAnnouncementEvent,
    QAction,
    QFontMetrics,
    QFontMetricsF,
    QKeyEvent,
    QKeySequence,
    QMouseEvent,
    QPainter,
    QPaintEvent,
    QPalette,
    QPen,
)
from PySide6.QtGui import Qt as GuiQt
from PySide6.QtWidgets import (
    QFrame,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QStyle,
    QStyleOptionComboBox,
    QVBoxLayout,
    QWidget,
)

from lwsm import actions as project_actions
from lwsm import (
    browsers,
)
from lwsm.configfile import (
    display_text,
)
from lwsm.controller import (
    RUNNING_STATES,
    HealthAnswer,
    ProjectStatus,
    RowView,
)
from lwsm.controls import (
    MIN_TARGET_PX,
    WheelProofComboBox,
    WrappedLabel,
    breakable,
    is_held_enter,
    wrapped,
)
from lwsm.message import filled as _filled
from lwsm.message import isolated as _isolated
from lwsm.message import shown as _shown
from lwsm.outline import focus_ring_width
from lwsm.registry import (
    PortRule,
    said_source,
)
from lwsm.theme import (
    Theme,
)
from lwsm.usage import Usage

# The browser column is capped at the WIDTH of this many "x" characters: the
# same on-screen width in every script, so a wide script such as Chinese fits
# about half as many characters (LWSM-1343, the user 2026-10-01). A cap rather
# than a natural width because LWSM-1174 is open and says a long project name
# already pushes the buttons out of reach unrecoverably -- so a column that grew
# with its content would make a live defect worse. Resolved through the font
# metric, never in pixels (`§ O7`), so the 100-200 % text-size control still
# reaches it.
BROWSER_COLUMN_CHARS = 10

# Qt draws a picker's text two pixels inside the edit field it reports
# (measured, LWSM-1662).
COMBO_TEXT_INSET_PX = 2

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


def _default_browser_label() -> str:
    """The browser picker's first entry: the desktop's own default browser.

    Short, because the column is capped and every row shows it. "Default
    browser" showed as "Default b" (LWSM-1315, user 2026-09-25), and once the
    column was measured from the combo's real text area "Default" was cut as
    well, while widening it put the row past the magnifier band, so it reads
    "Auto" (L06-L1, user 2026-10-10). The tooltip carries the full words.
    """
    return QCoreApplication.translate("ProjectRow", "Auto")


def _drawn_width(metrics: QFontMetrics, text: str) -> int:
    """How wide `text` is as drawn: whole pixels, and a last letter can lean past
    its own width."""
    exact = QFontMetricsF(metrics)
    return ceil(max(exact.horizontalAdvance(text), exact.boundingRect(text).right()))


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
    """The state in full, for a pointer: a starting row carries its elapsed time
    and, once learned, its usual one (LWSM-1403); past `_slow_after` it says it
    is slow (LWSM-1402).

    The row itself shows `state_word` in the state column and the rest,
    `start_counter`, after the port (LWSM-1643).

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


def start_counter(row: RowView) -> tuple[str, ...]:
    """What a starting row shows after its port: how long it has been starting.

    The wordings that say it, the fullest first, for `PortCell` to show the
    first that fits. Empty when the row is not starting.
    """
    elapsed = _starting_seconds(row)
    if elapsed is None:
        return ()
    usual = row.usual_start_seconds
    templates = [QCoreApplication.translate("ProjectRow", "%1s")]
    if elapsed >= _slow_after(row):
        templates.insert(0, QCoreApplication.translate("ProjectRow", "slow — %1s"))
    elif usual is not None:
        templates.insert(
            0, QCoreApplication.translate("ProjectRow", "%1s of about %2s")
        )
    return tuple(
        _filled(
            template,
            QLocale().toString(elapsed),
            "" if usual is None else QLocale().toString(usual),
        )
        for template in templates
    )


def state_width(metrics: QFontMetrics) -> int:
    """The width the state column keeps, whatever state its rows are in.

    Every word an ordinary start and stop goes through fits it on one line. A
    longer state wraps, so only its longest word counts, or what Chinese keeps
    together. Kept wide enough for
    one of those whole, the column would put the row's buttons past the one
    lens view `design-accessibility.md` holds a row to (LWSM-1659).
    """
    ordinary = (
        ProjectStatus.STOPPED,
        ProjectStatus.UNKNOWN,
        ProjectStatus.STARTING,
        ProjectStatus.RUNNING,
        ProjectStatus.STOPPING,
    )
    words = [
        piece.rstrip()
        for status in ProjectStatus
        for piece in breakable(state_word(status))
    ]
    return max(
        metrics.horizontalAdvance(text)
        for text in ("stopped_", *map(state_word, ordinary), *words)
    )


def state_spoken(row: RowView) -> str:
    """The state as a screen reader hears it: without the counter.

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
        ).replace("%1", _isolated(QLocale().toString(row.usual_start_seconds)))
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
        "%1", _isolated(str(effective_port))
    )


def port_cell_text(row: RowView) -> str:
    """The port cell: the number, and how sure the app is of it. A health
    check's answer goes under it (`PortCell`).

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
    return _port_lines(row)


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
        "%1", _isolated(str(answer.code))
    )
    meaning = code_meaning(answer.code)
    return code if meaning is None else f"{code}\n{meaning}"


# An answer of each wording `health_text` has.
EVERY_ANSWER = tuple(HealthAnswer(code) for code in (None, 200, 300, 400, 404, 500))


def answer_width(metrics: QFontMetrics) -> int:
    """The width that holds any health answer."""
    return max(
        metrics.horizontalAdvance(line)
        for answer in EVERY_ANSWER
        for line in health_text(answer).split("\n")
    )


def usage_text(usage: Usage) -> str:
    """A running server's CPU and memory, as the row shows it (LWSM-1556).

    "CPU 3% · 142 MB", or the memory alone on the first sample, when no CPU
    rate exists yet. Decimal units: a megabyte here is 1,000,000 bytes, so
    the label is what the number means.
    """
    megabytes = usage.rss_bytes / 1_000_000
    if megabytes < 1000:
        memory = QCoreApplication.translate("ProjectRow", "%1 MB").replace(
            "%1", _isolated(QLocale().toString(round(megabytes)))
        )
    else:
        memory = QCoreApplication.translate("ProjectRow", "%1 GB").replace(
            "%1", _isolated(QLocale().toString(megabytes / 1000, "f", 1))
        )
    if usage.cpu_percent is None:
        return memory
    cpu = QCoreApplication.translate("ProjectRow", "CPU %1%").replace(
        "%1", _isolated(QLocale().toString(round(usage.cpu_percent)))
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
        source = _shown(said_source(found.source))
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
                    _shown(said_source(conflict.source)),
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
    return QCoreApplication.translate("ProjectRow", "%1 (hidden)").replace(
        "%1", _isolated(name)
    )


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


def _first_line_top(label: QLabel) -> int:
    """Where the first line of `label` starts. The label centres its lines as
    a block."""
    metrics = label.fontMetrics()
    inner = label.contentsRect()
    lines = label.text().count("\n") + 1
    block = lines * metrics.lineSpacing() - metrics.leading()
    return inner.top() + max(0, (inner.height() - block) // 2)


class PortCell(QLabel):
    """The port cell, with a side text painted after it: a running server's CPU
    and memory, or how long a starting one has been starting (LWSM-1643). Only
    one of them ever applies, so the two share the room.

    The side text is painted in room this label reserves at its far end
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
        self._side_wordings: tuple[str, ...] = ()
        self._reserve = 0
        # The cell as it should read, before `fit` elides a socket path.
        self._full = ""
        self._path_first = False
        # The health check's answer under it, and whether there can be one.
        self._answer = ""
        self._answers_come = False

    def side_text(self) -> str:
        """The side text as painted, or "" for none: the first wording that
        fits its room, or the last, cut short, where none does."""
        metrics = self.fontMetrics()
        room = self._side_room()
        for wording in self._side_wordings:
            if metrics.horizontalAdvance(wording) <= room:
                return wording
        last = self._side_wordings[-1] if self._side_wordings else ""
        return metrics.elidedText(last, Qt.TextElideMode.ElideRight, room)

    def usage_reserve(self) -> int:
        """The width kept for the side text and the gap before it, in pixels.

        Measured for the CPU and memory figure; a start counter takes what
        that gives it.
        """
        return self._reserve

    def set_usage_reserve(self, width: int) -> None:
        if width != self._reserve:
            self._reserve = width
            self.update()

    def set_cell_text(
        self,
        text: str,
        *,
        path_first: bool,
        answer: HealthAnswer | None = None,
        checked: bool = False,
    ) -> None:
        """Show `text`, and the health check's `answer` under it.

        `path_first` says the first line is a socket path, which `fit` may elide
        (LWSM-1020). `checked` says the health check is on: the cell then keeps
        the room of the widest and the tallest answer, so one that comes or goes
        moves nothing (LWSM-1659).
        """
        self._full = text
        self._path_first = path_first
        self._answer = "" if answer is None else health_text(answer)
        self._answers_come = checked or answer is not None
        self._show(*self._lines())
        self.keep_answer_room(self.fontMetrics())

    def keep_answer_room(self, metrics: QFontMetrics) -> None:
        """Keep the height of the tallest answer, if there can be one."""
        lines = 0
        if self._answers_come:
            answers = max(health_text(answer).count("\n") for answer in EVERY_ANSWER)
            lines = self._full.count("\n") + 1 + answers + 1
        self.setMinimumHeight(lines * metrics.lineSpacing())

    def text_width(self) -> int:
        """The widest line the text asks for, without the side text's room.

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
        answers = answer_width(metrics) if self._answers_come else 0
        return max([first, *rest, answers])

    def confirmed_width(self, conflicts: bool) -> int:
        """The widest word a detected port has now or gets from its first run,
        which confirms it and must not move the buttons (LWSM-1643)."""
        words = [QCoreApplication.translate("ProjectRow", "(confirmed)")]
        if conflicts:
            words.append(QCoreApplication.translate("ProjectRow", "(sources differ)"))
        metrics = self.fontMetrics()
        return max(metrics.horizontalAdvance(word) for word in words)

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

    def widest_words(self) -> int:
        """The widest anything under or in place of a port number gets."""
        metrics = self.fontMetrics()
        words = (
            QCoreApplication.translate("ProjectRow", "(files: %1)").replace(
                "%1", _isolated("65535")
            ),
            QCoreApplication.translate("ProjectRow", "(confirmed)"),
            QCoreApplication.translate("ProjectRow", "(detected)"),
        )
        return max(
            self.widest_port_line(), *(metrics.horizontalAdvance(w) for w in words)
        )

    def fit(self, width: int) -> None:
        """Elide a socket path to a cell `width` wide, keeping its end, which
        names the file. The tooltip and the spoken text carry the whole path."""
        if not self._path_first:
            return
        path, *rest = self._lines()
        metrics = self.fontMetrics()
        room = width - self._reserve
        # The guard is `ProjectRow._elide_name`'s.
        if metrics.horizontalAdvance(path) > room:
            path = metrics.elidedText(path, Qt.TextElideMode.ElideLeft, room)
        self._show(path, *rest)

    def _lines(self) -> list[str]:
        answer = self._answer.split("\n") if self._answer else []
        return self._full.split("\n") + answer

    def _show(self, first: str, *rest: str) -> None:
        # Only a path stands alone; the other lines are sentences of the app's.
        if self._path_first:
            first = _isolated(first)
        self.setText("\n".join((first, *rest)))

    def set_side_text(self, *wordings: str) -> None:
        """The wordings to choose from, the fullest first; none for no text."""
        if wordings != self._side_wordings:
            self._side_wordings = wordings
            self.update()

    def _side_room(self) -> int:
        """The width the side text itself gets, after the gap."""
        return self._reserve - self.fontMetrics().horizontalAdvance(USAGE_GAP)

    def paintEvent(self, event: QPaintEvent) -> None:
        super().paintEvent(event)
        text = self.side_text()
        if not text:
            return
        metrics = self.fontMetrics()
        room = self._side_room()
        # Level with the port's own line, the first of the cell's lines.
        inner = self.contentsRect()
        top = _first_line_top(self)
        # The column's far end, which every row shares, so the side texts line
        # up. A right-to-left layout mirrors the text to the right, so there the
        # room is at the left.
        if self.isRightToLeft():
            area = QRect(inner.left(), top, room, metrics.height())
            align = Qt.AlignmentFlag.AlignRight
        else:
            area = QRect(inner.right() + 1 - room, top, room, metrics.height())
            align = Qt.AlignmentFlag.AlignLeft
        painter = QPainter(self)
        # The label's own palette and role, so the side text is the port's
        # colour in every theme (INV-24).
        self.style().drawItemText(
            painter,
            area,
            # Absolute, or the painter turns the side round once more.
            int(align | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter),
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
        # The outer layout keeps the widget's default margins above and below.
        # Those at the sides are the two inner layouts', set in
        # `_apply_text_metrics`: the cells leave room for the glyph as well.
        outer = QVBoxLayout(self)
        layout = QHBoxLayout()
        outer.addLayout(layout)
        # The failure message and the buttons under the cells.
        self._under_cells = QVBoxLayout()
        outer.addLayout(self._under_cells)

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
        self._name_display = self._name_bare = display_text(row.name)
        self._name_hidden = False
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
        # The texts are set in `update_from`, so a language change reaches them.
        self.browser_box = BrowserPicker(self)
        self.browser_box.addItem("", "")
        for browser in self._browsers:
            self.browser_box.addItem("", browser.entry_id)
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
                entry = QAction(self)
                entry.triggered.connect(
                    lambda _checked=False, i=index: self.custom_action_triggered.emit(i)
                )
                self.insertAction(self.custom_actions_action, entry)
                self._custom_entries.append((entry, action))
        running = row.status in RUNNING_STATES
        for entry, action in self._custom_entries:
            # Doubled, so a label never creates a mnemonic (LWSM-1623). Set each
            # time, as a language read the other way draws it differently.
            entry.setText(_isolated(action.label).replace("&", "&&"))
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
        self._state_floor = state_width(metrics)
        # Every row keeps the lines of the longest state, and never fewer than
        # the two of a port and where it was found, so no state makes a row
        # taller (LWSM-1659).
        state_lines = max(
            2,
            *(
                wrapped(
                    state_word(status), self._state_floor, metrics.horizontalAdvance
                ).count("\n")
                + 1
                for status in ProjectStatus
            ),
        )
        self._state.setMinimumHeight(state_lines * metrics.lineSpacing())
        # With the room the CPU and memory figure keeps after it (LWSM-1556),
        # which the cell's size hint carries too, so floor and hint agree.
        self._port.set_usage_reserve(usage_reserve(metrics))
        self._port.keep_answer_room(metrics)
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
        # Lines past the second come out of the space above and below first, so
        # that rows get no taller for a state few of them are ever in.
        spare = min(
            self._base_margins.top(),
            self._base_margins.bottom(),
            (state_lines - 2) * metrics.lineSpacing() // 2,
        )
        layout.setContentsMargins(
            self._base_margins.left() + glyph_left,
            self._base_margins.top() - spare,
            self._base_margins.right() + self._glyph_width - glyph_left,
            self._base_margins.bottom() - spare,
        )
        # Clear of the focus ring, which is painted on the row and so under them.
        ring = self.focus_ring_width()
        self._under_cells.setContentsMargins(
            max(self._base_margins.left(), ring),
            0,
            max(self._base_margins.right(), ring),
            0,
        )
        # The side the row is read from. Left to itself a label takes the direction
        # of its own first letter, so an English name in a Hebrew window, or the
        # other way round, was drawn at the far end of its column (LWSM-1551).
        side = (
            Qt.AlignmentFlag.AlignRight
            if self.isRightToLeft()
            else Qt.AlignmentFlag.AlignLeft
        )
        for label in (self._state, self._name, self._port):
            label.setAlignment(
                side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter
            )
        # The browser column is FIXED and capped -- see `BROWSER_COLUMN_CHARS`.
        # It therefore does NOT join `natural_widths`' tuple: every row gets the
        # same width from the same font, so the column is aligned by
        # construction and there is nothing for `_align_columns` to reconcile.
        # The default entry's label counts: it is on every row, and it was the
        # one left out (L06-L1).
        widest = max(
            _drawn_width(metrics, text)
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

        self._show_state()

        # The buttons are sized from the same metric and so go stale with it.
        # No `hasattr` guard: both callers — the end of `__init__` and a later
        # `FontChange` — run after every widget exists (LWSM-1280).
        self._fit_buttons()

    def _show_state(self) -> None:
        """The state's word, wrapped to the width its column keeps."""
        if self._view is not None:
            word = state_word(self._view.status)
            measure = self.fontMetrics().horizontalAdvance
            self._state.setText(wrapped(word, self._state_floor, measure))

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
        # It answers the warning before this one. `offer_port_change` brings it
        # back where this is another about the port.
        self._drop_port_button()
        if not message:
            # An empty label would sit in the accessibility tree unnamed
            # (LWSM-1071); no message means no label.
            self._drop_error_label()
            return
        if self._error is None:
            self._error = WrappedLabel(parent=self)
            # PlainText for the reason the cells are: a failure interpolates a
            # project's own name and a launcher's own error string.
            self._error.setTextFormat(Qt.TextFormat.PlainText)
            self._error.setFont(self.font())
            self._under_cells.addWidget(self._error)
        self._error.setText(message)
        self._error.show()
        if say:
            QAccessible.updateAccessibility(QAccessibleAnnouncementEvent(self, message))

    def says_error(self, message: str) -> bool:
        """Whether `message`, as given to `show_error`, is what the row says now."""
        return self._error is not None and self._error_said is message

    def clear_error(self) -> None:
        """Destroy the label rather than blanking it — see `__init__` on why an
        empty one may not be left in the accessibility tree."""
        self._drop_port_button()
        self._drop_error_label()

    def _drop_port_button(self) -> None:
        if self._port_button is not None:
            self._remove_button(self._port_button)
            self._port_button = None

    def _drop_error_label(self) -> None:
        if self._error is None:
            return
        self._under_cells.removeWidget(self._error)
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
        self._under_cells.addWidget(button, alignment=Qt.AlignmentFlag.AlignLeft)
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
        if self.window().focusWidget() is button:
            self.setFocus(Qt.FocusReason.OtherFocusReason)
        self._under_cells.removeWidget(button)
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
        """The width the browser picker draws its text in: its edit field, less
        what Qt leaves clear inside it.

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
            - COMBO_TEXT_INSET_PX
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
            _drawn_width(self.browser_box.fontMetrics(), text)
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

    def _confirmed_port_width(self) -> int:
        """The room this row's port needs once a run confirms it, or 0 where
        the cell never says how sure the app is of the port."""
        row = self._view
        if (
            row is None
            or row.socket_path is not None
            or row.effective_port is None
            or row.port_overridden
        ):
            return 0
        return self._port.confirmed_width(bool(row.port_conflicts))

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
                max(self._port.text_width(), self._confirmed_port_width())
                + self._port.usage_reserve(),
            ),
        )

    def plain_size(self) -> QSize:
        """The room this row takes with a plain port cell and nothing under it.

        What the window's size floor is measured from (LWSM-1637). An error, a
        button under the row makes it taller for a while, a health check for as
        long as it is on, and a port line or an answer can widen its cell. None
        of them may move the window, so the port cell counts at the widest it
        gets, and the row at the lines of its state.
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
            max(self._port.widest_words(), answer_width(self.fontMetrics()))
            + self._port.usage_reserve(),
        )
        frame = 2 * self.frameWidth()
        # Each of the two has the layout's spacing after it, as the others do
        # but the last.
        gaps = (len(fixed) + 1) * self._cells_layout.spacing()
        return QSize(
            self._state_floor
            + widest_port
            + sum(size.width() for size in fixed)
            + gaps
            + margins.left()
            + margins.right()
            + outer.left()
            + outer.right()
            + frame,
            max(
                self._state.minimumHeight(),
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

    def _with_mark(self, name: str) -> str:
        """`name`, said to be hidden where the user hid this project."""
        return hidden_name(name) if self._name_hidden else name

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
        bare = self._name_bare
        # A guard, not an optimisation: `elidedText` is free to cut a string
        # whose advance merely EQUALS the width it is given, and the column is
        # set to exactly that advance for any name under the cap -- which is
        # every short name in the list.
        if not width or metrics.horizontalAdvance(self._name_display) <= width:
            elided = self._name_display
        else:
            # The mark is never what is cut, or a hidden project looks like any
            # other.
            marks = metrics.horizontalAdvance(self._name_display) - (
                metrics.horizontalAdvance(bare)
            )
            elided = self._with_mark(
                metrics.elidedText(bare, Qt.TextElideMode.ElideRight, width - marks)
            )
        self._name.setText(_isolated(elided))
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
            # Beside the first line of the STATE CELL, never centred on the row:
            # a failure line under it makes the row taller, and the glyph would
            # drift down to sit beside nothing (LWSM-1032).
            QRect(
                self._glyph_left(),
                self._state.y() + _first_line_top(self._state),
                self._glyph_width,
                self._state.fontMetrics().height(),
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
        # `design-accessibility.md`: the app never steals focus). The window's
        # own `focusWidget()`: `hasFocus()` is false while another window is in
        # front, and Qt moves focus then too (LWSM-1665).
        focused = self.window().focusWidget()
        if any(
            button is focused and not ok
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
        # and then ask nothing; Open must know who holds the port it goes to,
        # which only `open_port_is_ours` answers, so a server of ours whose port
        # we cannot confirm still asks — and must not be called a stranger's
        # (LWSM-1295).
        foreign = running and not row.managed and not row.supervised
        unconfirmed = (
            running
            and row.supervised
            and not row.managed
            and not row.open_port_is_ours
            and row.open_port is not None
        )
        if not foreign:
            stranger_text = ""
        elif row.own_unit and on_socket:
            stranger_text = QCoreApplication.translate(
                "ProjectRow",
                "%1 is running as its systemd service. You will be shown what "
                "is holding the socket before anything happens.",
            ).replace("%1", _isolated(self._name_display))
        elif row.own_unit:
            stranger_text = QCoreApplication.translate(
                "ProjectRow",
                "%1 is running as its systemd service. You will be shown what "
                "is holding the port before anything happens.",
            ).replace("%1", _isolated(self._name_display))
        elif on_socket:
            stranger_text = QCoreApplication.translate(
                "ProjectRow",
                "%1 is running, but this manager did not start it. You will "
                "be shown what is holding the socket before anything happens.",
            ).replace("%1", _isolated(self._name_display))
        else:
            stranger_text = QCoreApplication.translate(
                "ProjectRow",
                "%1 is running, but this manager did not start it. You will "
                "be shown what is holding the port before anything happens.",
            ).replace("%1", _isolated(self._name_display))
        unconfirmed_text = (
            QCoreApplication.translate(
                "ProjectRow",
                "This manager started %1, but cannot confirm it is what holds "
                "the port. You will be shown what holds it before anything opens.",
            ).replace("%1", _isolated(self._name_display))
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
            button.setAccessibleName(
                accessible.replace("%1", _isolated(self._name_display))
            )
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

        # The word alone: the start counter goes after the port, in room every
        # row keeps, so that it moves no button (LWSM-1643).
        self._show_state()
        # What a screen reader hears, which says more than the word does: that a
        # start is slow, or how long one usually takes (LWSM-1402).
        self._state.setAccessibleName(state_spoken(row))
        # The marker is rendered TEXT, not a colour and not an accessibility-only
        # string. Colour alone carries no meaning to a screen reader, and the
        # announcement below is built from the rendered cells precisely so no
        # accessibility string can drift from what is on screen.
        self._name_bare = display_text(row.name)
        self._name_hidden = row.hidden
        self._name_display = self._with_mark(self._name_bare)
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
            port_cell_text(row),
            path_first=row.socket_path is not None,
            answer=row.health,
            checked=row.health_check,
        )
        if self._port_width:
            self._port.fit(self._port_width)
        # One phrase when spoken: a line break read aloud is a pause in the
        # middle of "port 5005 (confirmed)", or nothing at all (LWSM-1393).
        self._port.setAccessibleName(port_cell_spoken(row))
        # Hover for a pointer, the description for a screen reader; the
        # disagreement itself is in the cell text above (LWSM-1385 § 4.5).
        detail = port_detail(row)
        counter = start_counter(row)
        usage = "" if row.usage is None else usage_text(row.usage)
        # The figure is painted elided where the column is narrow, so the whole
        # of it is here for a pointer and for a magnifier user (LWSM-1600). In
        # the cell's description, not its name or the row's announcement: it
        # changes every poll and must not re-announce (`PortCell`).
        # The description is the tooltip's own words, never left empty beside
        # it: Qt then reads out the tooltip, which is escaped rich text
        # (LWSM-1637).
        #
        # The start counter is in the tooltip alone. A screen reader hears the
        # state, which has no count, and what it is told must not change every
        # second (LWSM-1643).
        side = state_text(row) if counter else usage
        whole = f"{detail}\n{side}" if detail and side else detail or side
        self._port.setToolTip(_plain_tooltip(whole))
        self._port.setAccessibleDescription(
            (detail or state_spoken(row)) if counter else whole
        )
        self.setAccessibleDescription(detail)
        self._port.set_side_text(*(counter or ((usage,) if usage else ())))

        # Signals blocked: this runs once a second from the poll, and the user's
        # own `currentIndexChanged` handler writes projects.json. Without the
        # blocker every tick would rewrite the registry with the value it just
        # read -- a write loop that would look like nothing at all until the
        # disk activity was noticed.
        with QSignalBlocker(self.browser_box):
            self.browser_box.setItemText(0, _default_browser_label())
            for place, browser in enumerate(self._browsers, start=1):
                self.browser_box.setItemText(place, _isolated(browser.name))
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
                "%1", _isolated(self._name_display)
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
