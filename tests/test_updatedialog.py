"""LWSM-1548 — the update window. INV-13 and INV-14 of
`docs/specs/LWSM-1548-appimage-self-update.md`, and its buttons.
"""

from __future__ import annotations

import ast
import base64
from pathlib import Path

import pytest
from PySide6.QtCore import (
    QEvent,
    QLocale,
    QObject,
    QPoint,
    QSize,
    Qt,
    QUrl,
    Signal,
)
from PySide6.QtGui import QDesktopServices, QImage, QTextDocument
from PySide6.QtWidgets import QAbstractButton, QApplication, QPushButton, QWidget

from lwsm import mainwindow, update_fetch, updatedialog
from lwsm.update import Release
from lwsm.updatedialog import ReleaseNotes, UpdateDialog

pytestmark = pytest.mark.gui

HOSTILE_NOTES = (
    "See [the page](https://example.invalid/page).\n\n"
    "![x](file:///etc/hostname)\n\n"
    "Some <b>raw</b> text."
)


class FakeInstaller(QObject):
    progress = Signal(int, int)
    downloaded = Signal()
    installed = Signal(object)
    failed = Signal(str, str)

    def __init__(self) -> None:
        super().__init__()
        self.started = 0
        self.cancelled = 0

    def start(self) -> None:
        self.started += 1

    def cancel(self) -> None:
        self.cancelled += 1
        self.failed.emit(update_fetch.INSTALL_INCOMPLETE, update_fetch.CANCELLED)


def _release(version=(0, 7, 0), body: str = HOSTILE_NOTES) -> Release:
    url = "https://github.invalid/a.AppImage"
    return Release(version, body, url, url + ".sig", 100)


@pytest.fixture
def made() -> list[FakeInstaller]:
    return []


@pytest.fixture
def dialog(qtbot, made: list[FakeInstaller]) -> UpdateDialog:
    def make(release, path, owner) -> FakeInstaller:
        installer = FakeInstaller()
        made.append(installer)
        return installer

    offered = _release()
    window = UpdateDialog(
        (0, 5, 1),
        offered,
        [offered, _release((0, 6, 0), "Older notes.")],
        "/apps/lwsm.AppImage",
        make_installer=make,  # type: ignore[arg-type]
    )
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    return window


# INV-13


def test_the_notes_load_nothing_open_nothing_and_render_no_html(
    dialog: UpdateDialog, monkeypatch, qtbot
) -> None:
    opened: list[QUrl] = []
    monkeypatch.setattr(QDesktopServices, "openUrl", lambda url: opened.append(url))
    notes = dialog._notes

    text = notes.document().toPlainText()
    assert "<b>raw</b>" in text
    assert "Version 0.7.0" in text and "Version 0.6.0" in text
    assert text.index("Version 0.7.0") < text.index("Version 0.6.0")
    style = QTextDocument.ResourceType.StyleSheetResource
    assert notes.loadResource(style, QUrl("file:///etc/hostname")) is None
    assert notes.openLinks() is False
    assert notes.openExternalLinks() is False

    # Activate the link the way a user would: find it and click it.
    cursor = notes.document().find("the page")
    rect = notes.cursorRect(cursor)
    qtbot.mouseClick(
        notes.viewport(), Qt.MouseButton.LeftButton, pos=rect.center() - QPoint(2, 0)
    )
    assert opened == []
    assert notes.source() == QUrl()


@pytest.mark.parametrize("where", ["path", "file", "data", "web", "missing"])
def test_the_notes_draw_no_picture(qtbot, tmp_path, where: str) -> None:
    """LWSM-1656. Qt loads a picture by itself when `loadResource` gives it
    nothing, and draws an icon where it finds none, so this looks at what is
    drawn. The notes hold the picture alone: any drawing at all is it."""
    picture = tmp_path / "red.png"
    red = QImage(40, 40, QImage.Format.Format_RGB32)
    red.fill(0xFFFF0000)
    assert red.save(str(picture))
    encoded = base64.b64encode(picture.read_bytes()).decode()
    address = {
        "path": str(picture),
        "file": picture.as_uri(),
        "data": f"data:image/png;base64,{encoded}",
        "web": "https://example.invalid/red.png",
        "missing": str(tmp_path / "none.png"),
    }[where]
    notes = ReleaseNotes()
    qtbot.addWidget(notes)
    notes.resize(300, 200)
    notes.show()
    qtbot.waitExposed(notes)
    blank = notes.viewport().grab().toImage()

    notes.set_notes(f"![x]({address})")

    html = notes.document().toHtml()
    assert "<img" in html, "the picture is not in the notes, so this proves nothing"
    assert notes.viewport().grab().toImage() == blank


