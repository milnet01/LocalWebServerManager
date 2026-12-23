"""LWSM-1630 — the words of the theme questions, and the dialog that asks them.

When a question is asked, and what an answer does, is the window's and is in
`test_mainwindow.py`.
"""

from __future__ import annotations

import pytest
from PySide6.QtCore import QEvent, Qt
from PySide6.QtGui import QKeyEvent, QTextOption
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QWidget

from core_translator import in_capitals
from lwsm.contrast import Shortfall, shortfalls
from lwsm.mainwindow import MIN_TARGET_PX
from lwsm.message import Message
from lwsm.themedialog import (
    Question,
    QuestionDialog,
    builtin_name_reason,
    discards_changes,
    import_question,
    refusal,
    remove_question,
    shortfall_line,
    token_words,
)
from lwsm.themefile import TOKENS, Replaced
from theme_samples import fog, harbour, theme_of

pytestmark = pytest.mark.gui


def shown(qtbot, question: Question) -> QuestionDialog:
    dialog = QuestionDialog(question)
    qtbot.addWidget(dialog)
    dialog.show()
    with qtbot.waitActive(dialog):
        dialog.activateWindow()
    return dialog


def warning() -> Question:
    theme = theme_of(fog())
    return import_question(theme, shortfalls(theme.colours), replaces=None)


def test_a_held_enter_does_not_answer_whether_to_leave(qtbot, monkeypatch) -> None:
    """LWSM-1672 (19.3). Held on Cancel, it chose Keep editing by itself."""
    still_open: list[bool] = []

    def hold_enter(dialog: QDialog) -> int:
        dialog.show()
        for where in (dialog, *dialog.findChildren(QPushButton)):
            held = QKeyEvent(
                QEvent.Type.KeyPress,
                Qt.Key.Key_Return,
                Qt.KeyboardModifier.NoModifier,
                "\r",
                True,
            )
            QApplication.sendEvent(where, held)
        still_open.append(dialog.isVisible())
        return QDialog.DialogCode.Rejected

    monkeypatch.setattr(QDialog, "exec", hold_enter)
    window = QWidget()
    qtbot.addWidget(window)

    assert not discards_changes(window)
    assert still_open == [True]


def test_every_shortfall_has_a_line_of_its_own(qtbot) -> None:
    """INV-7. Dies on a capped list."""
    theme = theme_of(fog())
    found = shortfalls(theme.colours)
    dialog = shown(qtbot, warning())

    lines = dialog.view.toPlainText().split("\n")

    wanted = [shortfall_line(problem) for problem in found]
    assert len(set(wanted)) == len(found) > 50
    assert [line for line in lines if line in wanted] == wanted
    assert "Ctrl+Shift+T" in lines[-1] and "Midnight" in lines[-1]


@pytest.mark.parametrize(
    "key", [Qt.Key.Key_Return, Qt.Key.Key_Enter, Qt.Key.Key_Escape]
)
def test_enter_and_escape_choose_cancel(qtbot, key: Qt.Key) -> None:
    """INV-7. Dies on the first button added becoming the default. Pressed from
    where the dialog opens."""
    dialog = shown(qtbot, warning())
    answers: list[int] = []
    dialog.finished.connect(answers.append)
    assert dialog.reject_button.isDefault()
    assert dialog.accept_button is not None
    assert not dialog.accept_button.isDefault()

    qtbot.keyClick(QApplication.focusWidget(), key)

    assert answers == [QDialog.DialogCode.Rejected]


