"""LWSM-1357 — `configfile.load_json_object`, the one JSON config reader.

Three readers (`registry.load_projects`, `settings.load`, `TrustStore._load`)
each repeated the same load sequence and their guards drifted: only the
registry noted duplicate keys and the trust store refused no `NaN`. These
pin the sequence once; each caller's own tests pin its wording.
"""

from __future__ import annotations

import errno
import logging
import os
from pathlib import Path

import pytest

from core_translator import in_capitals, marked
from lwsm.configfile import (
    MAX_FILE_BYTES,
    MAX_REASON_CHARS,
    BoundedReasons,
    ConfigFileError,
    JsonFileRefused,
    load_json_object,
    quoted,
    quoted_error,
    refuse_existing_target,
    write_atomically,
)
from lwsm.message import Message, shown, why


def write(tmp_path: Path, text: str | bytes) -> Path:
    path = tmp_path / "file.json"
    if isinstance(text, bytes):
        path.write_bytes(text)
    else:
        path.write_text(text, encoding="utf-8")
    return path


def refusal(path: Path) -> JsonFileRefused:
    with pytest.raises(JsonFileRefused) as caught:
        load_json_object(path)
    return caught.value


def test_an_object_loads_and_a_byte_order_mark_is_tolerated(tmp_path: Path) -> None:
    path = write(tmp_path, '﻿{"a": 1}'.encode())
    loaded = load_json_object(path)
    assert loaded.data == {"a": 1}
    assert loaded.duplicate_keys == ()


def test_a_missing_file_is_not_a_refusal(tmp_path: Path) -> None:
    """First run: each caller treats it as no file, not as a broken one."""
    with pytest.raises(FileNotFoundError):
        load_json_object(tmp_path / "absent.json")


def test_an_unreadable_file_is_refused_with_its_cause(tmp_path: Path) -> None:
    path = write(tmp_path, b"x" * (MAX_FILE_BYTES + 1))
    refused = refusal(path)
    assert refused.stage == "unreadable"
    assert isinstance(refused.cause, OSError)


@pytest.mark.parametrize(
    ("text", "stage"),
    [
        (b"\xff\xfe{}", "not_utf8"),
        ("{not json", "not_json"),
        ('{"a": NaN}', "unparseable"),
        ('{"a": Infinity}', "unparseable"),
        ('{"a": -Infinity}', "unparseable"),
        ("[" * 100_000 + "]" * 100_000, "unparseable"),
        ('{"port": ' + "9" * 5000 + "}", "unparseable"),
        ("[1, 2]", "not_object"),
    ],
    ids=[
        "bytes",
        "syntax",
        "nan",
        "infinity",
        "minus-infinity",
        "nesting",
        "huge-int",
        "array",
    ],
)
def test_each_way_a_file_fails_is_named(tmp_path: Path, text, stage: str) -> None:
    """The stage, so each caller can keep its own wording for it. `NaN` and
    `Infinity` are Python's, not JSON's: accepted, they are written back
    bare and no other tool can read the file (known-issue-056)."""
    refused = refusal(write(tmp_path, text))
    assert refused.stage == stage
    assert isinstance(refused, ConfigFileError), "callers catch the base class"


def test_a_non_object_names_what_it_found(tmp_path: Path) -> None:
    assert refusal(write(tmp_path, '"text"')).found == "str"


def test_duplicate_keys_keep_the_last_and_are_reported(tmp_path: Path) -> None:
    """`json`'s own rule is last-wins, silently; the loss is reported so a
    caller can say a hand-edit lost a value."""
    loaded = load_json_object(
        write(tmp_path, '{"a": 1, "a": 2, "b": {"c": 1, "c": 3}}')
    )
    assert loaded.data == {"a": 2, "b": {"c": 3}}
    assert loaded.duplicate_keys == ("c", "a")


# --- LWSM-1361: one capped reason list ----------------------------------------


def test_bounded_reasons_keeps_the_first_cap_and_counts_the_rest() -> None:
    """Hand-written four times before (scanner, registry load, merge, import).
    A cap with no tail reads exactly like completeness, so the count of what
    was dropped is always said once anything was."""
    from lwsm.configfile import BoundedReasons

    bounded = BoundedReasons(cap=2, tail="and %1 more, not shown")
    for n in range(5):
        bounded.note(f"r{n}")

    assert bounded.close() == ["r0", "r1", "and 3 more, not shown"]


