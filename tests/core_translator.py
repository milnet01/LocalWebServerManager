"""Stand-in translations of the core modules' sentences (LWSM-1478).

Each one changes every template it is asked for and none of the values filled
into it, so a sentence that lost its `Message` on the way, or a part of one,
shows as plain English. They differ only in the mark a test finds easiest to
read. All need the `qapp` fixture.

Not named `test_*`, so pytest imports it rather than collecting it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager

from PySide6.QtCore import QCoreApplication, QTranslator


class _Stand(QTranslator):
    def __init__(self, change: Callable[[str], str], contexts: tuple[str, ...]) -> None:
        super().__init__()
        self._change = change
        self._contexts = contexts

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        # None, not "": PySide shows a returned "" as empty text.
        return self._change(sourceText) if context in self._contexts else None


@contextmanager
def _installed(
    change: Callable[[str], str], contexts: tuple[str, ...] = ("Core",)
) -> Iterator[QTranslator]:
    translator = _Stand(change, contexts)
    assert QCoreApplication.installTranslator(translator)
    try:
        yield translator
    finally:
        QCoreApplication.removeTranslator(translator)


def core_translated():
    """`<...>` round each template."""
    return _installed(lambda source: f"<{source}>")


def in_capitals():
    """Each template in capitals."""
    return _installed(str.upper)


def marked(own: Mapping[str, str] | None = None, *contexts: str):
    """`«...»` round each template of `contexts`, "Core" when none is named;
    `own` words some itself."""
    words = own or {}
    return _installed(
        lambda source: words.get(source, f"«{source}»"), contexts or ("Core",)
    )


def longer(change: Callable[[str], str], *contexts: str):
    """Each template of `contexts` as `change` words it."""
    return _installed(change, contexts)


def unmarked(text: str) -> str:
    """The English under the marks."""
    return text.replace("«", "").replace("»", "")
