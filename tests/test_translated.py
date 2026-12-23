"""LWSM-1554: the app in a language that is not English.

The language is `pseudo_translation`'s, made from the source as each run starts.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path

import pytest
from PySide6.QtCore import QLocale, QPoint, QRect, Qt
from PySide6.QtWidgets import (
    QApplication,
    QDialog,
    QDialogButtonBox,
    QLabel,
    QMessageBox,
    QPushButton,
    QScrollArea,
    QStyleOptionButton,
    QWidget,
)

import pseudo_translation
from banner import message_of
from lwsm import language, logbuffer, registry
from lwsm.__main__ import _speak, build_window
from lwsm.actionsdialog import ActionForm, ActionsDialog
from lwsm.configfile import BoundedReasons, ConfigFileError, display_message
from lwsm.controls import SCREEN_SHARE, WrappingCheckBox
from lwsm.firstrun import FirstRunDialog
from lwsm.logbuffer import LogSource
from lwsm.logpanel import LogPanel
from lwsm.mainwindow import MainWindow
from lwsm.mergetask import Imported
from lwsm.message import Message, counted, shown
from lwsm.portlookup import PortLookupDialog
from lwsm.profile import ProfileExtras
from lwsm.registry import CHANGED, NEW, MergeResult, ProjectRecord, RegistryError
from lwsm.settings import default_settings_path
from lwsm.settings import load as load_settings
from lwsm.settingsdialog import SettingsDialog
from lwsm.startcommanddialog import StartCommandDialog
from lwsm.theme import THEMES
from lwsm.themedialog import QuestionDialog, not_removed
from lwsm.updatedialog import UpdateDialog
from window_fixtures import assert_no_state_moves_a_button, wait_for_first_poll

pytestmark = pytest.mark.gui


@pytest.fixture(scope="module")
def pseudo(tmp_path_factory) -> Path:
    return pseudo_translation.build(tmp_path_factory.mktemp("pseudo"))


@pytest.fixture
def translations(qapp, pseudo) -> Iterator[language.Translations]:
    """English again afterwards; `conftest` puts the number format back."""
    chosen = language.Translations(pseudo)
    yield chosen
    chosen.apply(language.ENGLISH)


@pytest.fixture
def opened(qtbot, tmp_path, monkeypatch, translations):
    """Open the main window on two projects, with `stored` as its language."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    controllers = []

    def open_in(stored: str) -> MainWindow:
        path = default_settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps({"schema_version": 1, "language": stored}), encoding="utf-8"
        )
        rows = []
        for name in ("alpha", "beta"):
            (tmp_path / name).mkdir()
            rows.append(
                {"path": str(tmp_path / name), "name": name, "port": 5000 + len(rows)}
            )
        projects = tmp_path / "projects.json"
        projects.write_text(
            json.dumps({"schema_version": 1, "projects": rows}), encoding="utf-8"
        )
        window, controller = build_window(projects, translations=translations)
        controllers.append(controller)
        qtbot.addWidget(window)
        with qtbot.waitExposed(window):
            window.show()
        wait_for_first_poll(qtbot, controller)
        return window

    yield open_in
    for controller in controllers:
        controller.stop()


def _settings(folder: Path) -> QWidget:
    return SettingsDialog(
        roots=[folder],
        poll_interval_ms=1000,
        log_max_mib=5,
        single_key_shortcuts=True,
        error_markers=("ERROR",),
        update_check=True,
        start_at_login=True,
        languages=("en", "de"),
    )


def _first_run(folder: Path) -> QWidget:
    record = ProjectRecord(path=folder, name="alpha", port=5000)
    return FirstRunDialog([record], [], units_unavailable=True)


def _update(_folder: Path) -> QWidget:
    from lwsm.update import Release

    offered = Release((0, 9, 1), "", None, None, 0)
    return UpdateDialog((0, 9, 0), offered, [], "/x.AppImage")


