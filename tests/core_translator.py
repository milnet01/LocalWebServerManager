"""A translator that knows every core sentence (LWSM-1478).

It puts brackets round each template, so a test sees one pair per sentence and
per sentence inside a sentence. Text that was glued together, or that lost its
`Message`, has no brackets.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from PySide6.QtCore import QCoreApplication, QTranslator


class _Brackets(QTranslator):
    def translate(self, context, sourceText, disambiguation=None, n=-1):
        # None, not "": PySide shows a returned "" as empty text.
        return f"<{sourceText}>" if context == "Core" else None


@contextmanager
def core_translated() -> Iterator[None]:
    """Install it. Needs the `qapp` fixture."""
    translator = _Brackets()
    assert QCoreApplication.installTranslator(translator)
    try:
        yield
    finally:
        QCoreApplication.removeTranslator(translator)
