"""The questions about an imported theme, and the dialog that asks them (LWSM-1630).

`QuestionDialog` also asks `MainWindow`'s questions whose text can be long: before a
launcher or a command runs (LWSM-1636), about a server it did not start, and those
that list projects.

UI layer — imports QtWidgets, so no core module may import it back
(`docs/standards/coding-overrides.md § O1`, enforced by `tests/test_layering.py`).

The functions turn facts into words; `QuestionDialog` shows them; `MainWindow`
decides when to ask and acts on the answer. The dialog never sets a colour: a
dialog cannot be themed apart from the app here (`docs/claude/traps.md`), so
`MainWindow._in_readable_theme` paints the whole app first.

Every string goes through the one context "QuestionDialog", repeated as a literal
because `pyside6-lupdate` skips a call whose context is not one. A `Message`'s is
"Core".
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

from PySide6.QtCore import (
    QT_TRANSLATE_NOOP,
    QCoreApplication,
    QLocale,
    QRect,
    Qt,
    QTextBoundaryFinder,
)
from PySide6.QtGui import QGuiApplication, QTextCursor, QTextOption
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QHBoxLayout,
    QPlainTextEdit,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from lwsm import message
from lwsm.configfile import display_text
from lwsm.contrast import Shortfall
from lwsm.controls import (
    SCREEN_SHARE,
    Application,
    WrappedLabel,
    act_once_on_enter,
)
from lwsm.mainwindow import MIN_TARGET_PX, _filled
from lwsm.message import Message
from lwsm.projectrow import state_word
from lwsm.theme import TOKEN_BY_STATE
from lwsm.themefile import Replaced, ThemeFile

# The opening width, in characters, and the most lines shown before the text
# scrolls. Counts, not pixels, so both follow the text size (`§ O7`).
WIDTH_CHARS = 60
MAX_LINES_SHOWN = 14
# With a longer word than this, lines break inside words: looking for a place
# between words held the window for a minute over a 1 MiB word (LWSM-1636).
MAX_WORD_CHARS = 5000
MAX_CHARS_MEASURED = 10 * WIDTH_CHARS * MAX_LINES_SHOWN


@dataclass(frozen=True)
class Question:
    """What `QuestionDialog` shows. The texts are plain text, never markup."""

    title: str
    heading: str
    lines: tuple[str, ...]
    accept: str | None  # the agreeing button, or None when there is nothing to do
    reject: str
    accept_is_default: bool = False


def token_words(token: str) -> str:
    """What a warning calls a colour: what the user sees painted in it."""
    for status, name in TOKEN_BY_STATE.items():
        if name == token:
            return _filled(
                QCoreApplication.translate("QuestionDialog", "the word “%1”"),
                state_word(status),
            )
    return {
        "window": QCoreApplication.translate("QuestionDialog", "the window background"),
        "base": QCoreApplication.translate(
            "QuestionDialog", "the background of menus, lists and text boxes"
        ),
        "alt_base": QCoreApplication.translate(
            "QuestionDialog", "the striped-row background"
        ),
        "text": QCoreApplication.translate("QuestionDialog", "ordinary text"),
        "muted_text": QCoreApplication.translate("QuestionDialog", "quiet text"),
        "accent": QCoreApplication.translate("QuestionDialog", "the highlight colour"),
        "accent_soft": QCoreApplication.translate(
            "QuestionDialog", "the soft highlight colour"
        ),
        "attention": QCoreApplication.translate("QuestionDialog", "attention text"),
        "border": QCoreApplication.translate("QuestionDialog", "the outline colour"),
    }[token]


def shortfall_line(shortfall: Shortfall) -> str:
    """One hard-to-read pair, as a sentence."""
    if shortfall.kind == "alike":
        line = _filled(
            QCoreApplication.translate("QuestionDialog", "%1 and %2 look too alike"),
            token_words(shortfall.first),
            token_words(shortfall.second),
        )
        return _sentence_case(line)
    first = {
        "text": token_words(shortfall.first),
        "selected": QCoreApplication.translate("QuestionDialog", "selected text"),
        "focus": QCoreApplication.translate("QuestionDialog", "the focus outline"),
        "outline": token_words(shortfall.first),
    }[shortfall.kind]
    line = _filled(
        QCoreApplication.translate(
            "QuestionDialog", "%1 on %2: %3 to 1, needs %4 to 1"
        ),
        first,
        token_words(shortfall.second),
        # Rounded down, so a near miss never reads as a pass.
        QLocale().toString(math.floor(shortfall.measured * 100) / 100, "f", 2),
        QLocale().toString(shortfall.needed, "g", 3),
    )
    return _sentence_case(line)


def _sentence_case(line: str) -> str:
    return line[:1].upper() + line[1:]


def _warnings(problems: Sequence[Shortfall], replaces: Replaced | None) -> list[str]:
    """What to know before taking a theme, a blank line between the parts."""
    lines: list[str] = []
    if replaces is not None:
        lines.append(
            _filled(
                QCoreApplication.translate(
                    "QuestionDialog", "It replaces the theme “%1” you already have."
                )
                if replaces.is_theme
                else QCoreApplication.translate(
                    "QuestionDialog",
                    "It replaces the file “%1” in the app's themes folder. That "
                    "file cannot be used as it is, and may be your only copy.",
                ),
                display_text(replaces.shown),
            )
        )
    if problems:
        if lines:
            lines.append("")
        lines.append(
            QCoreApplication.translate(
                "QuestionDialog", "Some of its colours are hard to read together:"
            )
        )
        lines.extend(shortfall_line(problem) for problem in problems)
        lines.append("")
        lines.append(
            QCoreApplication.translate(
                "QuestionDialog",
                "If you cannot read the window afterwards, press Ctrl+Shift+T. "
                "It brings Midnight back.",
            )
        )
    return lines


def import_question(
    theme: ThemeFile, problems: Sequence[Shortfall], replaces: Replaced | None
) -> Question:
    """Before importing a theme that replaces one, or is hard to read."""
    return Question(
        title=QCoreApplication.translate("QuestionDialog", "Import a theme"),
        heading=_filled(
            QCoreApplication.translate("QuestionDialog", "Import the theme “%1”?"),
            display_text(theme.name),
        ),
        lines=tuple(_warnings(problems, replaces)),
        accept=QCoreApplication.translate("QuestionDialog", "&Import"),
        reject=QCoreApplication.translate("QuestionDialog", "&Cancel"),
    )


def profile_question(
    title: str,
    text: str,
    theme: ThemeFile,
    problems: Sequence[Shortfall],
    replaces: Replaced | None,
) -> Question:
    """`text`, the question about a profile's preferences, when those bring
    `theme` with them (§ 4.13)."""
    brings = _filled(
        QCoreApplication.translate(
            "QuestionDialog", "They bring a theme of their own, “%1”."
        ),
        display_text(theme.name),
    )
    return Question(
        title=title,
        heading=text,
        lines=(brings, *_warnings(problems, replaces)),
        accept=QCoreApplication.translate("QuestionDialog", "&Yes"),
        reject=QCoreApplication.translate("QuestionDialog", "&No"),
    )


def _notice(title: str, heading: str, lines: Sequence[str]) -> Question:
    """Something to read, with only a way out. A line may be a `Message`."""
    return Question(
        title=title,
        heading=heading,
        lines=tuple(message.shown(line) for line in lines),
        accept=None,
        reject=QCoreApplication.translate("QuestionDialog", "&Close"),
    )


def refusal(reasons: Sequence[str]) -> Question:
    """A theme file that cannot be used, one problem to a line."""
    return _notice(
        QCoreApplication.translate("QuestionDialog", "Theme not imported"),
        QCoreApplication.translate(
            "QuestionDialog",
            "This file cannot be used as a theme. Nothing has changed.",
        ),
        reasons,
    )


def not_imported(reason: str) -> Question:
    """A theme that could not be kept."""
    return _notice(
        QCoreApplication.translate("QuestionDialog", "Theme not imported"),
        QCoreApplication.translate(
            "QuestionDialog", "The theme was not imported. Nothing has changed."
        ),
        (reason,),
    )


def not_saved(reason: str) -> Question:
    """A theme that could not be written to the user's file."""
    return _notice(
        QCoreApplication.translate("QuestionDialog", "Theme not saved"),
        QCoreApplication.translate(
            "QuestionDialog", "The theme was not saved to a file."
        ),
        (reason,),
    )


