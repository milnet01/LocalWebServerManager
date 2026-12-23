"""LWSM-1554: the app in a language that is not English.

The language is `pseudo_translation`'s, made from the source as each run starts.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QLocale, Qt
from PySide6.QtWidgets import QApplication, QDialog, QWidget

import pseudo_translation
from banner import message_of
from lwsm import language
from lwsm.__main__ import _speak, build_window
from lwsm.actionsdialog import ActionForm, ActionsDialog
from lwsm.configfile import BoundedReasons, display_message
from lwsm.firstrun import FirstRunDialog
from lwsm.mainwindow import MainWindow
from lwsm.message import Message, counted, shown
from lwsm.portlookup import PortLookupDialog
from lwsm.registry import ProjectRecord
from lwsm.settings import default_settings_path
from lwsm.settings import load as load_settings
from lwsm.settingsdialog import SettingsDialog
from lwsm.startcommanddialog import StartCommandDialog
from lwsm.theme import THEMES
from lwsm.themedialog import QuestionDialog, not_removed
from lwsm.updatedialog import UpdateDialog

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
