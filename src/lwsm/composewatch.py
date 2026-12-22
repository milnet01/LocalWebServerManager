"""When Docker is asked about the Compose projects, and what it last said.

Core module — no Qt at all (`docs/standards/coding-overrides.md § O1`). Contract:
`docs/specs/LWSM-1628-compose-and-plain-php.md` §§ 4.5 and 4.6. `compose.py` asks
Docker; `controller.py` runs that on a worker, tells this what the port table
and the buttons did, and reads the answers. Used from one thread only.

Readings are numbered as they are sent. A reading sent before a Start or Stop
ended cannot say how it ended, however late it arrives, so each thing that waits
for one names the lowest number it accepts.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Collection, Mapping
from dataclasses import dataclass
from pathlib import Path

from lwsm.compose import (
    COMPOSE_READ_SECONDS,
    COMPOSE_SETTLE_PACE,
    COMPOSE_SETTLE_SECONDS,
    Container,
)

# What a project listens on: a port, or a unix socket's path.
Endpoint = int | str


@dataclass
class _Project:
    containers: tuple[Container, ...] = ()
    # Which of its endpoints the last poll found held, by anyone.
    held: frozenset[Endpoint] = frozenset()
    # The last reading put here, and the first that answers each of: a held
    # endpoint that changed, our last Start or Stop beginning, and its end.
    applied: int = 0
    since_held: int = 0
    since_began: int = 0
    since_ended: int = 0
    # Our last command has ended, and the last one was a Start.
    ended: bool = False
    started: bool = False
    # Asked about when a held endpoint changes, and not for as long as it is held:
    # a start script that no longer runs, whose port a stranger may keep for days.
    once: bool = False
    # Soon after a start, when a reading first showed no server or one that may be
    # going, and whether to ask again shortly for that (`settling`).
    doubted_at: float | None = None
    again: bool = False

    @property
    def up(self) -> bool:
        return any(one.up for one in self.containers)

    @property
    def waiting(self) -> bool:
        return self.applied < max(self.since_held, self.since_ended)

    @property
    def due(self) -> bool:
        """Whether there is something to ask Docker. `once` is asked twice, since a
        port may be taken just before its container counts as up."""
        return (
            self.up
            or self.waiting
            or self.again
            or (bool(self.held) and not (self.once and self.applied > self.since_held))
        )


class ComposeWatch:
    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._projects: dict[Path, _Project] = {}
        self._sent = 0
        self._sent_at = 0.0
        self._out = False
        self._timed_out = False

    # -- what happened -----------------------------------------------------

    def observe(
        self, held: Mapping[Path, frozenset[Endpoint]], once: Collection[Path] = ()
    ) -> None:
        """One poll: every Compose project, with its endpoints that are held. For
        those in `once`, one that stays held is no reason to go on asking; becoming
        one of them, as when a script ends, is a reason to ask again."""
        for path in set(self._projects) - set(held):
            del self._projects[path]
        for path, endpoints in held.items():
            one = self._projects.setdefault(path, _Project())
            became_once = path in once and not one.once
            one.once = path in once
            if endpoints == one.held and not (became_once and endpoints):
                continue
            one.held = endpoints
            # Free, and nothing of its own up: nothing left to ask Docker.
            one.since_held = self._sent + 1 if endpoints or one.up else 0

    def began(self, path: Path) -> None:
        """A Start or a Stop of ours begins."""
        one = self._projects.setdefault(path, _Project())
        one.since_began = self._sent + 1
        one.ended = False

    def ended(self, path: Path, *, start: bool) -> None:
        """Its docker command has ended, well or not."""
        one = self._projects.setdefault(path, _Project())
        one.since_ended = self._sent + 1
        one.ended = True
        one.started = start
        one.doubted_at = None

    def settling(self, path: Path) -> bool:
        """Whether to wait for another reading before a start is said to have come
        to nothing: for `COMPOSE_SETTLE_SECONDS` from the first that shows so, and
        meanwhile Docker is asked every `COMPOSE_SETTLE_PACE`."""
        one = self._projects.setdefault(path, _Project())
        now = self._clock()
        if one.doubted_at is None:
            one.doubted_at = now
        one.again = now - one.doubted_at < COMPOSE_SETTLE_SECONDS
        return one.again

    def settled(self, path: Path) -> None:
        """The last reading is believed."""
        one = self._projects.get(path)
        if one is not None:
            one.doubted_at = None
            one.again = False

    def next_reading(self) -> int | None:
        """The number of the reading to send now, or None while none is due.

        At once when something waits for one, else every `COMPOSE_READ_SECONDS`,
        which is also the pace after a reading that timed out, and sooner while a
        start is `settling`. None at all
        while every project is stopped and its port free (INV-9): where systemd
        starts Docker on demand, asking would start it."""
        projects = self._projects.values()
        if self._out or not any(one.due for one in projects):
            return None
        at_once = not self._timed_out and any(one.waiting for one in projects)
        soon = not self._timed_out and any(one.again for one in projects)
        pace = COMPOSE_SETTLE_PACE if soon else COMPOSE_READ_SECONDS
        now = self._clock()
        if not at_once and self._sent and now - self._sent_at < pace:
            return None
        self._sent += 1
        self._sent_at = now
        self._out = True
        return self._sent

    def answer(
        self, number: int, own: Mapping[Path, tuple[Container, ...]]
    ) -> frozenset[Path]:
        """Reading `number`: the own containers of each project it was sent for.
        Returns the projects that had one up in the last reading and have none now."""
        self._out = self._timed_out = False
        gone: set[Path] = set()
        for path, containers in own.items():
            one = self._projects.get(path)
            if one is None:
                continue
            was_up = one.up
            one.containers = containers
            one.applied = number
            if was_up and not one.up:
                gone.add(path)
        return frozenset(gone)

    def timed_out(self, none_known: Collection[Path] = ()) -> None:
        """The reading out proves nothing: what is known, and waited for, stands.
        Except for `none_known`, which take it as an answer that shows none."""
        self._out = False
        self._timed_out = True
        for path in none_known:
            one = self._projects.get(path)
            if one is not None:
                one.containers = ()
                one.applied = self._sent

    # -- what is known -----------------------------------------------------

    def paths(self) -> Collection[Path]:
        return tuple(self._projects)

    def containers(self, path: Path) -> tuple[Container, ...]:
        return self._projects.get(path, _Project()).containers

    def up(self, path: Path) -> bool:
        """Whether an own container is up."""
        return self._projects.get(path, _Project()).up

    def started(self, path: Path) -> bool:
        """Whether the app's last action on the project was a Start."""
        return self._projects.get(path, _Project()).started

    def undecided(self, path: Path) -> bool:
        """Whether a reading is due and not back, where the last one cannot say
        what holds the port now, or what stopped holding it (INV-11)."""
        one = self._projects.get(path, _Project())
        return one.waiting and bool(one.held or one.up)

    def seen_since_began(self, path: Path) -> bool:
        """Whether a reading sent after our last Start or Stop began is in."""
        one = self._projects.get(path, _Project())
        return one.applied >= one.since_began

    def seen_since_ended(self, path: Path) -> bool:
        """Whether our last command has ended and a reading sent after that is in."""
        one = self._projects.get(path, _Project())
        return one.ended and one.applied >= one.since_ended
