"""Application log: the manager's own diary, distinct from the per-project
server logs (ADR-0003). Contract: `docs/design.md § Observability`."""

from __future__ import annotations

import contextlib
import copy
import errno
import io
import logging
import os
import stat
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import cast

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm.configfile import prepare_config_dir
from lwsm.message import Message

LOGGER_NAME = "lwsm"
MAX_BYTES = 1024 * 1024
BACKUP_COUNT = 5
_LINE_FORMAT = "%(asctime)s %(levelname)-8s %(name)s: %(message)s"


class _CleanFormatter(logging.Formatter):
    """A formatter whose message cannot start a second log line.

    Callers log outside text (a file's content, a path, a unit name); a
    newline in it would forge a well-formed record. The message becomes
    `configfile.clean_display_text` of itself, unclipped. A traceback's
    own line breaks are not part of the message and stay.
    """

    def format(self, record: logging.LogRecord) -> str:
        from lwsm.configfile import clean_display_text

        # A copy, so another handler sees the record as logged.
        record = copy.copy(record)
        record.msg = clean_display_text(record.getMessage())
        record.args = None
        return super().format(record)


def _require_private_regular_file(fd: int, path: str) -> None:
    """Raise unless `fd` is a regular file, singly linked, owned by us."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        refusal = Message(QT_TRANSLATE_NOOP("Core", "log path is not a regular file"))
        raise OSError(errno.EINVAL, refusal, path)
    if info.st_nlink != 1:
        refusal = Message(QT_TRANSLATE_NOOP("Core", "log path has another hard link"))
        raise OSError(errno.EMLINK, refusal, path)
    if info.st_uid != os.geteuid():
        refusal = Message(
            QT_TRANSLATE_NOOP("Core", "log path is owned by another user")
        )
        raise OSError(errno.EPERM, refusal, path)


def open_private_regular(path: Path, flags: int) -> int:
    """Open `path` as a regular file of ours alone, following nothing.

    One function because there were two copies and they had diverged
    (`coding.md § 1.3`): the log's open was hardened and the rotation backup's
    was not, which is exactly the shape a second copy fails in. The app log's
    own handler and the supervisor's child logs both open through it.

    `O_NONBLOCK` belongs in the open rather than beside it. `O_NOFOLLOW`
    refuses a symlink and says nothing about a FIFO, and opening one for
    writing blocks until a reader appears -- forever, on whichever thread
    asked, with no error and no log line. This module and `configfile.py` were
    both written after measuring that. It is dropped again once the check
    passes, because a regular file must write blocking or a line can be
    short-written.
    """
    fd = os.open(path, flags | os.O_NOFOLLOW | os.O_NONBLOCK, 0o600)
    try:
        _require_private_regular_file(fd, str(path))
        os.set_blocking(fd, True)
    except BaseException:
        os.close(fd)
        raise
    return fd


class _NoFollowRotatingFileHandler(RotatingFileHandler):
    """`RotatingFileHandler` that writes only to a private regular file.

    The stock handler opens the path with `open()`, so a symlink planted at
    `app.log` by another local process redirects the whole log — attacker-
    chosen content appended into any file this user owns. Verified 2026-08-03
    before this class existed. `O_NOFOLLOW` makes that an `OSError` instead.

    `O_NOFOLLOW` closed only part of it. Both gaps below were reproduced
    2026-08-06 against the previous version of this class:

    - a **hard link** is not a symlink, so a link from `app.log` to a file we
      own still received every record — the guarantee stated above was false;
    - `O_NOFOLLOW` does not reject a **FIFO**, and `O_WRONLY` on one blocks
      until a reader appears, so startup hung indefinitely with no error, no
      timeout and no log line.

    So the fd is interrogated rather than trusted. `O_NONBLOCK` is what makes
    that possible at all — without it the FIFO case never reaches the check —
    and it is dropped again once the check passes, because a regular file must
    write blocking or a record can be short-written.
    """

    def emit(self, record: logging.LogRecord) -> None:
        """Write `record`, to a new file where the open one has been deleted or
        replaced since: the app may run for weeks in the tray."""
        if self.stream is not None and not _handler_stream_is_current(
            self, Path(self.baseFilename)
        ):
            # The next write opens the file afresh.
            with contextlib.suppress(OSError):
                self.stream.close()
            self.stream = None
        super().emit(record)

    def _open(self) -> io.TextIOWrapper:
        fd = open_private_regular(
            Path(self.baseFilename), os.O_WRONLY | os.O_CREAT | os.O_APPEND
        )
        try:
            # `0o600` in the open applies only when it CREATES the file; a log
            # that already existed kept whatever mode it had. The open just
            # proved it is ours, so it is narrowed on every open
            # (known-issue-003, LWSM-1322).
            os.fchmod(fd, 0o600)
        except BaseException:
            os.close(fd)
            raise
        # `open()` owns the fd from here, including if it raises — so this is
        # outside the try, or a failure there would close the fd twice.
        #
        # `cast`, because `open` types a mode held in a `str` as `IO[Any]` while
        # `FileHandler._open` promises a `TextIOWrapper` — which a text mode
        # always yields; the handler's mode is `"a"` (LWSM-1066).
        return cast(
            "io.TextIOWrapper",
            open(fd, self.mode, encoding=self.encoding, errors=self.errors),
        )


def prepare_state_dir(directory: Path) -> None:
    """Create `directory` and every missing component of it as 0700.

    `mkdir(parents=True, mode=0o700)` applies the mode to the LEAF only, so
    every intermediate it created landed at the umask default — measured 0o755
    on 2026-08-06, while the comment at the call site claimed 0700 throughout.
    Creating each component explicitly is what makes that claim true.

    A **symlinked** state directory is supported on purpose, not overlooked: a
    symlinked `~/.local/state` is ordinary with dotfile managers, and
    `test_idempotent_through_a_symlinked_state_dir` pins it. The 2026-08-06
    review proposed refusing one, on the grounds that `O_NOFOLLOW` on the log
    file covers only the final component. That was calibrated down: planting a
    symlink here needs write access to the user's own `~/.local/state`, which
    already implies enough access to edit their shell startup files, so it is
    not an escalation — whereas refusing it breaks a documented configuration.
    The file itself is still guarded, by the handler above.

    `O_DIRECTORY` is deliberate though, and does not conflict with that: it
    rejects a plain file (or a symlink to one) sitting where the state directory
    should be, which is never legitimate, and gives `fchmod` a target that
    cannot change under it between the check and the call.
    """
    # The one copy of the create walk (LWSM-1618). Its `exist_ok` does not
    # weaken the mode guarantee: a component reaches the create only because
    # it did NOT exist at the check, so one there now was made inside the
    # window, by another copy of the same walk, at 0700 (LWSM-1271).
    prepare_config_dir(directory)

    fd = os.open(directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        # semgrep's insecure-file-permissions rule calls 0o700 "widely
        # permissive" and suggests 0o644, which is world-READABLE and the
        # opposite of what this directory needs; 0o700 is owner-only, and on a
        # directory the x bit is what makes it traversable at all. Verified
        # false positive — docs/audit-allowlist.md allowlist-005.
        os.fchmod(fd, 0o700)  # nosemgrep
    finally:
        os.close(fd)


def _handler_stream_is_current(handler: RotatingFileHandler, target: Path) -> bool:
    """True when `handler`'s open fd is still the file living at `target`.

    An external delete or replace — logrotate, `systemd-tmpfiles`, or a user
    tidying `~/.local/state` — leaves the handler holding an unlinked inode, and
    every later record goes somewhere no name can reach. Comparing inodes is
    what `logging.handlers.WatchedFileHandler` does, for this exact reason.
    """
    stream = getattr(handler, "stream", None)
    if stream is None or stream.closed:
        return False
    try:
        open_file = os.fstat(stream.fileno())
        on_disk = os.stat(target)
    except OSError:
        return False
    return (open_file.st_dev, open_file.st_ino) == (on_disk.st_dev, on_disk.st_ino)


def configure_stderr_logging(level: int = logging.INFO) -> None:
    """Attach a stderr handler in place of the file one.

    For the entry point to call when `configure_logging` raises: a diagnostic
    log that cannot be written is a reason to warn, not to refuse to start. The
    hardening above deliberately turns several hostile filesystem states into an
    `OSError`, so without this it would have converted a log-integrity attack
    into a total-outage one.
    """
    logger = get_logger()
    logger.setLevel(level)
    logger.propagate = False
    for existing in list(logger.handlers):
        logger.removeHandler(existing)
        existing.close()
    handler = logging.StreamHandler()
    handler.setLevel(level)
    handler.setFormatter(_CleanFormatter(_LINE_FORMAT))
    logger.addHandler(handler)


def default_state_dir() -> Path:
    """`$XDG_STATE_HOME/localwebservermanager`, else `~/.local/state/...`.

    Raises `OSError` when there is no home directory to fall back to — the same
    guard `registry.default_projects_path` has carried since LWSM-1026, added
    here on 2026-08-07 after a review found the twin call site unguarded
    (LWSM-1116). `OSError` rather than a bespoke type because it is this
    module's existing error contract and the entry point's one handler.
    """
    xdg = os.environ.get("XDG_STATE_HOME")
    # The XDG spec requires a relative path to be ignored, not resolved against
    # the cwd — honouring one would put the log somewhere different per launch.
    if xdg and Path(xdg).is_absolute():
        base = Path(xdg)
    else:
        try:
            base = Path.home() / ".local" / "state"
        except RuntimeError as exc:
            # Path.home() raises when neither HOME nor a passwd entry resolves.
            # Uncaught it was a RuntimeError, which `__main__.main`'s `except
            # OSError` does not catch, so the app died with a traceback and no
            # window — turning a missing home directory into the total outage
            # `configure_stderr_logging` exists to prevent.
            raise OSError(
                errno.ENOENT, f"cannot locate a home directory ({exc})"
            ) from exc
    return base / "localwebservermanager"


def get_logger(name: str | None = None) -> logging.Logger:
    """The application logger, or a named child of it."""
    if name is None or name == LOGGER_NAME:
        return logging.getLogger(LOGGER_NAME)
    # Callers pass `__name__`, which inside this package is ALREADY dotted and
    # already carries the `lwsm.` prefix — prefixing again yields
    # `lwsm.lwsm.scanner`, which still logs (the ancestor exists) but names
    # every module wrongly and makes `getLogger("lwsm.scanner").setLevel(...)`
    # target a logger nothing writes to.
    if name.startswith(f"{LOGGER_NAME}."):
        return logging.getLogger(name)
    return logging.getLogger(f"{LOGGER_NAME}.{name}")


def configure_logging(
    state_dir: Path | None = None,
    level: int = logging.INFO,
) -> Path:
    """Attach the rotating file handler; return the path being written to.

    `state_dir` is injected rather than derived so tests never touch the real
    one (testing-overrides.md § T1).
    """
    directory = state_dir if state_dir is not None else default_state_dir()
    # 0700/0600 rather than the umask default: this log records every spawn,
    # signal, port probe and config write, i.e. the user's whole project
    # inventory and directory layout. `.gitignore` treats that as private, so
    # writing it world-readable would contradict the project's own posture.
    prepare_state_dir(directory)
    log_path = directory / "app.log"

    logger = get_logger()
    logger.setLevel(level)
    # Root already has handlers under pytest and Qt; propagating would write
    # every record twice.
    logger.propagate = False

    # `FileHandler.baseFilename` is `os.path.abspath`, which does NOT resolve
    # symlinks — comparing it against `Path.resolve()` makes the two unequal
    # whenever any component is a symlink (a symlinked ~/.local/state is common
    # with dotfile managers), so the guard misses and every line is written
    # twice. Normalise both sides the same way.
    target = Path(os.path.abspath(log_path))

    # EVERY handler that is not the one we are keeping, which is what
    # `configure_stderr_logging` already does (LWSM-1271). This skipped past
    # anything that was not a `RotatingFileHandler`, so a stderr fallback
    # attached by that function survived a later successful `configure_logging`
    # and duplicated every record. Latent — no caller reaches the fallback and
    # then retries — and the asymmetry is the kind that stops being latent
    # silently.
    #
    # Two cases send a ROTATING handler here, and both mean it has to go.
    # Reconfigured to a different directory: keeping it would fan every record
    # out to every previous location and make the returned path only half true.
    # Same path but a different inode: the file was deleted or replaced
    # underneath us, so keeping it would append into an unlinked inode forever,
    # silently (reproduced 2026-08-06).
    keep: RotatingFileHandler | None = None
    for existing in list(logger.handlers):
        if (
            isinstance(existing, RotatingFileHandler)
            and Path(existing.baseFilename) == target
            and _handler_stream_is_current(existing, target)
        ):
            keep = existing
            continue
        logger.removeHandler(existing)
        existing.close()

    if keep is not None:
        keep.setLevel(level)
        return log_path

    handler = _NoFollowRotatingFileHandler(
        target,
        maxBytes=MAX_BYTES,
        backupCount=BACKUP_COUNT,
        encoding="utf-8",
    )
    handler.setLevel(level)
    handler.setFormatter(_CleanFormatter(_LINE_FORMAT))
    logger.addHandler(handler)
    return log_path
