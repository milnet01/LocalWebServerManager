"""LWSM-1551: the app in a language read from right to left.

The languages are `pseudo_translation`'s, with Hebrew and Arabic letters. Where the
words matter, the sentences here are real ones.
"""

from __future__ import annotations

import ast
import json
import re
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from PySide6.QtCore import QEvent, QLocale, QPoint, Qt
from PySide6.QtGui import QClipboard, QGuiApplication, QTextLayout, QTextOption
from PySide6.QtWidgets import (
    QAbstractButton,
    QApplication,
    QComboBox,
    QDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QTableWidget,
    QWidget,
)

import pseudo_translation
from banner import message_of
from lwsm import controls, language, mainwindow, message, registry
from lwsm.__main__ import _identify, _speak, build_window
from lwsm.actions import Broken, OpenFile, OpenUrl, RunCommand, store
from lwsm.actionsdialog import ActionForm, ActionsDialog
from lwsm.browsers import Browser
from lwsm.configfile import quoted
from lwsm.controller import ProjectStatus, RowView
from lwsm.controls import WrappedLabel, keep_marks_off_clipboard
from lwsm.logbuffer import LogSource
from lwsm.logpanel import LogPanel
from lwsm.mainwindow import MainWindow
from lwsm.message import (
    Message,
    Worded,
    clipped,
    filled,
    isolated,
    left_to_right,
    shown,
)
from lwsm.portlookup import PortLookupDialog
from lwsm.projectrow import ProjectRow
from lwsm.registry import RegistryError
from lwsm.settings import default_settings_path
from lwsm.startcommanddialog import StartCommandDialog
from lwsm.theme import THEMES
from lwsm.themedialog import QuestionDialog, not_removed
from test_translated import DIALOGS
from window_fixtures import assert_no_state_moves_a_button, wait_for_first_poll

pytestmark = pytest.mark.gui

RIGHT = Qt.LayoutDirection.RightToLeft
LEFT = Qt.LayoutDirection.LeftToRight
PATH = "/srv/app/start.sh"
# Isolates, and the marks that open a line.
MARKS = re.compile(
    "[\N{LEFT-TO-RIGHT ISOLATE}-\N{POP DIRECTIONAL ISOLATE}"
    "\N{LEFT-TO-RIGHT MARK}\N{RIGHT-TO-LEFT MARK}]"
)
HEBREW = "הקובץ %1 אינו קובץ רגיל"
ARABIC = "الملف %1 ليس ملفا عاديا"


@pytest.fixture
def right_to_left(qapp) -> Iterator[None]:
    message.read_right_to_left(True)
    yield
    message.read_right_to_left(False)


def drawn(text: str, direction: Qt.LayoutDirection = RIGHT) -> str:
    """The letters of one line of `text` as the eye meets them, from the left."""
    layout = QTextLayout(text)
    option = QTextOption()
    option.setTextDirection(direction)
    option.setWrapMode(QTextOption.WrapMode.NoWrap)
    layout.setTextOption(option)
    layout.beginLayout()
    line = layout.createLine()
    layout.endLayout()
    letters = [at for at, letter in enumerate(text) if not MARKS.match(letter)]
    return "".join(
        text[at]
        for at in sorted(
            letters, key=lambda at: line.glyphRuns(at, 1)[0].positions()[0].x()
        )
    )


# --- a value inside a sentence ------------------------------------------------


@pytest.mark.parametrize("sentence", [HEBREW, ARABIC], ids=["Hebrew", "Arabic"])
@pytest.mark.parametrize(
    "value",
    [PATH, "~/web/", "./run.sh --port 5000", "http://localhost:5000/", "app (old)"],
)
def test_a_value_is_drawn_as_it_is_written(right_to_left, sentence, value) -> None:
    assert value in drawn(filled(sentence, value))


@pytest.mark.parametrize("value", [PATH, "http://localhost:5000/", "beta!"])
def test_a_value_alone_is_drawn_as_it_is_written(right_to_left, value) -> None:
    """The first check is that it would not be, without the marks."""
    assert drawn(value) != value
    assert drawn(isolated(value)) == value