def not_removed(reason: str) -> Question:
    """A file that is still in the themes folder."""
    return _notice(
        QCoreApplication.translate("QuestionDialog", "Theme not removed"),
        QCoreApplication.translate("QuestionDialog", "Nothing was removed."),
        (reason,),
    )


def guide_not_opened(address: str) -> Question:
    """The guide, where no browser would open it. The address can be copied."""
    return _notice(
        QCoreApplication.translate("QuestionDialog", "How to make a theme"),
        QCoreApplication.translate(
            "QuestionDialog", "No browser opened. The guide is at this address:"
        ),
        (address,),
    )


def builtin_name_reason(name: str) -> Message:
    """A `Message`: it is logged in English, and an import that brings a language
    too draws it in that one."""
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "“%1” is the name of a theme that comes with the app. Give yours "
            "another name.",
        ),
        display_text(name),
    )


def remove_question(
    shown: str, reason: str, *, in_use: bool, only_copy: bool
) -> Question:
    """Before removing a theme, or a file that is not used because of `reason`.

    `only_copy` is `ThemeStore.may_be_only_copy`'s answer.
    """
    lines = []
    if reason:
        lines.append(message.shown(reason))
    if in_use:
        lines.append(
            QCoreApplication.translate(
                "QuestionDialog", "You are using it now. Midnight will be used instead."
            )
        )
    lines.append(
        QCoreApplication.translate(
            "QuestionDialog",
            "This file may be your only copy, so it goes to the desktop's bin, "
            "where you can get it back.",
        )
        if only_copy
        else QCoreApplication.translate(
            "QuestionDialog",
            "This deletes the app's own copy. A file you imported it from stays "
            "where it is.",
        )
    )
    return Question(
        title=QCoreApplication.translate("QuestionDialog", "Remove a theme"),
        heading=_filled(
            QCoreApplication.translate("QuestionDialog", "Remove “%1”?"),
            display_text(shown),
        ),
        lines=tuple(lines),
        accept=QCoreApplication.translate("QuestionDialog", "&Remove"),
        reject=QCoreApplication.translate("QuestionDialog", "&Cancel"),
    )