def test_import_is_reached_and_pressed_from_the_keyboard(qtbot) -> None:
    """The arrow keys scroll the text and Tab leaves it."""
    dialog = shown(qtbot, warning())
    assert QApplication.focusWidget() is dialog.view
    bar = dialog.view.verticalScrollBar()
    assert bar.maximum() > 0

    qtbot.keyClick(dialog.view, Qt.Key.Key_PageDown)
    assert bar.value() > 0
    qtbot.keyClick(dialog.view, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is dialog.accept_button
    qtbot.keyClick(dialog.accept_button, Qt.Key.Key_Tab)
    assert QApplication.focusWidget() is dialog.reject_button

    qtbot.keyClick(dialog.reject_button, Qt.Key.Key_Backtab)
    assert QApplication.focusWidget() is dialog.accept_button
    qtbot.keyClick(QApplication.focusWidget(), Qt.Key.Key_Space)
    assert dialog.result() == QDialog.DialogCode.Accepted


def test_a_refusal_offers_only_close(qtbot) -> None:
    dialog = shown(qtbot, refusal(["One thing.", builtin_name_reason("Midnight")]))

    assert dialog.accept_button is None
    buttons = dialog.findChildren(QPushButton)
    assert [button.accessibleName() for button in buttons] == ["Close"]
    lines = dialog.view.toPlainText().split("\n")
    assert lines[0] == "One thing."
    assert "“Midnight” is the name of a theme that comes with the app" in lines[1]


def test_every_control_is_named_and_large_enough(qtbot) -> None:
    dialog = shown(qtbot, warning())

    assert dialog.view.accessibleName()
    for button in dialog.findChildren(QPushButton):
        assert button.accessibleName() and "&" not in button.accessibleName()
        assert button.width() >= MIN_TARGET_PX
        assert button.height() >= MIN_TARGET_PX


def test_a_name_is_shown_as_text_and_never_as_markup(qtbot) -> None:
    theme = theme_of(harbour(name="<b>50% &%1</b>"))
    question = import_question(theme, (), replaces=Replaced(theme.name, True))
    dialog = shown(qtbot, question)

    assert dialog.heading.textFormat() is Qt.TextFormat.PlainText
    assert "“<b>50% &%1</b>”" in dialog.heading.text()
    assert "“<b>50% &%1</b>”" in dialog.view.toPlainText()
    assert "Ctrl+Shift+T" not in dialog.view.toPlainText()


def test_the_dialog_fits_the_screen_at_a_large_text_size(qtbot) -> None:
    """The user's own settings: large text and a magnifier. The buttons stay on
    screen and the text scrolls down, never sideways."""
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    before = app.font()
    large = app.font()
    large.setPointSizeF(before.pointSizeF() * 2)
    app.setFont(large)
    try:
        dialog = shown(qtbot, warning())
        screen = dialog.screen().availableGeometry()
        assert dialog.width() <= screen.width()
        assert dialog.height() <= screen.height()
        assert dialog.view.horizontalScrollBar().maximum() == 0
        assert dialog.view.height() >= 3 * dialog.view.fontMetrics().lineSpacing()
        for button in dialog.findChildren(QPushButton):
            assert dialog.rect().contains(button.geometry())
            assert button.width() >= button.sizeHint().width()
    finally:
        app.setFont(before)


def test_a_huge_word_is_broken_anywhere(qtbot) -> None:
    """LWSM-1636. Qt took a minute to lay out a 1 MiB word it could only break
    at its end, and a project's own files can hold one. Ordinary text still
    breaks between words."""

    def mode(text: str) -> QTextOption.WrapMode:
        question = Question("t", "h", ("ordinary words", text), None, "&Close")
        dialog = shown(qtbot, question)
        return dialog.view.wordWrapMode()

    assert mode("x" * 6000) is QTextOption.WrapMode.WrapAnywhere
    # Python splits at each of these; Qt breaks no line at either.
    assert mode("x\N{NO-BREAK SPACE}" * 3000) is QTextOption.WrapMode.WrapAnywhere
    assert mode(")x " * 2000) is QTextOption.WrapMode.WrapAnywhere
    assert mode("word " * 2000) is not QTextOption.WrapMode.WrapAnywhere


def test_a_short_text_does_not_say_there_is_more(qtbot) -> None:
    dialog = shown(qtbot, Question("t", "h", ("one line",), None, "&Close"))
    assert not dialog.more_label.isVisible()


def test_looking_for_more_never_asks_itself(qtbot, monkeypatch) -> None:
    """LWSM-1636. Lines are laid out as they come into view, which changes the
    scroll bar's range, which asked again from inside the question."""
    depth = deepest = calls = 0
    look = QuestionDialog._say_whether_there_is_more

    def watched(dialog: QuestionDialog) -> None:
        nonlocal depth, deepest, calls
        depth, calls = depth + 1, calls + 1
        deepest = max(deepest, depth)
        look(dialog)
        depth -= 1

    monkeypatch.setattr(QuestionDialog, "_say_whether_there_is_more", watched)
    lines = ("word " * 120,) * 300
    dialog = shown(qtbot, Question("t", "h", lines, None, "&Close"))
    bar = dialog.view.verticalScrollBar()
    for _ in range(20):
        bar.setValue(bar.value() + 1)
        QApplication.processEvents()

    assert calls > 20
    assert deepest == 1


def test_every_colour_has_words() -> None:
    words = [token_words(token) for token in TOKENS]

    assert len(set(words)) == len(TOKENS)
    assert not any("_" in word for word in words)


@pytest.mark.parametrize(
    ("shortfall", "line"),
    [
        (
            # 4.4999 rounded to two places would read as a pass.
            Shortfall("text", "muted_text", "window", 4.4999, 4.5),
            "Quiet text on the window background: 4.49 to 1, needs 4.5 to 1",
        ),
        (
            Shortfall("text", "state_running", "base", 1.0, 4.5),
            "The word “running” on the background of menus, lists and text boxes: "
            "1.00 to 1, needs 4.5 to 1",
        ),
        (
            Shortfall("selected", "base", "accent", 2.0, 4.5),
            "Selected text on the highlight colour: 2.00 to 1, needs 4.5 to 1",
        ),
        (
            Shortfall("focus", "accent", "alt_base", 2.5, 3.0),
            "The focus outline on the striped-row background: 2.50 to 1, needs 3 to 1",
        ),
        (
            Shortfall("outline", "border", "window", 2.5, 3.0),
            "The outline colour on the window background: 2.50 to 1, needs 3 to 1",
        ),
        (
            Shortfall("alike", "state_running", "state_starting", 1.0, 5.0),
            "The word “running” and the word “starting” look too alike",
        ),
        (
            Shortfall("alike", "state_running", "text", 0.0, 5.0),
            "The word “running” and ordinary text look too alike",
        ),
    ],
    ids=lambda value: value.kind if isinstance(value, Shortfall) else "",
)
def test_a_shortfall_is_a_plain_sentence(shortfall: Shortfall, line: str) -> None:
    assert shortfall_line(shortfall) == line


def test_removing_says_what_is_deleted_and_what_is_not() -> None:
    question = remove_question("Harbour", "", in_use=True, only_copy=False)

    assert question.heading == "Remove “Harbour”?"
    said = " ".join(question.lines)
    assert "Midnight will be used instead" in said
    assert "stays where it is" in said
    assert question.accept is not None and question.reject == "&Cancel"


def test_removing_what_may_be_the_only_copy_says_it_goes_to_the_bin() -> None:
    question = remove_question("a.json", "Why.", in_use=False, only_copy=True)

    said = " ".join(question.lines)
    assert "may be your only copy" in said and "bin" in said
    assert "deletes" not in said and "stays where it is" not in said


# --- LWSM-1478: what the window shows is translated -------------------------


def test_why_a_theme_is_refused_is_translated() -> None:
    reason = Message("The colour “%1” is missing.", "text")

    with in_capitals():
        refused = refusal([reason, "/srv/plain"])
        removing = remove_question("a.json", reason, in_use=False, only_copy=True)

    assert refused.lines == ("THE COLOUR “text” IS MISSING.", "/srv/plain")
    assert removing.lines[0] == "THE COLOUR “text” IS MISSING."
