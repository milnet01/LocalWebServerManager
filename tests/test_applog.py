"""Application log — LWSM-1026.

Contract: `docs/design.md § Observability` — an app-level log at
`$XDG_STATE_HOME/localwebservermanager/app.log` (falling back to `~/.local/state`
when that variable is unset), INFO by default, rotating at 1 MB with 5 kept,
recording every spawn, signal, port-probe result and config write.

These tests name what the design promises, not what the implementation does
(`~/.claude/standards/testing.md` § 3). None of them touches the real state directory:
T1 forbids it,
and a test that writes to `~/.local/state` on a developer's machine is a side
effect wearing a test's clothes.
"""

from __future__ import annotations

import logging
import os
import signal
import stat
from logging.handlers import RotatingFileHandler
from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import applog
from lwsm.message import shown


def _our_handlers() -> list[RotatingFileHandler]:
    """Narrow to our own handler type, so an unrelated handler on the `lwsm`
    logger cannot mask a duplicate.

    (Not, as an earlier version of this comment claimed, because pytest
    attaches handlers here — verified 2026-08-03: pytest's `LogCaptureHandler`
    goes on the ROOT logger, and `lwsm` has none of its own.)
    """
    return [
        h for h in applog.get_logger().handlers if isinstance(h, RotatingFileHandler)
    ]


@pytest.fixture(autouse=True)
def _reset_logging():
    """Undo configure_logging between tests.

    Logging is process-global, so without this the first test to configure a
    handler leaks it into every later test and the assertions start passing for
    the wrong reason. `propagate` is restored too: leaving it False would make
    every later module's `caplog` assertions on an `lwsm.*` logger see nothing
    — which fails mysteriously, or passes for the wrong reason when the
    assertion is about absence.
    """
    logger = logging.getLogger(applog.LOGGER_NAME)
    propagate = logger.propagate
    yield
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    logger.setLevel(logging.NOTSET)
    logger.propagate = propagate


def test_log_file_lands_in_the_state_dir_it_was_given(tmp_path: Path):
    """The state directory is injected, never derived inside the function.

    This is what makes T1 satisfiable at all: a module that computes
    `~/.local/state/...` internally cannot be tested without writing there.
    """
    applog.configure_logging(state_dir=tmp_path)

    assert (tmp_path / "app.log").exists(), (
        f"contents of {tmp_path}: {list(tmp_path.iterdir())}"
    )


def test_default_state_dir_follows_the_xdg_spec(monkeypatch, tmp_path: Path):
    """Honours an absolute XDG_STATE_HOME; ignores a relative one; falls back
    to ~/.local/state when unset.

    `HOME` is redirected so the fallback branch asserts a literal rather than
    re-deriving the implementation's own expression (`~/.claude/standards/testing.md`
    § 10), and so
    the test does not depend on the ambient environment having a home at all.
    """
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path))
    assert applog.default_state_dir() == tmp_path / "localwebservermanager"

    # The XDG spec says a relative value must be ignored, not resolved.
    monkeypatch.setenv("XDG_STATE_HOME", "relative/path")
    monkeypatch.setenv("HOME", str(tmp_path))
    assert applog.default_state_dir() == (
        tmp_path / ".local" / "state" / "localwebservermanager"
    ), "a relative XDG_STATE_HOME must be ignored in favour of the default"

    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    assert applog.default_state_dir() == (
        tmp_path / ".local" / "state" / "localwebservermanager"
    )


def test_a_missing_home_directory_is_an_oserror_not_a_runtimeerror(monkeypatch):
    """The twin of `registry.default_projects_path`, which has had this guard
    since LWSM-1026 while this one went without it (LWSM-1116).

    `Path.home()` raises `RuntimeError` when neither `HOME` nor a passwd entry
    resolves — rare, but real in a stripped container. `__main__.main` guards
    `configure_logging()` with `except OSError` only, so the bare `RuntimeError`
    sailed past it and killed the app before any window or log existed, which is
    exactly the total outage `configure_stderr_logging` exists to prevent.

    `OSError` rather than a new exception type because that is already this
    module's error contract: every other way `configure_logging` can fail —
    unwritable directory, symlink, hard link, FIFO — raises `OSError`, and the
    entry point's one handler is written against it.
    """

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(Path, "home", staticmethod(no_home))

    with pytest.raises(OSError, match="home directory"):
        applog.default_state_dir()