def test_bounded_reasons_says_nothing_extra_when_nothing_was_dropped() -> None:
    from lwsm.configfile import BoundedReasons

    bounded = BoundedReasons(cap=2, tail="and %1 more, not shown")
    bounded.note("only")

    assert bounded.close() == ["only"]


# --- review-code 2026-10-08 L03-L4: what a crash or a first run leaves ---------


def test_a_temporary_a_crash_left_behind_is_removed_by_the_next_write(
    tmp_path: Path,
) -> None:
    """A crash between `mkstemp` and `os.replace` leaves `.projects-*.tmp` in
    the config directory, and nothing ever removed it. The next write of the
    same file removes its own prefix's leftovers -- only old ones, so a
    temporary another write is filling right now is never touched.

    Dies on removing nothing, and on removing a fresh temporary.
    """
    import os
    import time

    from lwsm.configfile import write_atomically

    stale = tmp_path / ".projects-crashed.tmp"
    stale.write_bytes(b"half a file")
    an_hour_ago = time.time() - 2 * 3600
    os.utime(stale, (an_hour_ago, an_hour_ago))
    fresh = tmp_path / ".projects-in-flight.tmp"
    fresh.write_bytes(b"being written")
    other = tmp_path / ".settings-crashed.tmp"
    other.write_bytes(b"not this writer's")
    os.utime(other, (an_hour_ago, an_hour_ago))

    write_atomically(tmp_path / "projects.json", b"{}", prefix=".projects-")

    assert not stale.exists()
    assert fresh.exists()
    assert other.exists(), "another writer's leftover is its own to remove"


def test_a_write_can_skip_the_stale_temporary_sweep(tmp_path: Path) -> None:
    """`sweep_stale=False` writes the file and leaves an old temporary of the
    same prefix alone; the default still removes it.

    Dies on ignoring the argument, and on making it the default.
    """
    import os
    import time

    from lwsm.configfile import write_atomically

    old = time.time() - 2 * 3600
    kept = tmp_path / ".projects-old.tmp"
    kept.write_bytes(b"x")
    os.utime(kept, (old, old))

    write_atomically(tmp_path / "a.json", b"{}", prefix=".projects-", sweep_stale=False)

    assert kept.exists()
    assert (tmp_path / "a.json").read_bytes() == b"{}"

    write_atomically(tmp_path / "b.json", b"{}", prefix=".projects-")

    assert not kept.exists()


def test_a_first_write_makes_the_directories_it_created_durable(
    tmp_path: Path, monkeypatch
) -> None:
    """On a first run `prepare_config_dir` creates the config directory, and
    only the file's own directory was synced: the new directory's entry in its
    parent could be lost to a crash, taking the file with it. Each parent of a
    directory created here is synced too.

    Dies on syncing the file's directory alone.
    """
    import os

    from lwsm.configfile import write_atomically

    synced: list[str] = []
    real_fsync = os.fsync

    def recording(fd: int) -> None:
        synced.append(os.readlink(f"/proc/self/fd/{fd}"))
        real_fsync(fd)

    monkeypatch.setattr(os, "fsync", recording)
    target = tmp_path / "a" / "b" / "projects.json"

    write_atomically(target, b"{}", prefix=".projects-")

    for directory in (tmp_path, tmp_path / "a", tmp_path / "a" / "b"):
        assert str(directory) in synced, f"{directory} was not synced"


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_a_quoted_message_is_english_quoted_and_its_translation_quoted(qapp) -> None:
    said = Message("it's %1, not %2", "a\nb", Message("empty"))

    assert quoted(said) == quoted(str(said)) == '"it\'s a\\nb, not empty"'
    assert shown(quoted(said)) == quoted(said), "no translator, so the English"
    with in_capitals():
        assert shown(quoted(said)) == '"IT\'S a\\nb, NOT EMPTY"'
        assert shown(Message("gone: %1", quoted(said))) == (
            'GONE: "IT\'S a\\nb, NOT EMPTY"'
        )
        cleaned = quoted(said).mapped(lambda value: value.replace("a", "z"))
        assert shown(cleaned) == '"IT\'S z\\nb, NOT EMPTY"'


