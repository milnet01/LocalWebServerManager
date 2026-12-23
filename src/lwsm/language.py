"""Which language the app speaks: finding, choosing and loading a translation.

Core module (LWSM-1554). A translation is `translations/lwsm_<code>.qm` beside
this file, `<code>` being a locale name such as `de` or `pt_BR`. English is the
language the source is written in, so it has no file and is always offered.

The app's own sentences and Qt's (the buttons of a message box, say) are two
files, loaded together: Qt ships its own with PySide6.
"""

from __future__ import annotations

import logging
import re
from collections.abc import Collection, Sequence
from pathlib import Path

from PySide6.QtCore import (
    QCoreApplication,
    QEvent,
    QLibraryInfo,
    QLocale,
    Qt,
    QTranslator,
)

from lwsm.message import read_right_to_left

log = logging.getLogger(__name__)

ENGLISH = "en"
TRANSLATIONS_DIR = Path(__file__).with_name("translations")
# `settings.json` is hand-editable and a code becomes part of a file name, so
# only this shape is one.
LANGUAGE_CODE = re.compile(r"[a-z]{2,3}(_[A-Z][a-z]{3})?(_[A-Z]{2})?\Z")

_PREFIX = "lwsm_"


def available(directory: Path = TRANSLATIONS_DIR) -> tuple[str, ...]:
    """The languages the app can show, English first."""
    codes = (
        file.stem.removeprefix(_PREFIX) for file in directory.glob(f"{_PREFIX}*.qm")
    )
    return (ENGLISH, *sorted(code for code in codes if LANGUAGE_CODE.match(code)))


# Qt names these three by country, or leaves out the one that matters: "American
# English", "español de España", and plain "português" for Brazil's.
_OWN_NAMES = {ENGLISH: "English", "es": "español", "pt_BR": "português (Brasil)"}


def own_name(code: str) -> str:
    """The language's name as its readers write it, so they can find it in a list."""
    return _OWN_NAMES.get(code) or QLocale(code).nativeLanguageName() or code


def reads_right_to_left(code: str) -> bool:
    return QLocale(code).textDirection() == Qt.LayoutDirection.RightToLeft


def best_match(wanted: Sequence[str], offered: Collection[str]) -> str:
    """The offered language the user would rather read, English when none is.

    `wanted` is `QLocale.uiLanguages()`: the user's languages, best first. An
    English one ends the search. `QTranslator.load(QLocale)` does not stop there,
    so it gives German to someone who reads English first and German second.

    A language matches in the same script only: Simplified Chinese is not an
    answer to Traditional. The same country is preferred, and another one's
    wording is still better than English.
    """
    for tag in wanted:
        locale = QLocale(tag)
        if locale.language() == QLocale.Language.English:
            return ENGLISH
        same = [
            code
            for code in offered
            if QLocale(code).language() == locale.language()
            and QLocale(code).script() == locale.script()
        ]
        if same:
            return next(
                (c for c in same if QLocale(c).territory() == locale.territory()),
                same[0],
            )
    return ENGLISH


class Translations:
    """The translators installed in the running app, replaced as one set.

    Changing them sends every window `LanguageChange`, which redraws it.
    """

    def __init__(self, directory: Path = TRANSLATIONS_DIR) -> None:
        self._directory = directory
        # Qt keeps no reference to a translator, so this must.
        self._installed: list[QTranslator] = []

    def available(self) -> tuple[str, ...]:
        return available(self._directory)

    def apply(self, choice: str | None) -> str:
        """Speak `choice`, or the system's language for None; return which.

        A chosen language with no translation here, such as one from a newer
        build's settings, reads as English.
        """
        offered = self.available()
        if choice is None:
            system = QLocale.system()
            code = best_match(system.uiLanguages(), offered)
            numbers = system
        else:
            code = choice if choice in offered else ENGLISH
            if code != choice:
                log.warning("no translation for %r; showing English", choice)
            numbers = QLocale(code)

        for old in self._installed:
            QCoreApplication.removeTranslator(old)
        self._installed.clear()
        # Before the translators: installing one redraws the windows, and what
        # they draw holds numbers, and names set apart from the words round them.
        QLocale.setDefault(numbers)
        read_right_to_left(reads_right_to_left(code))
        if code != ENGLISH:
            # Qt's own first: the last one installed is asked first.
            qt = QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath)
            self._install(f"qtbase_{code}", qt)
            self._install(f"{_PREFIX}{code}", str(self._directory))
        # Two choices can both read as English and still write numbers
        # differently. Then no translator changed and Qt sends nothing.
        app = QCoreApplication.instance()
        if app is not None:
            QCoreApplication.sendEvent(app, QEvent(QEvent.Type.LanguageChange))
        return code

    def _install(self, name: str, directory: str) -> None:
        translator = QTranslator()
        # Not every language has Qt's own sentences; those stay English.
        if not translator.load(name, directory):
            log.info("no translation file %s in %s", name, directory)
            return
        QCoreApplication.installTranslator(translator)
        self._installed.append(translator)