def test_a_folder_with_a_hebrew_name_still_reads_from_the_left(right_to_left) -> None:
    """Its first letter is Hebrew, and the address starts at the "/" all the same."""
    seen = drawn(filled(HEBREW, "/בית/app"))
    assert "/תיב/app" in seen


def test_a_command_that_opens_in_hebrew_reads_from_the_left(right_to_left) -> None:
    assert drawn(left_to_right("שלום --port 5")).startswith("םולש --port 5")


@pytest.mark.parametrize("sentence", ["%1% מעבד", "%1 MB", "פורט %1"])
def test_a_number_keeps_hold_of_the_sign_beside_it(right_to_left, sentence) -> None:
    assert filled(sentence, "3") == sentence.replace("%1", "3")
    assert "3%" in drawn(filled("%1% מעבד", "3"))


@pytest.mark.parametrize(
    ("sentence", "side"),
    [("%1 נעצר", RIGHT), ("%1 has stopped", LEFT), ("%1", RIGHT)],
    ids=["translated", "not translated", "a value alone"],
)
def test_a_line_is_laid_out_by_its_own_words_and_not_by_a_value(
    qtbot, right_to_left, sentence, side
) -> None:
    """A text box goes by the first letter it meets, which here is the value's."""
    box = QPlainTextEdit()
    qtbot.addWidget(box)
    for value in ("alpha", "שלום"):
        box.setPlainText(filled(sentence, value))
        assert box.document().firstBlock().textDirection() == side, value


def test_each_line_of_a_value_stands_under_its_heading(right_to_left) -> None:
    assert isolated("  alpha") == "  " + isolated("alpha")
    lines = filled("אלה ייעצרו:\n%1\nלהמשיך?", "  alpha\n  5000").split("\n")
    box = QPlainTextEdit("\n".join(lines))
    block = box.document().firstBlock()
    while block.isValid():
        assert block.textDirection() == RIGHT, block.text()
        block = block.next()


# --- where there must be no marks ---------------------------------------------


def test_english_the_log_and_a_saved_text_hold_no_marks(right_to_left) -> None:
    said = Message("%1 is not a regular file", PATH)
    assert str(said) == f"{said}" == f"{PATH} is not a regular file"
    assert MARKS.search(shown(said))
    message.read_right_to_left(False)
    assert shown(said) == filled("%1 is not a regular file", PATH) == said
    assert isolated(PATH) == left_to_right(PATH) == PATH
    assert message.unmarked(isolated(PATH)) == PATH


def test_a_sentence_in_quotes_shows_no_escaped_mark(right_to_left) -> None:
    said = quoted(Message("%1 is not a regular file", PATH))
    assert repr(f"{PATH} is not a regular file") in message.unmarked(shown(said))


def test_a_worded_sentence_can_be_had_without_marks(right_to_left) -> None:
    said = Worded(lambda: filled(HEBREW, PATH))
    assert shown(said) == filled(HEBREW, PATH)
    for whole in (said, Message("%1", said)):
        assert shown(whole, marked=False) == HEBREW.replace("%1", PATH)


def test_a_cut_sentence_closes_what_it_cut(right_to_left) -> None:
    cut = clipped(filled("שגיאה: %1", "x" * 300), 40)
    assert cut.endswith("…\N{POP DIRECTIONAL ISOLATE}")
    assert drawn(cut + " סוף").startswith("ףוס ")
    assert clipped("קצר", 40) == "קצר"


@pytest.mark.parametrize("mode", ["Clipboard", "Selection"])
@pytest.mark.parametrize("ours", [True, False])
def test_what_is_copied_holds_no_marks(
    qapp, right_to_left, monkeypatch, mode, ours
) -> None:
    """And another program's text is left as it is."""
    board = QGuiApplication.clipboard()
    where = board.Mode[mode]
    if mode == "Selection" and not board.supportsSelection():
        pytest.skip("no selection on this platform")
    # Offscreen, Qt never says the text is the app's own.
    monkeypatch.setattr(controls, "_is_ours", lambda *_: ours)
    keep_marks_off_clipboard()
    board.setText(filled("%1 אינו קובץ", PATH), where)
    copied = f"{PATH} אינו קובץ" if ours else filled("%1 אינו קובץ", PATH)
    assert board.text(where) == copied


