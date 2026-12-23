"""Following a project's output into a bounded ring, for the log panel.

Core module — `QtCore` only, never `QtWidgets` (`docs/standards/coding-overrides.md
§ O1`), so all of it is tested without a display. The panel that shows it is
`logpanel.py`.

Contract: `docs/design.md § Observability` (the ring of the last 2000 lines,
kept after the server exits) and ADR-0003's verb table, whose logs row gives
the sources:

- a process-managed project's own log file, which `Supervisor` writes and
  names (`Supervisor.log_path_for`);
- a service-managed project's journal, `journalctl --user` for its unit; and
- a Compose project's containers, through `docker compose logs` (LWSM-1628).

Each source is followed on a plain thread of its own, which hands text to a
callback. `LogFeed` turns those callbacks into a queued Qt signal, so nothing
on the follower's thread touches a widget (`§ O2`). LWSM-1015.
"""

from __future__ import annotations

import codecs
import contextlib
import errno
import os
import re
import signal
import subprocess
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP, QObject, Qt, QTimer, Signal

from lwsm import compose
from lwsm.applog import get_logger, open_private_regular
from lwsm.configfile import DISPLAY_CONTROL_CLASS
from lwsm.message import Message, why
from lwsm.scanner import MAX_SOURCE_LINE_CHARS, valid_unit_name
from lwsm.settings import DEFAULT_ERROR_MARKERS
from lwsm.supervisor import docker_env

log = get_logger(__name__)

# design.md § Observability: "the last N lines (default 2000)".
MAX_LINES = 2000

# design.md § Detection rules: "the LogPanel elides at" the canonical per-line
# limit, so one number governs every untrusted string the app shows.
MAX_LINE_CHARS = MAX_SOURCE_LINE_CHARS

# How often a file is checked for growth. A quarter-second reads as live and
# costs one `fstat` per tick on one file, since only one panel is open.
POLL_SECONDS = 0.25

# How much of an existing file is read on opening. 2000 lines of a typical
# server's output is far less; a log nothing capped can be gigabytes, and
# reading it all to keep the tail would stall the panel.
INITIAL_BYTES = 2 * 1024 * 1024

_READ_CHUNK = 64 * 1024
# The bytes just before the read offset, kept and compared each poll: a file
# truncated and written past the old offset between two polls is not smaller,
# but those bytes changed (LWSM-1591).
_MARK_BYTES = 64
# The open's own refusals (`applog.open_private_regular`), plus a symlink's
# ELOOP: a file this app must not follow. Any other error may pass, so it is
# retried, as a missing file is (LWSM-1591).
_REFUSALS = frozenset({errno.ELOOP, errno.EINVAL, errno.EMLINK, errno.EPERM})

# How long a stopped journal reader gets after SIGTERM before SIGKILL.
STOP_WAIT_SECONDS = 2.0
_END_POLL_SECONDS = 0.01

# CSI (colours, cursor moves), OSC (window titles, ended by BEL or ST), the
# other string sequences (DCS, SOS, PM and APC, ended by ST, their payload
# going with them; CAN and SUB abort any string, as on a terminal), and any
# other escape: intermediates then a final, as in
# `ESC ( B`, or a lone final, as in `ESC 7`, `ESC c` and `ESC =`. Then every C0
# control but tab, and DEL.
_ESCAPES = re.compile(
    r"\x1b\[[0-?]*[ -/]*[@-~]"
    r"|\x1b\][^\x07\x18\x1a\x1b]*(?:[\x07\x18\x1a]|\x1b\\)?"
    r"|\x1b[PX^_][^\x18\x1a\x1b]*(?:[\x18\x1a]|\x1b\\)?"
    r"|\x1b[ -/]*[0-~]?"
)
_CONTROLS = re.compile(r"[\x00-\x08\x0b-\x1f\x7f]")
# An OSC string, or a DCS, SOS, PM or APC string, still open at the end of a
# line: its payload runs on into the next (LWSM-1608). Each `_ESCAPES` stops
# where these do.
_OPEN_OSC = re.compile(r"\x1b\][^\x07\x18\x1a\x1b]*\Z")
_OPEN_DCS = re.compile(r"\x1b[PX^_][^\x18\x1a\x1b]*\Z")
_OSC_END = re.compile(r"[\x07\x18\x1a\x1b]")
_DCS_END = re.compile(r"[\x18\x1a\x1b]")
# Either kind of string where something ends it, up to that end.
_ENDED_STRING = re.compile(
    r"\x1b\][^\x07\x18\x1a\x1b]*(?=[\x07\x18\x1a\x1b])"
    r"|\x1b[PX^_][^\x18\x1a\x1b]*(?=[\x18\x1a\x1b])"
)
# What is left of `configfile`'s display set once those are gone, tab aside:
# C1, the line separators and the direction controls. Shown as U+FFFD, as a
# name is: a line ending in U+202E reversed the panel's own "Last error: %1"
# after it (LWSM-1515).
_SHOWN_CONTROLS = re.compile(rf"(?!\t){DISPLAY_CONTROL_CLASS}")