def test_get_logger_does_not_double_the_package_prefix():
    """Modules pass `__name__`, which already starts with `lwsm.`.

    Without this, every module in the package logs as `lwsm.lwsm.<module>` —
    which still reaches the file, so nothing looks broken, while the log names
    its own modules wrongly and per-subsystem level control targets a logger
    nothing writes to.
    """
    assert applog.get_logger("lwsm.applog").name == "lwsm.applog"
    assert applog.get_logger("scanner").name == "lwsm.scanner"
    assert applog.get_logger().name == "lwsm"


def test_idempotent_through_a_symlinked_state_dir(tmp_path: Path):
    """The duplicate-handler guard must survive a symlinked path component.

    `FileHandler.baseFilename` is `abspath` (symlinks intact) while
    `Path.resolve()` follows them, so comparing the two made the guard miss and
    wrote every line twice. A symlinked `~/.local/state` is common with dotfile
    managers, and `tmp_path` alone never reproduces it.
    """
    real = tmp_path / "real"
    real.mkdir()
    link = tmp_path / "link"
    link.symlink_to(real)

    applog.configure_logging(state_dir=link)
    applog.configure_logging(state_dir=link)
    applog.get_logger().info("once")

    assert len(_our_handlers()) == 1, "symlinked path defeated the idempotence guard"
    lines = (real / "app.log").read_text().strip().splitlines()
    assert len(lines) == 1, f"line written {len(lines)}x: {lines}"


def test_reconfiguring_elsewhere_replaces_the_handler(tmp_path: Path):
    """A second call with a different directory must not leave the first open.

    Otherwise the logger fans every record out to both files and the returned
    path — documented as "the path being written to" — is only half true.
    """
    first = tmp_path / "first"
    second = tmp_path / "second"
    applog.configure_logging(state_dir=first)
    applog.configure_logging(state_dir=second)
    applog.get_logger().info("only in second")

    assert len(_our_handlers()) == 1
    assert "only in second" in (second / "app.log").read_text()
    assert "only in second" not in (first / "app.log").read_text()


def test_state_dir_and_log_are_not_world_readable(tmp_path: Path):
    """The log records the user's whole project inventory and layout.

    `.gitignore` treats that as private — writing it 0644 under the default
    umask would contradict the project's own posture, and `coding.md § 7` asks
    for 0600 on anything config-like.
    """
    state = tmp_path / "state"
    applog.configure_logging(state_dir=state)

    dir_mode = state.stat().st_mode & 0o777
    file_mode = (state / "app.log").stat().st_mode & 0o777
    assert dir_mode == 0o700, f"state dir is {oct(dir_mode)}, want 0o700"
    assert file_mode == 0o600, f"app.log is {oct(file_mode)}, want 0o600"


def test_refuses_to_write_through_a_planted_symlink(tmp_path: Path):
    """A symlink at app.log would redirect the log into any file we own.

    Attacker-chosen content (a managed server's own output reaches this log
    indirectly) appended into an arbitrary file is the impact; `O_NOFOLLOW`
    turns it into an error instead. Verified as live behaviour before the fix.
    """
    state = tmp_path / "state"
    state.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("original\n")
    (state / "app.log").symlink_to(victim)

    with pytest.raises(OSError):
        applog.configure_logging(state_dir=state)

    assert victim.read_text() == "original\n", "log was written through the symlink"


def test_refuses_to_write_through_a_hard_link(tmp_path: Path):
    """A hard link is not a symlink, so `O_NOFOLLOW` does not see it.

    Same impact as the symlink case above and the same attacker: a local process
    that can create a name in the state directory links `app.log` to a file we
    own, and every record lands in it. Reproduced 2026-08-06 against the
    `O_NOFOLLOW`-only handler — the victim gained our log lines. A link count
    above one is the tell.
    """
    state = tmp_path / "state"
    state.mkdir()
    victim = tmp_path / "victim.txt"
    victim.write_text("original\n")
    os.link(victim, state / "app.log")

    with pytest.raises(OSError):
        applog.configure_logging(state_dir=state)

    assert victim.read_text() == "original\n", "log was written through the hard link"