def test_another_programs_clipboard_is_never_read(monkeypatch) -> None:
    """LWSM-1672 (14.5). Reading it waits for that program, on every copy."""
    read = []
    board = SimpleNamespace(
        ownsClipboard=lambda: False,
        ownsSelection=lambda: False,
        text=lambda mode: read.append(mode) or "",
    )
    monkeypatch.setattr(
        controls, "QGuiApplication", SimpleNamespace(clipboard=lambda: board)
    )

    for mode in (QClipboard.Mode.Clipboard, QClipboard.Mode.Selection):
        controls._unmark_clipboard(mode)

    assert read == []


def test_the_app_watches_its_clipboard(qapp, right_to_left, monkeypatch) -> None:
    started = []
    monkeypatch.setattr(
        "lwsm.controls.keep_marks_off_clipboard", lambda: started.append(1)
    )
    _identify(qapp)
    assert started == [1]


def test_every_value_put_in_a_sentence_is_isolated() -> None:
    """A template filled by hand goes round `filled`, which would isolate it."""
    sources = Path(message.__file__).parent
    bare = []
    for source in sorted(sources.glob("*.py")):
        for call in ast.walk(ast.parse(source.read_text(encoding="utf-8"))):
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Attribute)
                and call.func.attr == "replace"
                and call.args
                and isinstance(call.args[0], ast.Constant)
                and re.fullmatch(r"%\d", str(call.args[0].value))
                and not re.search(
                    r"_isolated\(|_left_to_right\(|folders\(", ast.unparse(call.args[1])
                )
            ):
                bare.append(f"{source.name}:{call.lineno}")
            # A list of names or folders isolates each, not only the list whole.
            if (
                isinstance(call, ast.Call)
                and isinstance(call.func, ast.Name)
                and call.func.id == "_list_join"
                and isinstance(call.args[0], ast.ListComp)
                and "_isolated(" not in ast.unparse(call.args[0])
            ):
                bare.append(f"{source.name}:{call.lineno}")
    assert bare == []


# --- the app in it ------------------------------------------------------------


@pytest.fixture(scope="module", params=["he", "ar"])
def code(request) -> str:
    return request.param


@pytest.fixture(scope="module")
def pseudo(tmp_path_factory, code) -> Path:
    return pseudo_translation.build(tmp_path_factory.mktemp("pseudo"), code)


@pytest.fixture
def translations(qapp, pseudo) -> Iterator[language.Translations]:
    chosen = language.Translations(pseudo)
    yield chosen
    _speak(chosen, language.ENGLISH)


NAMES = ("alpha (old)", "בדיקה", "sock")
SOCKET = "/run/user/1000/a/long/folder/for/it/app.sock"