# LWSM-1553


def _notes_text(qtbot, notes: list[Release], **kwargs) -> str:
    window = UpdateDialog((0, 5, 1), notes[0], notes, "/a", **kwargs)
    qtbot.addWidget(window)
    return window._notes.document().toPlainText()


def test_a_release_with_no_notes_says_so(qtbot) -> None:
    text = _notes_text(qtbot, [_release(), _release((0, 6, 0), " \n")])
    assert text.count("No notes were published for this version.") == 1
    assert text.index("Version 0.6.0") < text.index("No notes were published")


def test_versions_missing_from_the_list_are_named(qtbot) -> None:
    notes = [_release(), _release((0, 6, 0), "Older notes.")]
    assert "not listed" not in _notes_text(qtbot, notes)

    text = _notes_text(qtbot, notes, notes_complete=False)
    assert (
        "Versions after 0.5.1 and before 0.6.0 are not listed here. Their notes "
        "are on the app's releases page on GitHub."
    ) in text
    assert text.index("Older notes.") < text.index("not listed")


# INV-14


def test_the_window_is_non_modal_named_and_has_no_default(dialog: UpdateDialog) -> None:
    assert dialog.isModal() is False
    for button in dialog.findChildren(QAbstractButton):
        assert button.accessibleName(), button.text()
    assert dialog._notes.accessibleName()
    assert not [b.text() for b in dialog.findChildren(QPushButton) if b.isDefault()]


def test_enter_installs_nothing(dialog: UpdateDialog, qtbot, made) -> None:
    qtbot.keyClick(dialog, Qt.Key.Key_Return)
    assert made == []


def test_the_window_is_never_opened_with_exec() -> None:
    """The window itself, and the method of the main window that opens it."""

    def tree(module) -> ast.Module:
        return ast.parse(Path(module.__file__).read_text(encoding="utf-8"))

    (opener,) = [
        node
        for node in ast.walk(tree(mainwindow))
        if isinstance(node, ast.FunctionDef) and node.name == "open_update_window"
    ]
    calls = [
        node
        for part in (tree(updatedialog), opener)
        for node in ast.walk(part)
        if isinstance(node, ast.Attribute) and node.attr == "exec"
    ]
    assert calls == []


# The buttons


def test_update_now_starts_one_install_and_shows_cancel(
    dialog: UpdateDialog, qtbot, made
) -> None:
    qtbot.mouseClick(dialog._update, Qt.MouseButton.LeftButton)

    assert [i.started for i in made] == [1]
    assert dialog._cancel.isVisible()
    assert dialog._progress.isVisible()
    assert not dialog._update.isVisible()
    assert dialog._progress.maximum() == 100


@pytest.mark.parametrize(
    ("kind", "detail", "words"),
    [
        (update_fetch.INSTALL_INCOMPLETE, "unreachable", "didn't finish"),
        (update_fetch.INSTALL_UNVERIFIED, "", "couldn't be proved"),
        (update_fetch.INSTALL_UNWRITABLE, "/opt/apps", "replace itself in /opt/apps"),
        (update_fetch.INSTALL_WRITE_FAILED, "No space left", "No space left"),
    ],
)
def test_a_failure_is_said_and_the_buttons_return(
    dialog: UpdateDialog, qtbot, made, spoken, kind, detail, words
) -> None:
    qtbot.mouseClick(dialog._update, Qt.MouseButton.LeftButton)
    made[0].failed.emit(kind, detail)

    assert words in dialog._message.text()
    assert dialog._message.isVisible()
    # Focus goes to a button, so the label alone told a screen reader nothing
    # (LWSM-1637).
    assert spoken == [dialog._message.text()]
    assert dialog._update.isVisible()
    assert not dialog._cancel.isVisible()


def test_the_progress_is_counted_in_the_new_languages_digits(dialog, made) -> None:
    """LWSM-1672. A control keeps the number format it was made with."""
    dialog._update.click()
    made[0].progress.emit(50, 100)
    before = QLocale()
    assert dialog._progress.text() == before.toString(50) + "%", "precondition"
    QLocale.setDefault(QLocale(QLocale.Language.Arabic, QLocale.Country.Egypt))
    try:
        QApplication.sendEvent(dialog, QEvent(QEvent.Type.LanguageChange))
        assert QLocale().toString(50) in dialog._progress.text()
    finally:
        QLocale.setDefault(before)


def test_cancel_stops_the_download(dialog: UpdateDialog, qtbot, made) -> None:
    qtbot.mouseClick(dialog._update, Qt.MouseButton.LeftButton)
    qtbot.mouseClick(dialog._cancel, Qt.MouseButton.LeftButton)

    assert made[0].cancelled == 1
    assert "didn't finish" in dialog._message.text()