# The most of an unfinished line the ring holds. Only the text after its last
# carriage return is ever shown, and that is cut at MAX_LINE_CHARS; the rest
# is room for escapes, which go before the cut. Without a bound, a progress
# line redrawn with CR and never LF grew without limit, and every read
# re-copied it on the GUI thread (LWSM-1515).
MAX_PARTIAL_CHARS = 4 * MAX_LINE_CHARS

# How many lines a string left open may take before it is judged a stray
# `ESC ]`, from binary bytes say, and what it took is shown after all. A real
# payload with newlines in it, an image, is rarely longer.
MAX_HELD_LINES = 100

# Bytes a follower may have sent that the GUI thread has not yet taken. Past
# it the reader waits, so a server in a tight loop cannot outpace the window
# (LWSM-1515). Eight reads: the rates were not measured, and this only has to
# be a bound, not a tuned one.
MAX_BYTES_IN_FLIGHT = 8 * _READ_CHUNK

# The reasons a follower gives up, as facts rather than sentences: the panel
# composes the words, so they stay translatable (the controller's
# `action_done` makes the same split).
UNREADABLE = "unreadable"
NO_JOURNAL = "no-journal"
JOURNAL_ENDED = "journal-ended"
# The journal follower's own thread crashed, or its unit name was refused: not
# a log file the panel can call unreadable.
JOURNAL_FAILED = "journal-failed"
BAD_UNIT = "bad-unit"
# The same three for a Compose project's output, which Docker keeps.
NO_DOCKER = "no-docker"
COMPOSE_ENDED = "compose-ended"
COMPOSE_FAILED = "compose-failed"


def _clean(line: str) -> str:
    """One line as a plain-text view should show it.

    A carriage return redraws a line in place on a terminal, so a progress bar
    is the text after the last one. Escapes go first, so a CR inside one, as
    in an OSC 8 link target, cuts nothing (LWSM-1608), and before the length
    cap, so the cap counts what is shown.
    """
    line = _ESCAPES.sub("", line)
    line = line.rstrip("\r").rsplit("\r", 1)[-1]
    line = _CONTROLS.sub("", line)
    line = _SHOWN_CONTROLS.sub("�", line)
    if len(line) > MAX_LINE_CHARS:
        line = line[: MAX_LINE_CHARS - 1] + "…"
    return line


# A non-zero exit, in the words runtimes and systemd use for one: "exit code
# 1", "exited with code 3", "exit status: 2", and systemd's "code=exited,
# status=1/FAILURE". Fixed by us, never user input, and linear: no group is
# repeated and the digit runs are bounded. `status` alone is not enough — an
# HTTP access log prints "status 500" on every line.
_EXIT_LINE = re.compile(
    r"\bexit(?:ed)?(?: with)?(?: exit)? (?:code|status):? ?(-?\d{1,9})\b"
    r"|\bcode=exited, status=(\d{1,9})\b",
    re.IGNORECASE,
)


class ErrorMatcher:
    """Which output lines look like errors (LWSM-1036).

    A line is an error when it contains one of `markers` exactly as written —
    a substring, case and all, never a pattern, because markers are user
    input (`settings.DEFAULT_ERROR_MARKERS` says why) — or when it reports a
    non-zero exit, which no substring can express.
    """

    def __init__(self, markers: tuple[str, ...] = DEFAULT_ERROR_MARKERS) -> None:
        self.markers = markers

    def matches(self, line: str) -> bool:
        if any(marker in line for marker in self.markers):
            return True
        return any(
            int(code) != 0
            for found in _EXIT_LINE.finditer(line)
            for code in found.groups()
            if code is not None
        )