@pytest.mark.gui
def test_a_translation_s_own_spaces_are_not_escaped(qapp) -> None:
    """French puts a no-break space before a colon, and `repr` escapes one."""
    said = Message("gone: %1", "a\nb")

    with marked({"%1": "%1", "gone: %1": "disparu\u202f:\xa0%1"}):
        assert shown(quoted(said)) == "'disparu : a\\nb'"


@pytest.mark.gui
def test_a_quoted_message_keeps_the_bound_when_it_is_translated(qapp) -> None:
    said = Message("cannot read %1", "\U000e0001" * 5000)

    with in_capitals():
        translated = shown(quoted(said))

    assert translated.startswith("'CANNOT READ ")
    assert len(translated) == len(quoted(said)) == MAX_REASON_CHARS + 1


@pytest.mark.gui
def test_an_error_quoted_whole_keeps_its_translation(tmp_path: Path, qapp) -> None:
    said = Message("%1: is a symlink", "x")
    ours = OSError(errno.EINVAL, Message("not a regular file"), "/x")
    theirs = OSError(errno.EACCES, "Permission denied", "/x")

    for exc in (ConfigFileError(said), ours, theirs):
        assert quoted_error(exc) == quoted(str(exc))
    with in_capitals():
        assert shown(quoted_error(ConfigFileError(said))) == "'x: IS A SYMLINK'"
        assert shown(quoted_error(ours)) == ("\"[ERRNO 22] NOT A REGULAR FILE: '/x'\"")
        assert shown(quoted_error(theirs)) == quoted(str(theirs))


@pytest.mark.gui
def test_a_refused_target_and_an_oversized_write_are_translated(
    tmp_path: Path, qapp
) -> None:
    link = tmp_path / "link"
    link.symlink_to(tmp_path)

    with pytest.raises(ConfigFileError) as target:
        refuse_existing_target(link)
    with pytest.raises(ConfigFileError) as size:
        write_atomically(tmp_path / "f", b"x" * (MAX_FILE_BYTES + 1), prefix=".f-")

    assert str(target.value) == f"'{link}': is a symlink; refusing to replace it"
    with in_capitals():
        assert shown(why(target.value)) == (
            f"'{link}': IS A SYMLINK; REFUSING TO REPLACE IT"
        )
        assert shown(why(size.value)) == (
            f"'{tmp_path / 'f'}': TOO LARGE TO WRITE: {MAX_FILE_BYTES + 1} BYTES, "
            f"LIMIT {MAX_FILE_BYTES}; NOT WRITTEN"
        )


@pytest.mark.gui
def test_the_tail_of_a_bounded_list_is_translated(qapp) -> None:
    bounded = BoundedReasons(cap=1, tail="and %1 more, not shown")
    for reason in ("a", "b", "c"):
        bounded.note(reason)

    with in_capitals():
        assert [shown(reason) for reason in bounded.close()] == [
            "a",
            "AND 2 MORE, NOT SHOWN",
        ]


@pytest.mark.parametrize("durable", [True, False])
def test_every_file_written_is_in_the_app_log(
    tmp_path: Path, monkeypatch, caplog, durable: bool
) -> None:
    """LWSM-1640 (review 01.2): one that was written, and not made durable, too."""
    from lwsm import configfile

    caplog.set_level(logging.INFO, logger="lwsm")
    path = tmp_path / "a.json"
    if durable:
        write_atomically(path, b"{}", prefix=".a-")
    else:
        real, synced = os.fsync, []

        def second_fails(fd: int) -> None:
            synced.append(fd)
            if len(synced) > 1:
                raise OSError(5, "Input/output error")
            real(fd)

        monkeypatch.setattr(configfile.os, "fsync", second_fails)
        with pytest.raises(configfile.ConfigFileNotDurable):
            write_atomically(path, b"{}", prefix=".a-")

    assert f"wrote '{path}' (2 bytes)" in caplog.text