@pytest.fixture
def opened(qtbot, tmp_path, monkeypatch, translations):
    """The main window on three projects, with `stored` as its language."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    controllers = []

    def open_in(stored: str | None) -> MainWindow:
        path = default_settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        settings = {"schema_version": 1}
        if stored:
            settings["language"] = stored
        path.write_text(json.dumps(settings), encoding="utf-8")
        rows = []
        for place, name in enumerate(NAMES):
            (tmp_path / f"p{place}").mkdir()
            row = {"path": str(tmp_path / f"p{place}"), "name": name}
            row |= {"port": 5000 + place}
            if name == "sock":
                row["socket_path"] = SOCKET
            rows.append(row)
        projects = tmp_path / "projects.json"
        projects.write_text(
            json.dumps({"schema_version": 1, "projects": rows}), encoding="utf-8"
        )
        window, controller = build_window(projects, translations=translations)
        controllers.append(controller)
        qtbot.addWidget(window)
        window.resize(1600, 900)
        with qtbot.waitExposed(window):
            window.show()
        wait_for_first_poll(qtbot, controller)
        return window

    yield open_in
    for controller in controllers:
        controller.stop()


def _left_in(widget: QWidget, window: QWidget) -> int:
    return widget.mapTo(window, QPoint(0, 0)).x()


def test_the_window_is_laid_out_from_the_right_at_start(opened, code) -> None:
    window = opened(code)
    row = window._ordered_rows()[0]
    assert window.layoutDirection() == RIGHT
    cells = [row._state, row._name, row._port, row.browser_box, row.start_button]
    places = [_left_in(cell, window) for cell in cells]
    assert places == sorted(places, reverse=True)


def test_following_the_system_language_sets_the_direction(
    opened, code, monkeypatch
) -> None:
    system = QLocale(code)
    monkeypatch.setattr(QLocale, "system", staticmethod(lambda: system))
    assert opened(None).layoutDirection() == RIGHT


def test_a_live_switch_turns_the_window_round_and_back(
    opened, code, translations
) -> None:
    window = opened("en")
    row = window._ordered_rows()[0]
    assert row._name.text() == "alpha (old)"

    _speak(translations, code)
    QApplication.processEvents()
    assert row.layoutDirection() == RIGHT
    assert row._name.text() == isolated("alpha (old)") != "alpha (old)"

    _speak(translations, "en")
    QApplication.processEvents()
    assert row.layoutDirection() == LEFT
    assert not any(MARKS.search(text) for text in _said(window))


def _hidden(window: MainWindow, path: Path) -> None:
    window.set_project_hidden(path, True)


def _hidden_unsaved(window: MainWindow, path: Path) -> None:
    """The refusal is inside a sentence, and another is said after it."""
    refusal = RegistryError(Message("%1 is not a regular file", "alpha (old)"))
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(registry, "save_projects", Mock(side_effect=refusal))
        window.set_project_hidden(path, True)


def _stopped(window: MainWindow, _path: Path) -> None:
    window.set_status_message(lambda: mainwindow.stopped_text(("alpha (old)", "b")))


@pytest.mark.parametrize("say", [_hidden, _hidden_unsaved, _stopped])
def test_a_message_on_screen_gets_and_loses_its_marks_with_the_language(
    opened, tmp_path, code, translations, say
) -> None:
    window = opened("en")
    path = tmp_path / "p0"
    say(window, path)
    # On another project's row: a hidden one's failure would take the message's place.
    window._report_failure(tmp_path / "p1", Message("%1 is not a regular file", PATH))
    row = window._rows[tmp_path / "p1"]
    english = (message_of(window), row._error.text())
    assert "alpha (old)" in english[0]
    assert not MARKS.search("".join(english))

    for _ in range(2):
        _speak(translations, code)
        QApplication.processEvents()
        said = message_of(window)
        name = "\N{FIRST STRONG ISOLATE}alpha (old)\N{POP DIRECTIONAL ISOLATE}"
        assert said.count("alpha (old)") == said.count(name) > 0
        assert f"\N{LEFT-TO-RIGHT ISOLATE}{PATH}" in row._error.text()

        _speak(translations, "en")
        QApplication.processEvents()
        assert (message_of(window), row._error.text()) == english


def test_the_log_panels_message_gets_and_loses_its_marks_with_the_language(
    qtbot, code, translations
) -> None:
    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("alpha (old)", LogSource())
    panel.find_box.setText("no such (line)")
    panel.find_next()
    english = panel.status.text()
    assert "no such (line)" in english

    _speak(translations, code)
    QApplication.processEvents()
    assert isolated("no such (line)") in panel.status.text()

    _speak(translations, "en")
    QApplication.processEvents()
    assert panel.status.text() == english


def test_the_start_counter_is_painted_after_the_port(opened, code) -> None:
    """At the far end of its cell: the left, where the language is read from the
    right. The port's own number must not run under it."""
    window = opened(code)
    for row in window._ordered_rows():
        row.update_from(replace(row._view, status=ProjectStatus.STOPPED))
        row._port.set_side_text()
        _, last = _ink(row._port)
        first, _ = _ink(row._port)
        row._port.set_side_text("42 / 60")
        painted, still_last = _ink(row._port)
        assert still_last == last
        assert painted < row._port.usage_reserve() <= first