class LogBuffer:
    """The last `max_lines` complete lines, and the fragment after them.

    A fragment released by `flush` stays the last line until a newline ends
    it, as on a terminal: more of it replaces that line rather than adding
    one, so a progress line redrawn once a second does not fill the ring
    (LWSM-1608). `replaced_last` says whether the last call's first line
    did so.

    Lines inside an escape string an earlier line left open are its payload and
    are held back, then dropped once it ends. If the source goes quiet first, or
    `MAX_HELD_LINES` are held, nothing was ending it and they are shown: a stray
    `ESC ]` must not hide a server's output.
    """

    def __init__(self, max_lines: int = MAX_LINES) -> None:
        self._lines: deque[str] = deque(maxlen=max_lines)
        self._partial = ""
        # Incremental, so a character split across two reads decodes whole.
        self._decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")
        # The last ring line is `_partial` as flushed, and more may follow.
        self._shown_partial = False
        # Text came since the flush, so another flush has something new.
        self._partial_grew = False
        # Where an escape string left open at the end of a line ends.
        self._string_end: re.Pattern[str] | None = None
        # What that string has taken so far, cleaned.
        self._held: list[str] = []
        self.replaced_last = False

    def feed_bytes(self, data: bytes) -> list[str]:
        return self.feed(self._decoder.decode(data))

    def feed(self, text: str) -> list[str]:
        """Add `text`; return the lines it completed, cleaned, in order."""
        pieces = (self._partial + text).split("\n")
        rest = pieces.pop()
        shown = [self._completed(piece) for piece in pieces]
        # After the lines before it, which say whether a string is open here.
        outside = self._after_carried(rest)
        if outside is not None:
            self._close_string()
            rest = outside
        self._partial = _bounded_partial(rest)
        self._partial_grew = self._partial_grew or bool(text)
        replacing = self._shown_partial and bool(shown) and bool(shown[0])
        added = [line for lines in shown for line in lines]
        if pieces:
            self._shown_partial = self._partial_grew = False
        return self._keep(added, replacing)

    def flush(self, *, final: bool = False) -> list[str]:
        """Release a fragment no newline has followed.

        Called once a source has gone quiet: a server's last words are often
        written with no newline, and holding them for one would hide them for
        ever. The line stays open, so more of it replaces it (LWSM-1608).
        `final` ends it, for a source that restarted or failed: what follows
        is a new text. Lines a string still open has held come out first.
        """
        if final:
            # Bytes held back for a character cut in half become U+FFFD here.
            self._partial += self._decoder.decode(b"", final=True)
            text = self._partial
        else:
            # U+FFFD for now; decoded whole if the rest of it comes.
            cut = "\N{REPLACEMENT CHARACTER}" if self._decoder.getstate()[0] else ""
            text = self._partial + cut
        replacing = self._shown_partial
        released = self._close_string()
        if text and (self._partial_grew or not self._shown_partial):
            released.append(_clean(text))
            self._shown_partial, self._partial_grew = True, False
        if final:
            self._partial = ""
            self._shown_partial = self._partial_grew = False
        return self._keep(released, replacing)

    def show_unfinished(self) -> list[str]:
        """Release the fragment while its source is still writing (LWSM-1697).

        A progress line redrawn without a pause never goes quiet. A string an
        earlier line left open is not closed here, as `flush` does: more of its
        payload may be on the way.
        """
        return [] if self._string_end is not None else self.flush()

    def _keep(self, lines: list[str], replacing: bool) -> list[str]:
        self.replaced_last = replacing and bool(lines) and bool(self._lines)
        if self.replaced_last:
            self._lines[-1] = lines[0]
            self._lines.extend(lines[1:])
        else:
            self._lines.extend(lines)
        return lines

    def _after_carried(self, line: str) -> str | None:
        """`line` without the payload of a string a line before it left open,
        or None when it is all payload."""
        if self._string_end is None:
            return line
        found = self._string_end.search(line)
        if found is None:
            return None
        # BEL, CAN and SUB end the string; ESC is the first byte of ST or of the
        # next escape, which `_ESCAPES` then removes.
        return line[found.start() if found.group() == "\x1b" else found.end() :]

    def _completed(self, line: str) -> list[str]:
        """The lines to show, cleaned, now that `line` has its newline."""
        outside = self._after_carried(line)
        if outside is None:
            self._held.append(_clean(line))
            return self._close_string() if len(self._held) >= MAX_HELD_LINES else []
        self._close_string()
        if _OPEN_OSC.search(outside):
            self._string_end = _OSC_END
        elif _OPEN_DCS.search(outside):
            self._string_end = _DCS_END
        return [_clean(outside)]

    def _close_string(self) -> list[str]:
        """Close the open string, if any, and return what it had taken."""
        held, self._held, self._string_end = self._held, [], None
        return held

    def lines(self) -> list[str]:
        return list(self._lines)


