"""A sentence a core module writes and the window translates (LWSM-1478).

The core builds refusals and warnings that three readers want differently: the
log wants English, a few callers match on the English, and the window wants the
user's language, which can change while a sentence is on screen. So a
`Message` IS its English text, and also remembers the template and the values
it was built from; `shown()` turns it into the user's language when it is drawn.

Mark every template where it is written, or `pyside6-lupdate` cannot see it:

    raise LauncherRefused(
        Message(QT_TRANSLATE_NOOP("Core", "%1 is not a regular file"), path)
    )

**What loses the translation**, leaving plain English: an f-string, `+`,
`.join()`, any `str` method, `str(exc)` and a `Signal(str)`. Nest one message as
another's value, use `joined()`, `mapped()` and `why()`, and declare the signal
argument `object`.

A sentence whose wording follows a number is marked with `counted` instead, so
that a translation can have each of its language's plural forms.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable

from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication

_PLACEHOLDER = re.compile(r"%\d+")

# Qt takes a 32-bit number, and a file's size can be larger.
_QT_COUNTS_TO = 2_000_000_000


def filled(template: str, *values: str) -> str:
    """Substitute `%1`, `%2`, ... in ONE pass.

    Chained `.replace()` calls rescan what they just wrote, so a value holding
    `%2` captures the next substitution into itself. That was LWSM-1181 in the
    trust dialog and LWSM-1260 in the message banner, both fed by names taken from
    a scanned directory. `re.sub` never rescans its own output.

    A placeholder with no value is left as written rather than raising: these
    are message-banner paths, and several of them are already reporting a
    failure.
    """
    fields = {f"%{index}": value for index, value in enumerate(values, start=1)}
    return _PLACEHOLDER.sub(
        lambda match: fields.get(match.group(), match.group()), template
    )


class _Counted(str):
    """A template and the number that chooses its plural form."""

    __slots__ = ("number",)

    number: int


def counted(context: str, source: str, disambiguation: None, count: int) -> _Counted:
    """`QT_TRANSLATE_NOOP` for a sentence that depends on `count`.

    `scripts/translations.sh` tells `pyside6-lupdate` to read it as it reads
    `translate`, whose arguments these are: given four, it asks a translator for
    the plural forms. Write the number as `%1` or `%2`, never `%n`, which Qt fills
    in ASCII digits. Mark a limit that is never 1 too: a language may word 5 and
    22 apart. In English say "file(s)" where the number can be 1.
    """
    marked = _Counted(source)
    marked.number = count
    return marked


class Message(str):
    """English text that can still be shown in the user's language."""

    __slots__ = ("number", "source", "values")

    source: str
    values: tuple[str, ...]
    # Which plural form a translation uses; -1, Qt's own, for a sentence with none.
    number: int

    # `object`, because PySide6's stubs give that as QT_TRANSLATE_NOOP's result.
    def __new__(cls, source: object, *values: object) -> Message:
        template = str(source)
        kept = tuple(v if isinstance(v, str) else str(v) for v in values)
        self = super().__new__(cls, filled(template, *kept))
        self.source = template
        self.values = kept
        self.number = source.number if isinstance(source, _Counted) else -1
        return self

    def mapped(self, change: Callable[[str], str]) -> Message:
        """This message with `change` applied to every plain value in it.

        For cleaning untrusted text: the template is the app's own.
        """
        changed = type(self)(
            self.source,
            *(
                v.mapped(change) if isinstance(v, Message) else change(v)
                for v in self.values
            ),
        )
        changed.number = self.number
        return changed


class Worded(str):
    """Text `say` words in the user's language, worded again when it is drawn.

    For a sentence of the window's own, whose context `Message` does not know and
    which may hold a number or a list written the language's way. It equals the
    words of the moment it was made. `say` runs again long after, so it must
    not read a name that an `except` clause has let go, nor one its own result
    is given to.
    """

    __slots__ = ("say",)

    say: Callable[[], str]

    def __new__(cls, say: Callable[[], str]) -> Worded:
        self = super().__new__(cls, say())
        self.say = say
        return self


def shown(text: str) -> str:
    """`text` in the user's language as it is now; text that is neither a
    `Message` nor `Worded` comes back as is."""
    if isinstance(text, Worded):
        return text.say()
    if not isinstance(text, Message):
        return text
    number = text.number
    if number >= _QT_COUNTS_TO:
        # A plural form follows from the last digits, which this keeps.
        number = _QT_COUNTS_TO // 2 + number % 1_000_000
    # lint: the literal is at the Message's own QT_TRANSLATE_NOOP.
    template = QCoreApplication.translate("Core", text.source, None, number)
    return filled(template, *(shown(value) for value in text.values))


def why(exc: BaseException) -> str:
    """What `exc` says, still a `Message` if it was raised with one.

    `str(exc)` always returns a plain `str`. That a system error was raised with
    one, as `OSError(errno, Message, path)`, shows in its `strerror`.
    """
    if len(exc.args) == 1 and isinstance(exc.args[0], Message):
        return exc.args[0]
    english = str(exc)
    if isinstance(exc, OSError) and isinstance(exc.strerror, Message):
        if exc.filename is None:
            whole = Message(
                QT_TRANSLATE_NOOP("Core", "[Errno %1] %2"), exc.errno, exc.strerror
            )
        else:
            whole = Message(
                QT_TRANSLATE_NOOP("Core", "[Errno %1] %2: %3"),
                exc.errno,
                exc.strerror,
                repr(exc.filename),
            )
        # Not for one naming two files, which `str()` words another way.
        if whole == english:
            return whole
    return english


def joined(parts: Iterable[str]) -> str:
    """`"; ".join(parts)` that keeps each part translatable."""
    whole = ""
    for part in parts:
        whole = (
            Message(QT_TRANSLATE_NOOP("Core", "%1; %2"), whole, part) if whole else part
        )
    return whole


def together(*parts: str, between: str = " ") -> str:
    """Whole sentences one after another, empty ones left out, each still worded
    again when it is drawn."""
    kept = [part for part in parts if part]
    return Worded(lambda: between.join(shown(part) for part in kept))
