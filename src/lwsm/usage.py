"""How much CPU and memory a running server uses (LWSM-1556).

Core module — no Qt at all (`docs/standards/coding-overrides.md § O1`).

A server is the process holding its port **and every descendant**, summed:
a dev server is often a launcher with workers under it, and the holder alone
would understate it.

CPU is measured the way `top` measures it: 100 % is one core kept busy, so a
runaway single-threaded loop reads 100 % on any machine rather than a small
share of a many-core one. It is a rate, so it needs two samples: a holder
seen for the first time has no CPU figure yet, only memory.

Memory is the resident set (RSS) summed over the tree. Pages two processes
share count in each, so the figure can overstate; it is what `top` and `ps`
show, and it costs one `/proc` read per process where the exact figure (USS)
reads every mapping.
"""

from __future__ import annotations

import threading
from collections.abc import Iterable
from dataclasses import dataclass, field

import psutil


@dataclass(frozen=True)
class Usage:
    """One server's use at the last sample."""

    # Percent of one core, summed over the tree. None on the first sample of
    # this holder: a rate needs an earlier sample to measure from.
    cpu_percent: float | None
    # Resident memory in bytes, summed over the tree.
    rss_bytes: int


class UsageSampler:
    """Samples process trees, keeping each process object between samples.

    `psutil.Process.cpu_percent` measures since that SAME object's previous
    call, so the objects are kept by PID. `is_running` compares the start
    time, so a PID the kernel has reused counts as a new process.

    Locked: the controller may abandon a slow poll's pool and start a fresh
    one while the old task is still sampling (`_join_or_abandon`).
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._processes: dict[int, psutil.Process] = {}

    def sample(self, roots: Iterable[int]) -> dict[int, Usage]:
        """Each root's tree, keyed by the root's PID.

        A root that has gone, or that this user may not read, is left out. A
        descendant that goes or refuses mid-sample is skipped; the rest still
        count. Processes no root reaches are forgotten, so the cache holds
        only what is running.
        """
        with self._lock:
            calls = _Call()
            result: dict[int, Usage] = {}
            for root in dict.fromkeys(roots):
                usage = self._tree(root, calls)
                if usage is not None:
                    result[root] = usage
            self._processes = calls.kept
            return result

    def _tree(self, root: int, call: _Call) -> Usage | None:
        try:
            top = self._keep(root, None, call)
            members = [top, *top.children(recursive=True)]
        except psutil.Error:
            return None
        cpu = 0.0
        rss = 0
        counted = False
        for member in members:
            if member.pid not in call.measured:
                try:
                    process = self._keep(member.pid, member, call)
                    with process.oneshot():
                        call.measured[member.pid] = (
                            process.cpu_percent(interval=None),
                            process.memory_info().rss,
                        )
                except psutil.Error:
                    continue
            rate, resident = call.measured[member.pid]
            cpu += rate
            rss += resident
            counted = True
        if not counted:
            return None
        # Asked of the root, not of how this tree reached it: a root another
        # root's tree met first this call is still new (LWSM-1556).
        return Usage(cpu_percent=None if root in call.new else cpu, rss_bytes=rss)

    def _keep(
        self, pid: int, found: psutil.Process | None, call: _Call
    ) -> psutil.Process:
        """The object to sample `pid` through, noting in `call` if it is new.

        The cached one while it is the same process; else `found` (a child
        `children()` just built) or a fresh one, whose first rate reads zero.
        """
        if pid in call.kept:
            return call.kept[pid]
        cached = self._processes.get(pid)
        if cached is not None and cached.is_running():
            call.kept[pid] = cached
            return cached
        process = found if found is not None else psutil.Process(pid)
        call.kept[pid] = process
        call.new.add(pid)
        return process


@dataclass
class _Call:
    """What one `sample` call has found so far."""

    # The objects to keep for the next call: exactly those this one reached.
    kept: dict[int, psutil.Process] = field(default_factory=dict)
    # PIDs first seen this call, which have no rate yet.
    new: set[int] = field(default_factory=set)
    # Each process measured once per call, so a process two roots share reads
    # the same in both: a second `cpu_percent` straight after the first
    # measures a few microseconds and reads as noise, 0 % to over 100 %.
    measured: dict[int, tuple[float, int]] = field(default_factory=dict)