def _bounded_partial(partial: str) -> str:
    """The part of an unfinished line `_clean` could still show, capped.

    The text after the last carriage return outside an escape, except one at
    the very end, which may be the first half of a CRLF split across two
    reads. A CR inside an escape, or inside a string still open, cuts nothing
    (LWSM-1608).
    """
    body = partial.rstrip("\r")
    # The text between two escapes, one stretch at a time, so the work grows
    # with the length alone: this runs on the GUI thread, on any project's output.
    cut = outside = 0
    for found in _ESCAPES.finditer(body):
        cut = max(cut, body.rfind("\r", outside, found.start()) + 1)
        outside = found.end()
    cut = max(cut, body.rfind("\r", outside) + 1)
    kept = body[cut:] + partial[len(body) :]
    if len(kept) > MAX_PARTIAL_CHARS:
        # Or the cap could cut off a string's end and keep its start, and the lines
        # that follow would be taken for its payload.
        kept = _ENDED_STRING.sub("", kept)
    return kept[:MAX_PARTIAL_CHARS]


@dataclass(frozen=True)
class LogSource:
    """Where one project's output is read from.

    `unit` wins when set: a service-managed project has no log file of ours
    (ADR-0003). Neither set means there is nowhere to read — a window built
    with no supervisor. `output_unavailable` is design.md's `running
    (foreign)` case: the running server's output goes somewhere this app
    cannot see, though the file may still hold earlier output.
    """

    file: Path | None = None
    unit: str | None = None
    output_unavailable: bool = False
    # A Compose project's name, from its containers' label: Docker keeps their
    # output (LWSM-1628 § 4.7). Set, it wins over `file`.
    compose_project: str | None = None
    # Which run of that project this is, counted by the app: containers whose
    # output ended and that run again have a new one.
    run: int = 0

    @property
    def readable(self) -> bool:
        """Whether there is anywhere to read from."""
        return not (self.file is self.unit is self.compose_project is None)


def journal_argv(unit: str) -> list[str]:
    """`journalctl --user --unit=<unit> --follow`, ADR-0003's logs row.

    `--unit=<unit>`, glued, rather than `systemctl`'s `-- <unit>`: `--unit` takes
    `--` as its own argument and the unit then becomes a journal match, which
    journalctl refuses (measured 2026-11-05, systemd 261). Glued, a name
    beginning with `-` is the option's value and never an option of its own;
    `valid_unit_name` refuses such a name as well.

    `--output=cat` shows the message alone, as the log file does.
    """
    if not valid_unit_name(unit):
        raise ValueError(f"refusing to read {unit!r}: not a unit name")
    return [
        "journalctl",
        "--user",
        f"--unit={unit}",
        "--follow",
        f"--lines={MAX_LINES}",
        "--output=cat",
        "--no-pager",
    ]


TextSink = Callable[[bytes], None]
ErrorSink = Callable[[str, str], None]


class _Follower:
    """A daemon thread with a stop flag, the shape both followers share."""

    def __init__(self, on_text: TextSink, on_error: ErrorSink) -> None:
        self._on_text = on_text
        self._on_error = on_error
        self._stopping = threading.Event()
        self._thread = threading.Thread(target=self._guarded, daemon=True)

    # The reason given when `_run` raises: what the panel calls that source.
    _crash_reason = UNREADABLE

    def start(self) -> None:
        self._thread.start()

    def is_alive(self) -> bool:
        return self._thread.is_alive()

    def _guarded(self) -> None:
        # A plain thread prints an escaping exception and dies silently; the
        # panel would then wait for output for ever. Report it instead.
        try:
            self._run()
        except Exception as exc:
            log.exception("the log follower stopped")
            self._on_error(self._crash_reason, why(exc))

    def _run(self) -> None:
        raise NotImplementedError

    def ask_to_end(self) -> None:
        """Begin `stop()` without waiting for any of it."""
        self._stopping.set()

    def stop(self) -> None:
        """End the reader and wait until it is gone, or for a bounded time."""
        raise NotImplementedError

    def _join(self) -> None:
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(STOP_WAIT_SECONDS + 1.0)