def test_the_start_counters_line_up(opened, code, translations) -> None:
    """At the end they are read from, whatever their length."""
    window = opened("en")
    cell = window._ordered_rows()[0]._port
    cell.setText("")
    for side in (LEFT, RIGHT):
        starts = []
        for wording in ("בב", "בבבבבב"):
            cell.set_side_text(wording)
            first, last = _ink(cell)
            starts.append(first if side == LEFT else last)
        assert abs(starts[0] - starts[1]) <= 1, side
        _speak(translations, code)
        QApplication.processEvents()
        cell.setText("")


@pytest.mark.parametrize("percent", [100, 200])
@pytest.mark.parametrize("health_check", [False, True], ids=["", "health check"])
def test_no_button_moves_in_any_state(
    monkeypatch, opened, percent, health_check
) -> None:
    window = opened("he")
    window.set_text_scale(percent)
    assert_no_state_moves_a_button(window, monkeypatch, health_check=health_check)


# --- text on several lines ----------------------------------------------------


def _spaces_before(label: QLabel) -> list[int]:
    """How far from the right edge the ink of each line of `label` starts."""
    image = label.grab().toImage()
    ground = image.pixel(0, 0)
    spaces = []
    height = image.height() // round(image.height() / label.fontMetrics().lineSpacing())
    for top in range(0, image.height() - height + 1, height):
        inked = [
            x
            for x in range(image.width())
            if any(image.pixel(x, y) != ground for y in range(top, top + height))
        ]
        spaces.append(image.width() - 1 - inked[-1])
    return spaces


# One letter to start every line with, so that all of them start alike.
LINES = " ".join(["הזה"] * 20)


@pytest.mark.parametrize("times", [1, 2], ids=["100%", "200%"])
def test_every_line_of_a_wrapped_text_starts_at_the_right(
    qtbot, qapp, right_to_left, times
) -> None:
    """LWSM-1660. Qt drew each line but the last one space too far left, and cut
    the letter at the other end. Turned round after it was made, as a language
    change does, and back."""
    font = qapp.font()
    font.setPointSizeF(font.pointSizeF() * times)
    label = WrappedLabel(LINES)
    qtbot.addWidget(label)
    label.setFont(font)
    label.setLayoutDirection(RIGHT)
    for width in range(150 * times, 180 * times, 7):
        label.resize(width, label.heightForWidth(width))
        spaces = _spaces_before(label)
        assert len(spaces) > 2
        assert max(spaces) - min(spaces) <= 1, (width, spaces)

    # The mouse reaches what is behind it, whichever way it reads.
    through = Qt.WidgetAttribute.WA_TransparentForMouseEvents
    assert label.testAttribute(through)
    label.setLayoutDirection(LEFT)
    assert not label.testAttribute(through)
    assert label.textInteractionFlags() == QLabel().textInteractionFlags()


def test_a_text_that_can_be_copied_can_be_in_either_direction(qtbot) -> None:
    label = WrappedLabel(LINES, selectable=True)
    qtbot.addWidget(label)
    flags = label.textInteractionFlags()
    assert flags & Qt.TextInteractionFlag.TextSelectableByKeyboard
    for side in (RIGHT, LEFT):
        label.setLayoutDirection(side)
        assert label.textInteractionFlags() == flags
        assert not label.testAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)


def test_every_wrapped_label_is_drawn_whole() -> None:
    """A label made to wrap elsewhere goes round `WrappedLabel`, and is cut from
    right to left (LWSM-1660). The one other is a list."""
    found = []
    for source in sorted(Path(message.__file__).parent.glob("*.py")):
        if source.name == "controls.py":
            continue
        tree = ast.parse(source.read_text(encoding="utf-8"))
        for holder in ast.walk(tree):
            if not isinstance(holder, ast.ClassDef | ast.Module):
                continue
            for node in ast.walk(holder):
                if (
                    isinstance(node, ast.Call)
                    and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "setWordWrap"
                ):
                    held = getattr(holder, "name", source.name)
                    found.append(f"{held}: {ast.unparse(node)}")
    wraps = "self.setWordWrap(True)"
    assert found == [f"actionsdialog.py: {wraps}", f"_EntryList: {wraps}"]