DIALOGS: dict[str, Callable[[Path], QWidget]] = {
    "preferences": _settings,
    "first run": _first_run,
    "start command": lambda folder: StartCommandDialog(
        folder, "alpha", ("python", "app.py"), None, None
    ),
    "actions": lambda folder: ActionsDialog(folder, "alpha", []),
    "one action": lambda folder: ActionForm(folder, None),
    "question": lambda _folder: QuestionDialog(not_removed("")),
    "update": _update,
    "port": lambda _folder: PortLookupDialog(lookup=lambda _port: ""),
}

# A theme's and a language's own name, and the buttons Qt translates.
NOT_OURS = (
    *(theme.label for theme in THEMES.values()),
    *("English", "Deutsch"),
    *("OK", "Abbrechen", "Speichern", "Schließen"),
)


def _at_text_size(app: QApplication, times: int) -> None:
    font = app.font()
    font.setPointSizeF(font.pointSizeF() * times)
    app.setFont(font)


@pytest.mark.parametrize("times", [1, 2], ids=["100%", "200%"])
@pytest.mark.parametrize("name", DIALOGS)
def test_a_dialog_is_translated_whole_and_holds_the_longer_text(
    qtbot, qapp, tmp_path, translations, name, times
) -> None:
    _at_text_size(qapp, times)
    translations.apply("de")
    dialog = DIALOGS[name](tmp_path)
    qtbot.addWidget(dialog)
    with qtbot.waitExposed(dialog):
        dialog.show()
    # The room it asks for. The stand-in screen is too narrow to give it all.
    dialog.resize(dialog.sizeHint())
    qapp.processEvents()

    data = (*NOT_OURS, str(tmp_path))
    assert pseudo_translation.unreached(dialog, data) == []
    assert pseudo_translation.cut(dialog) == []


def _in_view(area: QScrollArea, widget: QWidget) -> bool:
    """All of `widget` shows through `area`."""
    port = area.viewport()
    return port.rect().contains(QRect(widget.mapTo(port, QPoint(0, 0)), widget.size()))


def _shown_at(qtbot, app: QApplication, dialog: QWidget) -> None:
    qtbot.addWidget(dialog)
    with qtbot.waitExposed(dialog):
        dialog.show()
    dialog.activateWindow()
    qtbot.waitUntil(dialog.isActiveWindow)
    app.processEvents()


@pytest.mark.parametrize("times", [1, 1.5, 2], ids=["100%", "150%", "200%"])
@pytest.mark.parametrize("code", ["en", "de"])
@pytest.mark.parametrize("name", DIALOGS)
def test_a_dialog_opens_whole_on_a_narrow_screen(
    qtbot, qapp, tmp_path, translations, name, code, times
) -> None:
    """LWSM-1653: at the size it opens at, on the stand-in screen, 800 wide."""
    _at_text_size(qapp, times)
    translations.apply(code)
    dialog = DIALOGS[name](tmp_path)
    _shown_at(qtbot, qapp, dialog)

    assert dialog.screen().availableGeometry().width() == 800
    assert dialog.width() <= 800 and dialog.height() <= 800
    for kind in range(3 if isinstance(dialog, ActionForm) else 1):
        if isinstance(dialog, ActionForm):
            dialog.kind_box.setCurrentIndex(kind)
            qapp.processEvents()
        assert pseudo_translation.cut(dialog) == []
        for area in dialog.findChildren(QScrollArea):
            assert area.horizontalScrollBar().maximum() == 0
            # It scrolls only when the screen is full, and its bar stands beside it.
            if dialog.height() < 800 * SCREEN_SHARE:
                assert area.verticalScrollBar().maximum() == 0
            if dialog.width() < 800 * SCREEN_SHARE:
                assert area.viewport().width() >= area.widget().sizeHint().width()
            assert area.focusPolicy() == Qt.FocusPolicy.NoFocus, "a stop with no name"
            inside = area.widget()
            fields = [w for w in inside.findChildren(QWidget) if w.isVisible()]
            assert all(
                w.mapTo(inside, QPoint(w.width(), 0)).x() <= inside.width()
                for w in fields
            )
    for box in dialog.findChildren(QDialogButtonBox):
        assert box.height() == box.sizeHint().height()
    areas = dialog.findChildren(QScrollArea)
    for button in dialog.findChildren(QPushButton):
        if button.isVisible() and not any(a.isAncestorOf(button) for a in areas):
            corner = button.mapTo(dialog, QPoint(button.width(), button.height()))
            assert corner.x() <= dialog.width() and corner.y() <= dialog.height()