class FileFollower(_Follower):
    """Follow one of our own log files: read its tail, then what is added.

    Opened through `open_private_regular`, the discipline every log of ours
    has: a symlink, a hard link, a FIFO or a file of another user's at the
    path is refused, never followed (LWSM-1049). The open is retried while the
    file does not exist, so a panel opened before the first start shows it.

    Two things change a file under a follower. `Supervisor.rotate_if_needed`
    truncates it IN PLACE, so a size below the offset, or changed bytes just
    before it, means "start again from the top". Something replacing it
    changes the inode, so the path is reopened. What was already read stays
    in the ring either way.
    """

    def __init__(
        self,
        path: Path,
        on_text: TextSink,
        on_error: ErrorSink,
        *,
        interval: float = POLL_SECONDS,
        initial_bytes: int = INITIAL_BYTES,
        on_restart: Callable[[], None] | None = None,
    ) -> None:
        super().__init__(on_text, on_error)
        self._on_restart = on_restart
        self._path = Path(path)
        self._interval = interval
        self._initial_bytes = initial_bytes
        self._mark = b""

    def stop(self) -> None:
        self._stopping.set()
        self._join()

    def _open(self) -> int | None:
        try:
            return open_private_regular(self._path, os.O_RDONLY)
        except FileNotFoundError:
            return None

    def _run(self) -> None:
        fd: int | None = None
        offset = 0
        retry_noted = False
        try:
            while not self._stopping.is_set():
                if fd is None:
                    try:
                        fd = self._open()
                    except OSError as exc:
                        # `strerror` is the refusal's own words ("log path has
                        # another hard link"); the errno's would be "Too many
                        # links".
                        reason = exc.strerror or os.strerror(exc.errno or errno.EIO)
                        if exc.errno not in _REFUSALS:
                            if not retry_noted:
                                retry_noted = True
                                log.warning(
                                    "cannot open %s yet, retrying: %s",
                                    self._path,
                                    reason,
                                )
                            self._stopping.wait(self._interval)
                            continue
                        log.warning("refusing to follow %s: %s", self._path, reason)
                        self._on_error(UNREADABLE, reason)
                        return
                    if fd is not None:
                        offset = self._first_offset(fd)
                if fd is not None:
                    offset = self._read_from(fd, offset)
                    if self._replaced(fd):
                        os.close(fd)
                        fd = None
                        self._restarted()
                        continue
                self._stopping.wait(self._interval)
        finally:
            if fd is not None:
                os.close(fd)

    def _first_offset(self, fd: int) -> int:
        """Where to start: the top, or the first whole line of the tail."""
        size = os.fstat(fd).st_size
        if size <= self._initial_bytes:
            first = 0
        else:
            start = size - self._initial_bytes
            head = os.pread(fd, self._initial_bytes, start)
            newline = head.find(b"\n")
            first = size if newline < 0 else start + newline + 1
        begin = max(0, first - _MARK_BYTES)
        self._mark = os.pread(fd, first - begin, begin) if first else b""
        return first

    def _read_from(self, fd: int, offset: int) -> int:
        size = os.fstat(fd).st_size
        if size < offset or not self._unchanged_before(fd, offset):
            offset = 0  # truncated in place by a rotation
            self._mark = b""
            self._restarted()
        while offset < size and not self._stopping.is_set():
            chunk = os.pread(fd, min(_READ_CHUNK, size - offset), offset)
            if not chunk:
                break
            offset += len(chunk)
            self._mark = (self._mark + chunk)[-_MARK_BYTES:]
            self._on_text(chunk)
        return offset

    def _unchanged_before(self, fd: int, offset: int) -> bool:
        """Whether the bytes read last still end at `offset`."""
        mark = self._mark
        if not mark or offset < len(mark):
            return True
        return os.pread(fd, len(mark), offset - len(mark)) == mark

    def _restarted(self) -> None:
        """Say the text starts again, so a held fragment is not joined to it."""
        if self._on_restart is not None:
            self._on_restart()

    def _replaced(self, fd: int) -> bool:
        try:
            now = os.stat(self._path, follow_symlinks=False)
        except FileNotFoundError:
            return True
        held = os.fstat(fd)
        return (now.st_dev, now.st_ino) != (held.st_dev, held.st_ino)