def _ink(label: QLabel) -> tuple[int, int]:
    """The first and last columns of `label` that hold any of its text."""
    image = label.grab().toImage()
    ground = image.pixel(0, 0)
    columns = [
        x
        for x in range(image.width())
        if any(image.pixel(x, y) != ground for y in range(image.height()))
    ]
    return columns[0], columns[-1]


def test_a_cell_starts_at_the_side_the_row_is_read_from(
    opened, code, translations
) -> None:
    """Whatever letters it holds. By its own letters, an English name lay at the
    far end of its column, and the socket's path over the figures after it."""
    window = opened("en")
    for side in (LEFT, RIGHT):
        for row in window._ordered_rows():
            for cell in (row._name, row._port):
                first, last = _ink(cell)
                near = first if side == LEFT else cell.width() - 1 - last
                assert near <= 4, f"{cell.text()!r} is {near} px from its side"
        _speak(translations, code)
        QApplication.processEvents()


def test_a_long_socket_path_keeps_its_end(opened, code) -> None:
    window = opened(code)
    cell = window._ordered_rows()[2]._port
    seen = drawn(cell.text().split("\n")[0])
    assert seen.startswith("…")
    assert seen.endswith("app.sock")


def test_where_the_window_stands_is_not_mirrored(opened, code, translations) -> None:
    window = opened("en")
    window.setGeometry(120, 80, 1500, 700)
    QApplication.processEvents()
    before, corner = window.geometry(), window.pos()
    _speak(translations, code)
    QApplication.processEvents()
    assert window.geometry().topLeft() == before.topLeft()

    saved = []
    window._save_geometry = lambda rect, _big, _known: saved.append(rect)
    window.close()
    assert QPoint(saved[0].x, saved[0].y) == corner


# --- the keyboard -------------------------------------------------------------


def test_tab_goes_through_a_row_from_right_to_left(qtbot, opened, code) -> None:
    window = opened(code)
    window.activateWindow()
    row = window._ordered_rows()[0]
    row.setFocus(Qt.FocusReason.TabFocusReason)
    stops = [row.browser_box, row.start_button]
    places = []
    for stop in stops:
        qtbot.keyClick(QApplication.focusWidget() or window, Qt.Key.Key_Tab)
        assert QApplication.focusWidget() is stop
        places.append(_left_in(stop, window))
    assert places == sorted(places, reverse=True)


def test_what_has_the_focus_is_in_view_and_where_it_says_it_is(
    qtbot, opened, code
) -> None:
    """In a window too narrow for its rows, which then scroll sideways."""
    window = opened(code)
    window.set_text_scale(200)
    window.resize(700, 700)
    window.activateWindow()
    window._filter.setFocus(Qt.FocusReason.TabFocusReason)
    seen = set()
    for _ in range(30):
        focused = QApplication.focusWidget()
        assert focused is not None
        if focused in seen:
            break
        seen.add(focused)
        if isinstance(focused, (QPushButton, QComboBox)):
            shown_part = focused.visibleRegion().boundingRect()
            assert shown_part.width() >= min(focused.width(), 200), focused
            middle = focused.mapTo(window, shown_part.center())
            assert window.childAt(middle) is focused
        elif focused in window._rows.values():
            # Where it starts, at the right: the state and the name.
            assert not focused._state.visibleRegion().isEmpty()
        qtbot.keyClick(focused, Qt.Key.Key_Tab)
    assert len(seen) > 5


def test_an_arrow_key_moves_the_way_it_points(qtbot, translations, code) -> None:
    _speak(translations, code)
    box = QMessageBox()
    qtbot.addWidget(box)
    box.setText("?")
    yes = box.addButton(QMessageBox.StandardButton.Yes)
    no = box.addButton(QMessageBox.StandardButton.No)
    box.show()
    box.activateWindow()
    by_place = sorted((yes, no), key=lambda button: _left_in(button, box))
    by_place[1].setFocus()
    qtbot.keyClick(by_place[1], Qt.Key.Key_Left)
    assert box.focusWidget() is by_place[0]
    qtbot.keyClick(by_place[0], Qt.Key.Key_Right)
    assert box.focusWidget() is by_place[1]


# --- the dialogs and the log --------------------------------------------------


