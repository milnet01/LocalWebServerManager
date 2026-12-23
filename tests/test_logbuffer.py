"""LWSM-1015 — following a project's output into a bounded ring.

The core half of the log panel: the ring, the two followers (a log file of
ours, or a systemd unit's journal) and the Qt bridge that hands lines to the
GUI thread. No widget here, so every behaviour is tested without a display
(`docs/standards/coding-overrides.md § O1`).
"""

from __future__ import annotations

import errno
import logging
import os
import sys
import threading
import time
from pathlib import Path

import psutil
import pytest
from PySide6.QtCore import QCoreApplication

from core_translator import core_translated
from lwsm import logbuffer
from lwsm.compose import log_command
from lwsm.logbuffer import (
    MAX_LINE_CHARS,
    MAX_LINES,
    ComposeFollower,
    ErrorMatcher,
    FileFollower,
    JournalFollower,
    LogBuffer,
    LogFeed,
    LogSource,
    journal_argv,
)
from lwsm.message import Message, shown

# Follow the file quickly in tests; the real interval is a quarter-second.
FAST = 0.02


def wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("timed out waiting for the follower")


class Collected:
    """What a follower handed over, from whichever thread it ran on."""

    def __init__(self) -> None:
        self.data: list[bytes] = []
        self.errors: list[tuple[str, str]] = []
        self._lock = threading.Lock()

    def on_text(self, data: bytes) -> None:
        with self._lock:
            self.data.append(data)

    def on_error(self, kind: str, detail: str) -> None:
        with self._lock:
            self.errors.append((kind, detail))

    def joined(self) -> str:
        with self._lock:
            return b"".join(self.data).decode()


# --- the ring ----------------------------------------------------------------


def test_the_ring_keeps_the_newest_lines_and_drops_the_oldest() -> None:
    """design.md § Observability: "the last N lines (default 2000)". Both
    halves at once — the bound, and WHICH end goes — so a ring that kept the
    first N, or kept everything, fails here."""
    ring = LogBuffer()
    ring.feed("".join(f"line {n}\n" for n in range(MAX_LINES + 5)))

    lines = ring.lines()
    assert MAX_LINES == 2000
    assert len(lines) == MAX_LINES
    assert lines[0] == "line 5"
    assert lines[-1] == f"line {MAX_LINES + 4}"


def test_a_line_is_held_until_it_ends_and_flush_releases_it() -> None:
    """A read can stop mid-line. Showing the half would split one line in two;
    holding it for ever would hide a last line written with no newline, which
    is exactly how a crashing server's final words often arrive."""
    ring = LogBuffer()
    assert ring.feed("Traceback (most") == []
    assert ring.feed(" recent call last):\n  File") == [
        "Traceback (most recent call last):"
    ]
    assert ring.flush() == ["  File"]
    assert ring.lines() == ["Traceback (most recent call last):", "  File"]
    assert ring.flush() == [], "a flushed fragment was released twice"


def test_a_slow_progress_line_is_one_line_however_often_it_is_flushed() -> None:
    """LWSM-1608 (review row 08.3). Each quiet flush released the fragment as a
    new ring line, so `\r51%` redrawn once a second filled the ring and pushed
    out the error lines it is there to keep. A flushed fragment is the last
    line until a newline ends it: more of it replaces that line.

    Dies on appending each flush."""
    ring = LogBuffer()
    ring.feed("Error: first\n")
    assert ring.feed("Downloading \r51%") == []
    assert ring.flush() == ["51%"] and not ring.replaced_last
    ring.feed("\r52%")
    assert ring.flush() == ["52%"] and ring.replaced_last
    assert ring.flush() == [], "nothing new came, so nothing is released"
    assert ring.feed("\r100%\nnext\n") == ["100%", "next"] and ring.replaced_last
    assert ring.lines() == ["Error: first", "100%", "next"]
    assert ring.feed("after\n") == ["after"] and not ring.replaced_last


def test_an_osc_payload_holding_a_carriage_return_shows_nothing_of_it() -> None:
    """LWSM-1608 (review row 08.4). The line was cut at its last CR before
    escapes were removed, so a CR inside an OSC 8 link target showed the
    target's tail as text."""
    ring = LogBuffer()
    assert ring.feed("\x1b]8;;http://a\rb\x07link\x1b]8;;\x07\n") == ["link"]
    ring.feed("\x1b]8;;http://a\rb\x07lin")
    assert ring.flush() == ["lin"]


def test_an_osc_payload_crossing_a_newline_or_a_flush_shows_nothing_of_it() -> None:
    """LWSM-1608 (review row 08.4). An OSC 52 clipboard payload running past a
    newline, or cut by a quiet flush, left its tail on the next line."""
    ring = LogBuffer()
    assert ring.feed("\x1b]52;c;abc\ndef\x07ok\n")[-1] == "ok"
    ring.feed("\x1b]8;;http://a")
    ring.flush()
    assert ring.feed("bc\x07link\n")[-1] == "link"


def test_terminal_escapes_and_control_characters_are_removed() -> None:
    """npm and most dev servers colour their output. Shown literally in a
    plain-text view, an escape sequence is noise a magnifier user has to read
    past; a carriage return redraws a progress line in place on a terminal."""
    ring = LogBuffer()
    lines = ring.feed(
        "\x1b[32mready\x1b[0m in 40 ms\r\n"
        "\x1b]0;title\x07plain\x07 bell\n"
        "10%\r50%\r100%\n"
        "tab\tkept\n"
    )
    assert lines == ["ready in 40 ms", "plain bell", "100%", "tab\tkept"]