def _has_a_huge_word(text: str) -> bool:
    """Whether Qt has nowhere to break a line for `MAX_WORD_CHARS` characters.
    Asked of Qt: it keeps some words with a space between them together."""
    if len(text) <= MAX_WORD_CHARS:
        return False
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Line, text)
    last = 0
    while (place := finder.toNextBoundary()) != -1:
        if place - last > MAX_WORD_CHARS:
            return True
        last = place
    return False


class QuestionDialog(QDialog):
    """A heading, text that scrolls, and the buttons. Modal.

    Enter, from where the dialog opens, and Escape both choose the button that
    changes nothing. With `accept_is_default` Enter chooses the other.
    """

    def __init__(self, question: Question, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setModal(True)
        self.setWindowTitle(question.title)
        self.heading = WrappedLabel(question.heading, self)
        # PlainText: it holds a name a stranger may have chosen.
        self.heading.setTextFormat(Qt.TextFormat.PlainText)

        # A text box rather than a label: a long list scrolls, by keyboard too,
        # and can be copied.
        text = "\n".join(question.lines)
        self.view = QPlainTextEdit(self)
        # Before the text, which is laid out as it is set.
        if _has_a_huge_word(text):
            self.view.setWordWrapMode(QTextOption.WrapMode.WrapAnywhere)
        if self.isRightToLeft():
            # A plain text box never mirrors its own alignment.
            option = self.view.document().defaultTextOption()
            option.setAlignment(Qt.AlignmentFlag.AlignRight)
            self.view.document().setDefaultTextOption(option)
        self.view.setPlainText(text)
        self.view.setReadOnly(True)
        self.view.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByKeyboard
            | Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.view.setTabChangesFocus(True)
        # Wrapped, never scrolled sideways, as the log panel's text is.
        self.view.setLineWrapMode(QPlainTextEdit.LineWrapMode.WidgetWidth)
        self.view.setAccessibleName(
            QCoreApplication.translate("QuestionDialog", "Details")
        )

        # The buttons are always in view, so unread text must be said in words.
        # Its room is kept when it goes, or the text would grow and bring it back.
        self.more_label = WrappedLabel(
            QCoreApplication.translate(
                "QuestionDialog", "There is more below. Scroll down to read it."
            ),
            self,
        )
        policy = self.more_label.sizePolicy()
        policy.setRetainSizeWhenHidden(True)
        self.more_label.setSizePolicy(policy)
        bar = self.view.verticalScrollBar()
        # Queued: asking where the text ends lays lines out, which can change the
        # range and ask again from inside the question.
        queued = Qt.ConnectionType.QueuedConnection
        bar.rangeChanged.connect(self._say_whether_there_is_more, queued)
        bar.valueChanged.connect(self._say_whether_there_is_more, queued)
        self._say_whether_there_is_more()

        # In the order they are seen, which is the order Tab takes.
        buttons = QHBoxLayout()
        buttons.addStretch(1)
        self.accept_button: QPushButton | None = None
        if question.accept is not None:
            self.accept_button = self._button(question.accept)
            self.accept_button.clicked.connect(self.accept)
            buttons.addWidget(self.accept_button)
        self.reject_button = self._button(question.reject)
        self.reject_button.clicked.connect(self.reject)
        buttons.addWidget(self.reject_button)
        # Said outright: Qt's own default would be the first button added.
        if self.accept_button is not None and question.accept_is_default:
            self.accept_button.setDefault(True)
        else:
            self.reject_button.setDefault(True)

        layout = QVBoxLayout(self)
        layout.addWidget(self.heading)
        layout.addWidget(self.view, 1)
        layout.addWidget(self.more_label)
        layout.addLayout(buttons)
        self._open_at_a_readable_size(layout)

    def _say_whether_there_is_more(self) -> None:
        # By where the text ends: the scroll bar has a step left when the last
        # line is already in view.
        end = QTextCursor(self.view.document())
        end.movePosition(QTextCursor.MoveOperation.End)
        bottom = self.view.viewport().rect().bottom()
        self.more_label.setVisible(self.view.cursorRect(end).bottom() > bottom)

    def _button(self, text: str) -> QPushButton:
        button = QPushButton(text, self)
        button.setAccessibleName(text.replace("&", ""))
        button.setMinimumSize(MIN_TARGET_PX, MIN_TARGET_PX)
        return button

    def _open_at_a_readable_size(self, layout: QVBoxLayout) -> None:
        """Wide enough to read, tall enough for a short text, inside the screen."""
        metrics = self.view.fontMetrics()
        line = metrics.lineSpacing()
        width = metrics.averageCharWidth() * WIDTH_CHARS
        wanted = metrics.boundingRect(
            QRect(0, 0, width, 0),
            int(Qt.TextFlag.TextWordWrap),
            # More than the lines shown can hold: measuring a whole long text
            # would hold the window up.
            self.view.toPlainText()[:MAX_CHARS_MEASURED],
        ).height()
        shown = min(wanted, line * MAX_LINES_SHOWN) + 2 * line
        self.view.setMinimumHeight(min(shown, 3 * line))
        margins = layout.contentsMargins()
        outer = width + 2 * line + margins.left() + margins.right()
        height = layout.totalHeightForWidth(outer) - self.view.sizeHint().height()
        want = self.minimumSizeHint().expandedTo(self.size())
        want.setWidth(outer)
        want.setHeight(height + shown)
        screen = (self.parentWidget() or self).screen() or (
            QGuiApplication.primaryScreen()
        )
        if screen is not None:
            want = want.boundedTo(screen.availableGeometry().size() * SCREEN_SHARE)
        self.resize(want)


def discards_changes(parent: QWidget) -> bool:
    """Ask whether to leave `parent` without saving what was changed in it.

    Escape is one key, and it threw the changes away with no way back
    (LWSM-1637). Enter and Escape here both keep editing. Not asked at a
    logout, which would wait for the answer.
    """
    app = QApplication.instance()
    if isinstance(app, Application) and app.ending:
        return True
    dialog = QuestionDialog(
        Question(
            title=QCoreApplication.translate("QuestionDialog", "Unsaved changes"),
            heading=QCoreApplication.translate(
                "QuestionDialog", "Leave without saving?"
            ),
            lines=(
                QCoreApplication.translate(
                    "QuestionDialog", "What you changed in this window will be lost."
                ),
            ),
            accept=QCoreApplication.translate("QuestionDialog", "Discard changes"),
            reject=QCoreApplication.translate("QuestionDialog", "Keep editing"),
        ),
        parent,
    )
    act_once_on_enter(dialog)
    try:
        return dialog.exec() == QDialog.DialogCode.Accepted
    finally:
        dialog.deleteLater()


def leaves_without_asking(before: Sequence[object], now: Sequence[object]) -> bool:
    """Whether at most one field of a form differs: that one is typed again
    sooner than a question is answered. A list never is: many edits of it are
    still one field."""
    changed = [new for old, new in zip(before, now, strict=True) if old != new]
    return len(changed) <= 1 and not any(isinstance(new, tuple) for new in changed)
