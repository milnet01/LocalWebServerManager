"""A made-up translation of the whole app, to find what a real one would (LWSM-1554).

Each sentence the extractor finds comes back longer, with accented letters, in
«marks», and with its placeholders and mnemonic kept. A visible sentence with no
marks is one no translator can reach, and a control too small for its text is one
that would cut a longer language.

It is made with `scripts/translations.sh`, as a real one is, and calls itself
German so that Qt's own German sentences and its number format come with it. Built as
Hebrew or Arabic, its letters are that language's, so the app reads right to left
(LWSM-1551). It is never part of the app.

Not named `test_*`, so pytest imports it rather than collecting it.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from collections.abc import Iterable, Iterator
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QAction
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSpinBox,
    QComboBox,
    QGroupBox,
    QLabel,
    QLineEdit,
    QPushButton,
    QWidget,
)

REPO = Path(__file__).resolve().parents[1]
CODE = "de"
# German needs about a third more room than English, and short words more.
_LONGER = 0.4
_ACCENTED = str.maketrans("aeiouAEIOUcn", "áéíöüÁÉÍÖÜçñ")
_LATIN = "abcdefghijklmnopqrstuvwxyz"
# A letter for each English one: no words, but the right shapes and direction.
_LETTERS = {
    "de": (_ACCENTED, "ßü"),
    "he": (str.maketrans(_LATIN, "אבצדעפגהיחקלמנוףרשסתטםךזןץ"), "שה"),
    "ar": (str.maketrans(_LATIN, "ابجدهوزحطيكلمنسعفصقرشتثخذض"), "لم"),
}
_PLACEHOLDER = re.compile(r"(%\d+)")


def worded(source: str, code: str = CODE) -> str:
    """`source` as the made-up language says it."""
    letters, filler = _LETTERS[code]
    text = "".join(
        part
        if _PLACEHOLDER.fullmatch(part)
        else (part if code == CODE else part.lower()).translate(letters)
        for part in _PLACEHOLDER.split(source)
    )
    padding = filler * (1 + int(len(source) * _LONGER / 2))
    # In words, as a sentence is, so that it can wrap.
    words = " ".join(padding[i : i + 8] for i in range(0, len(padding), 8))
    return f"«{text} {words}»"


def _script(tree: Path, *args: str) -> None:
    done = subprocess.run(
        ["bash", str(tree / "scripts/translations.sh"), *args],
        capture_output=True,
        text=True,
        check=False,
        # The tools of the environment the tests run in, as an activated one gives.
        env={
            **os.environ,
            "VIRTUAL_ENV": sys.prefix,
            "PATH": f"{Path(sys.executable).parent}:{os.environ['PATH']}",
        },
    )
    assert done.returncode == 0, done.stdout + done.stderr


def sources(tree: Path, code: str = CODE) -> Path:
    """The `.ts` a translator starts from, made in `tree`."""
    shutil.copytree(
        REPO / "src/lwsm", tree / "src/lwsm", ignore=shutil.ignore_patterns("*.pyc")
    )
    (tree / "scripts").mkdir()
    shutil.copy(REPO / "scripts/translations.sh", tree / "scripts")
    _script(tree, "update", code)
    return tree / f"src/lwsm/translations/lwsm_{code}.ts"


def build(tree: Path, code: str = CODE) -> Path:
    """The folder of `.qm` files that holds the made-up translation."""
    path = sources(tree, code)
    # Our own tool's output, from our own source.
    document = ET.parse(path)  # noqa: S314
    for message in document.getroot().iter("message"):
        translation = message.find("translation")
        assert translation is not None
        translation.attrib.pop("type", None)
        text = worded(message.findtext("source") or "", code)
        forms = translation.findall("numerusform")
        if not forms:
            translation.text = text
        for place, form in enumerate(forms):
            name = "many" if place else "one"
            form.text = f"«{name}: {text[1:]}"
    document.write(path, encoding="utf-8", xml_declaration=True)
    _script(tree, "build")
    return path.parent


def without_translated(text: str) -> str:
    """`text` less each marked sentence and what was filled into it."""
    left, depth = [], 0
    for letter in text:
        depth += letter == "«"
        if not depth:
            left.append(letter)
        depth -= letter == "»"
    return "".join(left)


def _texts(widget: QWidget) -> Iterator[str]:
    yield widget.toolTip()
    yield widget.accessibleName()
    yield widget.accessibleDescription()
    if widget.isWindow():
        yield widget.windowTitle()
    if isinstance(widget, (QLabel, QAbstractButton)):
        yield widget.text()
    if isinstance(widget, QLineEdit):
        yield widget.placeholderText()
    if isinstance(widget, QGroupBox):
        yield widget.title()
    if isinstance(widget, QComboBox):
        yield from (widget.itemText(i) for i in range(widget.count()))
    if isinstance(widget, QAbstractSpinBox):
        yield widget.text()


def _in_view(window: QWidget) -> list[QWidget]:
    return [
        window,
        *(w for w in window.findChildren(QWidget) if w.isVisibleTo(window)),
    ]


def unreached(window: QWidget, data: Iterable[str] = ()) -> list[str]:
    """Every sentence of `window` with no translation. `data` is what is no
    sentence of the app's: a project's name, a path, Qt's own words."""
    known = sorted(data, key=len, reverse=True)
    found = []
    said = [(widget, text) for widget in _in_view(window) for text in _texts(widget)]
    # Those of the menus too, which are closed.
    for action in window.findChildren(QAction):
        said += [(action, action.text()), (action, action.toolTip())]
    for owner, text in said:
        left = without_translated(text)
        for name in known:
            left = left.replace(name, "")
        if re.search(r"[^\W\d_]{2}", left):
            found.append(f"{type(owner).__name__}: {text!r}")
    return found


def cut(window: QWidget) -> list[str]:
    """Every label and button of `window` with less room than its text needs."""
    found = []
    for widget in _in_view(window):
        if not isinstance(widget, (QLabel, QAbstractButton)) or not widget.text():
            continue
        if widget.hasHeightForWidth():
            short = widget.height() < widget.heightForWidth(widget.width())
        elif isinstance(widget, QPushButton):
            # By its text and not its hint: the window gives some less padding.
            text = widget.fontMetrics().size(
                Qt.TextFlag.TextShowMnemonic, widget.text()
            )
            short = widget.width() < text.width()
        else:
            # Qt rounds the hint up, by a pixel more than the text it draws.
            short = widget.width() + 1 < widget.minimumSizeHint().width()
        if short:
            found.append(f"{type(widget).__name__} {widget.size()}: {widget.text()!r}")
    return found
