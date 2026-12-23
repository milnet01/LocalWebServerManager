"""LWSM-1554: which translation is loaded, and that it is."""

from __future__ import annotations

import subprocess
from collections.abc import Iterator
from pathlib import Path

import pytest
from PySide6.QtCore import QCoreApplication, QEvent, QLocale, QObject

from lwsm import language

TS = """<?xml version="1.0" encoding="utf-8"?>
<!DOCTYPE TS>
<TS version="2.1" language="{code}">
<context><name>Core</name>
<message><source>port %1 is free</source><translation>{text}</translation></message>
</context></TS>
"""


@pytest.fixture(scope="module")
def translations(tmp_path_factory) -> Path:
    """German and Brazilian Portuguese, built as the app's own are."""
    folder = tmp_path_factory.mktemp("translations")
    for code, text in (("de", "Port %1 ist frei"), ("pt_BR", "a porta %1 livre")):
        source = folder / f"lwsm_{code}.ts"
        source.write_text(TS.format(code=code, text=text), encoding="utf-8")
        subprocess.run(
            ["pyside6-lrelease", str(source), "-qm", str(source.with_suffix(".qm"))],
            check=True,
            capture_output=True,
        )
    return folder


@pytest.fixture
def speaking(qapp, translations) -> Iterator[language.Translations]:
    """Put back to English, whatever the test chose."""
    before = QLocale()
    chosen = language.Translations(translations)
    yield chosen
    chosen.apply(language.ENGLISH)
    QLocale.setDefault(before)


def _drawn() -> str:
    return QCoreApplication.translate("Core", "port %1 is free")


@pytest.mark.parametrize(
    ("wanted", "expected"),
    [
        pytest.param(["de-DE", "de"], "de", id="its language"),
        pytest.param(["en-ZA", "en", "de"], "en", id="English before German"),
        pytest.param(["nl", "de"], "de", id="the second choice"),
        pytest.param(["fi"], "en", id="none offered"),
        pytest.param([], "en", id="none wanted"),
        pytest.param(["pt-BR"], "pt_BR", id="its country"),
        pytest.param(["pt-PT"], "pt_BR", id="another country"),
        pytest.param(["zh-CN"], "zh_CN", id="simplified"),
        pytest.param(["zh-TW"], "en", id="traditional is not simplified"),
    ],
)
def test_the_system_s_languages_choose_the_nearest_offered(wanted, expected) -> None:
    offered = ("en", "de", "pt_BR", "zh_CN")
    assert language.best_match(wanted, offered) == expected


def test_a_chosen_language_is_loaded_and_taken_back(speaking) -> None:
    assert speaking.available() == ("en", "de", "pt_BR")

    assert speaking.apply("de") == "de"
    assert _drawn() == "Port %1 ist frei"
    assert QLocale().language() == QLocale.Language.German

    assert speaking.apply("pt_BR") == "pt_BR"
    assert _drawn() == "a porta %1 livre"

    assert speaking.apply("en") == "en"
    assert _drawn() == "port %1 is free"


def test_qt_s_own_sentences_come_with_it(speaking) -> None:
    """A message box's Cancel is Qt's sentence, not this app's."""
    speaking.apply("de")

    assert QCoreApplication.translate("QPlatformTheme", "Cancel") == "Abbrechen"


def test_a_language_with_no_translation_reads_as_english(speaking) -> None:
    speaking.apply("de")

    assert speaking.apply("xx") == "en"
    assert _drawn() == "port %1 is free"


def test_following_the_system_uses_its_languages(speaking, monkeypatch) -> None:
    class System(QLocale):
        def uiLanguages(self, *args) -> list[str]:
            return ["de-DE", "de"]

    monkeypatch.setattr(
        language.QLocale, "system", staticmethod(lambda: System("de_DE"))
    )

    assert speaking.apply(None) == "de"
    assert _drawn() == "Port %1 ist frei"


def test_a_file_that_is_no_language_is_not_offered(tmp_path) -> None:
    for name in ("lwsm_de.qm", "lwsm_..%2F.qm", "lwsm_DE.qm", "other_fr.qm"):
        (tmp_path / name).touch()

    assert language.available(tmp_path) == ("en", "de")
    assert language.available(tmp_path / "missing") == ("en",)


def test_a_language_is_named_as_its_readers_write_it() -> None:
    names = [language.own_name(code) for code in ("en", "de", "es", "pt_BR")]
    assert names == ["English", "Deutsch", "español", "português (Brasil)"]


def test_windows_are_told_when_only_the_numbers_change(speaking, monkeypatch) -> None:
    """A German system and a chosen English both read as English here, and write
    1.000 and 1,000. No translator changes, so Qt itself says nothing."""

    class Listener(QObject):
        numbers: list[str]

        def eventFilter(self, _watched, event) -> bool:
            if event.type() == QEvent.Type.LanguageChange:
                self.numbers.append(QLocale().toString(1000))
            return False

    app = QCoreApplication.instance()
    assert app is not None
    only_english = language.Translations(Path("/nowhere"))
    monkeypatch.setattr(QLocale, "system", lambda: QLocale("de_DE"))
    only_english.apply("en")
    listener = Listener()
    listener.numbers = []
    app.installEventFilter(listener)
    try:
        only_english.apply(None)
        only_english.apply("en")
    finally:
        app.removeEventFilter(listener)

    assert listener.numbers == ["1.000", "1,000"]
