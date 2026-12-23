"""Ask the disk about a path without letting a dead mount hang the caller.

`lstat`, `open` and the rest block on a hard-mounted network share whose server
is down for as long as the server stays down, and nothing in Python can
interrupt them (LWSM-1589). So each question runs on its own thread and the
caller waits at most `RESOLVE_SECONDS`.

A question that times out leaves its thread blocked. While it is, the same one
is not asked again, so a mount that stays down costs one thread per question
rather than one per poll. Past `MAX_STUCK` of them nothing new is asked.

Core module: `QtCore` only marks its sentences for translation.
"""

from __future__ import annotations

import errno
import os
import shlex
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from concurrent.futures import Future
from contextlib import suppress
from functools import partial
from itertools import batched
from pathlib import Path

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm.message import Message

RESOLVE_SECONDS = 2.0
# For the files a command runs, which are read whole as well as found. The largest
# taken is 16 MiB, eight seconds from a disk so busy that it gives 2 MiB a second.
# No longer, because the window waits for this.
FILES_SECONDS = 10.0
MAX_STUCK = 64
# How many `ask_all` has open together, and for how many time limits it goes on.
# So one caller can leave 24 stuck at most, well short of `MAX_STUCK`, which is
# shared: past it nobody's question is asked.
ASKED_TOGETHER = 8
LIMITS_IN_ALL = 3

_lock = threading.Lock()
# The thread still working on each question that timed out.
_stuck: dict[str, threading.Thread] = {}


def _no_answer(about: str) -> TimeoutError:
    return TimeoutError(
        errno.ETIMEDOUT,
        Message(QT_TRANSLATE_NOOP("Core", "did not answer in time")),
        about,
    )


def _start[T](
    about: str, work: Callable[[], T]
) -> tuple[Future[T], threading.Thread | None]:
    """`work` on its own thread; no thread where the question is still stuck."""
    answer: Future[T] = Future()
    with _lock:
        for gone in [key for key, thread in _stuck.items() if not thread.is_alive()]:
            del _stuck[gone]
        if about in _stuck or len(_stuck) >= MAX_STUCK:
            answer.set_exception(_no_answer(about))
            return answer, None

    def run() -> None:
        try:
            answer.set_result(work())
        except BaseException as exc:  # the caller's to handle, on its own thread
            answer.set_exception(exc)

    worker = threading.Thread(target=run, name="lwsm-resolve", daemon=True)
    worker.start()
    return answer, worker


def _wait[T](
    about: str, answer: Future[T], worker: threading.Thread | None, seconds: float
) -> T:
    if worker is not None:
        worker.join(seconds)
        if worker.is_alive():
            with _lock:
                _stuck[about] = worker
            raise _no_answer(about)
    return answer.result()


def ask[T](about: str, work: Callable[[], T], seconds: float | None = None) -> T:
    """`work()`, or `TimeoutError`, an `OSError`, when it did not answer in time.

    What `work` itself raises comes through. `about` names the question, a path
    as a rule: one still stuck is refused at once. `work` runs on after the
    caller has gone, so it must close what it opens and change nothing.
    """
    answer, worker = _start(about, work)
    return _wait(about, answer, worker, RESOLVE_SECONDS if seconds is None else seconds)


def files_question(project: Path, argv: tuple[str, ...]) -> str:
    """What `ask` calls a question about the files `argv` runs in `project`."""
    return f"{project}: {shlex.join(argv)}"


def ask_files[T](project: Path, argv: tuple[str, ...], work: Callable[[], T]) -> T:
    """`ask` for a look at the files `argv` runs, one of which may be on a dead
    mount, or a link to one: raises `TimeoutError`, whose text is for the user,
    where there is no answer."""
    try:
        return ask(files_question(project, argv), work, FILES_SECONDS)
    except TimeoutError:
        raise TimeoutError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "a file or folder it uses did not answer in time"
                )
            )
        ) from None


def ask_all[T](
    questions: Mapping[str, Callable[[], T]], seconds: float | None = None
) -> dict[str, T]:
    """The answers, by question; one that did not answer in time is left out.

    Asked `ASKED_TOGETHER` at a time, each group within one time limit, so a dead
    folder costs its neighbours nothing. After `LIMITS_IN_ALL` limits the rest
    are left out unasked. What a `work` raises comes through, but for
    `TimeoutError`, which a share can give by itself and is no answer.
    """
    limit = RESOLVE_SECONDS if seconds is None else seconds
    gives_up = time.monotonic() + LIMITS_IN_ALL * limit
    answers: dict[str, T] = {}
    for group in batched(questions.items(), ASKED_TOGETHER, strict=False):
        ends = min(time.monotonic() + limit, gives_up)
        if ends <= time.monotonic():
            break
        asked = [(about, *_start(about, work)) for about, work in group]
        for about, answer, worker in asked:
            left = max(0.0, ends - time.monotonic())
            with suppress(TimeoutError):
                answers[about] = _wait(about, answer, worker, left)
    return answers


def resolve(path: str | os.PathLike[str], seconds: float | None = None) -> str | None:
    """`os.path.realpath(path)`, or None when it did not answer in time.

    None also when the path cannot be resolved at all (a NUL byte), or while an
    earlier resolve of the same path is still stuck.
    """
    text = os.fspath(path)
    try:
        return ask(text, lambda: os.path.realpath(text), seconds)
    except (OSError, ValueError):
        return None


def resolve_folder(project: str | os.PathLike[str]) -> Path:
    """`resolve` for a caller that cannot go on without a project's folder: raises
    `TimeoutError`, whose text is for the user, where there is no answer."""
    resolved = resolve(project)
    if resolved is None:
        raise TimeoutError(
            Message(QT_TRANSLATE_NOOP("Core", "its folder did not answer in time"))
        )
    return Path(resolved)


def resolve_all(paths: Iterable[str]) -> dict[str, str]:
    """`resolve` for each of `paths`, asked together as `ask_all` does. One it would
    give None for is left out."""
    answers = ask_all({path: partial(_realpath, path) for path in paths})
    return {path: real for path, real in answers.items() if real is not None}


def _realpath(path: str) -> str | None:
    try:
        return os.path.realpath(path)
    except (OSError, ValueError):
        return None
