"""Resolve a path without letting a dead mount hang the caller (LWSM-1589).

`os.path.realpath` calls `lstat` on each component, and on a hard-mounted
network share whose server is down that call blocks for as long as the server
stays down; nothing in Python can interrupt it. So the resolve runs on its own
thread and the caller waits at most `RESOLVE_SECONDS`.

A resolve that times out leaves its thread blocked. While it is, the same path
is not tried again, so a mount that stays down costs one thread per path rather
than one per poll, and at most `MAX_STUCK` paths are held that way.

Core, no Qt.
"""

from __future__ import annotations

import os
import threading

RESOLVE_SECONDS = 2.0
MAX_STUCK = 64

_lock = threading.Lock()
# The thread still resolving each path that timed out.
_stuck: dict[str, threading.Thread] = {}


def resolve(path: str | os.PathLike[str], seconds: float | None = None) -> str | None:
    """`os.path.realpath(path)`, or None when it did not answer in time.

    None also when the path cannot be resolved at all (a NUL byte), or while an
    earlier resolve of the same path is still stuck.
    """
    text = os.fspath(path)
    wait = RESOLVE_SECONDS if seconds is None else seconds
    with _lock:
        held = _stuck.get(text)
        if held is not None and held.is_alive():
            return None
        _stuck.pop(text, None)
        for gone in [key for key, thread in _stuck.items() if not thread.is_alive()]:
            del _stuck[gone]
        if len(_stuck) >= MAX_STUCK:
            return None
    answer: list[str] = []

    def work() -> None:
        try:
            answer.append(os.path.realpath(text))
        except (OSError, ValueError):
            pass

    worker = threading.Thread(target=work, name="lwsm-resolve", daemon=True)
    worker.start()
    worker.join(wait)
    if worker.is_alive():
        with _lock:
            _stuck[text] = worker
        return None
    return answer[0] if answer else None
