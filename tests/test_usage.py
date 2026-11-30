"""LWSM-1556 — a running server's CPU and memory, summed over its tree.

Real processes (`testing-overrides.md § T2`): a root that sleeps, with one
child that spins. Each test owns its own group and kills it by group id, so
nothing outlives it.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import time
from collections.abc import Iterator

import psutil
import pytest

from lwsm.usage import UsageSampler

# A rate over this long is a fair sample of a spinning child even on a busy
# machine, and costs the suite little.
SAMPLE_GAP_SECONDS = 0.5

# Far below the 100 % a spinning child reads on an idle core, so a loaded
# machine does not fail the test, and far above the near-zero a sleeping
# process or a back-to-back second read gives.
BUSY_FLOOR_PERCENT = 10.0

_ROOT = textwrap.dedent(
    """
    import subprocess, sys, time
    subprocess.Popen([sys.executable, "-c", "while True: pass"])
    while True:
        time.sleep(60)
    """
)


@pytest.fixture
def tree() -> Iterator[tuple[int, int]]:
    """(root PID, spinning child PID), in a process group of their own."""
    root = subprocess.Popen([sys.executable, "-c", _ROOT], start_new_session=True)
    try:
        deadline = time.monotonic() + 10
        children: list[psutil.Process] = []
        while not children and time.monotonic() < deadline:
            children = psutil.Process(root.pid).children()
            time.sleep(0.05)
        assert children, "the root never started its child"
        yield root.pid, children[0].pid
    finally:
        os.killpg(root.pid, signal.SIGKILL)
        root.wait(timeout=10)


def test_the_first_sample_has_memory_and_no_cpu_rate(tree) -> None:
    root, _ = tree
    usage = UsageSampler().sample([root])[root]

    assert usage.cpu_percent is None, "a rate needs an earlier sample"
    assert usage.rss_bytes > 0


def test_the_figure_covers_the_holders_descendants(tree) -> None:
    """The root only sleeps; the CPU is its child's, and so is part of the
    memory. A sampler reading the holder alone shows an idle server."""
    root, child = tree
    sampler = UsageSampler()
    sampler.sample([root])
    time.sleep(SAMPLE_GAP_SECONDS)
    usage = sampler.sample([root])[root]

    assert usage.cpu_percent is not None
    assert usage.cpu_percent >= BUSY_FLOOR_PERCENT, usage
    child_alone = psutil.Process(child).memory_info().rss
    assert usage.rss_bytes > child_alone, "the root's own memory is missing"


def test_a_process_two_roots_share_is_measured_once_per_sample(tree) -> None:
    """The child is in the root's tree and is a root itself, as when one
    server holds two ports. Read twice back to back, its second rate covers a
    few microseconds and is noise (measured 0 % to 129 %), so the child must
    read as itself what it added to the sleeping root's tree."""
    root, child = tree
    sampler = UsageSampler()
    first = sampler.sample([root, child])
    time.sleep(SAMPLE_GAP_SECONDS)
    usage = sampler.sample([root, child])

    assert first[child].cpu_percent is None, "met in the root's tree, still new"
    assert usage[child].cpu_percent is not None
    assert usage[root].cpu_percent is not None
    assert usage[child].cpu_percent >= BUSY_FLOOR_PERCENT, usage
    assert abs(usage[root].cpu_percent - usage[child].cpu_percent) < (
        BUSY_FLOOR_PERCENT
    ), usage


def test_a_holder_left_out_of_a_sample_is_forgotten(tree) -> None:
    """The cache holds only what the last sample reached, so it cannot grow
    with every server ever seen; a holder back again starts a new rate."""
    root, _ = tree
    sampler = UsageSampler()
    sampler.sample([root])
    sampler.sample([])

    assert sampler.sample([root])[root].cpu_percent is None


def test_a_holder_that_has_gone_is_left_out() -> None:
    gone = subprocess.Popen([sys.executable, "-c", "pass"])
    gone.wait(timeout=10)

    assert UsageSampler().sample([gone.pid]) == {}