@pytest.mark.parametrize("back", [False, True], ids=["Tab", "Shift+Tab"])
@pytest.mark.parametrize("name", ["preferences", "start command", "one action"])
def test_tab_brings_each_control_of_a_form_into_view(
    qtbot, qapp, tmp_path, translations, name, back
) -> None:
    """From the buttons too, which stand outside what scrolls."""
    _at_text_size(qapp, 2)
    translations.apply("de")
    dialog = DIALOGS[name](tmp_path)
    _shown_at(qtbot, qapp, dialog)
    # Lower than the form, so that it scrolls, with room for its tallest box.
    dialog.resize(dialog.width(), min(420, dialog.height() - 100))
    qapp.processEvents()
    (area,) = dialog.findChildren(QScrollArea)
    assert area.verticalScrollBar().maximum() > 0

    reached = []
    first = qapp.focusWidget()
    while True:
        widget = qapp.focusWidget()
        assert widget is not None and widget is not area
        if area.isAncestorOf(widget):
            reached.append(widget)
            if back or len(reached) > 1:
                assert _in_view(area, widget), widget
        qtbot.keyClick(widget, Qt.Key.Key_Backtab if back else Qt.Key.Key_Tab)
        if qapp.focusWidget() is first:
            break
    assert len(reached) >= 2


def test_a_mnemonic_and_page_down_scroll_the_form(
    qtbot, qapp, tmp_path, translations
) -> None:
    _at_text_size(qapp, 2)
    translations.apply("en")
    dialog = _settings(tmp_path)
    assert isinstance(dialog, SettingsDialog)
    _shown_at(qtbot, qapp, dialog)
    (area,) = dialog.findChildren(QScrollArea)
    dialog.resize(640, 420)
    qapp.processEvents()

    qtbot.keyClick(dialog, Qt.Key.Key_E, Qt.KeyboardModifier.AltModifier)

    assert dialog._markers.hasFocus() and _in_view(area, dialog._markers)

    dialog._shortcuts.setFocus()
    area.verticalScrollBar().setValue(0)
    qtbot.keyClick(dialog._shortcuts, Qt.Key.Key_PageDown)
    assert area.verticalScrollBar().value() > 0


def _scrolled_away(app: QApplication, dialog: QDialog, field: QWidget) -> QScrollArea:
    """A low window, the focus in `field`, and the form at its far end."""
    dialog.resize(dialog.width(), min(420, dialog.height() - 100))
    field.setFocus()
    app.processEvents()
    (area,) = dialog.findChildren(QScrollArea)
    bar = area.verticalScrollBar()
    bar.setValue(bar.maximum())
    return area