@pytest.mark.gui
def test_each_refusal_of_a_log_file_can_be_translated(qapp, tmp_path: Path):
    """LWSM-1478. The log panel shows `strerror`, so that is what must keep its
    translation."""
    linked = tmp_path / "linked.log"
    linked.touch()
    os.link(linked, tmp_path / "second-name.log")
    fifo = tmp_path / "fifo.log"
    os.mkfifo(fifo)
    # Owned by root on every Linux, and readable by all.
    others = Path("/etc/passwd")

    said = []
    with in_capitals():
        for path in (linked, fifo, others):
            with pytest.raises(OSError) as refusal:
                os.close(applog.open_private_regular(path, os.O_RDONLY | os.O_NONBLOCK))
            said.append(shown(refusal.value.strerror))

    assert said == [
        "LOG PATH HAS ANOTHER HARD LINK",
        "LOG PATH IS NOT A REGULAR FILE",
        "LOG PATH IS OWNED BY ANOTHER USER",
    ]


def test_refuses_a_fifo_rather_than_blocking_on_it(tmp_path: Path):
    """`O_NOFOLLOW` does not reject a non-regular file, and `O_WRONLY` on a FIFO
    blocks until a reader appears.

    So a FIFO planted at `app.log` is a denial of service with no error, no
    timeout and no log line: reproduced 2026-08-06, startup hung indefinitely.
    The alarm is the safety net — without it a regression hangs the whole suite
    instead of failing this one test.

    `_Blocked` derives from `BaseException`, deliberately: the obvious
    `TimeoutError` is a subclass of `OSError`, so the alarm would satisfy the
    `pytest.raises(OSError)` below and this test would pass by timing out —
    which it did, on first run.
    """
    state = tmp_path / "state"
    state.mkdir()
    os.mkfifo(state / "app.log")

    class _Blocked(BaseException):
        pass

    def _too_slow(_signum, _frame):
        raise _Blocked("configure_logging blocked on the FIFO")

    previous = signal.signal(signal.SIGALRM, _too_slow)
    signal.alarm(5)
    try:
        with pytest.raises(OSError):
            applog.configure_logging(state_dir=state)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_refuses_a_plain_file_where_the_state_dir_should_be(tmp_path: Path):
    """A regular file at the state-directory path is never legitimate.

    Distinct from a symlinked state directory, which IS supported — see
    `test_idempotent_through_a_symlinked_state_dir` and the reasoning in
    `prepare_state_dir`. This pins the half of the 2026-08-06 finding that
    survived calibration: `O_DIRECTORY` must reject a non-directory rather than
    letting the failure surface later as a confusing open error on `app.log`.
    """
    blocker = tmp_path / "state"
    blocker.write_text("not a directory\n")

    with pytest.raises(OSError):
        applog.configure_logging(state_dir=blocker)


def test_created_parent_directories_are_private_too(tmp_path: Path):
    """`mkdir(parents=True, mode=…)` applies the mode to the leaf only.

    Every intermediate it creates lands at the umask default — measured 0o755
    before the fix. `~/.local/state` at 0755 is the XDG norm and leaks nothing,
    but a deeper injected state directory got world-traversable intermediates,
    which is not what the 0700 comment in this module claims.
    """
    nested = tmp_path / "outer" / "inner" / "leaf"
    applog.configure_logging(state_dir=nested)

    for created in (tmp_path / "outer", tmp_path / "outer" / "inner", nested):
        mode = stat.S_IMODE(created.stat().st_mode)
        assert mode == 0o700, f"{created} is {oct(mode)}, want 0o700"