def test_closing_mid_download_cancels_it(dialog: UpdateDialog, qtbot, made) -> None:
    qtbot.mouseClick(dialog._update, Qt.MouseButton.LeftButton)
    dialog.close()

    assert made[0].cancelled == 1


def test_skip_names_the_offered_version(dialog: UpdateDialog, qtbot) -> None:
    with qtbot.waitSignal(dialog.skip_requested) as blocker:
        qtbot.mouseClick(dialog._skip, Qt.MouseButton.LeftButton)
    assert blocker.args == [(0, 7, 0)]
    assert not dialog.isVisible()


def test_a_finished_install_is_passed_on(dialog: UpdateDialog, qtbot, made) -> None:
    qtbot.mouseClick(dialog._update, Qt.MouseButton.LeftButton)
    with qtbot.waitSignal(dialog.installed) as blocker:
        made[0].installed.emit(Path("/apps/lwsm.AppImage"))
    assert blocker.args == [Path("/apps/lwsm.AppImage")]
    # The window goes on until the relaunch waits; there is nothing to cancel.
    assert "about to reopen" in dialog._message.text()
    assert dialog._message.isVisible()
    assert not dialog._cancel.isVisible()


def test_cancel_goes_once_the_install_begins(
    dialog: UpdateDialog, qtbot, made, spoken
) -> None:
    """LWSM-1672. It stayed, focused, and stopped nothing: the app was replaced and
    reopened though the user had pressed it."""
    qtbot.mouseClick(dialog._update, Qt.MouseButton.LeftButton)
    made[0].downloaded.emit()

    assert not dialog._cancel.isVisible()
    assert dialog._progress.isVisible() and dialog._progress.maximum() == 0
    assert dialog._message.text() == "Installing the update. The app then reopens."
    assert spoken == [dialog._message.text()]

    made[0].failed.emit(update_fetch.INSTALL_WRITE_FAILED, "disk full")
    assert dialog._update.isVisible() and not dialog._progress.isVisible()


# --- LWSM-1582: opening size and place, and the size remembered --------------


def _parented(
    qtbot, size: tuple[int, int] | None = None
) -> tuple[UpdateDialog, QWidget]:
    """An update window over a shown 700x500 main window.

    The main window is returned too: held by nothing else, Python frees it and
    Qt deletes the dialog with it.
    """
    main = QWidget()
    qtbot.addWidget(main)
    main.resize(700, 500)
    main.show()
    qtbot.waitExposed(main)
    offered = _release()
    window = UpdateDialog((0, 5, 1), offered, [offered], "/a", parent=main, size=size)
    return window, main


def _centre_offset(window: UpdateDialog, main: QWidget) -> QPoint:
    return window.frameGeometry().center() - main.frameGeometry().center()


def test_it_opens_large_and_centred_on_the_main_window_each_time(qtbot) -> None:
    """The user, 2026-11-18: nearly the main window's width and a little under
    half its height, centred on it. Centring is Qt's on X11 and KWin's on
    Wayland (measured on a private KWin, 2026-11-18), and both centre the size
    the window has when shown — so a size applied after `show()` dies here."""
    window, main = _parented(qtbot)
    window.show()
    qtbot.waitExposed(window)

    assert window.size() == QSize(630, 225)
    assert _centre_offset(window, main).manhattanLength() <= 2

    window.close()
    main.move(60, 40)
    window.show()
    qtbot.waitExposed(window)
    assert _centre_offset(window, main).manhattanLength() <= 2, (
        "not re-centred on reopening"
    )


@pytest.mark.parametrize(
    ("remembered", "expected"),
    [((500, 300), QSize(500, 300)), ((1, 1), None), ((32767, 32767), "screen")],
    ids=["remembered", "below-minimum", "beyond-screen"],
)
def test_a_remembered_size_wins_within_the_screen_and_the_minimum(
    qtbot, remembered, expected
) -> None:
    window, main = _parented(qtbot, size=remembered)
    if expected is None:
        expected = window.minimumSizeHint()
    elif expected == "screen":
        expected = main.screen().availableGeometry().size()
    assert window.size() == expected


def test_only_a_size_the_user_changed_is_handed_on(qtbot) -> None:
    """Unchanged, nothing is stored, so the default keeps following the main
    window. Changed, the new size goes out once, on closing."""
    window, _main = _parented(qtbot)
    sizes: list[object] = []
    window.resized.connect(sizes.append)
    window.show()
    qtbot.waitExposed(window)

    window.close()
    assert sizes == []

    window.show()
    window.resize(640, 400)
    window.close()
    window.show()
    window.close()
    assert sizes == [(640, 400)]