def test_a_refusal_is_in_view_beside_what_it_is_about(
    qtbot, qapp, tmp_path, translations, monkeypatch
) -> None:
    """A message under a form that scrolls would be off the screen."""
    # Closing the changed Preferences afterwards asks, with nobody to answer.
    monkeypatch.setattr(QuestionDialog, "exec", lambda _: QDialog.DialogCode.Accepted)
    _at_text_size(qapp, 2)
    translations.apply("de")

    start = DIALOGS["start command"](tmp_path)
    assert isinstance(start, StartCommandDialog)
    _shown_at(qtbot, qapp, start)
    area = _scrolled_away(qapp, start, start.command_edit)
    start.try_accept()
    qapp.processEvents()
    assert _in_view(area, start.error_label) and _in_view(area, start.command_edit)
    assert pseudo_translation.cut(start) == []

    form = DIALOGS["one action"](tmp_path)
    assert isinstance(form, ActionForm)
    _shown_at(qtbot, qapp, form)
    area = _scrolled_away(qapp, form, form.label_edit)
    form.try_accept()
    qapp.processEvents()
    assert _in_view(area, form.label_edit)
    assert pseudo_translation.cut(form) == []

    preferences = _settings(tmp_path)
    assert isinstance(preferences, SettingsDialog)
    _shown_at(qtbot, qapp, preferences)
    preferences._markers.setPlainText("a\tb")
    preferences.accept()
    qapp.processEvents()
    assert _in_view(preferences._form, preferences._markers_problem)
    assert _in_view(preferences._form, preferences._markers)

    preferences._choose_directory = lambda: "/a\nb"
    area = _scrolled_away(qapp, preferences, preferences._add)
    preferences._add.click()
    qapp.processEvents()
    assert _in_view(area, preferences._roots_problem)


def test_a_window_grows_for_a_refusal_where_the_screen_has_room(
    qtbot, qapp, tmp_path
) -> None:
    _at_text_size(qapp, 2)
    form = ActionForm(tmp_path, None)
    _shown_at(qtbot, qapp, form)

    form.try_accept()
    qapp.processEvents()

    assert form.error_label.text()
    assert form._form.verticalScrollBar().maximum() == 0
    assert form._form.horizontalScrollBar().maximum() == 0


def test_the_last_letter_of_a_label_above_its_field_is_drawn(
    qtbot, qapp, tmp_path, translations
) -> None:
    """Seen in a picture: "Your command" had lost the end of its last letter."""
    _at_text_size(qapp, 2)
    dialog = DIALOGS["start command"](tmp_path)
    _shown_at(qtbot, qapp, dialog)
    label = next(w for w in dialog.findChildren(QLabel) if w.text() == "&Your command")
    drawn = label.grab().toImage()
    edge = {drawn.pixel(drawn.width() - 1, y) for y in range(drawn.height())}
    assert len(edge) == 1


def test_a_check_box_breaks_its_words_only_where_it_may(qtbot, qapp) -> None:
    box = WrappingCheckBox()
    qtbot.addWidget(box)
    words = "\U0001f4e6 Only && when /srv/sites/alpha is &running"
    box.setText(words)
    assert box.minimumSizeHint().width() < box.sizeHint().width()

    lines = box._wrapped(1).split("\n")

    assert lines[:3] == ["\U0001f4e6", "Only", "&&"]
    assert lines[-1] == "&running"
    assert "".join(lines).replace(" ", "") == words.replace(" ", "")
    # What is drawn, at the width it is given.
    box.resize(box.minimumSizeHint())
    option = QStyleOptionButton()
    box.initStyleOption(option)
    assert "\n" in option.text
    assert option.text == box._wrapped(box.width() - box._beside_the_words())
    # A line more than it needs would open every window too tall.
    assert box.heightForWidth(box.sizeHint().width()) == box.sizeHint().height()
    assert box.text() == words


@pytest.mark.parametrize("percent", [100, 200])
def test_the_window_opens_translated_whole_and_holds_the_longer_text(
    qtbot, tmp_path, opened, percent
) -> None:
    """From the language stored, through the entry point's own route."""
    window = opened("de")
    window.set_text_scale(percent)
    window.show_output(tmp_path / "alpha")
    # Room for the output panel at 200%, which the stand-in screen does not have.
    window.resize(1600, 1200)

    data = (*NOT_OURS, "alpha", "beta", str(tmp_path))
    assert pseudo_translation.unreached(window, data) == []
    qtbot.waitUntil(lambda: pseudo_translation.cut(window) == [])