def _said(window: QWidget) -> list[str]:
    said = [window.windowTitle()]
    for widget in window.findChildren(QWidget):
        said += [widget.toolTip(), widget.accessibleName()]
        said.append(widget.accessibleDescription())
        if isinstance(widget, (QLabel, QAbstractButton, QLineEdit)):
            said.append(widget.text())
        if isinstance(widget, QPlainTextEdit):
            said.append(widget.toPlainText())
        if isinstance(widget, QListWidget):
            said += [widget.item(i).text() for i in range(widget.count())]
        if isinstance(widget, QComboBox):
            said += [widget.itemText(i) for i in range(widget.count())]
    return said


def _unclean(window: QWidget) -> list[str]:
    """Texts whose marks a cleaner took for a stranger's."""
    bad = re.compile("\N{REPLACEMENT CHARACTER}|" + r"\\u20(0[ef]|6[6-9])")
    return [text for text in _said(window) if bad.search(text)]


ACTIONS = (
    OpenFile("Notes (old)", "docs/readme.md"),
    OpenUrl("בדיקה", "http://localhost/a"),
    RunCommand("run!", ("./run.sh", "--x")),
    Broken("", Message("%1 is not a regular file", PATH)),
)


def test_no_text_holds_an_escaped_or_a_refused_mark(
    qtbot, tmp_path, opened, code, monkeypatch
) -> None:
    window = opened(code)
    path = tmp_path / "p0"
    window._report_failure(path, Message("%1 is not a regular file", PATH))
    window._report_failure(tmp_path / "gone", quoted(Message("%1; %2", PATH, "x")))
    window._log_panel.open_for("alpha (old)", LogSource())
    assert _unclean(window) == []
    assert MARKS.search(message_of(window))

    for make in DIALOGS.values():
        dialog = make(tmp_path)
        qtbot.addWidget(dialog)
        assert _unclean(dialog) == []
    dialog = ActionsDialog(tmp_path, "alpha (old)", ACTIONS)
    qtbot.addWidget(dialog)
    assert _unclean(dialog) == []

    asked = []

    def answer(box: QDialog) -> int:
        asked.append(box)
        assert _unclean(box) == []
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(mainwindow, "_answered", answer)
    window._confirm_dialog(
        path,
        PATH,
        ("bash", PATH),
        (("dev", "vite --port 5000"), (".npmrc", Message("%1 more", "x"))),
        5005,
        ("compose.yaml", ".env"),
    )
    window._confirm_command_dialog(path, ("python", "a b"))
    said = [box.view.toPlainText() for box in asked]
    assert left_to_right(PATH) in said[0]
    assert left_to_right(f"'bash' '{PATH}'") in said[0]
    assert left_to_right("vite --port 5000") in said[0]
    assert left_to_right("python 'a b'") in said[1]
    window._disclose_dialog(path, SimpleNamespace(cmdline="python -m x", exe=PATH))
    assert left_to_right("python -m x") in asked[2].view.toPlainText()
    member = SimpleNamespace(pid=7, started=1.7e9, exe=PATH, cmdline="שלום --x")
    window._confirm_tree_dialog(path, SimpleNamespace(members=(member,)), 0)
    table = asked[3].findChild(QTableWidget)
    assert table.item(0, 3).text() == left_to_right("שלום --x")
    window._confirm_stop_all_dialog(["alpha (old)"], ["beta"])
    window._ask_port("alpha (old)", "5000", "")
    assert len(asked) == 6
    # What is typed into it reads from the left.
    assert asked[-1].findChild(QLineEdit).layoutDirection() == LEFT


def test_what_a_program_reads_is_typed_from_the_left(
    qtbot, tmp_path, translations, code
) -> None:
    _speak(translations, code)
    form = ActionForm(tmp_path, None)
    start = StartCommandDialog(tmp_path, "a", ("python", "app.py"), None, None)
    none_found = StartCommandDialog(tmp_path, "a", (), None, None)
    port = PortLookupDialog(lookup=lambda _port: "")
    preferences = DIALOGS["preferences"](tmp_path)
    for dialog in (form, start, none_found, port, preferences):
        qtbot.addWidget(dialog)
        assert dialog.layoutDirection() == RIGHT
    for box in (
        *(form.file_edit, form.url_edit, form.command_edit),
        *(start.detected_edit, start.command_edit, port._port),
        *(preferences._roots, preferences._markers),
    ):
        assert box.layoutDirection() == LEFT, box
    # The app's own words, not a command.
    assert none_found.detected_edit.layoutDirection() == RIGHT
    assert form.label_edit.layoutDirection() == RIGHT


