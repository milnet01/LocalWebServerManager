"""A stand-in translation of every sentence the core modules write (LWSM-1478)."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtCore import QCoreApplication, QTranslator


class _Capitals(QTranslator):
    """Each template in capitals. The values filled into it are not its own, so
    a lower-case word left in a sentence is a value, or was never translated."""

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        # None, not "", which PySide shows as empty text.
        return sourceText.upper() if context == "Core" else None


@contextmanager
def in_capitals() -> Iterator[None]:
    """`shown()` answers in capitals inside the block. Needs `qapp`."""
    translator = _Capitals()
    assert QCoreApplication.installTranslator(translator)
    try:
        yield
    finally:
        QCoreApplication.removeTranslator(translator)
