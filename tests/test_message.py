"""LWSM-1478 — a core sentence is English to the log and translated to the window."""

from __future__ import annotations

import pytest
from PySide6.QtCore import QCoreApplication, QObject, QTranslator, Signal

from lwsm.message import Message, Worded, joined, shown, together, why


class Backwards(QTranslator):
    """Moves the placeholders, which gluing strings together cannot survive."""

    def translate(self, context, sourceText, disambiguation=None, n=-1):
        if context != "Core":
            return None  # PySide shows a returned "" as empty text
        return {
            "%1 cannot read %2": "[%2 unreadable by %1]",
            "%1; %2": "%1 / %2",
        }.get(sourceText)


@pytest.fixture
def translated(qapp):
    translator = Backwards()
    assert QCoreApplication.installTranslator(translator)
    yield
    QCoreApplication.removeTranslator(translator)


def test_it_is_its_english_text_even_with_a_translator(translated) -> None:
    said = Message("%1 cannot read %2", "app", 7)
    assert said == "app cannot read 7"
    assert f"{said}" == "app cannot read 7"


def test_the_window_shows_the_translation(translated) -> None:
    assert shown(Message("%1 cannot read %2", "app", "f")) == "[f unreadable by app]"


def test_an_untranslated_message_and_plain_text_show_as_written(translated) -> None:
    assert shown(Message("no %1 entry", "x")) == "no x entry"
    assert shown("plain") == "plain"


def test_a_message_inside_a_message_is_translated_too(translated) -> None:
    inner = Message("%1 cannot read %2", "app", "f")
    assert shown(Message("blog: %1", inner)) == "blog: [f unreadable by app]"
    assert shown(joined([inner, "x", inner])) == (
        "[f unreadable by app] / x / [f unreadable by app]"
    )
    assert joined([inner, "x"]) == "app cannot read f; x"
    assert joined([]) == ""


def test_a_value_holding_a_placeholder_is_not_filled_again(translated) -> None:
    assert shown(Message("%1 cannot read %2", "%2", "f")) == "[f unreadable by %2]"


def test_an_exception_keeps_its_message(translated) -> None:
    said = Message("%1 cannot read %2", "app", "f")
    assert shown(why(ValueError(said))) == "[f unreadable by app]"
    assert why(ValueError("plain")) == "plain"
    assert why(OSError(2, "gone")) == str(OSError(2, "gone"))


@pytest.mark.parametrize("where", [(), ("/a",), ("/a", None, "/b")])
def test_a_system_error_keeps_the_message_it_was_raised_with(translated, where) -> None:
    """`OSError(errno, Message, path)`: `str()` words it from three parts."""
    exc = OSError(22, Message("%1 cannot read %2", "app", "f"), *where)

    assert why(exc) == str(exc)
    if len(where) < 2:
        assert "[f unreadable by app]" in shown(why(exc))


def test_cleaning_reaches_nested_values_and_keeps_the_template(translated) -> None:
    said = Message("blog: %1", Message("%1 cannot read %2", "a\n", "f\n"))
    clean = said.mapped(lambda text: text.replace("\n", "?"))
    assert clean == "blog: a? cannot read f?"
    assert shown(clean) == "blog: [f? unreadable by a?]"


@pytest.mark.gui
def test_an_object_signal_keeps_the_message(qapp) -> None:
    class Source(QObject):
        said = Signal(object)

    got = []
    source = Source()
    source.said.connect(got.append)
    message = Message("no %1 entry", "x")
    source.said.emit(message)
    assert isinstance(got[0], Message)


@pytest.mark.gui
def test_worded_text_is_worded_again_when_drawn(qapp) -> None:
    """LWSM-1652: also as one of the values in a `Message`."""
    count = [1]
    said = Worded(lambda: f"{count[0]} saved")
    whole = Message("%1, then more", said)
    count[0] = 2

    assert (said, whole) == ("1 saved", "1 saved, then more")
    assert shown(said) == "2 saved"
    assert shown(whole) == "2 saved, then more"


def test_sentences_run_together_are_each_worded_again(translated) -> None:
    said = Message("%1 cannot read %2", "app", "f")
    whole = together("", said, "plain", between=" - ")

    assert whole == shown(whole) == "[f unreadable by app] - plain"
    assert together("", "") == ""