def test_the_output_is_read_from_the_left_in_a_mirrored_panel(opened, code) -> None:
    window = opened(code)
    panel = window._log_panel
    panel.open_for("alpha (old)", LogSource())
    QApplication.processEvents()
    assert panel.layoutDirection() == RIGHT
    assert panel.view.layoutDirection() == LEFT
    assert _left_in(panel.title, window) > _left_in(panel.close_button, window)


def test_a_questions_lines_start_at_the_right(qtbot, translations, code) -> None:
    _speak(translations, code)
    said = not_removed(Message("%1 is not a regular file", PATH))
    dialog = QuestionDialog(said)
    qtbot.addWidget(dialog)
    dialog.show()
    block = dialog.view.document().firstBlock()
    assert block.textDirection() == RIGHT
    line = block.layout().lineAt(0)
    ends = line.naturalTextRect().right()
    assert ends >= dialog.view.viewport().width() - 12


def test_an_action_is_shown_whole(qtbot, tmp_path, translations, code) -> None:
    """Qt left out the last line of an entry that holds marks: the font has none, and
    the one that lends them is taller."""
    _speak(translations, code)
    dialog = ActionsDialog(tmp_path, "alpha", ACTIONS)
    qtbot.addWidget(dialog)
    dialog.show()
    entries = dialog._list
    for place in range(entries.count()):
        item = entries.item(place)
        layout = QTextLayout(item.text(), entries.font())
        layout.beginLayout()
        heights = []
        while (line := layout.createLine()).isValid():
            line.setLineWidth(entries.viewport().width() - 6)
            heights.append(line.height())
        layout.endLayout()
        assert entries.visualItemRect(item).height() >= len(heights) * max(heights)


def test_names_the_user_chose_follow_the_language_where_they_stand_alone(
    right_to_left, qtbot
) -> None:
    """A browser in the picker, a custom action and a theme in a menu."""
    chrome = Browser("chrome.desktop", "Chrome (beta)!", ("chrome",))
    view = RowView(
        path=Path("/srv/a"),
        name="a",
        effective_port=5000,
        status=ProjectStatus.STOPPED,
        actions=store((OpenFile("Notes!", "notes.md"),)),
    )
    row = ProjectRow(view, THEMES["midnight"], None, (chrome,))
    qtbot.addWidget(row)
    message.read_right_to_left(False)
    row.retranslate()
    assert row.browser_box.itemText(1) == "Chrome (beta)!"
    assert [entry.text() for entry in row.custom_entries()] == ["Notes!"]
    message.read_right_to_left(True)
    row.retranslate()
    assert row.browser_box.itemText(1) == isolated("Chrome (beta)!")
    assert [entry.text() for entry in row.custom_entries()] == [isolated("Notes!")]
    assert mainwindow._menu_text("Dark & new!") == isolated("Dark && new!")


@pytest.mark.parametrize("say", [mainwindow.stopped_text, mainwindow.login_missed_text])
def test_a_list_of_names_is_read_in_order(right_to_left, say) -> None:
    """Each apart: together, English names would run from the left."""
    assert drawn(say(("one!", "two"))).count("one!") == 1
    assert say(("one!", "two")).count("\N{FIRST STRONG ISOLATE}") == 2


def test_an_imported_themes_name_follows_the_language(
    opened, code, translations
) -> None:
    """Listed once, at start, it kept the marks, or the lack of them, of then."""
    window = opened("en")
    listed = []
    window._list_own_themes = lambda: listed.append(QLocale().name())
    _speak(translations, code)
    QApplication.sendEvent(window, QEvent(QEvent.Type.LanguageChange))
    assert listed