def test_reopens_the_log_after_it_is_deleted_underneath_us(tmp_path: Path):
    """logrotate, `systemd-tmpfiles` and a user tidying `~/.local/state` all do
    this, and the failure is silent.

    The idempotence guard compared the path only, so it reused a handler holding
    an fd to an unlinked inode: every later record was written to a file no
    longer reachable by any name. Reproduced 2026-08-06 — the log never
    reappeared. "Why did it say that?" is unanswerable afterwards, which is the
    one thing `design.md § Observability` asks this log to guarantee.
    """
    log_path = applog.configure_logging(state_dir=tmp_path)
    applog.get_logger().info("before the delete")
    os.unlink(log_path)

    applog.configure_logging(state_dir=tmp_path)
    applog.get_logger().info("after the delete")

    assert log_path.exists(), "the log file was never reopened"
    assert "after the delete" in log_path.read_text()
    assert len(_our_handlers()) == 1, "the stale handler was left attached"


@pytest.mark.parametrize("how", ["deleted", "replaced"])
def test_a_log_deleted_while_the_app_runs_is_begun_again(tmp_path: Path, how: str):
    """LWSM-1672. The check above ran only at start-up, so an app left in the tray
    wrote the rest of its log to a file with no name."""
    log_path = applog.configure_logging(state_dir=tmp_path)
    applog.get_logger().info("before")
    os.unlink(log_path)
    if how == "replaced":
        log_path.write_text("another file\n")

    applog.get_logger().info("after")
    applog.get_logger().info("and on")

    text = log_path.read_text()
    assert "after" in text and "and on" in text
    assert ("another file" in text) is (how == "replaced")


def test_default_level_is_info_and_info_is_written(tmp_path: Path):
    applog.configure_logging(state_dir=tmp_path)
    applog.get_logger().info("a spawn happened")

    assert "a spawn happened" in (tmp_path / "app.log").read_text()


def test_debug_is_suppressed_at_the_default_level(tmp_path: Path):
    """ "INFO by default" is a claim about what is EXCLUDED as much as included.

    Paired with a positive control: a bare "DEBUG is absent" assertion also
    holds when the handler was never attached, the formatter is broken, or the
    level is CRITICAL — it is a negative with nothing proving the logger is
    alive.
    """
    applog.configure_logging(state_dir=tmp_path)
    applog.get_logger().debug("noisy internal detail")
    applog.get_logger().info("kept")

    text = (tmp_path / "app.log").read_text()
    assert "kept" in text, f"INFO was dropped too — the logger is dead: {text!r}"
    assert "noisy internal detail" not in text, f"DEBUG leaked through: {text!r}"


def test_level_is_overridable(tmp_path: Path):
    applog.configure_logging(state_dir=tmp_path, level=logging.DEBUG)
    applog.get_logger().debug("wanted this time")

    assert "wanted this time" in (tmp_path / "app.log").read_text()


def test_rotation_is_1mb_with_5_backups(tmp_path: Path):
    """The design states both numbers, so both are pinned here.

    Asserted against the handler rather than by writing a megabyte of log
    lines: the behaviour under test is the configuration, and a test that
    writes 5 MB to prove it would be slow for no extra confidence.
    """
    applog.configure_logging(state_dir=tmp_path)
    handlers = _our_handlers()

    assert len(handlers) == 1, "exactly one file handler, or lines get duplicated"
    handler = handlers[0]
    assert handler.maxBytes == 1024 * 1024
    assert handler.backupCount == 5


def test_configure_is_idempotent(tmp_path: Path):
    """Called twice, it must not stack a second handler.

    Every line would otherwise appear twice in the file — the kind of defect
    that looks like a logging bug and is actually a setup bug.
    """
    applog.configure_logging(state_dir=tmp_path)
    applog.configure_logging(state_dir=tmp_path)

    assert len(_our_handlers()) == 1


def test_creates_a_missing_state_dir(tmp_path: Path):
    """First run on a clean machine has no state directory at all."""
    nested = tmp_path / "not" / "yet" / "there"
    applog.configure_logging(state_dir=nested)

    assert (nested / "app.log").exists()