@pytest.mark.parametrize("percent", [100, 200])
def test_a_row_holds_a_reason_longer_than_a_name_may_be(
    qtbot, tmp_path, opened, percent
) -> None:
    """LWSM-1650. In the longer language too, and with the longest value."""
    window = opened("de")
    window.set_text_scale(percent)
    window.resize(1600, 1200)
    path = tmp_path / "alpha"
    unit = f"app-{'long' * 60}@autostart.service"

    window._report_failure(
        path,
        display_message(
            Message(
                "the server runs inside %1, whose unit file, folder "
                "and command all lie outside this project, so it was left alone",
                unit,
            )
        ),
    )

    error = window._rows[path]._error
    assert error is not None
    assert pseudo_translation.without_translated(error.text()) == ""
    assert len(error.text()) > 200
    qtbot.waitUntil(lambda: pseudo_translation.cut(window) == [])


@pytest.fixture
def choose(monkeypatch):
    """Answer Preferences with a language, in the dialog itself."""

    def choose(window: MainWindow, code: str | None) -> None:
        def answer(dialog: SettingsDialog) -> int:
            box = dialog._language
            assert box is not None
            box.setCurrentIndex(box.findData(code or ""))
            return QDialog.DialogCode.Accepted

        monkeypatch.setattr(SettingsDialog, "exec", answer)
        window._settings_action.trigger()
        QApplication.processEvents()

    return choose


def test_a_language_chosen_in_preferences_redraws_what_is_open(
    qtbot, tmp_path, opened, choose
) -> None:
    """The window, its menus, an open port window, a row's reason and the message
    strip, with no restart; and back again."""
    window = opened("en")
    window._port_lookup_action.trigger()
    port = window._port_lookup
    assert isinstance(port, PortLookupDialog)
    refused = Message("%1 was refused", "alpha")
    window._report_failure(tmp_path / "alpha", refused)
    window._report_failure(tmp_path / "gone", refused)
    data = (*NOT_OURS, "alpha", "beta", str(tmp_path), "gone: ", "was refused")
    row = window._rows[tmp_path / "alpha"]
    assert row._error is not None

    choose(window, "de")

    assert load_settings(default_settings_path()).settings.language == "de"
    assert pseudo_translation.unreached(window, data) == []
    assert pseudo_translation.unreached(port, data) == []
    assert QLocale().toString(1000) == "1.000"
    # The box takes the digits the new language writes.
    assert port._port.locale() == port._port.validator().locale() == QLocale()

    choose(window, "en")

    assert "«" not in window._settings_action.text() + port.windowTitle()
    assert QLocale().toString(1000) == "1,000"


def test_a_message_on_screen_is_said_again_in_the_new_language(
    tmp_path, opened, translations
) -> None:
    said = Message("port %1 is not an integer %2-%3", "0", "1", "65535")
    window = opened("en")
    window._report_failure(tmp_path / "alpha", said)
    window._report_failure(tmp_path / "gone", said)
    row = window._rows[tmp_path / "alpha"]
    assert row._error is not None

    translations.apply("de")
    QApplication.processEvents()

    assert row._error.text() == shown(said) != said
    assert message_of(window) == shown(said)
    data = (*NOT_OURS, "alpha", "beta", str(tmp_path))
    assert pseudo_translation.unreached(window, data) == []

    window.set_status_message("already words")
    translations.apply("en")
    QApplication.processEvents()

    assert row._error.text() == said
    assert message_of(window) == "already words"


def _hide(window: MainWindow, path: Path, _monkeypatch) -> None:
    window.set_project_hidden(path, True)


def _unsaved(window: MainWindow, path: Path, monkeypatch) -> None:
    """The sentence of a refused save holds the one of the edit."""

    def refuse(*_args, **_kwargs):
        raise RegistryError(Message("%1 is not a regular file", "alpha"))

    monkeypatch.setattr(registry, "save_projects", refuse)
    window.set_project_hidden(path, True)