@pytest.mark.parametrize(
    "control",
    ["\x85", "\x9b", " ", " ", "‮", "⁧"],
    ids=["nel", "csi-c1", "line-separator", "paragraph-separator", "rlo", "rli"],
)
def test_c1_separators_and_direction_controls_show_as_replacement(
    control: str,
) -> None:
    """LWSM-1515: the panel's own status reads "Last error: %1", so a server
    line ending in U+202E reversed the app's sentence after it. The set is
    `configfile`'s (LWSM-1469), shown as U+FFFD so the user sees something
    was there; tab survives, as above."""
    ring = LogBuffer()
    assert ring.feed(f"a\t{control}b\n") == ["a\t�b"]


def test_a_line_redrawn_without_ever_ending_holds_a_bounded_fragment() -> None:
    """LWSM-1515: a progress line redrawn with CR and never LF grew the held
    fragment without limit, and every read re-copied and re-split it. Only
    the text after the last CR is shown, so only that, capped, is kept."""
    ring = LogBuffer()
    for step in range(2000):
        ring.feed(f"{step:>40}%\r" * 50)
    assert len(ring._partial) <= 4 * MAX_LINE_CHARS
    assert ring.feed("done\n") == ["done"]


def test_a_carriage_return_ending_a_read_still_redraws_the_line() -> None:
    """The other half of the bound: trimming at the last CR must keep one
    that ends a read, or the text before it joins the redraw after it, and
    a CRLF split across two reads must keep its line."""
    ring = LogBuffer()
    assert ring.feed("50%\r") == []
    assert ring.feed("100%\n") == ["100%"]
    assert ring.feed("ready\r") == []
    assert ring.feed("\n") == ["ready"]


def test_a_line_longer_than_the_cap_is_cut_with_an_ellipsis() -> None:
    """design.md § Detection rules: the LogPanel elides at the canonical
    per-line limit, so one number governs every untrusted string."""
    ring = LogBuffer()
    (line,) = ring.feed("x" * (MAX_LINE_CHARS * 3) + "\n")
    assert MAX_LINE_CHARS == 4096
    assert len(line) == MAX_LINE_CHARS
    assert line.endswith("…")


def test_invalid_utf8_is_replaced_rather_than_dropping_the_read() -> None:
    ring = LogBuffer()
    assert ring.feed_bytes(b"caf\xe9 ok\n") == ["caf� ok"]


def test_a_character_split_across_two_reads_is_decoded_whole() -> None:
    """A read boundary can fall inside a multi-byte character."""
    ring = LogBuffer()
    encoded = "naïve\n".encode()
    cut = encoded.index(b"\xc3") + 1
    assert ring.feed_bytes(encoded[:cut]) == []
    assert ring.feed_bytes(encoded[cut:]) == ["naïve"]


# --- the journal argv --------------------------------------------------------


@pytest.mark.parametrize(
    ("opening", "end"),
    [("\x1b]1337;File=:", "\x07"), ("\x1bPq", "\x1b\\")],
    ids=["OSC", "DCS"],
)
def test_a_long_inline_picture_hides_nothing_after_it(opening: str, end: str) -> None:
    """LWSM-1672 (11.3). The end of a string longer than an unfinished line may
    be was cut off when it came before the newline, so the lines after it were
    held as part of the picture and then dropped."""
    ring = LogBuffer()
    ring.feed(opening + "A" * logbuffer.MAX_PARTIAL_CHARS)
    ring.feed("A" * 100 + end + "after")

    assert ring.feed("\n\x1b[32mnext\x1b[0m\n") == ["after", "next"]


def test_the_journal_argv_names_the_unit_so_it_cannot_be_read_as_an_option() -> None:
    """ADR-0003's verb table, logs row: `journalctl --user -u <unit> -f`.

    The unit goes in `--unit=<unit>`, glued to its option. `-u -- <unit>`, the
    `systemctl` shape, does not work here: measured 2026-11-05 on systemd 261,
    `-u` takes `--` as its argument and the unit becomes a journal match,
    which fails ("Failed to add match"). Glued, a name beginning with `-` is
    the option's value and cannot become an option of its own."""
    assert journal_argv("web.service") == [
        "journalctl",
        "--user",
        "--unit=web.service",
        "--follow",
        f"--lines={MAX_LINES}",
        "--output=cat",
        "--no-pager",
    ]


@pytest.mark.parametrize("unit", ["-H", "--host=evil", "", "a b.service"])
def test_the_journal_argv_refuses_a_name_that_is_not_a_unit(unit: str) -> None:
    with pytest.raises(ValueError, match="not a unit name"):
        journal_argv(unit)


# --- following a file -------------------------------------------------------


def follow_file(path: Path, collected: Collected, **kwargs) -> FileFollower:
    follower = FileFollower(
        path, collected.on_text, collected.on_error, interval=FAST, **kwargs
    )
    follower.start()
    return follower


def test_the_file_follower_reads_what_is_there_then_what_is_added(tmp_path) -> None:
    log = tmp_path / "web.log"
    log.write_text("before\n")
    collected = Collected()
    follower = follow_file(log, collected)
    try:
        wait_for(lambda: "before\n" in collected.joined())
        with log.open("a") as out:
            out.write("after\n")
        wait_for(lambda: collected.joined() == "before\nafter\n")
    finally:
        follower.stop()
    assert not follower.is_alive()