def test_each_line_carries_a_timestamp_and_a_level(tmp_path: Path):
    """ "Why did it say that?" needs when and how bad, not just what."""
    applog.configure_logging(state_dir=tmp_path)
    applog.get_logger().warning("port 5000 held by another user's process")

    line = (tmp_path / "app.log").read_text().splitlines()[0]
    assert "WARNING" in line, f"no level in: {line!r}"
    assert "port 5000 held by another user's process" in line, (
        f"no message in: {line!r}"
    )
    # ISO-ish date at the head of the line: 2026-08-03 ...
    # Split, so a failure names which half broke — a compound `and` reports
    # only `assert False` and never shows the line.
    assert line[:4].isdigit(), f"no 4-digit year at line start: {line!r}"
    assert line[4] == "-", f"no ISO date separator at position 4: {line!r}"


def test_a_newline_in_a_message_cannot_forge_a_second_log_line(tmp_path: Path):
    """Outside text (a file's content, a path) reaches `warning(...)`; a
    newline in it must not start a record of its own. A traceback's own
    line breaks stay."""
    applog.configure_logging(state_dir=tmp_path)
    log = applog.get_logger()
    log.warning("no project list: %s", "bad\n2026-01-01 00:00:00 ERROR lwsm: forged")
    try:
        raise ValueError("boom")
    except ValueError:
        log.exception("failed\r\x1b[31m")
    for handler in log.handlers:
        handler.flush()

    lines = (tmp_path / "app.log").read_text().splitlines()
    assert lines[0].count("forged") == 1, f"split into: {lines!r}"
    assert "\ufffd2026-01-01" in lines[0], f"not cleaned: {lines[0]!r}"
    assert "\x1b" not in "".join(lines), f"control kept: {lines!r}"
    assert any(line.startswith("Traceback") for line in lines), (
        f"traceback flattened: {lines!r}"
    )


# --- LWSM-1113: the three hardening checks, each pinned by its own consequence -
#
# All three could be deleted together with `tests/test_applog.py` still green,
# because each had a test that *named* it and was satisfied by a different
# mechanism (§ T9). What each test below asserts is the consequence only that
# check produces.


def test_refuses_a_fifo_that_has_a_reader_attached(tmp_path: Path):
    """The `S_ISREG` check, which the reader-less FIFO test never reaches.

    `test_refuses_a_fifo_rather_than_blocking_on_it` plants a FIFO with **no
    reader**, and `os.open(..., O_WRONLY | O_NONBLOCK)` then fails on its own
    with `ENXIO` before any check runs — so it pins `O_NONBLOCK`, not
    `S_ISREG`. Deleting the `S_ISREG` clause left that test, and the whole
    file, green.

    A reader is also the realistic shape: an attacker planting a FIFO to
    **capture** the log is holding one open. With a reader attached the open
    succeeds, and `S_ISREG` is the only thing standing between the handler and
    writing the user's whole project inventory into someone else's pipe.
    """
    state = tmp_path / "state"
    state.mkdir()
    fifo = state / "app.log"
    os.mkfifo(fifo)

    reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
    try:
        with pytest.raises(OSError) as exc_info:
            applog.configure_logging(state_dir=state)
        assert "not a regular file" in str(exc_info.value), (
            f"refused for the wrong reason: {exc_info.value!r}"
        )
    finally:
        os.close(reader)


def test_a_plain_file_at_the_state_dir_path_is_not_chmodded(tmp_path: Path):
    """The `O_DIRECTORY` flag, pinned by what happens to the victim.

    `test_refuses_a_plain_file_where_the_state_dir_should_be` asserts only that
    `OSError` is raised — and without `O_DIRECTORY` it still is, later, when
    `app.log` under a regular file gives `ENOTDIR`. So that test passes either
    way while the mutant quietly `fchmod`s the user's file to 0700 on the way
    past. The mode is the only observable difference, so the mode is what this
    asserts.
    """
    blocker = tmp_path / "state"
    blocker.write_text("not a directory\n")
    blocker.chmod(0o644)

    with pytest.raises(OSError):
        applog.configure_logging(state_dir=blocker)

    mode = stat.S_IMODE(blocker.stat().st_mode)
    assert mode == 0o644, (
        f"a regular file at the state-dir path was chmodded to {oct(mode)}; "
        "O_DIRECTORY is what stops the fchmod reaching it"
    )