Popen = Callable[..., subprocess.Popen[bytes]]


class CommandFollower(_Follower):
    """Follow a command that prints a source's last lines and then each new one.

    Its own session (`§ O4`): it outlives the call that starts it, and is
    stopped by `stop()`, never left behind. stderr is merged so a reader that
    cannot open its source says why in the panel.
    """

    # The reasons given when the command cannot be run, and when it ends.
    _missing_reason: str
    _ended_reason: str

    def __init__(
        self,
        argv: list[str],
        on_text: TextSink,
        on_error: ErrorSink,
        *,
        popen: Popen | None = None,
        env: dict[str, str] | None = None,
    ) -> None:
        super().__init__(on_text, on_error)
        self._argv = argv
        # Only what differs from this app's own: a journal reader's call is as
        # it was before there was a second kind.
        self._where = {} if env is None else {"env": env, "cwd": "/"}
        self._popen = popen if popen is not None else subprocess.Popen
        self._process: subprocess.Popen[bytes] | None = None
        self._lock = threading.Lock()

    def _run(self) -> None:
        with self._lock:
            if self._stopping.is_set():
                return
            try:
                process = self._popen(
                    self._argv,
                    stdin=subprocess.DEVNULL,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                    **self._where,
                )
            except OSError as exc:
                log.warning("could not read a log (argv %r): %s", self._argv, exc)
                self._on_error(self._missing_reason, str(exc))
                return
            self._process = process
            log.info("reading a log as pid %d (argv %r)", process.pid, self._argv)
        stdout = process.stdout
        if stdout is None:  # cannot happen with stdout=PIPE; a fake may omit it
            self._on_error(self._missing_reason, "no output pipe")
            return
        fd = stdout.fileno()
        while True:
            chunk = os.read(fd, _READ_CHUNK)
            if not chunk:
                break
            self._on_text(chunk)
        _ended(process, None)
        with self._lock:
            if self._stopping.is_set():
                # `stop()` reaps it, once it has killed what is left of the group.
                return
            code = process.wait()
        log.info(
            "reading a log, pid %d, ended by itself with code %d", process.pid, code
        )
        self._on_error(self._ended_reason, str(code))

    def ask_to_end(self) -> None:
        """Signal the command's whole group: `docker compose` is `docker` and a
        plugin it started, which a kill of the first alone leaves running."""
        with self._lock:
            if self._stopping.is_set():
                return
            self._stopping.set()
            process = self._process
            # Reaped only under this lock. Until then the leader's number, which
            # is the group's, cannot name anything else (ADR-0003).
            if process is not None and process.returncode is None:
                with contextlib.suppress(OSError):
                    os.killpg(process.pid, signal.SIGTERM)

    def stop(self) -> None:
        self.ask_to_end()
        with self._lock:
            process = self._process
            if process is not None and process.returncode is None:
                with contextlib.suppress(OSError):
                    ended = _ended(process, STOP_WAIT_SECONDS)
                    # Sent either way, for what the first left in the group.
                    os.killpg(process.pid, signal.SIGKILL)
                    log.info(
                        "stopped reading a log, pid %d%s",
                        process.pid,
                        "" if ended else ": it had to be killed",
                    )
                process.wait()
        self._join()
        if process is not None and process.stdout is not None:
            process.stdout.close()


def _ended(process: subprocess.Popen[bytes], seconds: float | None) -> bool:
    """Wait for `process` to end, for at most `seconds`, without reaping it.
    Whether it has."""
    flags = os.WEXITED | os.WNOWAIT
    deadline = None if seconds is None else time.monotonic() + seconds
    try:
        if deadline is None:
            os.waitid(os.P_PID, process.pid, flags)
            return True
        while os.waitid(os.P_PID, process.pid, flags | os.WNOHANG) is None:
            if time.monotonic() >= deadline:
                return False
            time.sleep(_END_POLL_SECONDS)
    except ChildProcessError:
        pass  # reaped by the other thread
    return True