def test_the_file_follower_waits_for_a_file_that_does_not_exist_yet(tmp_path) -> None:
    """A project that has never been started has no log yet. The panel opens
    on it anyway, and the first start must appear without reopening it."""
    log = tmp_path / "web.log"
    collected = Collected()
    follower = follow_file(log, collected)
    try:
        time.sleep(FAST * 5)
        assert collected.errors == [], "a missing file is not an error"
        log.write_text("first start\n")
        wait_for(lambda: collected.joined() == "first start\n")
    finally:
        follower.stop()


def test_the_file_follower_carries_on_after_the_log_is_rotated(tmp_path) -> None:
    """`Supervisor.rotate_if_needed` copies the file aside and TRUNCATES it in
    place, keeping the inode, because the child holds a duplicate of our
    descriptor. A follower holding its offset would wait for the file to grow
    past the old size and show nothing until it did."""
    log = tmp_path / "web.log"
    log.write_text("x" * 500 + "\n")
    collected = Collected()
    follower = follow_file(log, collected)
    try:
        wait_for(lambda: collected.joined().endswith("x\n"))
        with log.open("r+") as out:
            out.truncate(0)
        time.sleep(FAST * 5)
        with log.open("a") as out:
            out.write("after rotation\n")
        wait_for(lambda: collected.joined().endswith("after rotation\n"))
    finally:
        follower.stop()


def test_the_file_follower_reads_only_the_tail_of_a_large_file(tmp_path) -> None:
    """A log left uncapped can be gigabytes; reading it all to keep the last
    2000 lines would stall the panel. Only the tail is read, and the line the
    cut falls inside is dropped rather than shown half."""
    log = tmp_path / "web.log"
    with log.open("w") as out:
        for n in range(200):
            out.write(f"line {n:03d}\n")
    collected = Collected()
    follower = follow_file(log, collected, initial_bytes=95)
    try:
        wait_for(lambda: collected.joined().endswith("line 199\n"))
    finally:
        follower.stop()
    text = collected.joined()
    assert text.startswith("line 1"), f"a cut line was shown: {text[:12]!r}"
    assert len(text) <= 95
    assert "line 000" not in text


def test_the_file_follower_never_follows_a_symlink(tmp_path) -> None:
    """The log directory is ours, but a symlink planted at a log's name would
    show any file this user can read in the panel. `open_private_regular`
    refuses it (LWSM-1049: logs open with `O_NOFOLLOW`)."""
    secret = tmp_path / "secret.txt"
    secret.write_text("password=hunter2\n")
    log = tmp_path / "web.log"
    log.symlink_to(secret)
    collected = Collected()
    follower = follow_file(log, collected)
    try:
        wait_for(lambda: collected.errors)
    finally:
        follower.stop()
    assert "hunter2" not in collected.joined()
    assert collected.errors[0][0] == "unreadable"


# --- following a journal ----------------------------------------------------


def fake_journal(script: str):
    """A `popen` that runs a Python one-liner in place of `journalctl`."""
    import subprocess

    def popen(argv, **kwargs):
        popen.argv = argv
        popen.kwargs = kwargs
        return subprocess.Popen([sys.executable, "-c", script], **kwargs)

    return popen