def test_a_pre_existing_permissive_state_dir_is_tightened(tmp_path: Path):
    """The `fchmod`, whose only real job is a directory it did not create.

    `mkdir(mode=0o700)` already yields 0700 under the ambient umask, so both
    existing permission tests — which only ever see a freshly created
    directory — pass with the `fchmod` deleted. Tightening a state directory
    that was *already* there and permissive is the case it exists for, and it
    is the realistic one: an upgrade from a version that wrote 0755, or a
    directory a backup tool restored with the wrong mode.
    """
    state = tmp_path / "state"
    state.mkdir()
    # The permissive mode IS the precondition — S103 is correct in general and
    # inverted here, where 0o777 is the hostile state under test.
    os.chmod(state, 0o777)  # noqa: S103

    applog.configure_logging(state_dir=state)

    mode = stat.S_IMODE(state.stat().st_mode)
    assert mode == 0o700, (
        f"a pre-existing world-writable state dir stayed at {oct(mode)}; the log "
        "records the user's whole project inventory and directory layout"
    )


def test_a_stderr_fallback_is_removed_when_the_file_log_comes_back(tmp_path) -> None:
    """`configure_logging` skipped every handler that was not a rotating one.

    `configure_stderr_logging` attaches a `StreamHandler` when the file log
    cannot be opened, and removes ALL handlers to do it. `configure_logging` only
    ever considered `RotatingFileHandler`s, so a later successful call left the
    stderr handler attached beside the new file handler and every record was
    written twice (LWSM-1271).

    Latent — no caller falls back and then retries in one process — and the
    asymmetry between two functions that both own the same handler list is the
    kind that stops being latent without anyone deciding it should.
    """
    applog.configure_stderr_logging()
    logger = applog.get_logger()
    assert any(type(h) is logging.StreamHandler for h in logger.handlers), (
        "the fallback did not attach, so this test cannot see the defect"
    )

    applog.configure_logging(state_dir=tmp_path / "state")

    kinds = [type(h).__name__ for h in logger.handlers]
    assert not any(type(h) is logging.StreamHandler for h in logger.handlers), (
        f"the stderr fallback survived and will duplicate every record: {kinds}"
    )
    assert len(logger.handlers) == 1, kinds


def test_preparing_a_state_dir_survives_a_racing_first_run(
    tmp_path, monkeypatch
) -> None:
    """Two first-run copies both build the missing list; the loser raised.

    `prepare_state_dir` walks up collecting components that do not exist, then
    creates each one. Between the check and the create, another copy of the app
    can create the same component — and `mkdir(mode=0o700)` without `exist_ok`
    raised `FileExistsError` straight out of startup (LWSM-1271).

    The racer is simulated by creating the directory inside the first `mkdir`
    call, which is the window itself rather than an approximation of it: a bare
    second call would only prove idempotence, which was never in doubt.
    """
    target = tmp_path / "outer" / "state"
    real_mkdir = Path.mkdir
    raced = {"done": False}

    def racing_mkdir(self, *args, **kwargs):
        if not raced["done"]:
            raced["done"] = True
            real_mkdir(self, mode=0o700, parents=True, exist_ok=True)
        return real_mkdir(self, *args, **kwargs)

    monkeypatch.setattr(Path, "mkdir", racing_mkdir)

    applog.prepare_state_dir(target)

    assert raced["done"], "the race was never triggered, so nothing was tested"
    assert target.is_dir()
    assert stat.S_IMODE(target.stat().st_mode) == 0o700


def test_a_pre_existing_log_is_narrowed_to_0600(tmp_path: Path):
    """known-issue-003 (LWSM-1322): `O_CREAT`'s mode applies only to a new file.

    A log that already existed at 0644 kept 0644; the open now narrows it.
    """
    state = tmp_path / "state"
    state.mkdir(mode=0o700)
    log = state / "app.log"
    log.write_text("from before\n", encoding="utf-8")
    log.chmod(0o644)

    applog.configure_logging(state_dir=state)

    mode = stat.S_IMODE(log.stat().st_mode)
    assert mode == 0o600, f"a pre-existing app.log stayed {oct(mode)}"