class JournalFollower(CommandFollower):
    """Follow a systemd user unit's journal through `journalctl`."""

    _crash_reason = JOURNAL_FAILED
    _missing_reason = NO_JOURNAL
    _ended_reason = JOURNAL_ENDED

    def __init__(
        self,
        unit: str,
        on_text: TextSink,
        on_error: ErrorSink,
        *,
        popen: Popen | None = None,
    ) -> None:
        # `journal_argv` raises ValueError, which `LogFeed.start` catches.
        super().__init__(journal_argv(unit), on_text, on_error, popen=popen)


class ComposeFollower(CommandFollower):
    """Follow a Compose project's output through `docker compose logs`, run from
    `/` so that it reads no project file (LWSM-1628 § 4.7)."""

    _crash_reason = COMPOSE_FAILED
    _missing_reason = NO_DOCKER
    _ended_reason = COMPOSE_ENDED

    def __init__(
        self,
        project_name: str,
        on_text: TextSink,
        on_error: ErrorSink,
        *,
        popen: Popen | None = None,
    ) -> None:
        argv = compose.log_command(project_name, MAX_LINES)
        if argv is None:
            raise ValueError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "refusing to read %1: not a Compose name"
                    ),
                    repr(project_name),
                )
            )
        super().__init__(list(argv), on_text, on_error, popen=popen, env=docker_env())


class _FeedRelay(QObject):
    """The signals a reader thread emits on, owned by no window (LWSM-1591).

    `LogFeed.stop()` joins the reader with a time limit, and the panel then
    deletes the feed. A reader still stuck after that (a read on a hung
    mount) reported into the deleted feed, and an emit on a deleted object
    raises in the reader's thread. Parentless, this lives as long as the
    reader holds it, and the feed's slots are disconnected when the feed goes.
    """

    # Bytes, not text: a read can end inside a multi-byte character, and the
    # ring's incremental decoder is what puts it back together.
    text = Signal(object)
    # `object`, here and on `LogFeed.failed`: the detail may be a `Message`.
    error = Signal(str, object)
    # The file was truncated or replaced: what is held of the old text ends.
    restart = Signal()
    # The reader `LogFeed.stop_soon` was asked to end is gone.
    ended = Signal()


