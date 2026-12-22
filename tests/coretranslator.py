"""A translation that shows its own seams, for the tests of LWSM-1478.

Not named `test_*`, so pytest imports it rather than collecting it.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager

from PySide6.QtCore import QCoreApplication, QTranslator


class Marked(QTranslator):
    """Puts «» round every template it is asked for, so a sentence that lost its
    translation on the way, or a part of one, shows as plain English."""

    def __init__(self, own: Mapping[str, str], contexts: tuple[str, ...]) -> None:
        super().__init__()
        self._own = own
        self._contexts = contexts

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        if context not in self._contexts:
            return None  # PySide shows a returned "" as empty text
        return self._own.get(sourceText, f"«{sourceText}»")


@contextmanager
def marked(
    own: Mapping[str, str] | None = None, *contexts: str
) -> Iterator[QTranslator]:
    """Translate `contexts`, "Core" when none is named; `own` words some itself."""
    translator = Marked(own or {}, contexts or ("Core",))
    assert QCoreApplication.installTranslator(translator)
    try:
        yield translator
    finally:
        QCoreApplication.removeTranslator(translator)


def unmarked(text: str) -> str:
    """The English under the marks."""
    return text.replace("«", "").replace("»", "")