def _set_aside(window: MainWindow, path: Path, monkeypatch) -> None:
    monkeypatch.setattr(registry, "save_projects", lambda *_a, **_k: Path("alpha"))
    window.set_project_hidden(path, True)


def _rescanned(window: MainWindow, _path: Path, _monkeypatch) -> None:
    window._rescan_note = "alpha"
    records = window._controller.records()
    window._on_rescan_done(MergeResult(records, [], {NEW: 1, CHANGED: 2}))


def _first_saved(window: MainWindow, _path: Path, monkeypatch) -> None:
    monkeypatch.setattr(window, "is_first_run", lambda: True)
    monkeypatch.setattr(window, "_confirm_first_run", lambda records, _s: records[:1])
    window._on_rescan_done(MergeResult(window._controller.records(), [], {}))


def _imported(window: MainWindow, _path: Path, monkeypatch) -> None:
    def broken(*_args) -> str:
        raise TypeError("a bug")

    window._import_extras = (ProfileExtras(None, None, ()), True)
    monkeypatch.setattr(window, "_apply_profile_extras", broken)
    merged = MergeResult(window._controller.records(), [], {NEW: 1})
    window._on_import_done(Imported(merged, {}))


def _theme_unsaved(window: MainWindow, _path: Path, monkeypatch) -> None:
    def refuse(_theme: str) -> None:
        raise ConfigFileError(Message("%1 is not a regular file", "alpha"))

    monkeypatch.setattr(window, "_save_theme", refuse)
    window._switch_theme("parchment", "alpha")


def _restarted(window: MainWindow, path: Path, _monkeypatch) -> None:
    window._report_done(path, "restart")


@pytest.mark.parametrize(
    "say",
    [
        _hide,
        _unsaved,
        _set_aside,
        _rescanned,
        _first_saved,
        _imported,
        _theme_unsaved,
        _restarted,
    ],
)
def test_the_windows_own_message_is_said_again_in_the_new_language(
    tmp_path, opened, translations, monkeypatch, say
) -> None:
    """LWSM-1652. Each was a plain string by the time it was shown, such as
    "Listed 1 of 2 projects"; and back again."""
    window = opened("en")
    say(window, tmp_path / "alpha", monkeypatch)
    english = message_of(window)
    assert english

    translations.apply("de")
    QApplication.processEvents()

    left = pseudo_translation.without_translated(message_of(window))
    # Between two sentences, and a name on its own.
    assert left.replace("alpha", "").strip(" —") == "", message_of(window)

    translations.apply("en")
    QApplication.processEvents()
    assert message_of(window) == english


@pytest.mark.parametrize(
    "reason",
    [
        logbuffer.NO_JOURNAL,
        logbuffer.BAD_UNIT,
        logbuffer.JOURNAL_FAILED,
        logbuffer.JOURNAL_ENDED,
        logbuffer.NO_DOCKER,
        logbuffer.COMPOSE_ENDED,
        logbuffer.COMPOSE_FAILED,
        logbuffer.UNREADABLE,
    ],
)
def test_the_log_panels_failure_is_said_again_in_the_new_language(
    qtbot, translations, reason
) -> None:
    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("alpha", LogSource())
    panel._on_failed(reason, "7")
    english = panel.status.text()

    translations.apply("de")
    QApplication.processEvents()
    assert pseudo_translation.without_translated(panel.status.text()) == ""
    assert panel.view.accessibleDescription() == panel.status.text()

    translations.apply("en")
    QApplication.processEvents()
    assert panel.status.text() == english


def _wrapped_search(panel: LogPanel, *, backward: bool) -> None:
    for _ in range(2):
        panel._find(backward=backward)