class LogFeed(QObject):
    """One project's source, followed into a `LogBuffer`, as Qt signals.

    Lines reach `lines_added` on the thread this object lives on — the GUI
    thread — because the follower's callbacks emit a private signal connected
    QUEUED. The ring is touched only there, so it needs no lock.

    A fragment left without a newline is flushed once the source has been
    quiet for two ticks, so a server's last words show even when it died
    mid-line. One that keeps growing, as a progress line does, is shown every
    two ticks meanwhile.
    """

    lines_added = Signal(list)
    # The last line was a fragment a quiet flush released, and more of it
    # came: this is its new text (LWSM-1608).
    last_line_replaced = Signal(str)
    # (reason, detail): one of the module's reason constants, and what the
    # system said.
    failed = Signal(str, object)
    # This feed, once `stop_soon` has nothing left to wait for.
    stopped = Signal(object)

    def __init__(
        self,
        source: LogSource,
        parent: QObject | None = None,
        *,
        interval: float = POLL_SECONDS,
        popen: Popen | None = None,
        max_in_flight: int = MAX_BYTES_IN_FLIGHT,
    ) -> None:
        super().__init__(parent)
        self.source = source
        self.buffer = LogBuffer()
        # Bytes sent by the reader and not yet taken on this thread, and the
        # flag that releases a reader waiting on them once the feed stops:
        # stop() joins the reader here, where queued text cannot be taken.
        self._max_in_flight = max_in_flight
        self._in_flight = 0
        self._room = threading.Condition()
        self._closing = False
        self._interval = interval
        self._popen = popen
        self._follower: FileFollower | CommandFollower | None = None
        # Waits for the follower to go, after `stop_soon`.
        self._ender: threading.Thread | None = None
        self._relay = _FeedRelay()
        queued = Qt.ConnectionType.QueuedConnection
        self._relay.text.connect(self._on_text, queued)
        self._relay.error.connect(self._on_error, queued)
        self._relay.restart.connect(self._on_restart, queued)
        self._relay.ended.connect(self._on_ended, queued)
        # Restarted by every read, so it fires only once the source has been
        # quiet for two ticks.
        self._quiet = QTimer(self)
        self._quiet.setSingleShot(True)
        self._quiet.setInterval(max(1, int(interval * 2000)))
        self._quiet.timeout.connect(self._flush)
        # Not restarted by a read, so it fires however fast they come.
        self._unfinished = QTimer(self)
        self._unfinished.setSingleShot(True)
        self._unfinished.setInterval(self._quiet.interval())
        self._unfinished.timeout.connect(self._show_unfinished)

    def start(self) -> None:
        with self._room:
            self._closing = False
        source = self.source
        if source.unit is not None:
            try:
                self._follower = JournalFollower(
                    source.unit, self._send, self._relay.error.emit, popen=self._popen
                )
            except ValueError as exc:
                # A hand-edited unit name. This runs in a slot, where PySide6
                # swallows an exception and nothing would say why.
                log.warning("not following the journal: %s", exc)
                self._relay.error.emit(BAD_UNIT, source.unit)
                return
        elif source.compose_project is not None:
            try:
                self._follower = ComposeFollower(
                    source.compose_project,
                    self._send,
                    self._relay.error.emit,
                    popen=self._popen,
                )
            except ValueError as exc:
                log.warning("not following a Compose project: %s", exc)
                self._relay.error.emit(COMPOSE_FAILED, why(exc))
                return
        elif source.file is not None:
            self._follower = FileFollower(
                source.file,
                self._send,
                self._relay.error.emit,
                interval=self._interval,
                on_restart=self._relay.restart.emit,
            )
        else:
            return
        self._follower.start()

    def stop(self) -> None:
        """End the reader and wait for it, or for one `stop_soon` began on."""
        self._take_no_more()
        ender, self._ender = self._ender, None
        follower, self._follower = self._follower, None
        if ender is not None:
            ender.join()
        elif follower is not None:
            follower.stop()

    def stop_soon(self) -> None:
        """End the reader without holding the window: `docker` can take seconds
        to go (LWSM-1697). `stopped` says when it has.

        Until then the caller keeps this feed. A thread that dropped the last hold
        on it would free Qt objects off the GUI thread (LWSM-1580).
        """
        self._take_no_more()
        follower = self._follower
        if follower is None:
            self.stopped.emit(self)
            return
        follower.ask_to_end()
        self._ender = threading.Thread(target=self._end, args=(follower,), daemon=True)
        self._ender.start()

    def _end(self, follower: FileFollower | CommandFollower) -> None:
        """On a thread of its own: only the relay is safe to emit on."""
        try:
            follower.stop()
        except Exception:
            log.exception("a log reader could not be stopped")
        self._relay.ended.emit()

    def _on_ended(self) -> None:
        if self._ender is None:
            return  # `stop()` came first and waited for it
        self.stop()
        self.stopped.emit(self)

    def _take_no_more(self) -> None:
        self._quiet.stop()
        self._unfinished.stop()
        with self._room:
            self._closing = True
            self._room.notify_all()

    def _flush(self, *, final: bool = False) -> None:
        self._emit(self.buffer.flush(final=final))

    def _show_unfinished(self) -> None:
        self._emit(self.buffer.show_unfinished())

    def _emit(self, lines: list[str]) -> None:
        if lines and self.buffer.replaced_last:
            self.last_line_replaced.emit(lines[0])
            lines = lines[1:]
        if lines:
            self.lines_added.emit(lines)

    def _send(self, data: bytes) -> None:
        """The reader's sink: wait while the window is behind, then queue.

        Runs on the reader's thread. A chunk is sent whenever nothing is in
        flight, so one larger than the limit still goes.
        """
        with self._room:
            while (
                self._in_flight
                and self._in_flight + len(data) > self._max_in_flight
                and not self._closing
            ):
                self._room.wait()
            if self._closing:
                return
            self._in_flight += len(data)
        self._relay.text.emit(data)

    def _on_text(self, data: bytes) -> None:
        # Text and failures the reader queued before stop() joined it arrive
        # after it, when whoever showed this feed may have moved on to
        # another project (LWSM-1516). Only this thread sets the flag, so it
        # is read here without the lock.
        if self._closing:
            return
        with self._room:
            self._in_flight = max(0, self._in_flight - len(data))
            self._room.notify_all()
        self._emit(self.buffer.feed_bytes(data))
        self._quiet.start()
        if not self._unfinished.isActive():
            self._unfinished.start()

    def _on_restart(self) -> None:
        if not self._closing:
            self._flush(final=True)

    def _on_error(self, reason: str, detail: str) -> None:
        if self._closing:
            return
        self._flush(final=True)
        self.failed.emit(reason, detail)
