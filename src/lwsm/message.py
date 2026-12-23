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

A value drawn in a right-to-left language gets marks that keep it readable; `filled`
and `shown` add them, and `isolated` does for a value drawn alone (LWSM-1551).

A sentence whose wording follows a number is marked with `counted` instead, so
that a translation can have each of its language's plural forms.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Iterable

from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication

_PLACEHOLDER = re.compile(r"%\d+")

# Qt takes a 32-bit number, and a file's size can be larger.
_QT_COUNTS_TO = 2_000_000_000


# Unicode's isolates: what stands between an opening one and the closing one is laid
# out by itself, whatever direction the text round it reads in. The first takes the
# direction of the first letter inside it, as a project's name needs.
_ISOLATE = "\N{FIRST STRONG ISOLATE}"
_LEFT_TO_RIGHT = "\N{LEFT-TO-RIGHT ISOLATE}"
_END = "\N{POP DIRECTIONAL ISOLATE}"
_MARKS = dict.fromkeys(map(ord, (_ISOLATE, _LEFT_TO_RIGHT, _END)))
# Not drawn; as the first character of a line they settle which way it is read.
_RIGHT_TO_LEFT_LINE = "\N{RIGHT-TO-LEFT MARK}"
_LEFT_TO_RIGHT_LINE = "\N{LEFT-TO-RIGHT MARK}"
_LINE_MARK = re.compile(
    rf"(^|[{_ISOLATE}{_LEFT_TO_RIGHT}])[{_RIGHT_TO_LEFT_LINE}{_LEFT_TO_RIGHT_LINE}]",
    re.MULTILINE,
)
# A path or an address, quoted or not. It reads left to right even where the folder
# it starts with has a Hebrew name, and "/" has no direction to say so with.
_PATH_LIKE = re.compile(r"""['"]?(~|\.{1,2})?/|\S+/\S*\Z""")
# Digits keep their order in either direction. Isolated, "3%" would lose hold of its
# sign, which would then be drawn on the other side.
_NUMBER = re.compile(r"\d+([.,:]\d+)*\Z")

_right_to_left = False


def read_right_to_left(yes: bool) -> None:
    """Say which way the language on screen is read, before anything is drawn in it."""
    global _right_to_left
    _right_to_left = yes


def isolated(text: str) -> str:
    """`text`, kept readable inside a right-to-left sentence or label.

    Without this `/srv/app` is drawn as `srv/app/` in Hebrew, and `beta!` as
    `!beta` (LWSM-1551). In a left-to-right language it comes back as it was, so
    English on screen, the logs and the saved files hold no marks. For drawing only:
    never for a value that is saved, compared or cleaned afterwards.

    `display_text` has already taken such marks out of outside text, so none in
    `text` can end this early. A line at a time, because a line break ends one too.
    """
    if not _right_to_left:
        return text
    return "\n".join(_isolated_line(line) for line in text.split("\n"))


def left_to_right(text: str) -> str:
    """`isolated`, for a command or an address, whatever language it opens in."""
    if not _right_to_left:
        return text
    return "\n".join(
        f"{_LEFT_TO_RIGHT}{line}{_END}" if line else "" for line in text.split("\n")
    )


def _isolated_line(line: str) -> str:
    words = line.lstrip(" ")
    if not words or _NUMBER.match(words):
        return line
    # An indent stays outside, on the side the sentence starts at.
    indent = line[: len(line) - len(words)]
    start = _LEFT_TO_RIGHT if _PATH_LIKE.match(words) else _ISOLATE
    return f"{indent}{start}{words}{_END}"


def clipped(text: str, limit: int) -> str:
    """`text` cut to `limit` characters, with an ellipsis where it was cut, and any
    isolate the cut left open closed again."""
    if len(text) <= limit:
        return text
    kept = text[: limit - 1]
    opened = kept.count(_ISOLATE) + kept.count(_LEFT_TO_RIGHT) - kept.count(_END)
    return f"{kept}…{_END * opened}"


def unmarked(text: str) -> str:
    """`text` without the marks `isolated` adds, for the clipboard."""
    if not _right_to_left:
        return text
    return _LINE_MARK.sub(r"\1", text).translate(_MARKS)


def filled(template: str, *values: str) -> str:
    """`substituted`, for the screen: each value isolated from the words round it."""
    text = substituted(template, *(isolated(value) for value in values))
    if not _right_to_left:
        return text
    lines = text.split("\n")
    if len(lines) == 1 and _ISOLATE not in text and _LEFT_TO_RIGHT not in text:
        return text
    return "\n".join(_line_mark(line) + line for line in lines)


def _line_mark(line: str) -> str:
    """The mark that says which way `line` is read: by its first word outside a value.

    A text box and a message box go by the first letter they meet, inside a value or
    not, so `p2 has stopped` in Hebrew was laid out as English. A line of nothing but
    a value stays on the side of the heading it stands under.
    """
    inside = 0
    for letter in line:
        if letter in (_ISOLATE, _LEFT_TO_RIGHT):
            inside += 1
        elif letter == _END:
            inside -= 1
        elif not inside:
            direction = unicodedata.bidirectional(letter)
            if direction == "L":
                return _LEFT_TO_RIGHT_LINE
            if direction in ("R", "AL"):
                return _RIGHT_TO_LEFT_LINE
    return _RIGHT_TO_LEFT_LINE if line else ""


def substituted(template: str, *values: str) -> str:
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
        self = super().__new__(cls, substituted(template, *kept))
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


def shown(text: str, *, marked: bool = True) -> str:
    """`text` in the user's language as it is now; text that is neither a
    `Message` nor `Worded` comes back as is.

    `marked=False` leaves out the marks `isolated` adds, for a sentence that is
    escaped before it is drawn.
    """
    if isinstance(text, Worded):
        said = text.say()
        return said if marked else unmarked(said)
    if not isinstance(text, Message):
        return text
    number = text.number
    if number >= _QT_COUNTS_TO:
        # A plural form follows from the last digits, which this keeps.
        number = _QT_COUNTS_TO // 2 + number % 1_000_000
    # lint: the literal is at the Message's own QT_TRANSLATE_NOOP.
    template = QCoreApplication.translate("Core", text.source, None, number)
    fill = filled if marked else substituted
    return fill(template, *(shown(value, marked=marked) for value in text.values))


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