@pytest.mark.parametrize(
    ("find", "act"),
    [
        ("", LogPanel.jump_to_last_error),
        ("", LogPanel.copy_last_error),
        ("nowhere", LogPanel.find_next),
        ("boom", LogPanel.find_next),
        ("boom", partial(_wrapped_search, backward=False)),
        ("boom", partial(_wrapped_search, backward=True)),
    ],
    ids=["jump", "copy", "no match", "found", "wrapped", "wrapped back"],
)
@pytest.mark.parametrize("line", ["ERROR boom", "boom"], ids=["error", "no error"])
def test_the_log_panels_last_find_is_said_again_in_the_new_language(
    qtbot, translations, find, act, line
) -> None:
    panel = LogPanel()
    qtbot.addWidget(panel)
    panel.open_for("alpha", LogSource(file=Path("/none")))
    panel._stop_feed()
    panel.append_lines([line])
    panel.find_box.setText(find)
    act(panel)
    english = panel.status.text()
    assert panel._notice in english

    translations.apply("de")
    QApplication.processEvents()
    assert pseudo_translation.without_translated(panel.status.text()).strip() == ""

    translations.apply("en")
    QApplication.processEvents()
    assert panel.status.text() == english


def test_the_update_windows_message_is_said_again_in_the_new_language(
    qtbot, tmp_path, translations
) -> None:
    dialog = _update(tmp_path)
    assert isinstance(dialog, UpdateDialog)
    qtbot.addWidget(dialog)
    dialog._on_installed(tmp_path)
    english = dialog._message.text()

    translations.apply("de")
    QApplication.processEvents()
    assert dialog._message.text() != english
    assert pseudo_translation.without_translated(dialog._message.text()) == ""


def test_a_new_language_waits_for_a_dialog_that_wants_an_answer(
    qtbot, tmp_path, opened
) -> None:
    """A profile's import can finish while another dialog is open. Its words
    would stay as they were, with Qt's own buttons and the window changed."""
    window = opened("en")
    english = window._settings_action.text()
    extras = ProfileExtras({"language": "de"}, None, ())
    question = QMessageBox(window)
    question.open()
    assert QApplication.activeModalWidget() is question

    assert window._apply_profile_extras is not None
    window._apply_profile_extras(extras, True, {})
    qtbot.wait(300)
    assert window._settings_action.text() == english
    assert load_settings(default_settings_path()).settings.language == "de"

    question.done(0)
    qtbot.waitUntil(lambda: window._settings_action.text() != english)


def test_preferences_offers_no_language_while_english_is_the_only_one(
    qtbot, tmp_path, opened, translations, monkeypatch
) -> None:
    """And OK there keeps the language another build stored."""
    monkeypatch.setattr(translations, "_directory", tmp_path / "none")
    seen = []

    def answer(dialog: SettingsDialog) -> int:
        seen.append(dialog._language)
        return QDialog.DialogCode.Accepted

    monkeypatch.setattr(SettingsDialog, "exec", answer)
    window = opened("de")
    window._settings_action.trigger()

    assert seen == [None]
    assert load_settings(default_settings_path()).settings.language == "de"


# --- the direction it is read in ----------------------------------------------


def test_the_layout_follows_the_direction_the_language_is_read_in(
    qapp, tmp_path
) -> None:
    """Urdu, because Qt has no translation of its own to take it from."""
    (tmp_path / "lwsm_ur.qm").touch()
    chosen = language.Translations(tmp_path)

    _speak(chosen, "ur")
    urdu = QApplication.layoutDirection()
    _speak(chosen, "en")

    assert urdu == Qt.LayoutDirection.RightToLeft
    assert QApplication.layoutDirection() == Qt.LayoutDirection.LeftToRight


# --- plural forms -------------------------------------------------------------


def _survivors(count: int) -> Message:
    return Message(
        counted(
            "Core",
            "%1: %2 process(es) survived the last stop and are still running: %3",
            None,
            count,
        ),
        "alpha",
        str(count),
        "9",
    )