def test_the_journal_follower_streams_the_reader_and_stops_it(tmp_path) -> None:
    popen = fake_journal(
        "import sys, time\nprint('Started web.service.', flush=True)\ntime.sleep(60)\n"
    )
    collected = Collected()
    follower = JournalFollower(
        "web.service", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for(lambda: "Started web.service.\n" in collected.joined())
    finally:
        follower.stop()
    assert not follower.is_alive()
    assert popen.argv == journal_argv("web.service")
    # `coding-overrides.md § O4`: a child that outlives the call starting it
    # gets its own session; stdin is closed so it can never wait on us.
    assert popen.kwargs["start_new_session"] is True
    assert popen.kwargs["stdin"] is not None
    assert collected.errors == [], "a stop we asked for is not an error"


@pytest.mark.parametrize("stubborn", [False, True])
def test_a_log_reader_s_start_and_end_are_in_the_app_log(
    monkeypatch, caplog, stubborn: bool
) -> None:
    """LWSM-1640 (review 11.5)."""
    monkeypatch.setattr(logbuffer, "STOP_WAIT_SECONDS", 0.3 if stubborn else 10)
    caplog.set_level(logging.INFO, logger="lwsm")
    ignore = "signal.signal(signal.SIGTERM, signal.SIG_IGN)" if stubborn else ""
    popen = fake_journal(
        f"import signal, time\n{ignore}\nprint('up', flush=True)\ntime.sleep(60)\n"
    )
    collected = Collected()
    follower = JournalFollower(
        "web.service", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for(lambda: "up" in collected.joined())
    finally:
        follower.stop()

    assert "reading a log as pid " in caplog.text
    assert "--unit=web.service" in caplog.text
    assert "stopped reading a log, pid " in caplog.text
    assert ("it had to be killed" in caplog.text) is stubborn


def test_a_journal_reader_that_ends_on_its_own_is_reported() -> None:
    popen = fake_journal("import sys; print('No journal files.'); sys.exit(1)")
    collected = Collected()
    follower = JournalFollower(
        "web.service", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for(lambda: collected.errors)
    finally:
        follower.stop()
    assert "No journal files.\n" in collected.joined()
    assert collected.errors == [("journal-ended", "1")]


def test_a_missing_journalctl_is_reported_not_raised() -> None:
    def popen(argv, **kwargs):
        raise FileNotFoundError(2, "No such file or directory", "journalctl")

    collected = Collected()
    follower = JournalFollower(
        "web.service", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for(lambda: collected.errors)
    finally:
        follower.stop()
    assert collected.errors[0][0] == "no-journal"


# --- following a Compose project's containers (LWSM-1628) -------------------


def test_the_compose_follower_reads_its_containers_from_the_root(monkeypatch) -> None:
    """LWSM-1628 § 4.7: run from `/`, so that no project file is read, with the
    environment every docker command gets, and stopped with the panel."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///x.sock")
    monkeypatch.setenv("LWSM_TEST_SECRET", "leaked")
    popen = fake_journal(
        "import time; print('web-1  | up', flush=True); time.sleep(60)"
    )
    collected = Collected()
    follower = ComposeFollower(
        "site", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for(lambda: "web-1  | up\n" in collected.joined())
    finally:
        follower.stop()

    assert popen.argv == list(log_command("site", MAX_LINES) or ())
    assert popen.kwargs["cwd"] == "/"
    assert popen.kwargs["env"]["DOCKER_HOST"] == "unix:///x.sock"
    assert "LWSM_TEST_SECRET" not in popen.kwargs["env"]
    assert popen.kwargs["start_new_session"] is True
    assert collected.errors == []


@pytest.mark.integration
def test_stopping_a_follower_ends_the_plugin_docker_started(tmp_path) -> None:
    """LWSM-1628 § 4.7: `docker compose` is two processes, and the second is not
    ours by its number, only by its group. Neither end of the first, by our signal
    or before it, may leave the second reading Docker for ever."""
    plugin = (
        "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"open({str(tmp_path / 'pid')!r}, 'w').write(str(os.getpid())); "
        "print('up', flush=True); time.sleep(60)"
    )
    for leader_stays in (True, False):
        popen = fake_journal(
            "import subprocess, sys, time; "
            f"subprocess.Popen([sys.executable, '-c', {plugin!r}]); "
            f"time.sleep({60 if leader_stays else 0})"
        )
        collected = Collected()
        follower = ComposeFollower(
            "site", collected.on_text, collected.on_error, popen=popen
        )
        follower.start()
        try:
            wait_for(lambda seen=collected: "up\n" in seen.joined())
        finally:
            follower.stop()
        pid = int((tmp_path / "pid").read_text(encoding="utf-8"))
        wait_for(lambda pid=pid: not psutil.pid_exists(pid))
        assert not follower.is_alive()
        assert collected.errors == []


def test_a_compose_name_docker_would_not_give_is_never_run() -> None:
    """A label is text from outside: `--help` is no project's name."""
    with pytest.raises(ValueError, match="not a Compose name"):
        ComposeFollower("--help", print, print)


def test_why_a_reader_did_not_start_or_go_on_is_in_the_app_log(caplog) -> None:
    """LWSM-1672 (11.4). The panel says only that the output cannot be read."""
    caplog.set_level(logging.INFO, logger="lwsm")

    def refuse(*_args, **_kwargs):
        raise PermissionError(13, "Permission denied")

    ComposeFollower("web", print, lambda *_: None, popen=refuse)._run()
    assert "Permission denied" in caplog.text
    assert "'docker'" in caplog.text

    collected = Collected()
    ending = JournalFollower(
        "web.service",
        collected.on_text,
        collected.on_error,
        popen=fake_journal("raise SystemExit(7)"),
    )
    ending.start()
    wait_for(lambda: collected.errors)
    ending.stop()
    assert "ended by itself with code 7" in caplog.text


@pytest.mark.gui
def test_a_compose_source_wins_over_the_log_file(qtbot, tmp_path) -> None:
    popen = fake_journal("print('web-1  | up')")
    feed = LogFeed(
        LogSource(file=tmp_path / "web.log", compose_project="site"), popen=popen
    )
    failures: list[tuple[str, str]] = []
    feed.failed.connect(lambda reason, detail: failures.append((reason, detail)))
    feed.start()
    try:
        qtbot.waitUntil(lambda: bool(failures), timeout=3000)
    finally:
        feed.stop()
    assert feed.buffer.lines() == ["web-1  | up"]
    assert failures == [("compose-ended", "0")]


# --- the Qt bridge ----------------------------------------------------------


@pytest.mark.gui
def test_the_feed_delivers_lines_on_the_gui_thread(qtbot, tmp_path) -> None:
    """`coding-overrides.md § O2`: the follower's thread never touches a
    widget, so the lines must arrive on the thread the feed lives on."""
    log = tmp_path / "web.log"
    log.write_text("one\ntwo\n")
    feed = LogFeed(LogSource(file=log), interval=FAST)
    seen: list[tuple[list[str], bool]] = []
    feed.lines_added.connect(
        lambda lines: seen.append(
            (list(lines), threading.current_thread() is threading.main_thread())
        )
    )
    feed.start()
    try:
        qtbot.waitUntil(lambda: feed.buffer.lines() == ["one", "two"], timeout=3000)
    finally:
        feed.stop()
    assert seen and all(on_main for _lines, on_main in seen)


@pytest.mark.gui
def test_the_feed_keeps_the_tail_after_the_server_has_gone(qtbot, tmp_path) -> None:
    """Criterion 5: a server that dies on startup is diagnosable without a
    terminal. Its file outlives it, so a feed opened afterwards still shows
    the last words, a partial final line included."""
    log = tmp_path / "web.log"
    log.write_text("Traceback (most recent call last):\nOSError: port in use")
    feed = LogFeed(LogSource(file=log), interval=FAST)
    feed.start()
    try:
        qtbot.waitUntil(
            lambda: feed.buffer.lines()[-1:] == ["OSError: port in use"],
            timeout=3000,
        )
    finally:
        feed.stop()
    assert feed.buffer.lines()[0] == "Traceback (most recent call last):"


@pytest.mark.gui
def test_a_reader_waits_while_the_window_has_not_caught_up(qtbot) -> None:
    """LWSM-1515: after the first read nothing bounded how many chunks queued
    for the GUI thread, so a server in a tight loop could outpace the window.
    A reader past the limit waits until the window has taken what it sent."""
    feed = LogFeed(LogSource(), max_in_flight=10)
    sent = threading.Event()

    def reader() -> None:
        feed._send(b"one\n" * 2)
        feed._send(b"two\n")
        sent.set()

    thread = threading.Thread(target=reader, daemon=True)
    thread.start()
    try:
        assert not sent.wait(0.3), "the reader ran ahead of the window"
        qtbot.waitUntil(sent.is_set, timeout=3000)
        qtbot.waitUntil(lambda: feed.buffer.lines()[-1:] == ["two"], timeout=3000)
    finally:
        feed.stop()
        thread.join(5)


@pytest.mark.gui
def test_stopping_the_feed_releases_a_waiting_reader(qtbot) -> None:
    """The other half: stop() joins the reader on the GUI thread, which then
    cannot take queued text, so a reader waiting for room must be released."""
    feed = LogFeed(LogSource(), max_in_flight=1)
    feed._send(b"x\n")
    sent = threading.Event()
    thread = threading.Thread(
        target=lambda: (feed._send(b"y\n"), sent.set()), daemon=True
    )
    thread.start()
    assert not sent.wait(0.3)

    feed.stop()

    assert sent.wait(3), "a waiting reader was left blocked after stop"
    thread.join(5)


@pytest.mark.gui
def test_a_stopped_feed_delivers_nothing_it_had_queued(qtbot) -> None:
    """LWSM-1516: the reader queues text and failures for the GUI thread
    before stop() joins it, and they are taken after. A feed delivering them
    then put one project's output, or its failure, under the next one's name
    in a panel that had already moved on."""
    feed = LogFeed(LogSource())
    lines: list[list[str]] = []
    failures: list[tuple[str, str]] = []
    feed.lines_added.connect(lines.append)
    feed.failed.connect(lambda reason, detail: failures.append((reason, detail)))
    feed._send(b"late line\n")
    feed._send(b"half a line")
    feed._relay.error.emit("unreadable", "gone")

    feed.stop()
    qtbot.wait(50)

    assert lines == [], "a stopped feed delivered queued output"
    assert failures == [], "a stopped feed announced a queued failure"


@pytest.mark.gui
def test_a_source_with_neither_file_nor_unit_starts_nothing(qtbot) -> None:
    """A window with no supervisor has no log directory to name."""
    feed = LogFeed(LogSource())
    feed.start()
    feed.stop()
    assert feed.buffer.lines() == []


# --- LWSM-1036: which lines look like errors ----------------------------------


def test_the_usual_markers_find_the_usual_error_lines() -> None:
    """The four markers the roadmap names, as the runtimes print them."""
    matcher = ErrorMatcher()
    for line in (
        "Traceback (most recent call last):",
        "2026-11-05 10:00:01 ERROR app: database is locked",
        "CRITICAL: worker died",
        "java.lang.IllegalStateException: closed",
    ):
        assert matcher.matches(line), line
    for line in ("GET / 200", "Listening on port 5005", "0 errors, 0 warnings"):
        assert not matcher.matches(line), line


def test_a_marker_is_matched_as_written_never_as_a_pattern() -> None:
    """User input: `.` is a full stop, `(` is a bracket, and the case is the
    case typed. A regex reading would let `a.b` match `axb`, and a hostile
    pattern hang the panel."""
    matcher = ErrorMatcher(("a.b", "(x+x+)+y", "Fatal"))
    assert matcher.matches("saw a.b here")
    assert not matcher.matches("saw axb here")
    assert matcher.matches("literal (x+x+)+y")
    assert not matcher.matches("x" * 4000)
    assert not matcher.matches("fatal: lower case is not the marker")


@pytest.mark.parametrize(
    "line",
    [
        "Process finished with exit code 1",
        "server exited with code 3",
        "subprocess returned non-zero exit status 2.",
        "web.service: Main process exited, code=exited, status=1/FAILURE",
        "EXIT STATUS: 127",
    ],
)
def test_a_non_zero_exit_line_counts_even_with_no_markers(line: str) -> None:
    """Built in rather than a marker: "non-zero" is a number test, which a
    literal substring cannot express."""
    assert ErrorMatcher(()).matches(line)


@pytest.mark.parametrize(
    "line",
    [
        "Process finished with exit code 0",
        "web.service: Main process exited, code=exited, status=0/SUCCESS",
        "GET /health status 500",
        "exit codes are documented in README",
    ],
)
def test_a_clean_exit_or_an_http_status_is_not_an_error(line: str) -> None:
    """An HTTP status is a number after `status`, and the commonest line a web
    server prints; only an EXIT status counts."""
    assert not ErrorMatcher(()).matches(line)


def test_the_default_markers_are_the_settings_defaults() -> None:
    """One owner for the default set: `settings.py`, which may not import Qt."""
    from lwsm.settings import DEFAULT_ERROR_MARKERS

    assert ErrorMatcher().markers == DEFAULT_ERROR_MARKERS


# --- LWSM-1534: edge cases ----------------------------------------------------


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("a\x1b(Bb", "ab"),
        ("a\x1b)0b", "ab"),
        ("a\x1b7b\x1b8c", "abc"),
        ("a\x1bcb", "ab"),
        ("a\x1b=b\x1b>c", "abc"),
        ("a\x1bPq;secret\x1b\\b", "ab"),
        ("a\x1b_apc payload\x1b\\b", "ab"),
        ("a\x1b^pm payload\x1b\\b", "ab"),
        ("a\x1bXsos payload\x1b\\b", "ab"),
        ("a\x1b[31mb\x1b[0m", "ab"),
    ],
    ids=[
        "g0-charset",
        "g1-charset",
        "save-restore-cursor",
        "reset",
        "keypad-mode",
        "dcs",
        "apc",
        "pm",
        "sos",
        "csi-still-works",
    ],
)
def test_every_kind_of_escape_leaves_no_stray_text(raw: str, shown: str) -> None:
    """LWSM-1534: only two-character escapes in the Fe range were removed, so
    `ESC ( B` left "(B", `ESC 7` left a "7" and a DCS/APC/PM/SOS string left
    its payload."""
    assert LogBuffer().feed(raw + "\n") == [shown]


def test_a_flushed_fragment_ends_a_character_cut_in_half() -> None:
    """LWSM-1534: `flush` never decoded the decoder's last bytes, so a
    fragment ending inside a multi-byte character lost that character."""
    ring = LogBuffer()
    assert ring.feed_bytes(b"ab\xe2\x82") == []
    assert ring.flush() == ["ab�"]
    # A quiet flush leaves the line open (LWSM-1608), so the rest is its rest,
    # and the cut character is decoded with what follows.
    assert ring.feed_bytes(b"next\n") == ["ab�next"] and ring.replaced_last
    assert ring.feed_bytes(b"\xe2\x82\xac\n") == ["€"], "the decoder kept its state"


def test_a_truncate_or_replace_tells_the_reader_to_start_afresh(tmp_path) -> None:
    """LWSM-1534: a truncate or a replaced file is a new text, so what was
    held of the old one must not be joined to it."""
    log = tmp_path / "web.log"
    log.write_text("x" * 500 + "\n")
    restarts: list[int] = []
    collected = Collected()
    follower = FileFollower(
        log,
        collected.on_text,
        collected.on_error,
        interval=FAST,
        on_restart=lambda: restarts.append(1),
    )
    follower.start()
    try:
        wait_for(lambda: collected.joined().endswith("x\n"))
        assert restarts == []
        with log.open("r+") as out:
            out.truncate(0)
        wait_for(lambda: len(restarts) == 1)
        log.rename(tmp_path / "web.log.1")
        log.write_text("new\n")
        wait_for(lambda: len(restarts) == 2)
    finally:
        follower.stop()


def test_a_file_follower_gives_the_reason_a_log_was_refused(tmp_path, caplog) -> None:
    """LWSM-1534: `os.strerror(EMLINK)` turned "log path has another hard
    link" into "Too many links", and nothing was logged."""
    log = tmp_path / "web.log"
    log.write_text("x\n")
    (tmp_path / "other").hardlink_to(log)
    collected = Collected()
    with caplog.at_level("WARNING"):
        follower = follow_file(log, collected)
        try:
            wait_for(lambda: collected.errors)
        finally:
            follower.stop()
    assert collected.errors[0][0] == "unreadable"
    assert "hard link" in collected.errors[0][1]
    assert "hard link" in caplog.text


def test_a_passing_open_error_is_retried_not_final(tmp_path, monkeypatch) -> None:
    """LWSM-1591 (review row 08.4). Any `OSError` but a missing file ended the
    follower for good, so a moment out of file descriptors left the panel
    quiet until it was reopened. A refusal (a symlink, a hard link, another
    user's file) still ends it.

    Dies on treating EMFILE as a refusal."""
    log = tmp_path / "web.log"
    log.write_text("after the error\n")
    real = FileFollower._open
    failures = [OSError(errno.EMFILE, "Too many open files")]

    def flaky(self):
        if failures:
            raise failures.pop()
        return real(self)

    monkeypatch.setattr(FileFollower, "_open", flaky)
    collected = Collected()
    follower = follow_file(log, collected)
    try:
        wait_for(lambda: "after the error\n" in collected.joined())
    finally:
        follower.stop()
    assert collected.errors == []


def test_a_truncate_and_rewrite_within_one_poll_starts_again(tmp_path) -> None:
    """LWSM-1591 (review row 08.5). Only a size below the offset was read as a
    truncate, so a rotation followed by a write past the old offset before the
    next poll went unseen: the panel showed the new text from the old offset,
    a torn line.

    Dies on checking the size alone."""
    log = tmp_path / "web.log"
    log.write_text("old line\n")
    collected = Collected()
    restarts: list[int] = []
    follower = FileFollower(
        log,
        collected.on_text,
        collected.on_error,
        on_restart=lambda: restarts.append(1),
    )
    fd = os.open(log, os.O_RDONLY)
    try:
        offset = follower._read_from(fd, follower._first_offset(fd))
        with log.open("r+") as out:
            out.truncate(0)
            out.write("a new and longer first line\n")
        follower._read_from(fd, offset)
    finally:
        os.close(fd)
    assert restarts == [1]
    assert collected.joined() == "old line\na new and longer first line\n"


@pytest.mark.gui
def test_a_reader_still_running_after_its_feed_is_deleted_reports_safely(
    qtbot, tmp_path
) -> None:
    """LWSM-1591 (review row 08.10). `stop()` joins the reader with a time
    limit; one still stuck after it (a `pread` on a hung mount) reported
    later into a feed the panel had deleted, and an emit on a deleted object
    raises in the reader's thread.

    Dies on the reader emitting on the feed itself."""
    import shiboken6

    log = tmp_path / "web.log"
    log.write_text("x\n")
    feed = LogFeed(LogSource(file=log), interval=FAST)
    feed.start()
    follower = feed._follower
    feed.stop()
    shiboken6.delete(feed)

    follower._on_error("unreadable", "late")
    follower._on_restart()


def test_a_journal_follower_that_crashes_has_its_own_reason() -> None:
    """LWSM-1534: a crash was reported as "unreadable", which the panel words
    as "The log file cannot be read", for a service with no log file."""

    def popen(argv, **kwargs):
        raise RuntimeError("boom")

    collected = Collected()
    follower = JournalFollower(
        "web.service", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for(lambda: collected.errors)
    finally:
        follower.stop()
    assert collected.errors == [("journal-failed", "boom")]


@pytest.mark.gui
def test_a_bad_unit_name_is_reported_not_swallowed_in_a_slot(qtbot) -> None:
    """LWSM-1534: `journal_argv` raised inside `LogFeed.start`, which runs in a
    slot, where PySide6 swallows it; the panel was left half open."""
    feed = LogFeed(LogSource(unit="-bad unit"))
    failures: list[tuple[str, str]] = []
    feed.failed.connect(lambda reason, detail: failures.append((reason, detail)))
    feed.start()
    try:
        qtbot.waitUntil(lambda: bool(failures), timeout=3000)
    finally:
        feed.stop()
    assert failures[0][0] == "bad-unit"
    assert "-bad unit" in failures[0][1]


@pytest.mark.gui
def test_a_restart_releases_the_held_fragment_as_its_own_line(qtbot) -> None:
    """LWSM-1534: the half line of the old file is shown, not glued to the
    first line of the new one."""
    feed = LogFeed(LogSource())
    feed.buffer.feed_bytes(b"old tail")
    feed._relay.restart.emit()
    qtbot.waitUntil(lambda: feed.buffer.lines() == ["old tail"], timeout=3000)
    assert feed.buffer.feed_bytes(b"new\n") == ["new"]


@pytest.mark.gui
def test_a_feed_hears_its_file_follower_restart(qtbot, tmp_path) -> None:
    """LWSM-1534: the wiring from the follower's truncate to the feed."""
    log = tmp_path / "web.log"
    log.write_text("x" * 500 + "\n")
    feed = LogFeed(LogSource(file=log), interval=FAST)
    feed.start()
    try:
        qtbot.waitUntil(lambda: feed.buffer.lines() == ["x" * 500], timeout=3000)
        with qtbot.waitSignal(feed._relay.restart, timeout=3000):
            with log.open("r+") as out:
                out.truncate(0)
    finally:
        feed.stop()


# --- LWSM-1638: output that is hostile, or only unlucky ---------------------


def _python_steps(call) -> int:
    """How many lines of Python `call` runs, on any machine at any speed."""
    steps = 0

    def count(_frame, event, _arg):
        nonlocal steps
        steps += event == "line"
        return count

    before = sys.gettrace()
    sys.settrace(count)
    try:
        call()
    finally:
        sys.settrace(before)
    return steps


def test_a_carriage_return_in_every_escape_costs_time_in_proportion() -> None:
    """Twice the text is twice the work. Each CR was looked for in every escape
    before it, so 80,000 characters froze the window for eleven seconds."""

    def steps(count: int) -> int:
        ring = LogBuffer()
        return _python_steps(lambda: ring.feed("\x1b]\r\x07" * count))

    assert steps(1000) < 2.5 * steps(500)


def test_the_last_redraw_outside_an_escape_is_the_one_kept() -> None:
    """The cut must be the same one, found another way."""
    ring = LogBuffer()
    ring.feed("10%\r50%\x1b]8;;a\rb\x0790%\r\r\x1b]8;;c\rd\x07done\r")
    assert ring.flush() == ["done"]
    ring = LogBuffer()
    ring.feed("50%\x1b]8;;a\rb\x07 done")
    assert ring.flush() == ["50% done"]
    ring = LogBuffer()
    ring.feed("50%\x1b]8;;a\rb\x07 \x1b[1mdone")
    assert ring.flush() == ["50% done"]


@pytest.mark.parametrize("opening", ["\x1b]", "\x1bP", "\x1bX", "\x1b^", "\x1b_"])
def test_a_stray_string_opener_does_not_hide_what_follows_it(opening: str) -> None:
    """Binary bytes on stdout can hold one, and a plain log never ends it. The
    panel stayed empty for good. Once the source is quiet nothing is ending the
    string, so what it had taken is shown."""
    ring = LogBuffer()
    assert ring.feed(f"up{opening}\x01junk\nListening\nError: no database\n") == ["up"]
    assert ring.flush() == ["Listening", "Error: no database"]
    assert ring.feed("next\n") == ["next"], "the string was still open"
    assert ring.lines() == ["up", "Listening", "Error: no database", "next"]


def test_a_source_that_is_never_quiet_shows_its_lines_too() -> None:
    ring = LogBuffer()
    lines = [f"line {n}" for n in range(105)]
    assert ring.feed("\n".join(["\x1b]", *lines, ""])) == ["", *lines]


def test_a_last_word_with_no_newline_shows_after_a_stray_opener() -> None:
    ring = LogBuffer()
    ring.feed("\x1b]\nTraceback\nKeyErr")
    assert ring.flush(final=True) == ["Traceback", "KeyErr"]


@pytest.mark.parametrize("abort", ["\x18", "\x1a"], ids=["CAN", "SUB"])
def test_can_and_sub_end_a_string_as_on_a_terminal(abort: str) -> None:
    ring = LogBuffer()
    # The plain line after each shows that the string did not run on into it.
    assert ring.feed(f"\x1b]0;ti{abort}a\nplain\n") == ["a", "plain"]
    assert ring.feed(f"\x1bPq{abort}b\nplain\n") == ["b", "plain"]
    assert ring.feed(f"\x1b]52;c;abc\ndef{abort}ok\n") == ["", "ok"]
    assert ring.feed(f"\x1bPq\ndef{abort}ok\n") == ["", "ok"]


def test_what_an_ended_string_took_is_never_shown() -> None:
    """Not even when another opens on the line that ended it."""
    ring = LogBuffer()
    ring.feed("\x1b]52;c;\npayload\n\x07\x1b]\nListening\n")
    assert ring.flush() == ["Listening"]


def test_a_string_ended_in_an_unfinished_line_is_ended() -> None:
    """The line's last redraw is kept and the text before it cut, the string's
    end with it, so the rest read as payload."""
    ring = LogBuffer()
    ring.feed("\x1b]52;c;abc\n")
    ring.feed("def\x07ok\r50%")
    assert ring.feed("\nnext\n") == ["50%", "next"]


@pytest.mark.gui
def test_a_failure_s_detail_reaches_the_panel_translatable(qtbot) -> None:
    """LWSM-1478: through both signals, which as `str` deliver plain text."""
    feed = LogFeed(LogSource(compose_project="--help"))
    failures: list[tuple[str, str]] = []
    feed.failed.connect(lambda reason, detail: failures.append((reason, detail)))
    feed.start()
    try:
        qtbot.waitUntil(lambda: bool(failures), timeout=3000)
    finally:
        feed.stop()

    ((_reason, detail),) = failures
    assert detail == "refusing to read '--help': not a Compose name"
    with core_translated():
        assert shown(detail) == f"<{detail}>"


@pytest.mark.gui
def test_a_crashed_reader_s_reason_stays_translatable(qapp) -> None:
    """LWSM-1478."""

    class Failing(FileFollower):
        def _run(self) -> None:
            raise OSError(Message("%1 went away", "it"))

    collected = Collected()
    follower = Failing(Path("/nonexistent/log"), collected.on_text, collected.on_error)
    follower.start()
    try:
        wait_for(lambda: collected.errors)
    finally:
        follower.stop()

    detail = collected.errors[0][1]
    assert detail == "it went away"
    with core_translated():
        assert shown(detail) == "<it went away>"


# --- LWSM-1697: a progress line that never pauses ---------------------------


@pytest.mark.gui
def test_a_line_redrawn_without_a_pause_is_shown_meanwhile(qtbot) -> None:
    """Every read put the flush off again, so a download's progress stayed hidden
    until it paused. The next update is always here well inside the quiet time."""
    feed = LogFeed(LogSource())
    shown: list[str] = []
    feed.lines_added.connect(shown.extend)
    feed.last_line_replaced.connect(shown.append)
    updates = 0
    deadline = time.monotonic() + 10
    while len(shown) < 2 and time.monotonic() < deadline:
        updates += 1
        feed._on_text(f"\rupdate {updates}".encode())
        QCoreApplication.processEvents()
        time.sleep(0.005)
    feed.stop()

    assert len(shown) == 2, "nothing was shown while the line kept changing"
    assert feed.buffer.lines() == [shown[-1]], "the progress line is not one line"


@pytest.mark.gui
def test_showing_a_progress_line_does_not_show_an_open_escape_string(qtbot) -> None:
    """Only a source gone quiet proves a string open on an earlier line stray:
    the rest of this one's payload is still coming (LWSM-1638)."""
    feed = LogFeed(LogSource())
    shown: list[str] = []
    feed.lines_added.connect(shown.extend)
    feed._on_text(b"image:\x1b]1337;File=:first\nsecond")

    feed._unfinished.timeout.emit()
    assert shown == ["image:"]

    feed._on_text(b"\nthird\x07after\n")
    feed.stop()
    assert shown == ["image:", "after"]


@pytest.mark.integration
def test_a_reader_that_ends_when_asked_does_not_leave_its_plugin(tmp_path) -> None:
    """LWSM-1697: `stop()` now asks first and kills later. A leader reaped in
    between takes the group's number with it, and a plugin that ignored the first
    signal then ran on for ever."""
    plugin = (
        "import os, signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN); "
        f"open({str(tmp_path / 'new')!r}, 'w').write(str(os.getpid())); "
        f"os.rename({str(tmp_path / 'new')!r}, {str(tmp_path / 'pid')!r}); "
        "time.sleep(60)"
    )
    popen = fake_journal(
        "import subprocess, sys, time; "
        f"subprocess.Popen([sys.executable, '-c', {plugin!r}], "
        "stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL); time.sleep(60)"
    )
    collected = Collected()
    follower = ComposeFollower(
        "site", collected.on_text, collected.on_error, popen=popen
    )
    follower.start()
    try:
        wait_for((tmp_path / "pid").exists, timeout=30)
        follower.ask_to_end()
        wait_for(lambda: not follower.is_alive(), timeout=30)
    finally:
        follower.stop()

    pid = int((tmp_path / "pid").read_text(encoding="utf-8"))
    wait_for(lambda: not psutil.pid_exists(pid), timeout=30)
    assert collected.errors == []