@pytest.mark.parametrize(("count", "form"), [(1, "one"), (4, "many")])
def test_a_core_sentence_takes_the_plural_form_of_its_number(
    translations, count, form
) -> None:
    """Also after its values were cleaned, which makes a new `Message`."""
    message = _survivors(count)
    assert message == shown(message)
    assert message.startswith(f"alpha: {count} process(es)")

    translations.apply("de")

    assert shown(message).startswith(f"«{form}: ")
    assert shown(message.mapped(str.upper)).startswith(f"«{form}: ALPHA: ")


@pytest.mark.parametrize(("dropped", "form"), [(1, "one"), (3, "many")])
def test_the_tail_of_a_long_list_takes_the_plural_form_of_what_it_drops(
    translations, dropped, form
) -> None:
    """The number is known only once the list is done, after the tail was marked."""
    tail = counted("Core", "and %1 more problem(s), not shown", None, 0)
    bounded = BoundedReasons(1, tail)
    for _ in range(1 + dropped):
        bounded.note("one")

    said = bounded.close()[-1]

    assert said == f"and {dropped} more problem(s), not shown"
    translations.apply("de")
    assert shown(said).startswith(f"«{form}: ")
    assert f" {dropped} " in shown(said)


def test_a_size_past_what_qt_counts_in_still_has_a_plural_form(translations) -> None:
    """A 3 GB file: Qt takes a 32-bit number, and more raised `OverflowError`."""
    size = 3 * 10**9
    said = Message(
        counted("Core", "too large: %1 bytes, limit %2", None, size), size, 1024
    )
    translations.apply("de")
    assert shown(said).startswith("«many: ")
    assert " 3000000000 " in shown(said)


@pytest.mark.parametrize(("notices", "form"), [(2, "one"), (4, "many")])
def test_the_startup_summary_takes_the_plural_form_of_its_number(
    translations, notices, form
) -> None:
    said = [f"notice {n}" for n in range(notices)]
    assert MainWindow._notice_summary(said) == f"notice 0 (+{notices - 1} more)"

    translations.apply("de")

    summary = MainWindow._notice_summary(said)
    assert summary.startswith(f"«{form}: notice 0 ")
    assert f"(+{notices - 1} " in summary


@pytest.mark.parametrize("percent", [100, 150, 200])
@pytest.mark.parametrize("health_check", [False, True], ids=["", "health check"])
def test_no_button_moves_in_any_state_in_longer_words(
    monkeypatch, opened, percent, health_check
) -> None:
    """LWSM-1643 and LWSM-1659, where the state words differ more in width than
    the column's English floor allows for, and some take three lines."""
    window = opened("de")
    window.set_text_scale(percent)

    assert_no_state_moves_a_button(window, monkeypatch, health_check=health_check)


@pytest.mark.parametrize("percent", [100, 150, 200])
def test_the_log_panels_buttons_hold_their_words_in_a_narrow_window(
    qapp, opened, percent
) -> None:
    """LWSM-1660. The rows of buttons squeezed them, down to half their words.
    They stand in a column there, and in a row again where there is room."""
    window = opened("de")
    window.set_text_scale(percent)
    panel = window._log_panel
    panel.open_for("alpha", LogSource())

    def beside_each_other(*, width: int) -> bool:
        window.resize(width, 1000)
        for _ in range(10):
            qapp.processEvents()
        assert pseudo_translation.cut(panel) == []
        one, other = panel.jump_button, panel.errors_only
        return abs(one.geometry().center().y() - other.geometry().center().y()) <= 1

    assert beside_each_other(width=800) is (percent == 100)
    assert beside_each_other(width=1600)
    # A longer language, with no change of size.
    if percent == 150:
        panel.jump_button.setText(panel.jump_button.text() * 5)
        assert not beside_each_other(width=1600)
