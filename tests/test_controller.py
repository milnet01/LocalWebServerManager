"""LWSM-1005 INV-3, INV-4, INV-4b, INV-5, INV-11, INV-12, INV-16.

The controller's whole job is to derive status from observation and say so
once. Every test here injects a fake probe, which the `SupportsSnapshot`
Protocol makes the declared contract rather than a duck-typing accident.

Marked `gui`: a QTimer, QThreadPool and queued cross-thread signals all need a
Qt application object, which `qtbot` supplies (`docs/standards/testing-overrides.md
§ T6`).
"""

from __future__ import annotations

import ast
import gc
import logging
import os
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Collection, Iterator
from concurrent.futures import Future
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

import pytest
from PySide6.QtCore import QThreadPool
from shiboken6 import isValid

from core_translator import marked, unmarked
from fake_docker import NO_DAEMON, NO_PERMISSION, FakeDocker, container
from lwsm import compose, openlink
from lwsm import controller as controller_module
from lwsm.actions import command_fingerprint
from lwsm.browsers import Browser
from lwsm.compose import UP
from lwsm.configfile import MAX_DISPLAY_NAME_CHARS, canonical_json
from lwsm.controller import ProjectController, ProjectStatus
from lwsm.message import Message, shown, why
from lwsm.ports import PortSnapshot, ProbeError
from lwsm.registry import ProjectRecord, with_port_override
from lwsm.supervisor import (
    MAX_LOG_BYTES,
    ActionOutcome,
    ComposeOutcome,
    PortAlreadyBound,
    SocketAlreadyBound,
    StopOutcome,
    Supervisor,
    SupervisorError,
)
from lwsm.trust import LauncherRefused, LauncherUntrusted, launcher_fingerprint
from lwsm.usage import Usage

pytestmark = pytest.mark.gui


HOLDER_PID = 31337

# The holder ordinary tests mean by "a server is answering": the project's own
# login service, which ADR-0003 says is `running (managed)`. Without it every
# listening port in these tests is a stranger, which ADR-0004 calls `port
# blocked` (LWSM-1011). Tests about another holder patch these themselves.
SERVICE_HOLDER_UNIT = "project-own.service"


@pytest.fixture(autouse=True)
def _holders_are_the_projects_own_service(monkeypatch) -> None:
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: True)
    monkeypatch.setattr(
        controller_module, "unit_for_pid", lambda pid: SERVICE_HOLDER_UNIT
    )
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: True
    )
    monkeypatch.setattr(
        controller_module, "unit_is_missing", lambda unit: False, raising=False
    )
    # The holders' PIDs are made up, so the real answer is about whatever process
    # has that number here, which may be the login's own service manager.
    monkeypatch.setattr(controller_module, "is_user_manager", lambda pid: False)


class FakeProbe:
    """Records what it was asked, and on which thread."""

    def __init__(self, *ports: int) -> None:
        self.listening = set(ports)
        self.calls = 0
        self.threads: list[int] = []
        self.gate: threading.Event | None = None
        # Set on the pool thread as the probe returns. Waiting on this rather
        # than on `qtbot.waitUntil` is the point: waitUntil spins the event
        # loop, which would deliver the very emission a test may need to still
        # be in flight when it calls stop().
        self.finished = threading.Event()

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.calls += 1
        self.threads.append(threading.get_ident())
        if self.gate is not None:
            self.gate.wait(timeout=5)
        try:
            return PortSnapshot(
                frozenset(self.listening),
                {port: HOLDER_PID for port in self.listening},
            )
        finally:
            self.finished.set()


class FailingProbe:
    def __init__(self) -> None:
        self.calls = 0

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.calls += 1
        raise ProbeError("socket table unavailable")


class ExplodingProbe:
    """Raises something the poll loop was never told to expect (LWSM-1069).

    Not a ProbeError: the failure this exists to catch is an exception the
    task's `except` clause does not name, which PySide6 swallows on the way out
    of `QRunnable.run()`.
    """

    def __init__(self, exc: BaseException | None = None) -> None:
        self.calls = 0
        self._exc = exc or RuntimeError("malformed /proc/net/tcp line")

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.calls += 1
        raise self._exc


def record(name: str, port: int | None = 5005) -> ProjectRecord:
    return ProjectRecord(
        path=Path(f"/srv/{name}"), name=name, port=port, port_override=None
    )


@pytest.fixture
def controllers() -> Iterator[list[ProjectController]]:
    """Every controller built here is stopped in teardown (§ T5, INV-16)."""
    built: list[ProjectController] = []
    yield built
    for controller in built:
        controller.stop()


def build(controllers: list[ProjectController], records, probe) -> ProjectController:
    controller = ProjectController(records, probe)
    controllers.append(controller)
    return controller


# --- INV-3: one snapshot per poll, whatever the record count -------------------


def test_one_snapshot_per_poll(qtbot, controllers) -> None:
    probe = FakeProbe()
    records = [record(f"p{i}", 5000 + i) for i in range(10)]
    controller = build(controllers, records, probe)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert probe.calls == 1, "ten records, one socket-table read"


def test_one_row_is_the_row_rows_reports(qtbot, controllers) -> None:
    """`row(path)` is what a button handler reads instead of building every
    row; it must be the same view, and None for a path with no record."""
    probe = FakeProbe(5001)
    controller = build(controllers, [record("a", 5000), record("b", 5001)], probe)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.row(Path("/srv/b")) == controller.rows()[1]
    assert controller.row(Path("/srv/b")).status is ProjectStatus.RUNNING
    assert controller.row(Path("/srv/missing")) is None


# --- INV-4 / INV-4b: derived, not remembered ----------------------------------


def test_status_is_rederived_not_remembered(qtbot, controllers) -> None:
    # Two ticks on ONE controller. A fresh controller is not a valid fixture:
    # having no previous status it reports RUNNING under a sticky
    # implementation too, so it cannot fail for the breach INV-4 names.
    probe = FakeProbe(5005)
    controller = build(controllers, [record("a")], probe)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_probe_error_holds_previous_status(qtbot, controllers) -> None:
    class FlakyProbe:
        def __init__(self) -> None:
            self.fail = False

        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            if self.fail:
                raise ProbeError("gone")
            return PortSnapshot(frozenset({5005}), {5005: HOLDER_PID})

    probe = FlakyProbe()
    controller = build(controllers, [record("a")], probe)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING

    probe.fail = True
    # The first failure re-renders on purpose: it drops `managed` and the
    # holders, which LWSM-1231 forbids holding through an outage. A failure
    # after that is no news.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.assertNotEmitted(controller.projects_changed):
        one_poll(qtbot, controller)
    # Reporting `stopped` on a failed probe would report a state nobody
    # observed, and it would look like news.
    assert controller.rows()[0].status is ProjectStatus.RUNNING


class LanOnlyProbe:
    """Something is listening on `port`, but not on an address `localhost`
    reaches -- a LAN interface. `listening` still carries it, because the port
    cannot be bound again; `local` is empty, because nothing answers. The
    holder is named, so only the address keeps the project from claiming it."""

    def __init__(self, *ports: int) -> None:
        self._ports = frozenset(ports)

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        holders = dict.fromkeys(self._ports, HOLDER_PID)
        return PortSnapshot(self._ports, holders, frozenset())


def test_a_lan_only_listener_does_not_make_a_project_read_running(
    qtbot, controllers
) -> None:
    """Open builds `http://localhost:<port>/`, so a listener that does not
    answer there is not this project running (LWSM-1232)."""
    controller = build(controllers, [record("a")], LanOnlyProbe(5005))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_a_lan_only_listener_on_the_declared_port_reads_the_same_way(
    qtbot, controllers
) -> None:
    """The declared-port branch is a second call site, and a fix to one of two
    call sites is the shape this project has been bitten by before."""
    overridden = replace(record("a"), port=5005, port_override=6006)
    controller = build(controllers, [overridden], LanOnlyProbe(5005))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_an_abandoned_probe_keeps_its_signaller_after_the_controller_is_gone(
    qtbot, monkeypatch: pytest.MonkeyPatch
) -> None:
    """`abandon_pool` held the pool and not the object the task emits on.

    `_SnapshotSignals` is a CHILD of the controller, so the controller's own
    destructor destroys it -- while a pool thread the budget just gave up on
    may be inside `emit()`. That is a C++ use-after-free, and `run()`'s outer
    clause cannot catch it: it is not an exception (LWSM-1233).

    The race itself cannot be produced on demand, so what is asserted is the
    property that forbids it -- the signaller outlives the controller. That is
    exactly what `setParent(None)` buys, and it is what a pre-fix run does not
    have.

    Not registered with the `controllers` fixture: this test deletes the
    controller's C++ object, and the fixture's teardown `stop()` would raise on
    the dead wrapper. The pool is reaped here instead.
    """
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    gate = threading.Event()
    entered = threading.Event()

    class GatedProbe:
        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            entered.set()
            gate.wait(timeout=5)
            return PortSnapshot(frozenset())

    controller = ProjectController([record("a")], GatedProbe())
    try:
        controller.poll_once()
        assert entered.wait(timeout=5), "the probe never reached the gate"
        signals = controller._signals

        controller.stop()  # bounded at 100 ms, so the pool is abandoned
        assert isValid(signals), "still alive while the controller is"

        controller.deleteLater()
        qtbot.waitUntil(lambda: not isValid(controller), timeout=5000)

        assert isValid(signals), (
            "the abandoned task emits on this; destroying it under a running "
            "pool thread is the use-after-free"
        )
    finally:
        gate.set()
        controller_module.wait_for_abandoned_pools(5000)


def test_a_probe_failure_clears_the_managed_flag(qtbot, controllers) -> None:
    """`managed` is a claim about the socket table, so an outage must drop it.

    Statuses are held through a failed probe (INV-4b) and `_managed` was held
    with them, having no line of its own. But it gates Open-in-browser, and a
    stranger can take the port during the outage — which is the
    localhost-credibility shape ADR-0004 was written to close, reached through
    staleness rather than `chdir()`. Its safe direction is "a holder we cannot
    name is not ours" (LWSM-1231).

    The emission is asserted too, not just the flag: `_maybe_emit` compares
    statuses alone, so a cleared flag nothing repainted would leave the buttons
    exactly as they were.
    """
    our_pid = os.getpid()

    class OurSupervisor:
        def running(self) -> dict:
            return {Path("/srv/a"): object()}

        def owns_pid(self, project: Path, pid: int) -> bool:
            return pid == our_pid

        def exited(self, project: Path) -> bool:
            return False

        def is_stopping(self, project: Path) -> bool:
            return False

    class FlakyHolderProbe:
        def __init__(self) -> None:
            self.fail = False

        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            if self.fail:
                raise ProbeError("gone")
            return PortSnapshot(frozenset({5005}), {5005: our_pid})

    probe = FlakyHolderProbe()
    controller = ProjectController([record("a")], probe, OurSupervisor())
    controllers.append(controller)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].managed, "our own pid holds the port"

    probe.fail = True
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    row = controller.rows()[0]
    assert row.status is ProjectStatus.RUNNING, "INV-4b: the status is held"
    assert not row.managed, "but ownership is not something we can still claim"


def test_an_overridden_project_still_sitting_on_its_declared_port_reads_running(
    qtbot, controllers
) -> None:
    """ADR-0004: "a project's `declared` port is probed as well as its
    effective one, whenever the two differ".

    `effective_port` is the override once one is set, so the declared port was
    never looked at. The ADR spells out this exact consequence: a non-adopting
    project asked for 5999 is still on its hard-coded 5005, nothing holds 5999,
    the table says `stopped` — "then Start would cheerfully spawn a duplicate".

    With no child of ours, ADR-0004 names the state: a restarted manager
    "re-adopts it as `running (foreign)` on the port it really holds"
    (LWSM-1011). Any running state is what stops the duplicate.
    """
    stubborn = replace(record("a", 5005), port_override=5999)
    # Only the DECLARED port is held: the project ignored the override.
    controller = build(controllers, [stubborn], FakeProbe(5005))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.RUNNING_FOREIGN, (
        "nothing holds the override, so the project read as stopped and Start "
        "would have spawned a second server beside the one already running"
    )


def test_starting_a_second_project_does_not_make_the_first_read_stopped(
    qtbot, controllers
) -> None:
    """With no overlay of its own, A fell back to `stopped` while its child was
    alive and still binding — with Start enabled, which only earns an
    `AlreadyRunning` refusal.

    ADR-0004 defines `starting` as a DERIVED state — "live child, effective
    port held by nobody, child holds no port". A's overlay is dropped here, so
    only that derivation can answer.
    """
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers,
        # `startable`, not `record`: a spawn needs an argv, and without one
        # `start_project` refuses before the supervisor ever hears about it.
        [startable("a", 5005), startable("b", 6006)],
        FakeProbe(),
        supervisor,
    )

    controller.start_project(Path("/srv/a"))
    controller._drop_overlay(Path("/srv/a"))
    controller.start_project(Path("/srv/b"))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    first = next(row for row in controller.rows() if row.name == "a")
    assert first.status is ProjectStatus.STARTING, (
        "A's child is alive and has not bound its port yet, and A read "
        f"{first.status.value} — with Start offered on a live server"
    )


class SwitchableProbe:
    """A probe the test turns on and off between polls."""

    def __init__(self) -> None:
        self.fail: str | None = None

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        if self.fail is not None:
            raise ProbeError(self.fail)
        return PortSnapshot(frozenset({5005}), {5005: HOLDER_PID})


def test_a_probe_failure_is_reported_once_and_so_is_the_recovery(
    qtbot, controllers
) -> None:
    """`design.md`: "Every failure has a visible home... Nothing is swallowed."

    `_on_probe_error` correctly holds the previous statuses (INV-4b) and then
    called `_maybe_emit(self._statuses)` — passing the SAME object it compares
    against, so `previous != self._statuses` could never be true and no signal
    was emitted at all. Under `hidepid=2`, an LSM, or a container with no
    /proc, every row then showed plausible stale data for the rest of the
    session with only `app.log` as evidence.

    Reported through `action_failed` with no path, which `_report_failure`
    already routes to the banner rather than to a row — the failure is
    about the whole socket table, not about one project.

    The recovery is asserted too: a message that appears and never clears is
    its own defect, and the suppression that stops 86,400 log lines a day
    (LWSM-1079) must not also stop the second, different message.
    """
    probe = SwitchableProbe()
    controller = build(controllers, [record("a")], probe)
    reported: list[tuple[object, str]] = []
    controller.action_failed.connect(lambda path, text: reported.append((path, text)))

    # A good poll first: the first-poll branch emits unconditionally, so a
    # failure there would pass whether or not this works.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert reported == []

    probe.fail = "AccessDenied"
    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.poll_once()
    assert len(reported) == 1, reported
    assert reported[0][0] is None, "the whole table is unreadable, not one row"
    assert "AccessDenied" in reported[0][1]

    # The same failure again says nothing new.
    one_poll(qtbot, controller)
    assert len(reported) == 1, f"the repeat was reported too: {reported}"

    probe.fail = None
    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.poll_once()
    assert len(reported) == 2, reported
    assert reported[1][0] is None


def test_a_later_claimant_on_a_port_is_refused_at_start(qtbot, controllers) -> None:
    """ADR-0005 promises BOTH halves and only the flag existed.

    "every later claimant is marked *port claimed by <other project>* and its
    Start is refused with that message until the user re-ports one of them.
    No silent winner, and no state where two rows both claim to own one port."

    The flag is computed in `registry` at merge time and goes nowhere: nothing
    persists it, nothing renders it per row, and the only port check at Start
    is the supervisor's LIVE-SOCKET pre-flight, which fires only when the other
    project is already running — precisely not the state this rule is about
    (LWSM-1205).

    The tie-break is the ADR's own: earliest `added` wins, so the SECOND
    project is the one refused. Asserted in both directions, because a refusal
    that fired on the winner too would look the same from one assertion.
    """
    first = replace(startable("first", 5005), added="2026-01-01T00:00:00Z")
    second = replace(startable("second", 5005), added="2026-06-01T00:00:00Z")
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [first, second], FakeProbe(), supervisor)
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.start_project(Path("/srv/second"))

    assert messages, "the later claimant was started with no refusal at all"
    assert "5005" in messages[0] and "first" in messages[0], messages
    assert not supervisor.started, "it spawned anyway"

    controller.start_project(Path("/srv/first"))
    assert supervisor.started, "the earliest claimant owns the port and may start"


def test_a_failing_first_poll_still_emits(qtbot, controllers) -> None:
    # Exempt from INV-4b: with nothing before it, suppressing the emission
    # would leave the window at its blank initial state forever.
    controller = build(controllers, [record("a")], FailingProbe())

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN


def test_no_port_is_unknown_not_stopped(qtbot, controllers) -> None:
    controller = build(controllers, [record("a", port=None)], FakeProbe())

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.UNKNOWN


# --- INV-5: first poll always emits; afterwards only on change ----------------


def test_first_poll_emits_then_only_on_change(qtbot, controllers) -> None:
    probe = FakeProbe(5005)
    controller = build(controllers, [record("a")], probe)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    # Same statuses: a screen reader must not re-announce every row.
    with qtbot.assertNotEmitted(controller.projects_changed):
        one_poll(qtbot, controller)

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()


def test_first_poll_emits_with_zero_records(qtbot, controllers) -> None:
    # The case a difference-based emitter fails: the status map is empty before
    # and after, so nothing "differs" and the empty window is never rendered.
    controller = build(controllers, [], FakeProbe())

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows() == []


# --- INV-11 / INV-12 / INV-16: the worker ------------------------------------


def test_probe_runs_off_the_owning_thread(qtbot, controllers) -> None:
    probe = FakeProbe(5005)
    controller = build(controllers, [record("a")], probe)
    owning_thread = threading.get_ident()

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert probe.threads, "the probe was never called"
    assert owning_thread not in probe.threads, (
        "psutil must not block the thread that owns the window"
    )


def test_tick_skipped_while_probe_in_flight(qtbot, controllers) -> None:
    probe = FakeProbe(5005)
    probe.gate = threading.Event()
    controller = build(controllers, [record("a")], probe)

    controller.poll_once()
    controller.poll_once()  # must be dropped, not queued

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        probe.gate.set()

    # Asserted only after the outstanding task completed (§ T4) — taken any
    # earlier it would count one call and pass for the wrong reason.
    assert probe.calls == 1


def test_stop_waits_for_the_outstanding_task(qtbot, controllers) -> None:
    probe = FakeProbe(5005)
    probe.gate = threading.Event()
    controller = build(controllers, [record("a")], probe)

    controller.poll_once()
    probe.gate.set()
    controller.stop()

    # After stop() returns nothing is outstanding, so a snapshot arriving later
    # cannot touch a torn-down controller.
    assert probe.calls == 1


# --- LWSM-1069: an unexpected exception must not wedge the loop ---------------


def test_an_unexpected_exception_does_not_wedge_the_poll_loop(
    qtbot, controllers
) -> None:
    """The failure the worker exists to prevent, inverted.

    An exception escaping `QRunnable.run()` is swallowed by PySide6 — the
    process survives at exit 0 and **no** signal is emitted, so the in-flight
    guard is never cleared and every later tick returns early for the life of
    the process. The window then shows plausible, permanently frozen data.
    """
    probe = ExplodingProbe()
    controller = build(controllers, [record("a")], probe)

    # The first poll emits either way (INV-5). Under the swallowed exception it
    # emits nothing at all, so this waits out its timeout.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert probe.calls == 1

    # The tick after the failure is the whole test: wedged, it stays at 1.
    controller.poll_once()
    qtbot.waitUntil(lambda: probe.calls == 2, timeout=2000)


def test_the_loop_recovers_once_the_probe_does(qtbot, controllers) -> None:
    """A wedge is invisible; a recovery proves the guard was really cleared."""

    class RecoveringProbe:
        def __init__(self) -> None:
            self.explode = True

        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            if self.explode:
                raise RuntimeError("malformed /proc/net/tcp line")
            return PortSnapshot(frozenset({5005}), {5005: HOLDER_PID})

    probe = RecoveringProbe()
    controller = build(controllers, [record("a")], probe)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN

    probe.explode = False
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING


def test_an_unexpected_exception_is_reported_not_silent(
    qtbot, controllers, caplog
) -> None:
    """Frozen data with no dialog, no status change and no log line is the
    least debuggable failure this app can have."""
    controller = build(controllers, [record("a")], ExplodingProbe())

    with caplog.at_level(logging.DEBUG, logger="lwsm.controller"):
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()

    assert "RuntimeError" in caplog.text, (
        "the app log must name what actually went wrong, not just that it did"
    )
    # The assertion above cannot tell "traceback reported" from "no traceback":
    # the wrapping ProbeError's own message carries the string "RuntimeError"
    # from a different log line, so replacing `log.exception` in `run()` with
    # `pass` left it green (LWSM-1109). Only `log.exception` attaches exc_info.
    with_traceback = [record for record in caplog.records if record.exc_info]
    assert with_traceback, (
        "no log record carries a traceback — an unexpected exception is a "
        "defect report, and the stack is the report"
    )


def test_a_held_status_survives_an_unexpected_exception(qtbot, controllers) -> None:
    """INV-4b holds for any failed probe, not only a ProbeError: an unreadable
    socket table is not evidence that anything stopped."""

    class FlakyProbe:
        def __init__(self) -> None:
            self.explode = False

        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            if self.explode:
                raise RuntimeError("malformed /proc/net/tcp line")
            return PortSnapshot(frozenset({5005}), {5005: HOLDER_PID})

    probe = FlakyProbe()
    controller = build(controllers, [record("a")], probe)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING

    probe.explode = True
    # The first failure drops `managed` and the holders (LWSM-1231), which
    # re-renders; a failure after that is no news.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.assertNotEmitted(controller.projects_changed):
        one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.RUNNING


# --- LWSM-1079: a permanent failure must not scrub the log --------------------


def drain(qtbot, controller, probe, ticks: int) -> None:
    """Run `ticks` complete polls, waiting for each to land."""
    for expected in range(1, ticks + 1):
        controller.poll_once()
        # Bound `expected` at definition time: a bare closure over the loop
        # variable would read its final value on every iteration. And the probe
        # has been called before its answer lands: until then the next poll is
        # skipped.
        qtbot.waitUntil(
            lambda n=expected: probe.calls >= n and not controller._in_flight,
            timeout=5000,
        )


def test_a_repeated_probe_failure_is_logged_once(qtbot, controllers, caplog) -> None:
    """The poll is 1000 ms, so a permanently unreadable socket table wrote
    roughly 86,400 lines a day into a handler that rotates at 1 MiB keeping 5 —
    discarding the history the user is told to consult."""
    probe = FailingProbe()
    controller = build(controllers, [record("a")], probe)

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        drain(qtbot, controller, probe, 5)

    assert probe.calls == 5, "the loop must keep polling"
    lines = [r for r in caplog.records if "socket table unavailable" in r.getMessage()]
    assert len(lines) == 1, f"{len(lines)} log lines for one unchanging failure"


def test_a_changed_failure_message_is_logged_again(qtbot, controllers, caplog) -> None:
    """Suppressing by *message* rather than by count: a different failure is
    news, and hiding it would be the over-correction."""

    class DriftingProbe:
        def __init__(self) -> None:
            self.calls = 0

        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            self.calls += 1
            raise ProbeError(f"failure number {self.calls}")

    probe = DriftingProbe()
    controller = build(controllers, [record("a")], probe)

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        drain(qtbot, controller, probe, 3)

    logged = [
        r.getMessage() for r in caplog.records if "failure number" in r.getMessage()
    ]
    assert len(logged) == 3, logged


def test_the_suppressed_repeats_are_counted(qtbot, controllers, caplog) -> None:
    """Silence and suppression must be distinguishable in the log."""
    probe = FailingProbe()
    controller = build(controllers, [record("a")], probe)

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        drain(qtbot, controller, probe, 4)
        controller.stop()

    assert any("repeated 3" in r.getMessage() for r in caplog.records), [
        r.getMessage() for r in caplog.records
    ]


# --- LWSM-1073: stop() must actually stop, promptly, and only itself ----------


def test_no_snapshot_is_delivered_after_stop(qtbot, controllers) -> None:
    """INV-16 passed on its wording while failing its stated purpose.

    `waitForDone` waits for `run()` to *finish*, but the emit happens inside
    `run()` over a queued connection — so the event is already posted and is
    dispatched on the next event-loop spin, into a controller the app has
    already torn down. `mainwindow.py` connects that signal, so the late
    delivery re-enters the window's widgets after teardown.

    The probe is allowed to **complete** before `stop()` is called, which is
    the window a disconnect cannot close: Qt dispatches a `QMetaCallEvent`
    that has already been posted regardless of any later disconnect
    (LWSM-1098). Gating the probe instead puts the emit *inside*
    `waitForDone`, after the disconnect, where the earlier shape of this test
    could only catch "no disconnect at all".
    """
    probe = FakeProbe(5005)
    controller = build(controllers, [record("a")], probe)
    emissions: list[int] = []
    controller.projects_changed.connect(lambda: emissions.append(1))

    controller.poll_once()
    assert probe.finished.wait(timeout=5), "the probe never ran"
    # The emit is the next statement after the probe returns; this lets it be
    # posted without spinning the loop that would deliver it.
    time.sleep(0.05)

    controller.stop()
    assert emissions == [], "nothing is dispatched before the loop spins"

    # One spin is all it took to reproduce the late delivery.
    qtbot.wait(200)
    assert emissions == [], "a snapshot arrived after stop() returned"


def test_a_poll_started_after_stop_delivers_nothing(qtbot, controllers) -> None:
    """`poll_once` was unguarded, so a stray tick re-armed delivery into a
    controller that had already been torn down (LWSM-1111)."""
    probe = FakeProbe(5005)
    controller = build(controllers, [record("a")], probe)
    emissions: list[int] = []
    controller.projects_changed.connect(lambda: emissions.append(1))

    controller.stop()
    controller.poll_once()
    qtbot.wait(200)

    assert probe.calls == 0, "a stopped controller must not probe again"
    assert emissions == [], "a stopped controller emitted"


def test_completed_tasks_do_not_accumulate(qtbot, controllers) -> None:
    """`setAutoDelete(False)` kept every task for the life of the process.

    `QThreadPool.start()` transfers ownership to C++, so the slot clearing the
    controller's own reference freed nothing: one `_SnapshotTask` and one
    `_SnapshotSignals` per tick, about **210 MiB/day** at the 1000 ms
    interval, in an app whose whole point is to stay open (LWSM-1099). Each
    leaked signaller also held two live connections into the controller, so
    the connection list grew without bound beside it.

    The probe toggles so every poll changes status and therefore emits
    (INV-5), which is what makes each iteration wait for a *delivered snapshot*
    rather than for a sleep. That is not the same as a completed poll — the
    emission happens inside `run()` — so the pool is drained separately below.
    """

    class TogglingProbe:
        def __init__(self) -> None:
            self.calls = 0

        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            self.calls += 1
            held = {5005} if self.calls % 2 else set()
            return PortSnapshot(frozenset(held), dict.fromkeys(held, HOLDER_PID))

    probe = TogglingProbe()
    controller = build(controllers, [record("a")], probe)

    def live(kind: type) -> int:
        """Count objects of `kind` whose **C++** object is still alive.

        `gc.get_objects()` alone answers a different question, and that is what
        made this test load-flaky (LWSM-1158). PySide keeps a Python reference
        to every runnable it has been handed — the referrers of a survivor are
        a `list` and the `QThreadPool` itself — and purges those entries
        lazily. Measured 2026-08-20 under CPU load: 1, 26, 54 and 163 surviving
        wrappers across otherwise identical runs, with `isValid` reporting
        **0** live C++ objects every time. So the old count tracked PySide's
        purge cadence, not this code's behaviour, and a loaded machine looked
        exactly like the leak the test exists for.

        `isValid` asks what the test means: has the pool deleted the task, or
        is it still alive? Under `setAutoDelete(False)` it never is, which is
        the defect — and that is 200 here, not a handful.
        """
        gc.collect()
        return sum(1 for obj in gc.get_objects() if type(obj) is kind and isValid(obj))

    # Measured as GROWTH, not as an absolute count. `gc.get_objects()` is
    # session-global, and every other controller alive anywhere in the run holds
    # a signaller of its own — so `signals <= 1` was really asserting "this is
    # the only controller in the process", which is true only by accident of how
    # many windows the rest of the suite happens to be holding. It broke on
    # 2026-08-14 when LWSM-1131 added rescan-window tests, passing in isolation
    # and failing in a full run, which reads exactly like a leak and is not one.
    # The original defect was one task and one signaller **per tick**, so a delta
    # over 200 polls still catches it by a factor of 200.
    before_tasks = live(controller_module._SnapshotTask)
    before_signals = live(controller_module._SnapshotSignals)

    polls = 200
    for _ in range(polls):
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()
    assert probe.calls == polls

    # Wait for the POOL, not for a signal. The task emits from *inside*
    # `run()`, and the pool deletes it only once `run()` **returns**, so
    # `waitSignal` hands control back with that task still legitimately alive.
    # Under load the pool carries a backlog of them. `stop()` is the drain —
    # the controller's own bounded `waitForDone`, so this asks for quiescence
    # without reaching into the private pool — and after it a live task is a
    # genuine survivor rather than one still doing its job.
    controller.stop()

    # Zero, not INV-12's one: that invariant bounds what is outstanding while
    # the controller runs, and the drain above has just ended it. Nothing may
    # survive a quiesced pool.
    #
    # Deleting that drain leaves this green — measured 2026-08-20, 0 of 6
    # mutant runs red under load and 0 of 3 quiet, at this ceiling and at
    # `<= 1`. It is kept anyway, on the distinction the § T9 note in
    # `CLAUDE.md` draws: a surviving mutant proves the race is hard to lose,
    # not that there is none. Without the drain, "zero" holds only because the
    # last task's `run()` has always returned by the time the count is taken —
    # which is the same timing assumption this item exists to remove. The
    # drain makes it a guarantee rather than an observation.
    #
    # `polls // 10` had already been widened once, from `<= 1` on 2026-08-14,
    # to absorb exactly the wrapper-purge lag `live()` no longer counts — and
    # widening it again to clear a backlog of 182 would have taken it past the
    # 200 the original defect produces, i.e. past asserting anything at all.
    ceiling = 0
    tasks = live(controller_module._SnapshotTask) - before_tasks
    signals = live(controller_module._SnapshotSignals) - before_signals
    assert tasks <= ceiling, f"{tasks} more live tasks after {polls} completed polls"
    assert signals <= ceiling, (
        f"{signals} more live signallers after {polls} completed polls"
    )


def test_stop_does_not_wait_on_unrelated_work(qtbot, controllers) -> None:
    """The controller waited on `QThreadPool.globalInstance()`, so its shutdown
    blocked on every unrelated runnable in the process — including the
    per-project reader threads `design.md § State management` already plans."""
    from PySide6.QtCore import QRunnable, QThreadPool

    release = threading.Event()

    class Blocker(QRunnable):
        def run(self) -> None:
            release.wait(timeout=5)

    QThreadPool.globalInstance().start(Blocker())
    try:
        probe = FakeProbe(5005)
        controller = build(controllers, [record("a")], probe)
        controller.poll_once()

        started = time.perf_counter()
        controller.stop()
        elapsed = time.perf_counter() - started

        assert elapsed < 1.0, (
            f"stop() took {elapsed:.2f}s — it is waiting on the global pool, "
            f"not on its own probe"
        )
    finally:
        release.set()
        QThreadPool.globalInstance().waitForDone()


def importing_this_tree() -> dict[str, str]:
    """An environment in which a child process imports the `lwsm` these tests do.

    pytest's own `pythonpath` setting does not reach a child, which would take
    whichever copy is installed: another checkout's, in a second worktree."""
    source = Path(controller_module.__file__).parents[1]
    return {**os.environ, "PYTHONPATH": str(source)}


@pytest.mark.integration
def test_the_process_exits_promptly_when_a_probe_is_abandoned(tmp_path) -> None:
    """`stop()` being bounded is not the same as the process being bounded.

    `stop()` moved a still-running pool into `_ABANDONED` on the stated
    premise that holding it means it is "deliberately never released". CPython
    releases module globals at interpreter shutdown, which runs
    `~QThreadPool`, which calls `waitForDone()` with **no timeout** — so the
    budget did not remove the unbounded wait, it moved it thirty lines later.
    Measured before the fix: `stop()` returned in 0.10 s and the process took
    4.16 s to exit behind a 4 s probe (LWSM-1100).

    Measures the **process**, in a subprocess, because that is the thing whose
    boundedness `§ 6` is about; every in-process assertion here passed while
    the defect was live.
    """
    script = tmp_path / "abandon_a_probe.py"
    script.write_text(
        textwrap.dedent(
            """
            import os, sys, time
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from pathlib import Path
            from PySide6.QtCore import QCoreApplication
            from lwsm import controller as cm
            from lwsm.controller import ProjectController
            from lwsm.ports import PortSnapshot
            from lwsm.registry import ProjectRecord

            cm.STOP_WAIT_MS = 100

            class HangingProbe:
                def snapshot(self, sockets=()):
                    time.sleep(30)
                    return PortSnapshot(frozenset())

            app = QCoreApplication([])
            record = ProjectRecord(
                path=Path("/srv/a"), name="a", port=5005, port_override=None
            )
            controller = ProjectController([record], HangingProbe())
            controller.poll_once()
            time.sleep(0.3)          # let the probe reach its sleep
            controller.stop()        # bounded at 100 ms, abandons the pool
            cm.exit_without_waiting_for_abandoned_pools(0)
            sys.exit(0)              # only reached when nothing was abandoned
            """
        )
    )

    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=90,
        env=importing_this_tree(),
    )
    elapsed = time.perf_counter() - started

    assert proc.returncode == 0, proc.stderr
    # The probe sleeps 30 s. Anything near that is the interpreter waiting on
    # ~QThreadPool; anything near 1 s is the process declining to.
    assert elapsed < 10.0, (
        f"the process took {elapsed:.2f}s to exit after a 100 ms stop() — "
        f"the wait was deferred, not removed"
    )


@pytest.mark.integration
def test_a_process_that_reaps_does_not_pay_for_shutdown(tmp_path) -> None:
    """Acceptance (2) of LWSM-1117, asserted rather than observed.

    The reviewer's finding was a *measurement*: the suite's process wall was
    3.3 s longer than the time pytest reported, all of it spent after pytest had
    finished, in `~QThreadPool`. A number in a report rots; this asserts it.

    The script stamps its own last line, and the test compares that stamp to
    when the process actually exited — so what is measured is **shutdown cost
    alone**, with interpreter startup and the work itself excluded. Comparing
    total wall to a literal would fold in PySide6's ~0.3 s import and make the
    threshold meaningless.

    Not merged with `test_the_process_exits_promptly_when_a_probe_is_abandoned`:
    that one covers the `os._exit` path, which only the entry point may take.
    This one covers every other caller, which must reach shutdown holding
    nothing rather than exit early.

    **The probe finishes on its own, 4 s in, rather than being released**
    (LWSM-1417). It used to wait on a gate the script set just before the
    reap, so the thread ended within milliseconds with or without the reap:
    removing the reap measured 0.03 s either way, and all the test timed was
    interpreter exit — which a machine at load 71 stretched past 0.5 s with
    nothing wrong. Now the reap is what stands between the stamp and the
    probe's remaining seconds: measured 2026-10-19, a pass with it and 3.62 s
    with `wait_for_abandoned_pools` made a no-op, on a quiet machine.
    """
    script = tmp_path / "reap_then_exit.py"
    script.write_text(
        textwrap.dedent(
            """
            import os, sys, time
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from pathlib import Path
            from PySide6.QtCore import QCoreApplication
            from lwsm import controller as cm
            from lwsm.controller import ProjectController
            from lwsm.ports import PortSnapshot
            from lwsm.registry import ProjectRecord

            cm.STOP_WAIT_MS = 100

            class SlowProbe:
                def snapshot(self, sockets=()):
                    time.sleep(4.0)
                    return PortSnapshot(frozenset())

            app = QCoreApplication([])
            record = ProjectRecord(
                path=Path("/srv/a"), name="a", port=5005, port_override=None
            )
            controller = ProjectController([record], SlowProbe())
            controller.poll_once()
            time.sleep(0.3)
            controller.stop()          # bounded at 100 ms, abandons the pool
            cm.wait_for_abandoned_pools(10000)
            print(f"SCRIPT_END {time.time():.6f}", flush=True)
            """
        )
    )

    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=90,
        env=importing_this_tree(),
    )
    exited_at = time.time()

    assert proc.returncode == 0, proc.stderr
    stamp = [ln for ln in proc.stdout.splitlines() if ln.startswith("SCRIPT_END")]
    assert stamp, f"the script did not reach its end: {proc.stdout!r} {proc.stderr!r}"
    shutdown_cost = exited_at - float(stamp[0].split()[1])

    # Without the reap this is the remainder of the probe's 4 s, about 3.6 s.
    # 2 s sits clear of both that and load noise (0.74 s at load 71), where
    # LWSM-1117's own 0.5 s did not.
    assert shutdown_cost < 2.0, (
        f"the process spent {shutdown_cost:.2f}s after its last line — the "
        f"abandoned pool reached interpreter shutdown still holding a thread"
    )


@pytest.mark.integration
def test_an_unreaped_probe_says_so_before_the_process_blocks(tmp_path) -> None:
    """The hang is not preventable here, so it is at least diagnosable.

    A caller that neither exits nor reaps still blocks in `~QThreadPool`, and
    nothing can change that from inside a library: the only escape is `os._exit`
    with an exit code this code cannot see. What the `atexit` guard changes is
    that the process says why *before* it stops responding, instead of dying
    silently after its last line — which took three probe cycles and a
    three-minute kill to identify on 2026-08-07.

    The probe finishes at 3 s so this test terminates. That is the one thing the
    real failure does not do, and it is why the assertion is on the message
    rather than on the timing.
    """
    script = tmp_path / "never_reap.py"
    script.write_text(
        textwrap.dedent(
            """
            import os, sys, time
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from pathlib import Path
            from PySide6.QtCore import QCoreApplication
            from lwsm import controller as cm
            from lwsm.controller import ProjectController
            from lwsm.ports import PortSnapshot
            from lwsm.registry import ProjectRecord

            cm.STOP_WAIT_MS = 100

            class SlowProbe:
                def snapshot(self, sockets=()):
                    time.sleep(3)
                    return PortSnapshot(frozenset())

            app = QCoreApplication([])
            record = ProjectRecord(
                path=Path("/srv/a"), name="a", port=5005, port_override=None
            )
            controller = ProjectController([record], SlowProbe())
            controller.poll_once()
            time.sleep(0.3)
            controller.stop()   # abandons the pool; neither reaped nor exited
            """
        )
    )

    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=90,
        env=importing_this_tree(),
    )

    assert "never returned and were not reaped" in proc.stderr, (
        f"the process blocked with no explanation: {proc.stderr!r}"
    )
    assert "wait_for_abandoned_pools" in proc.stderr, (
        "the warning must name the way out, or it only reports the symptom"
    )
    # LWSM-1360: every abandoned pool is reported here — the port probes,
    # the systemctl pool and the window's rescan pool — so naming the port
    # probe sends whoever debugs a stuck rescan to the wrong place. (The
    # earlier line about the port probe being abandoned is accurate: that
    # one is from the port pool's own stop.)
    assert "port probe(s) never returned" not in proc.stderr, proc.stderr


@contextmanager
def waits_recorded(pool: QThreadPool) -> Iterator[list[int]]:
    """The milliseconds each wait for `pool` is given, in order."""
    given: list[int] = []
    wait = pool.waitForDone

    def recorded(wait_ms: int = -1) -> bool:
        given.append(wait_ms)
        return wait(wait_ms)

    pool.waitForDone = recorded
    try:
        yield given
    finally:
        # The pool would otherwise hold itself through `wait`.
        del pool.waitForDone


def test_stop_is_bounded_when_a_probe_never_returns(
    qtbot, controllers, monkeypatch
) -> None:
    """`§ 6` promises a stale display when a probe never returns. It does not
    promise an app that cannot be quit."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    probe = FakeProbe(5005)
    gate = threading.Event()
    probe.gate = gate
    controller = build(controllers, [record("a")], probe)
    controller.poll_once()

    try:
        # The wait it was given, not the time it took, which a loaded machine
        # stretches past any limit tight enough to mean something (LWSM-1109).
        with waits_recorded(controller._pool) as given:
            controller.stop()
        assert given == [controller_module.STOP_WAIT_MS]
        assert not probe.finished.is_set(), "stop() waited for the probe after all"
    finally:
        # Released even when an assertion failed, so the abandoned pool can go
        # idle and the session-wide reaper can drop it. Left unset, this test
        # leaked a blocked thread into the rest of the run and the whole suite
        # paid for it in `~QThreadPool` at interpreter shutdown, after pytest
        # had finished (LWSM-1117).
        gate.set()
        controller_module.wait_for_abandoned_pools(2000)


@pytest.mark.parametrize(
    ("pool_name", "signals_name", "threads"),
    [
        ("_pool", "_signals", 1),
        ("_service_pool", "_service_signals", controller_module.SERVICE_THREADS),
        ("_unit_stop_pool", "_service_signals", controller_module.UNIT_STOP_THREADS),
        ("_tree_pool", "_service_signals", controller_module.TREE_STOP_THREADS),
        ("_health_pool", "_health_signals", controller_module.HEALTH_THREADS),
        ("_scheme_pool", "_scheme_signals", controller_module.SCHEME_THREADS),
        ("_upkeep_pool", "_upkeep_signals", 1),
        ("_docker_pool", "_compose_signals", 1),
        ("_compose_pool", "_compose_signals", controller_module.COMPOSE_THREADS),
    ],
)
def test_stop_abandons_each_busy_pool_and_leaves_a_fresh_one(
    qtbot, controllers, monkeypatch, pool_name, signals_name, threads
) -> None:
    """Every pool `stop()` waits on goes through one helper: a busy one is
    abandoned, its signaller is released from the controller, and a pool of the
    same width takes its place."""
    from PySide6.QtCore import QRunnable

    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    monkeypatch.setattr(controller_module, "TREE_STOP_WAIT_MS", 100)
    gate = threading.Event()

    class Blocker(QRunnable):
        def run(self) -> None:
            gate.wait(5)

    controller = build(controllers, [record("a")], FakeProbe(5005))
    busy = getattr(controller, pool_name)
    signals = getattr(controller, signals_name)
    busy.start(Blocker())

    controller.stop()
    try:
        fresh = getattr(controller, pool_name)
        assert fresh is not busy
        assert fresh.maxThreadCount() == threads
        assert fresh.parent() is controller
        assert busy in controller_module._ABANDONED
        assert busy.parent() is None
        assert signals.parent() is None
    finally:
        gate.set()
        controller_module.wait_for_abandoned_pools(2000)


def test_the_shipped_stop_budget_is_pinned() -> None:
    """The budget tests all substitute their own value, so none pins the real one.

    Both of them patch `STOP_WAIT_MS` and then assert against
    `controller_module.STOP_WAIT_MS`, which makes INV-16's "returned within
    `STOP_WAIT_MS`" true for *any* value: 2000 → 60000 left the whole suite
    green (known-issue-007). Patching is right — a test must not wait two real
    seconds — so the shipped value needs its own assertion rather than a
    rewrite of those.

    2000 ms is a user-visible quit delay, justified in spec § 4.3 as ~60×
    headroom over a measured 33.4 ms probe. This pins both halves of that
    sentence, so a future edit has to change the reasoning too.
    """
    assert controller_module.STOP_WAIT_MS == 2000
    assert controller_module.STOP_WAIT_MS / 33.4 > 50, (
        "spec § 4.3 justifies this budget as ~60x headroom over a 33.4 ms "
        "probe; that reasoning no longer holds"
    )


def test_wait_for_abandoned_pools_reaps_a_pool_whose_probe_finished(
    qtbot, controllers, monkeypatch
) -> None:
    """The non-exiting half of the bound, for every caller that is not `run()`.

    `exit_without_waiting_for_abandoned_pools` is an `os._exit` and so belongs
    only to the entry point. Everything else — this suite, a future embedder, a
    reload path — needs a way to *not be holding* an abandoned pool when the
    interpreter shuts down, because there it is joined with no timeout at all.
    """
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    probe = FakeProbe(5005)
    gate = threading.Event()
    probe.gate = gate
    controller = build(controllers, [record("a")], probe)
    controller.poll_once()
    controller.stop()

    assert controller_module.wait_for_abandoned_pools(100) == 1, (
        "a pool whose probe is still blocked must be reported as live"
    )

    gate.set()

    assert controller_module.wait_for_abandoned_pools(2000) == 0
    assert controller_module._ABANDONED == [], "the reaped pool was not dropped"


def test_start_polling_polls_immediately(qtbot, controllers) -> None:
    probe = FakeProbe(5005)
    controller = build(controllers, [record("a")], probe)
    controller.set_poll_interval_ms(3_600_000)

    with qtbot.waitSignal(controller.projects_changed, timeout=5000):
        controller.start_polling()

    # Not left to the timer, which would leave the window blank for a second.
    assert controller.rows()[0].status is ProjectStatus.RUNNING


# --- LWSM-1113: the wiring, not just the helper -------------------------------
#
# Every test below reddens when a *shipped* line is deleted. Each was verified
# by deleting that line and watching the named test fail; before them, all three
# deletions left the full suite green (§ T9).


class FailingProbeThatSignalsCompletion:
    """`FailingProbe`, plus the `finished` event the stop() tests need.

    Kept separate rather than folded into `FailingProbe`: the existing failure
    tests drive the probe through `drain`, which waits on `calls`, and adding an
    event they never clear would be state nobody resets.
    """

    def __init__(self) -> None:
        self.calls = 0
        self.finished = threading.Event()

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.calls += 1
        try:
            raise ProbeError("socket table unavailable")
        finally:
            self.finished.set()


class RecoveringProbe:
    """Fails a fixed number of times, then succeeds."""

    def __init__(self, failures: int) -> None:
        self.calls = 0
        self._failures = failures

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.calls += 1
        if self.calls <= self._failures:
            raise ProbeError("socket table unavailable")
        return PortSnapshot(frozenset({5005}), {5005: HOLDER_PID})


def test_no_failure_is_delivered_after_stop(qtbot, controllers) -> None:
    """INV-16's failure twin, which nothing covered.

    INV-16 says *no* snapshot reaches the controller again, and
    `test_no_snapshot_is_delivered_after_stop` drives only a successful probe —
    so `_on_snapshot`'s `_stopped` guard was pinned and `_on_probe_error`'s was
    not. Deleting the latter left all 150 tests green (LWSM-1113).

    It is also the likelier of the two on the path that matters: a probe which
    outlives `stop()` is usually one that ends by failing. Unguarded, the late
    failure clears `_in_flight`, logs, and reaches `_maybe_emit` — which emits
    unconditionally while `_emitted_once` is False, straight into
    `MainWindow._sync_rows` after teardown.

    Shaped like its successful twin: the probe is allowed to **complete** before
    `stop()`, so the emit is already posted and no disconnect can recall it.
    """
    probe = FailingProbeThatSignalsCompletion()
    controller = build(controllers, [record("a")], probe)
    emissions: list[int] = []
    controller.projects_changed.connect(lambda: emissions.append(1))

    controller.poll_once()
    assert probe.finished.wait(timeout=5), "the probe never ran"
    # Let the emit be posted without spinning the loop that would deliver it.
    time.sleep(0.05)

    controller.stop()
    assert emissions == [], "nothing is dispatched before the loop spins"

    qtbot.wait(200)
    assert emissions == [], "a probe failure arrived after stop() returned"


def test_a_task_whose_signaller_is_gone_reports_rather_than_raises(caplog) -> None:
    """INV-4c's *outer* layer, which fires for real and was untested.

    A task abandoned by `stop()` can outlive the QObject its signals live on, so
    `emit` raises `RuntimeError: Signal source has been deleted` — from outside
    the inner clause, which is how it escaped `run()` before LWSM-1073. PySide6
    swallows what escapes `run()`, so the regression would come back silently:
    a traceback on stderr, exit 0, and no signal. Deleting the outer clause left
    all 150 tests green (LWSM-1113).

    Destroying the parent destroys the child signaller with it, which is the
    real teardown order — the QApplication outlives neither.
    """
    from PySide6.QtCore import QObject

    from lwsm.controller import _SnapshotSignals, _SnapshotTask

    owner = QObject()
    task = _SnapshotTask(FakeProbe(5005), _SnapshotSignals(owner))
    del owner
    gc.collect()

    with caplog.at_level(logging.DEBUG, logger="lwsm.controller"):
        task.run()

    assert any("no live signaller" in r.getMessage() for r in caplog.records), [
        r.getMessage() for r in caplog.records
    ]


def test_a_success_reports_the_suppressed_count(qtbot, controllers, caplog) -> None:
    """`§ 6` promises the count on three occasions; only two were tested.

    The suppressed count is reported "when the message changes, when a poll
    **succeeds**, and on `stop()`". The change and stop() halves each redden a
    test; the success half did not — deleting `_flush_repeated_error` from
    `_on_snapshot` left all 150 tests green (LWSM-1113).

    It is the half that matters for a recovering machine: without it, a failure
    that returns after a recovery is folded into the old count instead of being
    logged as news.
    """
    probe = RecoveringProbe(failures=3)
    controller = build(controllers, [record("a")], probe)

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        # One logged failure, then two suppressed.
        drain(qtbot, controller, probe, 3)
        caplog.clear()
        one_poll(qtbot, controller)
    assert probe.calls == 4

    assert any("repeated 2 more times" in r.getMessage() for r in caplog.records), (
        "the recovery did not report the suppressed run: "
        f"{[r.getMessage() for r in caplog.records]}"
    )


# --- LWSM-1010: the buttons and the optimistic overlay ------------------------


class FakeTrust:
    def __init__(self) -> None:
        self.confirmed: list[tuple[Path, str]] = []
        self.revoked: list[Path] = []
        # What `confirm` answers: why the yes was not saved, or None.
        self.save_failure: str | None = None

    def confirm(self, project: Path, fingerprint: str) -> str | None:
        self.confirmed.append((project, fingerprint))
        return self.save_failure

    def revoke(self, project: Path) -> None:
        self.revoked.append(project)

    # LWSM-1029: custom commands.
    def confirm_command(self, project: Path, fingerprint: str) -> str | None:
        self.confirmed.append((project, fingerprint))
        return self.save_failure

    def is_command_confirmed(self, project: Path, fingerprint: str) -> bool:
        return (project.resolve(), fingerprint) in self.confirmed or (
            project,
            fingerprint,
        ) in self.confirmed


class FakeSupervisor:
    """A supervisor whose every outcome the test chooses.

    `SupportsSupervision` is why this is a contract rather than a duck-typing
    workaround: a real `Supervisor` here would spawn processes for a test about
    an overlay.
    """

    def __init__(self, refusal: Exception | None = None) -> None:
        self.trust = FakeTrust()
        self.refusal = refusal
        self.started: list[tuple[Path, tuple[str, ...], int | None]] = []
        # The `BROWSER` value each start was handed, in order (LWSM-1586).
        self.browsers: list[str | None] = []
        self.ports_chosen: list[bool] = []
        self.sockets: list[str | None] = []
        self.stopped: list[Path] = []
        self._running: dict[Path, object] = {}
        self.futures: list[Future] = []
        # The child spawned and then died on its own. A real `Supervisor`
        # answers this from a non-reaping liveness check; here the test says so.
        self.exited_projects: set[Path] = set()
        # A stop the supervisor has reserved but not finished (LWSM-1191).
        self.stopping_projects: set[Path] = set()
        # PID per project, for `owns_pid`. Empty means nothing here is ours.
        self.child_pids: dict[Path, int] = {}
        # A stop whose future is already done when it is returned, which is
        # when `add_done_callback` runs inline (LWSM-1323).
        self.done_immediately = False
        # What `stop_async` raises, as a torn-down executor does (LWSM-1527).
        self.stop_refusal: Exception | None = None
        # The port each `check_launcher` call was given.
        self.vetted_ports: list[int | None] = []
        # What `check_launcher` raises (LWSM-1027).
        self.launcher_refusal: Exception | None = None
        # Custom commands run (LWSM-1029): (project, label, argv, on_done).
        self.commands: list[tuple[Path, str, tuple[str, ...], object]] = []
        # `docker compose up` commands at work, each with what its end calls,
        # the `PORT` each was given, and those a Stop ended (LWSM-1628).
        self.ups: dict[Path, object] = {}
        self.up_ports: list[int | None] = []
        self.ups_stopped: list[Path] = []
        # Scripts stopped as ones that run containers, what that warns of, and what
        # their end does to the containers (LWSM-1633).
        self.stopped_with: list[Path] = []
        self.stop_warning: str | None = None
        self.on_stopped = lambda: None
        self.stops_asked: list[Path] = []

    def start(
        self,
        project,
        name,
        argv,
        port,
        browser=None,
        *,
        port_chosen=False,
        socket=None,
    ):
        if self.refusal is not None:
            raise self.refusal
        self.started.append((project, tuple(argv), port))
        self.browsers.append(browser)
        self.ports_chosen.append(port_chosen)
        self.sockets.append(socket)
        self._running[project] = object()
        return self._running[project]

    # -- a Compose project's half (LWSM-1628); called for no other --------

    def preflight(self, port, socket=None):
        if self.refusal is not None:
            raise self.refusal

    def compose_up(self, project, name, argv, port, on_done):
        if self.launcher_refusal is not None:
            raise self.launcher_refusal
        self.up_ports.append(port)
        self.ups[project] = on_done

    def compose_up_running(self, project):
        return project in self.ups

    def stop_compose_up(self, project):
        on_done = self.ups.pop(project, None)
        if on_done is not None:
            self.ups_stopped.append(project)
            on_done(ComposeOutcome(None, stopped=True))

    def check_launcher(self, resolved_project, argv, chosen_port=None):
        self.vetted_ports.append(chosen_port)
        if self.launcher_refusal is not None:
            raise self.launcher_refusal

    def stop_async(self, project, *, runs_containers=None):
        if self.stop_refusal is not None:
            raise self.stop_refusal
        self.stops_asked.append(project)
        future: Future = Future()
        if runs_containers is None:
            self._stop(project, future)
        else:
            # Asked on the supervisor's own thread, as the real one does.
            threading.Thread(
                target=self._stop_script, args=(project, future, runs_containers)
            ).start()
        return future

    def _stop_script(self, project, future: Future, runs_containers) -> None:
        if not runs_containers():
            self._stop(project, future)
            return
        self.stopped_with.append(project)
        self._running.pop(project, None)
        self.on_stopped()
        future.set_result(StopOutcome(exit_code=0, warning=self.stop_warning))

    def _stop(self, project, future: Future) -> None:
        self._running.pop(project, None)
        self.futures.append(future)
        self.stopped.append(project)
        if self.done_immediately:
            future.set_result(StopOutcome(exit_code=0))

    def running(self):
        return dict(self._running)

    def owns_pid(self, project, pid):
        """Whether our own child for this project is that PID.

        False for anything this supervisor did not start, which is what makes a
        holder foreign — the state LWSM-1012 manages. Empty unless a test says
        otherwise, so a holder is foreign by default rather than by accident.
        """
        return self.child_pids.get(project) == pid

    def exited(self, project):
        return project in self.exited_projects

    def is_stopping(self, project):
        return project in self.stopping_projects

    def run_action(
        self, project, name, label, argv, port, browser=None, *, timeout, on_done
    ):
        self.commands.append((project, label, tuple(argv), on_done))
        return object()


def supervised(controllers, records, probe, supervisor):
    controller = ProjectController(records, probe, supervisor)
    controllers.append(controller)
    return controller


def startable(name: str = "a", port: int | None = 5005) -> ProjectRecord:
    return ProjectRecord(
        path=Path(f"/srv/{name}"), name=name, port=port, argv=("./start.sh",)
    )


def test_start_shows_starting_before_the_next_poll(qtbot, controllers) -> None:
    """The whole point of the overlay: the button feels responsive.

    Set only on a spawn that actually happened — marking a project `starting`
    and then reporting a refusal would leave the row claiming a transition
    nothing began, and `starting` is not a state probing can disagree with.
    """
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.start_project(Path("/srv/a"))

    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert supervisor.started == [(Path("/srv/a"), ("./start.sh",), 5005)]


def test_start_hands_the_project_its_chosen_browser(qtbot, controllers) -> None:
    """LWSM-1586: a project that opens its own page opens it in that browser.

    Three projects: one whose browser is installed, one with no choice, and one
    whose chosen browser is gone. Only the first gets a `BROWSER`; the other two
    fall back to the desktop default, as their Open does.
    """
    supervisor = FakeSupervisor()
    chose = replace(startable("a"), browser="brave.desktop")
    default = startable("b", port=5006)
    gone = replace(startable("c", port=5007), browser="uninstalled.desktop")
    controller = supervised(
        controllers, [chose, default, gone], FakeProbe(), supervisor
    )
    controller.set_browsers(
        (Browser("brave.desktop", "Brave", ("/usr/bin/brave", "--new-tab", "%U")),)
    )

    for path in ("/srv/a", "/srv/b", "/srv/c"):
        controller.start_project(Path(path))

    assert supervisor.browsers == ["/usr/bin/brave --new-tab %s", None, None]


def test_a_slow_start_keeps_the_overlay_until_the_port_appears(
    qtbot, controllers
) -> None:
    """ "There is no timeout on it: a slow start keeps the overlay until a poll
    disagrees."

    A server that has not finished binding reads as `stopped`, so clearing the
    overlay on any derived state would drop it on the very next tick and the row
    would flicker straight back — protecting nothing. This is the discriminating
    case, and a merge of the two rules passes without it.
    """
    probe = FakeProbe()
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.start_project(Path("/srv/a"))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.STARTING, (
        "a poll reporting 'not bound yet' must not discard a starting overlay"
    )

    # Our own child binds the port at last.
    supervisor.child_pids[Path("/srv/a")] = HOLDER_PID
    probe.listening.add(5005)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING


def test_a_port_less_project_does_not_freeze_on_starting(qtbot, controllers) -> None:
    """`port is None` means *unknown, never a guess*, so nothing can ever report
    `running` for this row — `_classify` returns UNKNOWN, which is neither of
    `_OVERLAY_SETTLES_ON`'s targets.

    Before LWSM-1133 the row read `starting` for the life of the session with
    all four buttons dead. The overlay covers the gap before a port binds; a
    project with no port has no such gap, so the honest answer is already
    available. Not a timeout — nothing is being waited out (ADR-0004
    § Slowness is not failure); it settles on the observation that there is
    nothing to observe.
    """
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers, [startable(port=None)], FakeProbe(), supervisor
    )
    controller.start_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STARTING

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.UNKNOWN
    assert not controller._overlays


def test_a_port_less_project_does_not_freeze_on_stopping(qtbot, controllers) -> None:
    """The mirror, and it needs its own case.

    `_on_stopped` deliberately leaves a successful stop's overlay for a poll to
    clear, because the port is what the row reports — but there is no port here,
    so the poll it defers to could never clear it either.
    """
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers, [startable(port=None)], FakeProbe(), supervisor
    )
    controller.start_project(Path("/srv/a"))
    controller.stop_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STOPPING
    # The stop's report is queued since LWSM-1323, never delivered inside
    # `set_result`, and it emits `projects_changed` itself, so it is waited for
    # separately; otherwise the poll's wait below is satisfied by the report.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        supervisor.futures[0].set_result(StopOutcome(exit_code=0))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.UNKNOWN
    assert not controller._overlays


def test_the_overlay_covers_each_started_project(qtbot, controllers) -> None:
    """It lives on the controller, one label per row, so it cannot become the
    second store `design.md § State management` forbids. It was one slot, and
    a second Start took the first project's label (LWSM-1590)."""
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers, [startable("a"), startable("b", 6006)], FakeProbe(), supervisor
    )

    controller.start_project(Path("/srv/a"))
    controller.start_project(Path("/srv/b"))

    assert controller._overlays == {
        Path("/srv/a"): ProjectStatus.STARTING,
        Path("/srv/b"): ProjectStatus.STARTING,
    }


def test_a_project_with_no_launcher_says_so_rather_than_failing(
    qtbot, controllers
) -> None:
    """The launcher is a DETECTED field, so the answer is a rescan — and saying
    that is more use than "failed to start"."""
    controller = supervised(
        controllers,
        [ProjectRecord(path=Path("/srv/a"), name="a", port=5005)],
        FakeProbe(),
        FakeSupervisor(),
    )
    messages: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.start_project(Path("/srv/a"))

    assert messages and "Rescan" in messages[0]
    assert controller.rows()[0].status is not ProjectStatus.STARTING


def test_an_unconfirmed_launcher_asks_rather_than_failing(qtbot, controllers) -> None:
    """ADR-0003 § Trust. The refusal carries the resolved path, the exact argv
    and the fingerprint, because a confirmation showing a friendly summary is
    security theatre."""
    refusal = LauncherUntrusted(Path("/srv/a/start.sh"), ("./start.sh",), "abc123")
    supervisor = FakeSupervisor(refusal=refusal)
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    asked: list[tuple] = []
    controller.confirmation_required.connect(lambda p, r: asked.append((p, r)))
    failures: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: failures.append(text))

    controller.start_project(Path("/srv/a"))

    assert asked == [(Path("/srv/a"), refusal)]
    assert failures == [], "an unconfirmed launcher is not a failure"
    assert controller.rows()[0].status is not ProjectStatus.STARTING

    supervisor.refusal = None
    controller.confirm_and_start(Path("/srv/a"), refusal.fingerprint)
    assert supervisor.trust.confirmed == [(Path("/srv/a"), "abc123")]
    assert supervisor.started


def test_a_yes_that_could_not_be_saved_is_said_and_the_start_goes_ahead(
    qtbot, controllers
) -> None:
    """LWSM-1605 (review row 07.4). `TrustStore.confirm` keeps the yes in
    memory and returns why the file was not written, and nothing read it: the
    user was asked again at the next launch with no word why. The start this
    session still goes ahead on the yes just given."""
    supervisor = FakeSupervisor()
    supervisor.trust.save_failure = "No space left on device"
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)

    assert controller.confirm_and_start(Path("/srv/a"), "abc123") == (
        "No space left on device"
    )
    assert supervisor.started


def test_a_refusal_reaches_the_row_with_what_to_do_at_its_end(
    qtbot, controllers
) -> None:
    """LWSM-1636. It was cut at a name's length, before the command that mends
    it. Cleaned still, and held to a bound."""
    end = "To fix this, run: chmod go-w /srv/a/start.sh"
    supervisor = FakeSupervisor(LauncherRefused("x" * 200 + chr(27) + end))
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    said: list[str] = []
    controller.action_failed.connect(lambda _path, text: said.append(text))

    controller.start_project(Path("/srv/a"))
    supervisor.refusal = LauncherRefused("y" * 9000)
    controller.start_project(Path("/srv/a"))

    assert said[0].endswith(end) and chr(27) not in said[0]
    assert len(said[1]) < 1100


def test_an_error_applying_the_upkeep_still_takes_the_next_snapshot(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1605 (review row 07.1). `poll_once` sets `_in_flight` and only
    the snapshot `_on_upkeep` starts clears it, so a raise before that start
    stopped every later snapshot for the session, silently.

    Dies on the snapshot start sitting after unguarded work."""
    controller = supervised(controllers, [startable()], FakeProbe(), FakeSupervisor())

    def boom() -> None:
        raise RuntimeError("exited() raised")

    monkeypatch.setattr(controller, "_settle_start_unobserved", boom)
    started: list[bool] = []
    monkeypatch.setattr(controller, "_start_snapshot", lambda: started.append(True))

    controller._on_upkeep(controller_module._Upkeep(), True)

    assert started == [True]


def test_an_error_applying_a_snapshot_is_reported_once_and_cleared(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1605 (review row 07.3). `_on_snapshot` was unguarded: a raise in
    the classification was swallowed by PySide6, so the statuses froze with
    nothing said, on every tick. It is reported once, like a probe error,
    and its end is reported too.

    Dies on letting the exception out of the slot."""
    probe = FakeProbe()
    controller = supervised(controllers, [startable()], probe, FakeSupervisor())
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))
    real = controller._classify

    def boom(*args, **kwargs):
        raise RuntimeError("owns_pid raised")

    monkeypatch.setattr(controller, "_classify", boom)
    controller._on_snapshot(probe.snapshot())
    controller._on_snapshot(probe.snapshot())
    assert len(messages) == 1 and "owns_pid raised" in messages[0]

    monkeypatch.setattr(controller, "_classify", real)
    controller._on_snapshot(probe.snapshot())
    assert len(messages) == 2 and "again" in messages[1]


def test_a_refused_start_names_the_process_holding_the_port(qtbot, controllers) -> None:
    """LWSM-1013: the pre-flight refusal says who is in the way.

    The holder is this test's own process, so `describe_holder` reads a real
    program path rather than a fake one — the message the user sees is built
    from what psutil answers, and a fake would only echo itself back.
    """
    import psutil

    me = os.getpid()
    supervisor = FakeSupervisor(refusal=PortAlreadyBound(5005, holder=me))
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    failures: list[str] = []
    controller.action_failed.connect(lambda _path, text: failures.append(text))

    controller.start_project(Path("/srv/a"))

    assert len(failures) == 1
    assert "5005" in failures[0]
    assert psutil.Process(me).exe() in failures[0], failures[0]
    assert f"PID {me}" in failures[0], failures[0]
    assert controller.rows()[0].status is not ProjectStatus.STARTING


@pytest.mark.parametrize(
    ("holder", "says"),
    [
        # No PID: another user's, on a network address only, or two listeners.
        # The refusal cannot tell which, so it claims none (LWSM-1423).
        (None, "a process that cannot be inspected"),
        # A PID that names nothing by the time it is described — gone, or
        # unreadable. Above any `pid_max` Linux allows, so it never exists.
        (2**23, "could not be read"),
    ],
    ids=["unnamed", "unreadable"],
)
def test_a_refused_start_says_when_the_holder_cannot_be_named(
    qtbot, controllers, holder: int | None, says: str
) -> None:
    """ADR-0004: "no name is invented" — the message says it does not know."""
    supervisor = FakeSupervisor(refusal=PortAlreadyBound(5005, holder=holder))
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    failures: list[str] = []
    controller.action_failed.connect(lambda _path, text: failures.append(text))

    controller.start_project(Path("/srv/a"))

    assert len(failures) == 1
    assert "5005" in failures[0]
    assert says in failures[0], failures[0]
    assert "another user" not in failures[0], failures[0]


def test_a_refused_start_offers_a_port_change_and_no_rescan(qtbot, controllers) -> None:
    """LWSM-1014: the warning's "change this project's port and Rescan" was the
    workaround until a port could be changed here. Now the window offers
    "Change port…" beside it, on a signal rather than on the warning's text."""
    supervisor = FakeSupervisor(refusal=PortAlreadyBound(5005, holder=None))
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    failures: list[str] = []
    taken: list[Path] = []
    controller.action_failed.connect(lambda _path, text: failures.append(text))
    controller.port_taken.connect(taken.append)

    controller.start_project(Path("/srv/a"))

    assert taken == [Path("/srv/a")]
    assert "Rescan" not in failures[0], failures[0]
    assert failures[0].endswith("free it, or change this project's port"), failures[0]


def test_a_start_refused_for_another_reason_offers_no_port_change(
    qtbot, controllers
) -> None:
    """The offer belongs to a taken port only: a project with no launcher is
    not helped by a new port."""
    controller = supervised(
        controllers,
        [ProjectRecord(path=Path("/srv/a"), name="a", port=5005)],
        FakeProbe(),
        FakeSupervisor(),
    )
    taken: list[Path] = []
    controller.port_taken.connect(taken.append)

    controller.start_project(Path("/srv/a"))

    assert taken == []


def test_stopping_a_project_this_manager_did_not_start_is_refused(
    qtbot, controllers
) -> None:
    """A `running (foreign)` project has no handle to signal through, and
    ADR-0003 forbids signalling a bare PID. The foreign-stop path is its own
    item; until then this reports rather than pretending."""
    controller = supervised(
        controllers, [startable()], FakeProbe(5005), FakeSupervisor()
    )
    messages: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.stop_project(Path("/srv/a"))

    assert messages and "not started by this manager" in messages[0]


def test_stop_shows_stopping_and_a_bound_port_afterwards_only_warns(
    qtbot, controllers
) -> None:
    """The stop runs on a worker, and its outcome arrives on the GUI thread.

    A port still bound after the child is gone is reported and never signalled
    a second time — the `or` ADR-0003 struck, because it fires exactly when our
    child is already reaped and something else holds the port.
    """
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    messages: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.stop_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    supervisor.futures[0].set_result(
        StopOutcome(port_still_bound=True, warning="port 5005 is still bound")
    )
    qtbot.waitUntil(lambda: bool(messages), timeout=2000)
    assert "still bound" in messages[0]
    assert supervisor.stops_asked == [Path("/srv/a")]


def test_a_restart_starts_only_after_the_stop_has_finished(qtbot, controllers) -> None:
    """Sequenced through the stop's completion, not run back to back: starting
    before the old process released the port is exactly what the pre-flight
    check would then refuse."""
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    supervisor.started.clear()

    controller.restart_project(Path("/srv/a"))
    assert supervisor.stopped == [Path("/srv/a")]
    assert supervisor.started == [], "the start must wait for the stop"

    supervisor.futures[0].set_result(StopOutcome(exit_code=0))
    qtbot.waitUntil(lambda: bool(supervisor.started), timeout=2000)
    assert controller.rows()[0].status is ProjectStatus.STARTING


@pytest.mark.parametrize("kind", ["child", "compose", "service"])
@pytest.mark.parametrize("answer", ["refused", "yes", "no"])
def test_a_restart_stops_nothing_before_its_start_can_run(
    qtbot, controllers, monkeypatch, compose_world, kind: str, answer: str
) -> None:
    """The launcher was looked at only after the stop. One that was missing, refused
    or changed left a healthy server down, and so did a No to "run this?".

    Dies on asking after the stop, on asking for one kind only, and on a yes that
    starts beside the running server."""
    if kind == "service":
        drive = RecordingDrive()
        controller, supervisor = service_running_beside_own_command(
            qtbot, controllers, monkeypatch, drive
        )
        path = Path("/srv/a")
        stopped, started = drive.calls, supervisor.started
    elif kind == "compose":
        world = compose_world()
        world.has(WEB, held={8080})
        world.settle()
        controller, supervisor, path = world.controller, world.supervisor, world.folder
        # Asked again as `up` begins, which is after the yes here.
        stopped, started = world.docker.asked, supervisor.ups
    else:
        supervisor, path = FakeSupervisor(), Path("/srv/a")
        supervisor.done_immediately = True
        controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
        controller.start_project(path)
        supervisor.started.clear()
        stopped, started = supervisor.stopped, supervisor.started
    said, asked = told(controller), []
    controller.confirmation_required.connect(lambda _path, why: asked.append(why))
    refusal = LauncherUntrusted(path / "start.sh", ("./start.sh",), "abc123")
    supervisor.launcher_refusal = (
        LauncherRefused("start.sh is missing") if answer == "refused" else refusal
    )

    controller.restart_project(path)

    qtbot.wait(20)
    assert not any("stop" in call for call in stopped) and not started
    if answer == "refused":
        assert len(said) == 1 and "start.sh is missing" in said[0]
        assert asked == []
        return
    assert asked == [refusal] and said == []
    if answer == "no":
        assert controller._restarting == set()
        return
    supervisor.launcher_refusal = None
    controller.confirm_and_start(path, "abc123")
    qtbot.waitUntil(lambda: bool(started), timeout=5000)
    assert any(call == path or "stop" in call for call in stopped)
    assert said == []


def test_a_no_to_a_restart_does_not_make_a_later_start_one(controllers) -> None:
    """Dies on keeping what the Restart asked once a Start asks."""
    path = Path("/srv/a")
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(path)
    refusal = LauncherUntrusted(path / "start.sh", ("./start.sh",), "abc123")
    supervisor.launcher_refusal = supervisor.refusal = refusal
    controller.restart_project(path)
    assert path in controller._restart_asked

    supervisor._running.clear()
    controller.start_project(path)

    assert controller._restart_asked == {}


def test_a_yes_to_restarting_our_own_server_stops_nobody_else_s(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1713. The app's own server ended while the question was open, and a
    service of the project took the port. Nobody was shown that one.

    Dies on going on as though the question had been about the service."""
    path, drive = Path("/srv/a"), RecordingDrive()
    adopted(monkeypatch, drive, "a.service")
    supervisor, probe = FakeSupervisor(), HoldingProbe({})
    controller = supervised(controllers, [startable("a", 4321)], probe, supervisor)
    controller.start_project(path)
    supervisor.launcher_refusal = LauncherUntrusted(
        path / "start.sh", ("./start.sh",), "abc123"
    )
    controller.restart_project(path)
    supervisor.launcher_refusal = None
    supervisor._running.clear()
    supervisor.started.clear()
    probe.holders = {4321: 7777}
    one_poll(qtbot, controller)
    said = told(controller)

    controller.confirm_and_start(path, "abc123")

    assert controller._service_pool.waitForDone(5000)
    assert drive.calls == [] and supervisor.started == []
    assert len(said) == 1 and "changed while you were deciding" in said[0]


@pytest.mark.parametrize("command", ["python3 mine.py", None])
def test_a_yes_after_our_own_server_ended_only_starts(
    qtbot, controllers, monkeypatch, command: str | None
) -> None:
    """LWSM-1713. Nothing is seen on the port, yet the project's service may be
    running, about to listen say, so it is neither stopped nor restarted."""
    from lwsm.service import UnitOutcome

    path, drive = Path("/srv/a"), RecordingDrive()
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    monkeypatch.setattr(
        controller_module,
        "set_drop_in",
        lambda unit, port, open_url_file=None: UnitOutcome(
            ok=True, verb="start", unit=unit
        ),
    )
    supervisor = FakeSupervisor()
    record = replace(startable("a", 4321), launcher_override="python3 mine.py")
    controller = supervised(controllers, [record], FakeProbe(), supervisor)
    controller.start_project(path)
    supervisor.launcher_refusal = LauncherUntrusted(
        path / "mine.py", ("python3", "mine.py"), "abc123"
    )
    controller.restart_project(path)
    supervisor.launcher_refusal = None
    supervisor._running.clear()
    supervisor.started.clear()
    controller.set_records(
        [replace(record, unit="a.service", launcher_override=command)]
    )

    controller.confirm_and_start(path, "abc123")

    assert controller._service_pool.waitForDone(5000)
    assert controller._unit_stop_pool.waitForDone(5000)
    assert {verb for verb, _unit in drive.calls} <= {"start"}, drive.calls
    assert bool(supervisor.started) is (command is not None)


class RecordingSupervisor(FakeSupervisor):
    """Keeps what the quit asked to be left for the next launch to offer."""

    left: list[tuple[Path, str, int | None]] | None = None

    def freeze_started_record(self, restarting=()) -> None:
        self.left = list(restarting)


@pytest.mark.parametrize(
    ("ending", "left"),
    [
        ("restart, still stopping", [(Path("/srv/a"), "a", 5005)]),
        ("restart, stop unheard", [(Path("/srv/a"), "a", 5005)]),
        ("restart, done", []),
        ("restart, stop failed", []),
        ("restart, stop refused", []),
        ("restart, start refused", []),
        ("stop", []),
    ],
)
def test_a_quit_names_only_the_restarts_it_cut_off(
    qtbot, controllers, ending: str, left: list
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1642): only a Restart whose start half can no
    longer come. After any other ending the record is what it was."""
    supervisor = RecordingSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    path = Path("/srv/a")
    controller.start_project(path)
    said: list[str] = []
    controller.action_failed.connect(lambda _path, text: said.append(text))

    if ending == "restart, stop refused":
        supervisor.stop_refusal = RuntimeError("no more stops")
    if ending == "stop":
        controller.stop_project(path)
    else:
        controller.restart_project(path)
    if ending == "restart, done":
        supervisor.futures[0].set_result(StopOutcome(exit_code=0))
        qtbot.waitUntil(lambda: len(supervisor.started) == 2, timeout=2000)
    elif ending == "restart, stop failed":
        supervisor.futures[0].set_exception(RuntimeError("the pool fell over"))
        qtbot.waitUntil(lambda: bool(said), timeout=2000)
    elif ending == "restart, start refused":
        supervisor.refusal = LauncherRefused("start.sh is unreadable")
        supervisor.futures[0].set_result(StopOutcome(exit_code=0))
        qtbot.waitUntil(lambda: bool(said), timeout=2000)

    controller.stop()
    if ending == "restart, stop unheard":
        # Its end is posted to a controller that listens no more.
        supervisor.futures[0].set_result(StopOutcome(exit_code=0))
        qtbot.wait(1)
    controller.freeze_started_record()

    assert supervisor.left == left


def test_a_stop_that_raises_clears_the_overlay_and_reports(qtbot, controllers) -> None:
    """`concurrent.futures` logs an exception out of a done-callback and drops
    it, so without the catch the row would read `stopping` for the life of the
    session."""
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    controller.stop_project(Path("/srv/a"))
    messages: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    supervisor.futures[0].set_exception(RuntimeError("the pool fell over"))

    qtbot.waitUntil(lambda: bool(messages), timeout=2000)
    assert "could not stop" in messages[0]
    assert controller.rows()[0].status is not ProjectStatus.STOPPING


def test_a_start_that_exits_without_binding_does_not_freeze_on_starting(
    qtbot, controllers
) -> None:
    """ADR-0004's own definition of `failed`: the child exited without ever
    binding.

    The derived status stays `stopped`, which never equals `RUNNING`, so before
    LWSM-1134 the row sat at `starting` permanently and only restarting the app
    recovered it. The evidence was available from the `Supervisor` all along and
    the controller never asked for it.
    """
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STARTING

    supervisor.exited_projects.add(Path("/srv/a"))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.STOPPED
    assert not controller._overlays


def test_a_start_reaped_before_the_snapshot_still_settles(qtbot, controllers) -> None:
    """The ordinary shape of a crashed start, which the test above misses.

    `poll_once` reaps BEFORE it probes, and a real `Supervisor` drops the entry
    of a launcher whose group is gone. `exited()` answers False for a project it
    holds no entry for, so by the time the snapshot arrives the evidence the
    settle reads is gone, and the row sat at `starting` with both buttons dead
    (2026-10-01 review, L6-H1). The fake above never reaps, which is why it
    passed.

    Dies on dropping the reaped set from `_on_upkeep` or from the settle.
    """

    class ReapingSupervisor(FakeSupervisor):
        def reap_exited(self):
            gone = {path: 1 for path in self.exited_projects}
            for path in gone:
                self._running.pop(path, None)
            self.exited_projects.clear()
            return gone

    supervisor = ReapingSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STARTING

    supervisor.exited_projects.add(Path("/srv/a"))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert not controller._overlays
    # ADR-0004: a child that exited without a stop being asked for reads
    # `failed`, for exactly one classification (LWSM-1011).
    assert controller.rows()[0].status is ProjectStatus.FAILED
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_a_child_that_dies_on_its_own_is_named_once(qtbot, controllers) -> None:
    """LWSM-1555: a server this app holds that exits with no Stop asked is
    named, once, for the tray and the banner. Dies on not emitting, or on
    emitting again from the next poll, which reads `stopped`."""

    class ReapingSupervisor(FakeSupervisor):
        def reap_exited(self):
            gone = {path: 1 for path in self.exited_projects}
            for path in gone:
                self._running.pop(path, None)
            self.exited_projects.clear()
            return gone

    supervisor = ReapingSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    stopped: list[object] = []
    controller.stopped_on_its_own.connect(stopped.append)
    controller.start_project(Path("/srv/a"))
    supervisor.exited_projects.add(Path("/srv/a"))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert stopped == [("a",)]


def test_a_stop_the_user_asked_for_names_nothing(qtbot, controllers) -> None:
    """LWSM-1555: the item's own exclusion. An exit reported before the Stop is
    not what that Stop's end is told as.

    Dies on a Stop that keeps what an earlier reap left."""
    supervisor = FakeSupervisor()
    probe = FakeProbe()
    controller = supervised(controllers, [startable()], probe, supervisor)
    stopped: list[object] = []
    controller.stopped_on_its_own.connect(stopped.append)
    controller.start_project(Path("/srv/a"))
    drain(qtbot, controller, probe, 1)
    controller._on_upkeep(
        controller_module._Upkeep(reaped=frozenset({Path("/srv/a")})), False
    )
    controller.stop_project(Path("/srv/a"))

    drain(qtbot, controller, probe, 2)

    assert stopped == []


def test_a_new_start_after_a_reap_is_not_settled_by_the_old_exit(
    qtbot, controllers
) -> None:
    """The reaped set is evidence about the child that died, not the next one.

    A Start clicked between the reap and the snapshot spawns a fresh child; the
    old exit must not end its `starting`.

    Dies on not discarding the path from the reaped set when an overlay is set.
    """
    controller = supervised(controllers, [startable()], FakeProbe(), FakeSupervisor())
    controller._reaped.add(Path("/srv/a"))
    controller.start_project(Path("/srv/a"))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller._overlays == {Path("/srv/a"): ProjectStatus.STARTING}


def test_a_reap_from_a_pass_dispatched_before_a_start_does_not_settle_it(
    qtbot, controllers
) -> None:
    """LWSM-1590 (review-code 2026-11-15, row 07.2). The upkeep pass runs on a
    worker; a Start clicked while it was out spawned a fresh child, and the
    pass's reap of the OLD child arrived afterwards and ended the new
    `starting`. Clearing the reaped set when the overlay was set could not
    help: the set was still empty then.

    Dies on taking the reap of a pass dispatched before the overlay."""
    probe = FakeProbe()
    controller = supervised(controllers, [startable()], probe, FakeSupervisor())
    path = Path("/srv/a")
    # A start through the project's unit: no child of ours derives `starting`
    # back once the overlay is gone, which is where the user sees the harm.
    controller._set_overlay(path, ProjectStatus.STARTING, service=True)

    controller._on_upkeep(controller_module._Upkeep(reaped=frozenset({path})), False)
    controller._on_snapshot(probe.snapshot())

    assert controller._status_of(path) is ProjectStatus.STARTING


def test_a_second_start_keeps_the_first_projects_starting_label(
    qtbot, controllers
) -> None:
    """LWSM-1590 (review-code 2026-11-15, row 07.7). The overlay was one slot,
    so starting a second project replaced the first's `starting`. A managed
    child still derived it back; a start through a systemd unit has no child
    of ours, so the row read `stopped` and offered Start while the unit was
    still starting.

    Dies on one overlay slot."""
    controller = supervised(
        controllers, [startable("a", 4321), startable("b", 4322)], FakeProbe(), None
    )
    first, second = Path("/srv/a"), Path("/srv/b")
    controller._set_overlay(first, ProjectStatus.STARTING, service=True)
    controller._set_overlay(second, ProjectStatus.STARTING, service=True)

    assert controller._status_of(first) is ProjectStatus.STARTING
    assert controller._status_of(second) is ProjectStatus.STARTING


def test_a_stop_whose_port_is_still_held_does_not_freeze_on_stopping(
    qtbot, controllers
) -> None:
    """The mirror case: the stop succeeded, and something this manager did not
    start holds the port.

    The derived status therefore reads `running` forever, `STOPPED` is
    unreachable, and the overlay would sit at `stopping` for the life of the
    session.
    """
    probe = FakeProbe()
    probe.listening.add(5005)
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.start_project(Path("/srv/a"))
    controller.stop_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STOPPING
    messages: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    supervisor.futures[0].set_result(
        StopOutcome(
            exit_code=0, port_still_bound=True, warning="port 5005 is still bound"
        )
    )

    qtbot.waitUntil(lambda: bool(messages), timeout=2000)
    assert not controller._overlays

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING, (
        "the row falls back to what is actually observable: someone holds it"
    )


def test_a_stop_whose_port_check_failed_still_waits_for_a_poll(
    qtbot, controllers
) -> None:
    """The discriminating case, and the reason the clear is keyed on
    `port_still_bound` rather than on `warning`.

    A warning is also emitted when the probe itself could not be read — there
    the port's state is *unknown*, not held, so nothing terminal has been
    observed and the ordinary settle still applies. Keying on `warning` passes
    the case above and fails this one.
    """
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    controller.stop_project(Path("/srv/a"))
    messages: list[str] = []
    # (path, message) since LWSM-1032; these tests assert the message.
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    supervisor.futures[0].set_result(
        StopOutcome(exit_code=0, warning="could not check port 5005 after stopping: x")
    )

    qtbot.waitUntil(lambda: bool(messages), timeout=2000)
    assert controller.rows()[0].status is ProjectStatus.STOPPING, (
        "an unreadable probe is not evidence that anything terminal happened"
    )

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_a_poll_during_a_stop_does_not_say_port_blocked(
    qtbot, controllers, tmp_path
) -> None:
    """LWSM-1648. The supervisor lets go of its entry before the first signal, so
    a poll taken while the server is still shutting down sees its port held by
    nobody of ours. That read `port blocked` for a tick, a stranger in the way,
    and the wider word moved the columns.

    Dies on `PORT_BLOCKED` ending a `stopping` whose stop has not reported."""
    probe = UnnamedHolderProbe({5005})
    supervisor = FakeSupervisor()
    # A real, empty folder: it is searched for a Compose file, since a container
    # may be the holder nobody names.
    path = tmp_path
    project = replace(startable(), path=path)
    controller = supervised(controllers, [project], probe, supervisor)
    controller.start_project(path)
    controller.stop_project(path)

    controller.poll_once()
    qtbot.waitUntil(
        lambda: controller._statuses.get(path) is ProjectStatus.PORT_BLOCKED,
        timeout=2000,
    )
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    # Once the stop has reported, the next poll says who holds the port.
    supervisor.futures[0].set_result(StopOutcome(exit_code=0))
    qtbot.waitUntil(lambda: path in controller._over_from, timeout=2000)
    controller.poll_once()
    qtbot.waitUntil(
        lambda: controller.rows()[0].status is ProjectStatus.PORT_BLOCKED,
        timeout=2000,
    )


def test_a_stopping_overlay_holds_while_the_dying_child_still_holds_the_port(
    qtbot, controllers
) -> None:
    """The exited-child evidence unsticks a START, and must not touch a STOP.

    Mid-sequence the child is already dead while its port is still bound, and
    the stop has not finished. Clearing on that would drop the row to `running`
    for a tick and then to `stopped` — the flicker `design.md § State
    management` and ADR-0004 exist to prevent. Only the port can say a stop is
    done, which is why `_on_stopped` defers to a poll in the first place.

    Dies on removing the `pending is STARTING` guard. The supervisor here keeps
    its entry through the stop: with the entry gone no poll reports the child
    gone, and the guard is never asked.
    """

    class SlowToLetGo(FakeSupervisor):
        def _stop(self, project, future):
            self.futures.append(future)

    probe = FakeProbe()
    probe.listening.add(5005)
    supervisor = SlowToLetGo()
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.start_project(Path("/srv/a"))
    controller.stop_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    supervisor.exited_projects.add(Path("/srv/a"))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller._child_gone(Path("/srv/a")), "precondition"
    assert controller.rows()[0].status is ProjectStatus.STOPPING, (
        "a dead child whose port is still bound has not finished stopping"
    )

    supervisor._running.clear()
    probe.listening.discard(5005)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_an_overlay_on_a_project_that_leaves_the_list_is_dropped(
    qtbot, controllers
) -> None:
    """A rescan can remove a row. An overlay keyed on a path nothing renders
    would sit there for the life of the session."""
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))

    controller.set_records([startable("b", 6006)])
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert not controller._overlays


# --- LWSM-1136: the poll is what makes the 5 MB log cap a cap ------------------


@pytest.mark.integration
def test_the_poll_caps_a_running_projects_log(qtbot, controllers, tmp_path) -> None:
    """`rotate_if_needed` had exactly one caller in the whole tree, and it was a
    test.

    So `design.md § Observability`'s "capped at 5 MB with one rotation" and
    LWSM-1009's bullet were both false in the shipped build: a chatty or looping
    server appended to an `O_APPEND` descriptor with no bound until the disk
    filled. A method with no production caller is not a cap, and a test that
    calls it directly cannot tell the two apart — which is what let this ship.

    So this drives the POLL, against a real `Supervisor` and a real child, and
    the controller holds no record for the project at all: the supervisor's own
    running set is what the cap is keyed on, and it must not depend on the row
    happening to be in the list.

    Dies on removing the rotation from `_do_upkeep`.
    """
    project = tmp_path / "chatty"
    project.mkdir()
    launcher = project / "start.sh"
    launcher.write_text(
        "#!/bin/sh\nwhile true; do sleep 0.05; done\n", encoding="utf-8"
    )
    launcher.chmod(0o700)

    supervisor = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="chatty", argv=["./start.sh"], port=None)
    try:
        # Written through our own descriptor, so the child is alive and still
        # holding its duplicate — a log grown after the start is exactly the case.
        os.pwrite(managed.log_fd, b"x" * (MAX_LOG_BYTES + 1), 0)
        rotated = managed.log_path.with_name(managed.log_path.name + ".1")
        assert not rotated.exists()

        controller = build(controllers, [], FakeProbe())
        controller._supervisor = supervisor
        controller.poll_once()
        # Off the window's thread since LWSM-1401.
        assert controller._upkeep_pool.waitForDone(3000), "the upkeep never finished"

        assert rotated.exists(), "a poll left the log over the cap"
        assert managed.log_path.stat().st_size < MAX_LOG_BYTES
    finally:
        for path in list(supervisor.running()):
            supervisor.stop(path, grace=0.5)
        supervisor.close()


def test_a_log_that_cannot_be_rotated_does_not_stop_the_poll(
    qtbot, controllers, caplog
) -> None:
    """Contained per project, and as wide as INV-4c's clause.

    `poll_once` runs in a timer slot on the GUI thread, so anything escaping it
    is swallowed by PySide6 — no crash, no dialog, no status change. One
    unreadable log would silently stop every other project being capped AND
    take the tick's probe with it, because the rotation runs before the probe
    is started.

    Dies on narrowing the `except Exception` to `OSError`, and on removing the
    try entirely.
    """

    class ExplodingSupervisor:
        def __init__(self) -> None:
            self.asked: list[Path] = []

        def running(self):
            return {Path("/srv/a"): object(), Path("/srv/b"): object()}

        def exited(self, project):
            return False

        def owns_pid(self, project, pid):
            return False

        def is_stopping(self, project):
            return False

        def rotate_if_needed(self, project: Path) -> bool:
            self.asked.append(project)
            if project == Path("/srv/a"):
                raise ValueError("a shape no clause names")
            return False

    supervisor = ExplodingSupervisor()
    probe = FakeProbe(5005)
    controller = build(controllers, [record("b", 5005)], probe)
    controller._supervisor = supervisor

    with caplog.at_level(logging.WARNING):
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()

    assert supervisor.asked == [Path("/srv/a"), Path("/srv/b")], (
        "one project's failure stopped the others being capped"
    )
    assert probe.calls == 1, "the tick's probe never ran"
    assert "could not rotate the log" in caplog.text


# --- LWSM-1165: the poll is what releases a self-exited project's slot ---------


@pytest.mark.integration
def test_the_poll_releases_the_slot_of_a_child_that_exited_on_its_own(
    qtbot, controllers, tmp_path
) -> None:
    """`reap_exited` is only worth anything if something CALLS it once a second.

    The same trap `rotate_if_needed` fell into above: a method with no
    production caller looks exactly like a working one, and its own unit test
    cannot tell the two apart. So this drives the POLL against a real
    `Supervisor` and a real child that exits by itself, and asserts the slot is
    released — which is the user-visible effect, since until it is, every
    Start on that project raises `AlreadyRunning` with Stop and Restart both
    greyed out.

    Dies on removing the reap from `_do_upkeep`.
    """
    project = tmp_path / "crasher"
    project.mkdir()
    launcher = project / "start.sh"
    launcher.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
    launcher.chmod(0o700)

    supervisor = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    supervisor.start(project, name="crasher", argv=["./start.sh"], port=None)
    try:
        deadline = time.monotonic() + 10.0
        while supervisor.running() and time.monotonic() < deadline:
            controller = build(controllers, [], FakeProbe())
            controller._supervisor = supervisor
            controller.poll_once()
            # Off the window's thread since LWSM-1401.
            assert controller._upkeep_pool.waitForDone(3000), "upkeep never ended"

        assert not supervisor.running(), "the poll never released the slot"
        # The whole point: there is a route back.
        supervisor.start(project, name="crasher", argv=["./start.sh"], port=None)
    finally:
        for path in list(supervisor.running()):
            supervisor.stop(path, grace=0.5)
        supervisor.close()


# --- LWSM-1401: the poll's process work runs off the window's thread -----------


class ThreadRecordingSupervisor(FakeSupervisor):
    """Records the thread each once-a-tick call runs on."""

    def __init__(self) -> None:
        super().__init__()
        self.threads: dict[str, set[int]] = {}
        self.rotations = 0

    def _note(self, name: str) -> None:
        self.threads.setdefault(name, set()).add(threading.get_ident())

    def reap_exited(self):
        self._note("reap_exited")
        return {}

    def rotate_if_needed(self, project: Path) -> bool:
        self._note("rotate_if_needed")
        self.rotations += 1
        return False

    def rotate_log_at(self, project: Path, name: str) -> bool:
        self._note("rotate_log_at")
        return False

    def group_alive(self, project: Path) -> bool:
        self._note("group_alive")
        return True


def test_the_poll_asks_the_os_nothing_on_the_window_thread(
    qtbot, controllers, monkeypatch
) -> None:
    """`design.md § State management`: "probing and process I/O do not block
    the UI". The poll walked every process on the machine (`group_alive`),
    reaped, rotated logs and ran `systemctl` (`unit_belongs_to`) on the GUI
    thread, so a slow system froze the window once a second (review-code
    2026-10-08 L01-M1, L01-M2, L02-M1).

    `a` is a launcher that exited while its group lives, so its group is
    walked; `b` is held by a process in a unit that is not the record's, so
    its binding is asked; the second poll rotates `b`'s log by path, since
    the first saw it running.

    Dies on moving any of the six calls back onto the poll's own thread.
    """
    supervisor = ThreadRecordingSupervisor()
    a = Path("/srv/a")
    supervisor._running[a] = object()
    supervisor.exited_projects.add(a)
    asked: dict[str, set[int]] = {}

    def noting(name, answer):
        def call(*args):
            asked.setdefault(name, set()).add(threading.get_ident())
            return answer

        return call

    monkeypatch.setattr(
        controller_module, "unit_for_pid", noting("unit_for_pid", "term.service")
    )
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", noting("unit_belongs_to", True)
    )
    probe = FakeProbe(5006)
    controller = supervised(
        controllers, [startable("a", 5005), startable("b", 5006)], probe, supervisor
    )

    for polls in (1, 2):
        controller.poll_once()
        qtbot.waitUntil(
            lambda polls=polls: probe.calls == polls and not controller._in_flight,
            timeout=3000,
        )

    assert controller.rows()[1].status is ProjectStatus.RUNNING
    calls = {**supervisor.threads, **asked}
    assert set(calls) == {
        "reap_exited",
        "rotate_if_needed",
        "rotate_log_at",
        "group_alive",
        "unit_for_pid",
        "unit_belongs_to",
    }
    main = threading.get_ident()
    on_main = sorted(name for name, threads in calls.items() if main in threads)
    assert on_main == [], f"ran on the window's thread: {on_main}"


def test_looks_like_is_asked_off_the_window_thread(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1450. `looks_like` reads `/proc/<pid>/exe`, `cwd` and `cmdline`,
    and a `cmdline` read can block behind a process stuck on a hung mount.
    `_classify` called it in `_on_snapshot`, on the window's thread.

    `a`'s effective port is held by a process in no unit; `b` sits on its
    declared port while its override is free, ADR-0004's re-adoption. Both
    read `running (foreign)`, and both answers were worked out on the pool.

    Dies on asking either holder from the slot."""
    asked: list[tuple[int, Path, int]] = []

    def noting(pid, project):
        asked.append((pid, project, threading.get_ident()))
        return True

    monkeypatch.setattr(controller_module, "looks_like", noting)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    b = replace(startable("b", 5006), port_override=5999)
    controller = supervised(
        controllers,
        [startable("a", 5005), b],
        HoldingProbe({5005: 4001, 5006: 4002}),
        FakeSupervisor(),
    )

    controller.poll_once()
    qtbot.waitUntil(lambda: controller._snapshot is not None, timeout=3000)

    assert [row.status for row in controller.rows()] == [
        ProjectStatus.RUNNING_FOREIGN,
        ProjectStatus.RUNNING_FOREIGN,
    ]
    assert {(pid, project) for pid, project, _ in asked} == {
        (4001, Path("/srv/a")),
        (4002, Path("/srv/b")),
    }
    main = threading.get_ident()
    assert all(thread != main for _, _, thread in asked), asked


def test_a_slow_snapshot_does_not_stop_the_logs_being_capped(
    qtbot, controllers
) -> None:
    """LWSM-1136 ran the rotation before the poll's in-flight guard, because a
    log cap that lapses while the socket table is slow is not a cap. Moving the
    work off the window's thread (LWSM-1401) must keep that: a tick that finds
    the snapshot still out still rotates.

    Dies on running the rotation inside the snapshot task, or behind its guard.
    """
    supervisor = ThreadRecordingSupervisor()
    supervisor._running[Path("/srv/a")] = object()
    probe = FakeProbe(5005)
    probe.gate = threading.Event()
    controller = supervised(controllers, [startable("a", 5005)], probe, supervisor)
    try:
        controller.poll_once()
        qtbot.waitUntil(lambda: probe.calls == 1, timeout=3000)
        assert controller._in_flight, "precondition: the snapshot is still out"

        controller.poll_once()
        qtbot.waitUntil(
            lambda: supervisor.rotations == 2 and not controller._upkeep_in_flight,
            timeout=5000,
        )
        # Counted once the pool is empty: its one thread is held by the first
        # snapshot, so a second one behind it has not been counted yet.
        probe.gate.set()
        assert controller._pool.waitForDone(5000)
        assert probe.calls == 1, "a second snapshot was queued behind the first"
    finally:
        probe.gate.set()


# --- LWSM-1402: a starting row carries how long it has been starting ----------


def clocked(controllers, records, probe, supervisor, now: list[float]):
    controller = ProjectController(records, probe, supervisor, clock=lambda: now[0])
    controllers.append(controller)
    return controller


def test_a_starting_row_carries_the_seconds_since_its_start(qtbot, controllers) -> None:
    """ADR-0004 § Slowness is not failure: `starting` has no deadline "and the
    UI shows the elapsed time" (review-code 2026-10-08 L02-H1). The count ends
    when the row stops reading `starting`.

    Dies on a view with no elapsed time, and on keeping it once the port binds.
    """
    now = [1000.0]
    supervisor = FakeSupervisor()
    probe = FakeProbe()
    controller = clocked(controllers, [startable()], probe, supervisor, now)
    assert controller.rows()[0].starting_for is None

    controller.start_project(Path("/srv/a"))
    assert controller.rows()[0].starting_for == 0
    now[0] += 42
    assert controller.rows()[0].starting_for == 42

    supervisor.child_pids[Path("/srv/a")] = HOLDER_PID
    probe.listening.add(5005)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING
    assert controller.rows()[0].starting_for is None


def test_a_starting_row_keeps_its_count_when_another_project_starts(
    qtbot, controllers
) -> None:
    """A row whose overlay has gone still reads its derived `starting`
    (LWSM-1202). Its count must carry on from its own start when another project
    starts, not end or restart there.

    Dies on keying the start time on the overlay.
    """
    now = [1000.0]
    controller = clocked(
        controllers,
        [startable("a", 5005), startable("b", 5006)],
        FakeProbe(),
        FakeSupervisor(),
        now,
    )
    controller.start_project(Path("/srv/a"))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    now[0] += 10
    controller._drop_overlay(Path("/srv/a"))
    controller.start_project(Path("/srv/b"))
    now[0] += 5

    a, b = controller.rows()
    assert a.status is ProjectStatus.STARTING
    assert (a.starting_for, b.starting_for) == (15, 5)


def test_every_poll_re_renders_while_a_row_is_starting(qtbot, controllers) -> None:
    """The count changes every second while nothing else does, and the window
    renders on `projects_changed` alone, so a poll that changes no status must
    still emit while a row is starting — or the counter freezes on screen.

    Dies on emitting only when a status changes.
    """
    controller = clocked(
        controllers, [startable()], FakeProbe(), FakeSupervisor(), [1000.0]
    )
    controller.start_project(Path("/srv/a"))
    for _ in range(3):
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()
        qtbot.waitUntil(lambda: not controller._in_flight, timeout=2000)


# --- LWSM-1018: the poll cadence is a setting ----------------------------------


def test_the_poll_interval_changes_without_stopping_the_timer(controllers) -> None:
    """A new cadence applies to a running poll loop, with no restart.

    The second assertion is the one with teeth. `QTimer.setInterval` is honoured
    on a live timer, so the correct implementation is one line — but a
    stop/setInterval/start version looks equally plausible and silently stops
    polling for good if the restart is ever dropped. Asserting only the interval
    would pass against that.

    Dies on replacing the body with `pass`, and on a stop-without-restart.
    """
    from lwsm.controller import POLL_INTERVAL_MS

    controller = build(controllers, [], FakeProbe())
    controller.start_polling()

    assert controller._timer.interval() == POLL_INTERVAL_MS
    assert controller._timer.isActive()

    controller.set_poll_interval_ms(5000)

    assert controller._timer.interval() == 5000
    assert controller._timer.isActive(), "changing the cadence stopped the poll loop"


# --- LWSM-1012: managing a server this manager did not start ------------------


class HoldingProbe:
    """A probe that also says who holds each port.

    `PortSnapshot.holders` is what makes a foreign server nameable, so a probe
    that only reports `listening` cannot express this item's subject at all.
    """

    def __init__(self, holders: dict[int, int]) -> None:
        self.holders = dict(holders)

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        return PortSnapshot(frozenset(self.holders), holders=dict(self.holders))


class UnnamedHolderProbe:
    """Ports listening with no holder named: another user's process, which
    the kernel will not attribute without privileges (ADR-0004)."""

    def __init__(self, ports: set[int]) -> None:
        self.ports = frozenset(ports)

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        return PortSnapshot(self.ports)


class RecordingDrive:
    """Stands in for `systemctl`, recording the verb and unit it was given."""

    def __init__(
        self,
        ok: bool = True,
        reason: str = "",
        *,
        rejected: bool = False,
        timed_out: bool = False,
    ) -> None:
        self.ok = ok
        self.reason = reason
        self.rejected = rejected
        self.timed_out = timed_out
        self.calls: list[tuple[str, str]] = []

    def __call__(self, verb: str, unit: str, **kwargs: object):
        self.calls.append((verb, unit))
        from lwsm.service import UnitOutcome

        return UnitOutcome(
            ok=self.ok,
            verb=verb,
            unit=unit,
            reason=self.reason,
            rejected=self.rejected,
            timed_out=self.timed_out,
        )


def adopted(
    monkeypatch, drive: RecordingDrive, unit: str | None, belongs: bool | None = True
) -> None:
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: unit)
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: belongs
    )


def test_a_reason_is_said_whole_and_its_outside_part_is_not() -> None:
    """LWSM-1650. The bound is on what comes from outside: the whole sentence was
    cut, and a cut sentence was shown in English."""
    reason = Message(
        "the server runs inside %1, whose unit file, folder "
        "and command all lie outside this project, so it was left alone",
        "evil\n\u202e" + "x" * 500,
    )

    cleaned = controller_module._cleaned(reason)

    assert cleaned.endswith("this project, so it was left alone")
    assert "x" * MAX_DISPLAY_NAME_CHARS not in cleaned
    assert "evil\ufffd\ufffdx" in cleaned
    with marked():
        assert shown(cleaned) == f"«{cleaned}»"
    assert len(controller_module._cleaned("x" * 500)) == MAX_DISPLAY_NAME_CHARS


def test_a_refusal_keeps_its_longer_bound_and_its_translation() -> None:
    refusal = LauncherRefused(Message("%1 is not a regular file", "x\n" * 2000))

    said = controller_module._reason(refusal)

    assert "\n" not in said
    assert said.endswith("... is not a regular file")
    assert MAX_DISPLAY_NAME_CHARS < len(said) < 1100
    with marked():
        assert shown(said) == f"«{said}»"


@pytest.mark.parametrize(
    ("belongs", "reason"),
    [
        (False, "all lie outside this project, so it was left alone"),
        (None, "could not read"),
    ],
)
def test_an_adopted_unit_outside_the_project_is_not_driven(
    qtbot, controllers, monkeypatch, belongs, reason
) -> None:
    """review-code 2026-10-01 L3-M4: the unit comes from whatever process holds
    the port. A terminal launched from an autostarted IDE puts its server in the
    IDE's cgroup, so Stop would drive the IDE. ADR-0003 binds a unit to a row
    only when it points inside the project; an unreadable unit proves nothing
    and is refused the same way."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "app-ide@autostart.service", belongs)
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    with qtbot.waitSignal(controller.action_failed, timeout=2000) as caught:
        controller.stop_project(Path("/srv/a"))

    assert drive.calls == []
    assert reason in caught.args[1]
    assert Path("/srv/a") not in controller._adopted_units, (
        "a refused unit must not be remembered, or the next Start drives it"
    )


@pytest.mark.parametrize("missing", [True, False])
@pytest.mark.parametrize("bound", [None, "own.service"], ids=["launcher", "unit"])
def test_a_start_whose_adopted_unit_is_gone_goes_the_project_s_own_way(
    qtbot, controllers, monkeypatch, bound, missing
) -> None:
    """LWSM-1693. A unit `systemd-run` made is gone once stopped. The Start after
    it was refused with a false reason, and only the second one worked.

    Dies on refusing it, and on starting where the unit exists."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "run-1.service")
    probe = HoldingProbe({4321: 1290})
    supervisor = FakeSupervisor()
    project = replace(startable("a", 4321), unit=bound)
    controller = supervised(controllers, [project], probe, supervisor)
    messages = told(controller)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitSignal(controller.action_done, timeout=2000):
        controller.stop_project(PROJECT_A)
    assert controller._adopted_units == {PROJECT_A: "run-1.service"}
    probe.holders = {}
    # What `systemctl show` says of a unit it does not know proves nothing of it.
    adopted(monkeypatch, drive, None, belongs=False)
    monkeypatch.setattr(
        controller_module, "unit_is_missing", lambda unit: missing, raising=False
    )

    controller.start_project(PROJECT_A)
    qtbot.waitUntil(lambda: not controller._adopted_units, timeout=5000)
    qtbot.waitUntil(
        lambda: len(drive.calls) == (2 if missing and bound else 1), timeout=5000
    )

    assert drive.calls[1:] == ([("start", bound)] if missing and bound else [])
    assert len(supervisor.started) == (1 if missing and bound is None else 0)
    if missing:
        assert messages == []
        assert controller._status_of(PROJECT_A) is ProjectStatus.STARTING
    else:
        assert "all lie outside this project" in messages[0]


def test_an_adopted_unit_whose_check_raised_is_not_the_projects_own(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1606. A binding check that raised ended in the task's catch-all
    outcome, which is not `unbound`, and the controller read every outcome
    but `unbound` as "the check passed". The stranger's unit was then the
    project's own for the session: `running (managed)`, its journal shown as
    the project's log. ADR-0004: membership of any unit is not enough.

    Dies on adopting a unit whose check never answered."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "app-ide@autostart.service")

    def raises(unit, project):
        raise OSError("systemctl vanished")

    monkeypatch.setattr(controller_module, "unit_belongs_to", raises)
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    path = Path("/srv/a")
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.stop_project(path)

    assert drive.calls == []
    assert path not in controller._adopted_units


def test_an_adopted_unit_is_not_the_projects_own_before_its_check(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1453. Restart put the holder's unit in `_adopted_units` before
    ADR-0003's binding check ran on the worker. A poll inside that window
    counted the stranger's unit as the project's own: `running (managed)`,
    health checks, its port confirmed. ADR-0003: a unit that fails the rule
    is neither driven nor remembered.

    The check is held open; a poll then classifies. Dies on remembering the
    unit before the check answers."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "app-ide@autostart.service", belongs=False)
    checking = threading.Event()
    release = threading.Event()
    real = controller_module._ServiceTask._binding_refusal

    def held(self, project):
        checking.set()
        release.wait(timeout=5)
        return real(self, project)

    monkeypatch.setattr(controller_module._ServiceTask, "_binding_refusal", held)
    probe = HoldingProbe({4321: 1290})
    controller = supervised(
        controllers, [startable("a", 4321)], probe, FakeSupervisor()
    )
    path = Path("/srv/a")
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller._statuses[path] is ProjectStatus.RUNNING_FOREIGN

    try:
        controller.restart_project(path)
        assert checking.wait(timeout=2), "precondition: the check is in flight"
        controller._on_snapshot(probe.snapshot())
        assert controller._statuses[path] is ProjectStatus.RUNNING_FOREIGN
    finally:
        release.set()
    qtbot.waitUntil(lambda: path not in controller._pending_units, timeout=2000)
    assert drive.calls == []
    assert path not in controller._adopted_units


def test_a_foreign_holder_is_named_on_the_row(qtbot, controllers) -> None:
    """`managed` says whether the holder is ours; this says who it is at all.

    Without it a foreign Stop has no PID to resolve a unit from, and ADR-0004's
    disclosure has nothing to describe.
    """
    controller = build(controllers, [record("a", 5005)], HoldingProbe({5005: 4242}))

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].holder_pid == 4242


def test_a_row_re_adopted_on_its_declared_port_names_that_holder(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1451, ADR-0004's own example: an override of 5999 the project
    ignores while it sits on its declared 5005. The row read `running
    (foreign)` from the declared port's holder, but only the effective port's
    was recorded, so `holder_pid` was None: the window's tree stop refused and
    `_stop_foreign` found no unit. ADR-0004 says a foreign row's Stop is
    enabled and asks first.

    Dies on recording the effective port's holder alone."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "hand-started.service")
    record = replace(startable("a", 5005), port_override=5999)
    controller = supervised(
        controllers, [record], HoldingProbe({5005: 4242}), FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    row = controller.rows()[0]
    assert row.status is ProjectStatus.RUNNING_FOREIGN
    assert row.holder_pid == 4242
    assert not row.managed

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.stop_project(record.path)
    qtbot.waitUntil(lambda: drive.calls != [], timeout=2000)
    assert drive.calls == [("stop", "hand-started.service")]


def test_stopping_a_logon_started_server_drives_its_unit(
    qtbot, controllers, monkeypatch
) -> None:
    """The reported case: a server started at logon, which the app must manage.

    Nothing is signalled. ADR-0003 forbids signalling a bare PID, and the unit
    name sidesteps it — systemd resolves the name itself, so a PID recycled
    between the poll and the click cannot be signalled by mistake.
    """
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers, [startable("a", 4321)], HoldingProbe({4321: 1290}), supervisor
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.stop_project(Path("/srv/a"))
    # The verb runs on a worker, so the overlay's own emit arrives first and
    # waiting for a signal here would assert before systemctl was ever called.
    qtbot.waitUntil(lambda: bool(drive.calls), timeout=2000)

    assert drive.calls == [("stop", "ants-stats.service")]
    assert supervisor.stopped == [], "a foreign server has no handle to signal"


@pytest.mark.parametrize("route", ["unit", "tree"])
@pytest.mark.parametrize(
    "holder_after",
    [7777, 1290],
    ids=["another-holder-took-the-port", "the-stopped-holder-still-holds-it"],
)
def test_a_port_retaken_after_a_service_stop_does_not_stay_stopping(
    qtbot, controllers, monkeypatch, holder_after: int, route: str
) -> None:
    """LWSM-1513: once a systemd stop has succeeded, something outside the
    stopped unit can bind the port again (a terminal `while true` loop). No
    poll then reads `stopped`, so the row said `stopping` for the session.

    ADR-0004: the first poll sent after the stop finished ends the overlay,
    whoever holds the port, the same process included (LWSM-1635). One sent before
    is `test_a_stop_ends_at_the_first_poll_after_it_whatever_that_shows`'s. Both
    routes: the holder's unit, and a confirmed foreign tree (LWSM-1301)."""
    from lwsm.foreign import Member, Tree, TreeOutcome

    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    probe = HoldingProbe({4321: 1290})

    def stop_tree(tree):
        probe.holders = {}
        return TreeOutcome(terminated=(1290,))

    monkeypatch.setattr(controller_module, "stop_tree", stop_tree)
    controller = supervised(
        controllers, [startable("a", 4321)], probe, FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitSignal(controller.action_done, timeout=2000):
        if route == "unit":
            controller.stop_project(Path("/srv/a"))
        else:
            tree = Tree(members=(Member(pid=1290, started=1.0),), handles=())
            controller.stop_foreign_tree(
                Path("/srv/a"), tree, disclosed_holder=(1290, None)
            )
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    probe.holders = {4321: holder_after}
    controller.poll_once()
    qtbot.waitUntil(
        lambda: (
            controller.rows()[0].holder_pid == holder_after
            and not controller._in_flight
        ),
        timeout=2000,
    )

    status = controller.rows()[0].status
    assert status in controller_module.RUNNING_STATES, status


def test_a_foreign_holder_with_no_unit_is_refused_rather_than_signalled(
    qtbot, controllers, monkeypatch
) -> None:
    """Signalling a process set this app did not create needs the enumeration
    and confirmation ADR-0004 describes, which is LWSM-1012's other half. Until
    then the refusal says why rather than acting on a PID."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    with qtbot.waitSignal(controller.action_failed, timeout=2000) as caught:
        controller.stop_project(Path("/srv/a"))

    assert drive.calls == []
    assert "systemd user service" in caught.args[1]


def test_start_after_a_service_stop_uses_the_remembered_unit(
    qtbot, controllers, monkeypatch
) -> None:
    """Once the unit stops, nothing holds its port and the PID that named it is
    gone — so a Start that resolved only from the live holder would fall back to
    spawning a rival server systemd knows nothing about."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers, [startable("a", 4321)], HoldingProbe({4321: 1290}), supervisor
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        controller.stop_project(Path("/srv/a"))

    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    controller._holders = {}
    controller.start_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: len(drive.calls) > 1, timeout=2000)

    assert drive.calls[-1] == ("start", "ants-stats.service")
    assert supervisor.started == [], "systemd owns this project, so we do not spawn"


@pytest.mark.parametrize("verb", ["stop", "restart"])
def test_a_scanner_bound_unit_is_driven_when_the_holder_names_none(
    qtbot, controllers, monkeypatch, verb
) -> None:
    """ADR-0003 review loop 2: Stop and Restart read the unit off the port's
    holder only. A holder the kernel will not name left a scanner-bound project
    unstoppable, and Restart fell through to a `start` of a running unit."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    bound = ProjectRecord(
        path=Path("/srv/a"), name="a", port=4321, unit="project-a.service"
    )
    controller = supervised(
        controllers, [bound], UnnamedHolderProbe({4321}), FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    getattr(controller, f"{verb}_project")(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(drive.calls), timeout=2000)

    assert drive.calls == [(verb, "project-a.service")]


def test_the_bound_unit_is_not_driven_when_a_named_holder_is_in_no_unit(
    qtbot, controllers, monkeypatch
) -> None:
    """A holder the kernel names, sitting in no unit, is not the bound unit's
    process: that process would be in the unit's cgroup. Driving the bound unit
    would leave the port held, so the fallback is for an unnamed holder only."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    bound = ProjectRecord(
        path=Path("/srv/a"), name="a", port=4321, unit="project-a.service"
    )
    controller = supervised(
        controllers, [bound], HoldingProbe({4321: 1290}), FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].holder_pid == 1290

    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.stop_project(Path("/srv/a"))

    assert drive.calls == []


def test_restarting_a_service_project_is_one_verb(
    qtbot, controllers, monkeypatch
) -> None:
    """ADR-0003's table gives service-managed restart its own row. systemd
    sequences the stop and start itself, which is what the managed path has to
    hand-roll because a spawn before the port is released would be refused."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.restart_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(drive.calls), timeout=2000)

    assert drive.calls == [("restart", "ants-stats.service")]


# --- LWSM-1641: the user's own start command wins over a service -------------


def own_command(**more) -> ProjectRecord:
    """A project a Rescan bound to a service after the user chose a command."""
    return ProjectRecord(
        path=Path("/srv/a"),
        name="a",
        port=4321,
        unit="project-a.service",
        launcher_override="python3 mine.py",
        **more,
    )


def test_the_user_s_own_command_starts_a_project_a_service_owns(
    controllers, monkeypatch
) -> None:
    """ADR-0005: user intent wins over what a scan detects. The unit won."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [own_command()], FakeProbe(), supervisor)

    assert controller.start_project(Path("/srv/a"))

    assert [start[1] for start in supervisor.started] == [("python3", "mine.py")]
    controller.stop()
    assert drive.calls == []


def test_the_user_s_own_command_is_vetted_before_a_login_start(controllers) -> None:
    """A login start runs that command, so a unit must not answer for it."""
    supervisor = FakeSupervisor()
    refusal = LauncherUntrusted("mine.py", ("python3", "mine.py"), "fp")
    supervisor.launcher_refusal = refusal
    controller = supervised(controllers, [own_command()], FakeProbe(), supervisor)

    assert controller.launcher_check(Path("/srv/a")) is refusal


def service_running_beside_own_command(qtbot, controllers, monkeypatch, drive):
    adopted(monkeypatch, drive, "project-a.service")
    supervisor = RecordingSupervisor()
    controller = supervised(
        controllers, [own_command()], HoldingProbe({4321: 1290}), supervisor
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING
    return controller, supervisor


def test_a_restart_replaces_the_service_with_the_user_s_own_command(
    qtbot, controllers, monkeypatch
) -> None:
    """The service was running when the user chose the command. A `systemctl
    restart` would run the service again. The unit the stop adopted for the
    session must not take the start back either."""
    drive = RecordingDrive()
    controller, supervisor = service_running_beside_own_command(
        qtbot, controllers, monkeypatch, drive
    )
    done: list[str] = []
    controller.action_done.connect(lambda _path, verb: done.append(verb))

    controller.restart_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(supervisor.started), timeout=2000)

    assert drive.calls == [("stop", "project-a.service")]
    assert [start[1] for start in supervisor.started] == [("python3", "mine.py")]
    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert done == [], "a Restart that goes on is not a Stop"


def test_a_restart_whose_service_went_away_is_not_left_pending(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1713. The service ended between the two looks for it, and a later plain
    Stop then started the project again."""
    drive = RecordingDrive()
    controller, supervisor = service_running_beside_own_command(
        qtbot, controllers, monkeypatch, drive
    )
    units = iter(["project-a.service", None])
    monkeypatch.setattr(controller, "_holder_unit", lambda path: next(units))
    said = told(controller)

    controller.restart_project(Path("/srv/a"))

    assert len(said) == 1 and drive.calls == []
    assert controller._restarting == set()


def test_a_plain_stop_of_the_service_starts_nothing(
    qtbot, controllers, monkeypatch
) -> None:
    drive = RecordingDrive()
    controller, supervisor = service_running_beside_own_command(
        qtbot, controllers, monkeypatch, drive
    )

    with qtbot.waitSignal(controller.action_done, timeout=2000):
        controller.stop_project(Path("/srv/a"))

    assert drive.calls == [("stop", "project-a.service")]
    assert supervisor.started == []


def test_a_service_that_would_not_stop_is_not_replaced(
    qtbot, controllers, monkeypatch
) -> None:
    """A second server would fight it for the port."""
    drive = RecordingDrive(ok=False, reason="Access denied")
    controller, supervisor = service_running_beside_own_command(
        qtbot, controllers, monkeypatch, drive
    )

    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.restart_project(Path("/srv/a"))

    assert supervisor.started == []
    controller.stop()
    controller.freeze_started_record()
    assert supervisor.left == []


def test_a_quit_while_the_service_is_replaced_is_offered_next_time(
    qtbot, controllers, monkeypatch
) -> None:
    """INV-9 of LWSM-1428: here the app, not systemd, owes the start half."""
    controller, supervisor = service_running_beside_own_command(
        qtbot, controllers, monkeypatch, RecordingDrive()
    )

    controller.restart_project(Path("/srv/a"))
    controller.stop()
    controller.freeze_started_record()

    assert supervisor.left == [(Path("/srv/a"), "a", 4321)]


def test_the_log_of_the_user_s_own_command_is_the_app_s_file(controllers) -> None:
    """The service's journal says nothing of why that command failed."""
    controller = logging_controller(controllers, [own_command()], FakeProbe())

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.unit is None
    assert source.file == Path("/state/logs/a.log")


def test_an_own_compose_command_wins_over_a_service(compose_world) -> None:
    world = compose_world(
        argv=(), unit="site.service", launcher_override="docker compose up"
    )

    world.start()

    assert world.supervisor.ups_stopped == []


def test_an_own_script_that_runs_compose_is_asked_about(compose_world) -> None:
    """Docker holds its port, whatever unit a Rescan has bound since."""
    world = compose_world(argv=(), unit="site.service", launcher_override="./up.sh")
    world.has(WEB, held={8080})
    world.settle()

    assert world.status is ProjectStatus.RUNNING


def test_a_quit_in_a_service_restart_leaves_nothing_to_offer(
    qtbot, controllers, monkeypatch
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1642): systemd does both halves, so the server
    comes back whether or not this app is still there."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    supervisor = RecordingSupervisor()
    controller = supervised(
        controllers, [startable("a", 4321)], HoldingProbe({4321: 1290}), supervisor
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.restart_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(drive.calls), timeout=2000)
    controller.stop()
    controller.freeze_started_record()

    assert drive.calls == [("restart", "ants-stats.service")]
    assert supervisor.left == []


@pytest.mark.parametrize("verb", ["start", "restart"])
@pytest.mark.parametrize("queued", [True, False], ids=["queued", "begun"])
def test_a_quit_names_a_restart_whose_service_verb_never_began(
    qtbot, controllers, monkeypatch, verb: str, queued: bool
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1657). A verb still queued at the quit is not sent.
    The `start` is the second half of a Restart of our own child, whose project a
    service has since taken over."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 50)
    drive = HeldDrive(True, True)
    adopted(monkeypatch, drive, A_UNIT if verb == "restart" else None)
    supervisor = RecordingSupervisor()
    other = replace(startable("b", 5006), argv=(), unit="b.service")
    probe = HoldingProbe({5005: 1290} if verb == "restart" else {})
    controller = supervised(controllers, [startable(), other], probe, supervisor)
    if verb == "restart":
        one_poll(qtbot, controller)
    else:
        controller.start_project(PROJECT_A)
        controller._adopted_units[PROJECT_A] = A_UNIT
    controller._service_pool.setMaxThreadCount(1)
    try:
        if queued:
            controller.start_project(other.path)
            qtbot.waitUntil(lambda: len(drive.calls) == 1, timeout=5000)
        controller.restart_project(PROJECT_A)
        if verb == "start":
            supervisor.futures[0].set_result(StopOutcome(exit_code=0))
            qtbot.waitUntil(lambda: not controller._restarting, timeout=5000)
        if not queued:
            qtbot.waitUntil(lambda: drive.calls == [(verb, A_UNIT)], timeout=5000)
        controller.stop()
        controller.freeze_started_record()
    finally:
        drive.release.set()
        assert controller_module.wait_for_abandoned_pools(5000) == 0

    assert ((verb, A_UNIT) in drive.calls) is not queued
    assert supervisor.left == ([(PROJECT_A, "a", 5005)] if queued else [])


def test_a_refused_service_restart_leaves_nothing_to_offer(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1693. Its verb was never sent, so a quit long after it wrote the project
    down as cut off, and the next launch offered to start it."""
    from lwsm.service import UnitOutcome

    drive = RecordingDrive()
    adopted(monkeypatch, drive, A_UNIT)
    monkeypatch.setattr(
        controller_module,
        "set_drop_in",
        lambda unit, port, open_url_file=None: UnitOutcome(
            ok=False, verb="start", unit=unit, reason="reload failed"
        ),
    )
    supervisor = RecordingSupervisor()
    controller = supervised(
        controllers, [startable()], HoldingProbe({5005: 1290}), supervisor
    )
    one_poll(qtbot, controller)
    messages = told(controller)

    controller.restart_project(PROJECT_A)
    qtbot.waitUntil(lambda: bool(messages), timeout=5000)
    controller.freeze_started_record()

    assert "reload failed" in messages[0]
    assert drive.calls == []
    assert supervisor.left == []


def test_a_start_that_outlasts_its_project_is_still_reported(controllers) -> None:
    """LWSM-1713. A Rescan had dropped the project, so asking for its status raised
    and the timeout was never told."""
    from lwsm.service import UnitOutcome

    controller = supervised(controllers, [], FakeProbe(), FakeSupervisor())
    said = told(controller)

    controller._on_service_done(
        PROJECT_A,
        UnitOutcome(
            ok=False, verb="start", unit=A_UNIT, reason="no answer", timed_out=True
        ),
    )

    assert len(said) == 1 and "no answer" in said[0]


def _restarted_unit_that_reports(qtbot, controllers, monkeypatch, state):
    """A service restart systemd accepted, after which the unit reports `state`.

    The port is free afterwards, so the derived status is `stopped` and the
    poll alone can never settle the `starting` overlay.
    """
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    asked: list[str] = []

    def fake_state(unit: str) -> str:
        asked.append(unit)
        return state

    monkeypatch.setattr(controller_module, "unit_state", fake_state)
    probe = HoldingProbe({4321: 1290})
    controller = supervised(
        controllers, [startable("a", 4321)], probe, FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.waitSignal(controller.action_done, timeout=2000):
        controller.restart_project(Path("/srv/a"))
    probe.holders = {}
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))
    controller.poll_once()
    qtbot.waitUntil(lambda: bool(asked), timeout=2000)
    qtbot.waitUntil(lambda: not controller._unit_checks_in_flight, timeout=2000)
    return controller, messages, asked


def test_a_service_that_fails_after_start_does_not_freeze_on_starting(
    qtbot, controllers, monkeypatch
) -> None:
    """systemd accepting a verb is not the unit staying up (2026-10-01 review,
    L6-M3).

    A `Type=simple` unit that crashes right after `start` exits 0 from
    `systemctl`, and there is no child of ours for `exited()` to report. The
    unit's own `failed` state is ADR-0004's evidence, and before this nothing
    read it: the row kept Start and Stop disabled for the session.

    Dies on removing the `_check_watched_unit()` call from `poll_once`, and on
    not recording the watched unit in `_on_service_done`.
    """
    controller, messages, asked = _restarted_unit_that_reports(
        qtbot, controllers, monkeypatch, "failed"
    )

    assert asked == ["ants-stats.service"]
    assert not controller._overlays
    assert messages == ["a did not stay up: its service is failed"]


def test_a_service_still_activating_keeps_its_starting_overlay(
    qtbot, controllers, monkeypatch
) -> None:
    """A slow start is not a failure (ADR-0004), so only an ENDED state settles.

    Dies on settling on any state the query returns.
    """
    controller, messages, _ = _restarted_unit_that_reports(
        qtbot, controllers, monkeypatch, "activating"
    )

    assert controller._overlays == {Path("/srv/a"): ProjectStatus.STARTING}
    assert messages == []


def test_a_unit_that_did_not_stay_up_loses_its_link_directory(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1619. systemd's `failed` is the evidence the server stopped,
    as a reaped child is on the launcher path; `activating` is not."""
    directory = openlink.link_dir(Path("/srv/a"))
    assert directory is not None

    _restarted_unit_that_reports(qtbot, controllers, monkeypatch, "activating")
    assert directory.is_dir()

    _restarted_unit_that_reports(qtbot, controllers, monkeypatch, "failed")
    assert not directory.exists()


def test_a_row_held_by_its_own_unit_says_so(qtbot, controllers, monkeypatch) -> None:
    """LWSM-1619: Open reads the link file for it, as for a managed row. A
    stranger on the port is neither."""
    controller = build(controllers, [record("a")], FakeProbe(5005))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    row = controller.row(Path("/srv/a"))
    assert row.status is ProjectStatus.RUNNING and not row.managed
    assert row.own_unit

    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    row = controller.row(Path("/srv/a"))
    assert row.status is ProjectStatus.PORT_BLOCKED
    assert not row.own_unit


def _started_through_its_unit(qtbot, controllers, monkeypatch):
    """LWSM-1527 point 4b: a unit-bound project started through systemd whose
    unit is active but listens on 4400, not the expected 4321. Nothing of ours
    holds a child, so nothing but the user can end the `starting` overlay."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "active")
    bound = ProjectRecord(
        path=Path("/srv/a"), name="a", port=4321, unit="project-a.service"
    )
    controller = supervised(
        controllers, [bound], HoldingProbe({4400: 1290}), FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    # Until its result is in, a Stop would be one over a start still at work.
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        controller.start_project(Path("/srv/a"))
    return controller, drive


def test_a_start_through_a_unit_marks_its_starting_row(
    qtbot, controllers, monkeypatch
) -> None:
    """The row needs to know the `starting` is a service's, so Stop can stay
    live on it. Dies on `_row_view` never reading the flag."""
    controller, _ = _started_through_its_unit(qtbot, controllers, monkeypatch)

    row = controller.rows()[0]

    assert row.status is ProjectStatus.STARTING
    assert not row.supervised
    assert row.service_start


def test_a_start_of_our_own_child_is_not_marked_as_a_service_start(
    qtbot, controllers
) -> None:
    """Our own child keeps the rule it always had: Stop is live because the
    supervisor holds the child. Dies on setting the flag for every start."""
    controller = supervised(controllers, [startable()], FakeProbe(), FakeSupervisor())

    controller.start_project(Path("/srv/a"))

    row = controller.rows()[0]
    assert row.status is ProjectStatus.STARTING
    assert row.supervised
    assert not row.service_start


def test_stop_on_a_start_of_our_own_child_still_signals_the_child(
    qtbot, controllers, monkeypatch
) -> None:
    """The service rule must not touch our own child's Stop: the supervisor
    stops it and no unit is driven."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))

    controller.stop_project(Path("/srv/a"))

    assert supervisor.stopped == [Path("/srv/a")]
    assert drive.calls == []
    assert controller.rows()[0].status is ProjectStatus.STOPPING
    assert not controller.rows()[0].service_start


def test_a_service_restart_marks_its_starting_row(
    qtbot, controllers, monkeypatch
) -> None:
    """Restart through a unit reads `starting` the same way and ends the same
    way, so it needs the same way out."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "active")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.restart_project(Path("/srv/a"))

    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert controller.rows()[0].service_start


def test_stop_ends_a_service_start_that_never_settles(
    qtbot, controllers, monkeypatch
) -> None:
    """The way out: Stop drives the unit Start used, and the `starting` overlay
    gives way to `stopping` and then to the port's own state. The flag goes
    with the overlay it describes. Dies on a Stop that leaves `starting`."""
    controller, drive = _started_through_its_unit(qtbot, controllers, monkeypatch)
    assert controller.rows()[0].status is ProjectStatus.STARTING

    controller.stop_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: len(drive.calls) == 2, timeout=2000)

    assert drive.calls == [
        ("start", "project-a.service"),
        ("stop", "project-a.service"),
    ]
    assert controller.rows()[0].status is ProjectStatus.STOPPING
    assert not controller.rows()[0].service_start

    def stopped() -> bool:
        # Asked again: one poll may come before the stop's outcome is in.
        controller.poll_once()
        return controller.rows()[0].status is ProjectStatus.STOPPED

    qtbot.waitUntil(stopped, timeout=5000)


def test_the_service_marker_ends_with_the_overlay_it_describes(
    qtbot, controllers, monkeypatch
) -> None:
    """A service Start that failed cleared its overlay, so the row no longer
    reads `starting` and must not claim a service start. Dies on a flag that
    does not check the overlay is still `starting`."""
    drive = RecordingDrive(ok=False, reason="Unit not loaded.")
    adopted(monkeypatch, drive, None)
    bound = ProjectRecord(
        path=Path("/srv/a"), name="a", port=4321, unit="project-a.service"
    )
    controller = supervised(controllers, [bound], HoldingProbe({}), FakeSupervisor())
    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.start_project(Path("/srv/a"))

    assert controller.rows()[0].status is not ProjectStatus.STARTING
    assert not controller.rows()[0].service_start


def test_a_failed_verb_clears_the_overlay_and_says_why(
    qtbot, controllers, monkeypatch
) -> None:
    """An overlay left set by a failure is a row stuck mid-transition that no
    poll can correct — `starting` and `stopping` are not states probing can
    disagree with."""
    drive = RecordingDrive(ok=False, reason="Unit not loaded.")
    adopted(monkeypatch, drive, "ants-stats.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    with qtbot.waitSignal(controller.action_failed, timeout=2000) as caught:
        controller.stop_project(Path("/srv/a"))

    assert "Unit not loaded." in caught.args[1]
    assert controller.rows()[0].status is not ProjectStatus.STOPPING


# --- LWSM-1302: a successful verb has to say so ------------------------------


def test_a_successful_verb_reports_that_it_happened(
    qtbot, controllers, monkeypatch
) -> None:
    """Reported on the first real use of LWSM-1012: the restart worked and the
    app said nothing.

    Stop and Start are covered by the row changing state. A RESTART is `running`
    before and `running` after, so there is nothing to see — and a systemd
    restart beats the poll interval, so the `starting` overlay is gone before
    the next render. Without this signal the user's only evidence was the
    restarted app's own version banner.
    """
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "ants-stats.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    with qtbot.waitSignal(controller.action_done, timeout=2000) as caught:
        controller.restart_project(Path("/srv/a"))

    assert caught.args[0] == Path("/srv/a")
    assert caught.args[1] == "restart", "the window composes the sentence, not this"


def test_a_failed_verb_reports_the_failure_and_no_success(
    qtbot, controllers, monkeypatch
) -> None:
    """Both channels firing would put a success and a failure on screen for one
    click, and the user would believe whichever arrived last."""
    drive = RecordingDrive(ok=False, reason="Unit not loaded.")
    adopted(monkeypatch, drive, "ants-stats.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    done: list = []
    controller.action_done.connect(lambda path, verb: done.append(verb))

    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.stop_project(Path("/srv/a"))

    assert done == []


def test_a_start_waits_for_a_stop_of_the_same_unit_to_remove_its_drop_in(
    monkeypatch,
) -> None:
    """The service pool has two threads. A Stop's `clear_drop_in` ran after the
    next Start's `set_drop_in` once the poll let Start through, and removed the
    file the Start had just written."""
    from lwsm.service import UnitOutcome

    clearing = threading.Event()
    release = threading.Event()
    wrote = threading.Event()
    order: list[str] = []

    def clear_drop_in(unit):
        order.append("clear-begin")
        clearing.set()
        assert release.wait(5)
        order.append("clear-end")
        return UnitOutcome(ok=True, verb="stop", unit=unit)

    def set_drop_in(unit, port, open_url_file=None):
        order.append("set")
        wrote.set()
        return UnitOutcome(ok=True, verb="start", unit=unit)

    class Quiet:
        def emit(self, *args: object) -> None:
            pass

    class Signals:
        done = Quiet()

    monkeypatch.setattr(controller_module, "clear_drop_in", clear_drop_in)
    monkeypatch.setattr(controller_module, "set_drop_in", set_drop_in)
    monkeypatch.setattr(
        controller_module,
        "drive_unit",
        lambda verb, unit: UnitOutcome(ok=True, verb=verb, unit=unit),
    )
    try:
        path = Path("/srv/a")
        stop = controller_module._ServiceTask(path, "stop", "a.service", Signals())
        start = controller_module._ServiceTask(
            path, "start", "a.service", Signals(), 4321
        )
        stopper = threading.Thread(target=stop.run)
        starter = threading.Thread(target=start.run)
        stopper.start()
        assert clearing.wait(5)
        starter.start()

        assert not wrote.wait(0.3), "the start wrote while the stop was clearing"
        release.set()
        stopper.join(5)
        starter.join(5)
    finally:
        release.set()

    assert order[:3] == ["clear-begin", "clear-end", "set"]


# --- LWSM-1619: a unit start's Open link file ----------------------------------


class _Quiet:
    def emit(self, *args: object) -> None:
        pass


class _QuietSignals:
    done = _Quiet()


def run_unit_task(
    monkeypatch,
    verb: str,
    drive,
    *,
    drop_in_ok: bool = True,
    on_drop_in=lambda: None,
    **more: object,
):
    """Run one `_ServiceTask` for /srv/a on this thread, with systemd faked.

    Returns the `open_url_file` each `set_drop_in` was handed.
    """
    from lwsm.service import UnitOutcome

    handed: list[Path | None] = []

    def set_drop_in(unit, port, open_url_file=None):
        handed.append(open_url_file)
        on_drop_in()
        return UnitOutcome(
            ok=drop_in_ok, verb="start", unit=unit, reason="" if drop_in_ok else "no"
        )

    monkeypatch.setattr(controller_module, "set_drop_in", set_drop_in)
    monkeypatch.setattr(
        controller_module,
        "clear_drop_in",
        lambda unit: UnitOutcome(ok=True, verb="daemon-reload", unit=unit),
    )
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    controller_module._ServiceTask(
        Path("/srv/a"), verb, "a.service", _QuietSignals(), 4321, **more
    ).run()
    return handed


def spent_link() -> Path:
    """The link an earlier server of /srv/a left behind."""
    link = openlink.prepare(Path("/srv/a"))
    assert link is not None
    link.write_text("http://localhost:4321/?t=spent\n", encoding="utf-8")
    return link


@pytest.mark.parametrize("verb", ["start", "restart"])
def test_a_unit_start_names_a_fresh_link_file_in_its_drop_in(monkeypatch, verb) -> None:
    """The unit gets the path a launcher start puts in the child's
    environment, emptied first so Open never reads the earlier server's link."""
    link = spent_link()

    handed = run_unit_task(monkeypatch, verb, RecordingDrive())

    assert handed == [link]
    assert link.parent.is_dir()
    assert not link.exists()


def test_a_unit_start_with_no_runtime_directory_names_no_link_file(
    monkeypatch,
) -> None:
    monkeypatch.delenv("XDG_RUNTIME_DIR")

    assert run_unit_task(monkeypatch, "start", RecordingDrive()) == [None]


def test_a_unit_stop_systemd_finished_discards_the_link_directory(
    monkeypatch,
) -> None:
    """`systemctl stop` returns once the unit has stopped: the server
    is gone, as a reaped child is on the launcher path."""
    link = spent_link()

    run_unit_task(monkeypatch, "stop", RecordingDrive())

    assert not link.parent.exists()


@pytest.mark.parametrize(
    "drive",
    [
        RecordingDrive(ok=False, rejected=True),
        RecordingDrive(ok=False, timed_out=True),
    ],
    ids=["rejected", "timed-out"],
)
def test_a_unit_stop_that_may_not_have_stopped_keeps_the_link(
    monkeypatch, drive
) -> None:
    """A rejected stop stopped nothing, and one that did not finish may not
    have: the server may still be serving that link."""
    link = spent_link()

    run_unit_task(monkeypatch, "stop", drive)

    assert link.exists()


@pytest.mark.parametrize(
    ("drop_in_ok", "drive", "kept"),
    [
        (False, RecordingDrive(), False),
        (True, RecordingDrive(ok=False, rejected=True), False),
        (True, RecordingDrive(ok=False, timed_out=True), True),
    ],
    ids=["drop-in-failed", "rejected", "timed-out"],
)
def test_a_unit_start_that_started_nothing_discards_its_link_directory(
    monkeypatch, drop_in_ok, drive, kept
) -> None:
    """Nothing started, so nothing will write there. A start that did not
    finish may still be starting, and that server will write its link."""
    directory = spent_link().parent

    run_unit_task(monkeypatch, "start", drive, drop_in_ok=drop_in_ok)

    assert directory.is_dir() is kept


# --- LWSM-1251: what the outer catch-all leaves in the log --------------------


class RaisingSignal:
    """Stands in for a signal that cannot deliver — the outer clause's trigger."""

    def __init__(self, exc: BaseException) -> None:
        self._exc = exc

    def emit(self, *args: object) -> None:
        raise self._exc


class RaisingSignals:
    def __init__(self, exc: BaseException) -> None:
        self.done = RaisingSignal(exc)
        self.failed = RaisingSignal(exc)


def run_probe_whose_emit_raises(exc: BaseException) -> None:
    from lwsm.controller import _SnapshotTask

    _SnapshotTask(FakeProbe(5005), RaisingSignals(exc)).run()


def test_a_probe_that_never_reports_is_logged_above_the_shipped_level(
    caplog,
) -> None:
    """The rescan task's twin (LWSM-1251), and the same argument.

    The clause is wider than a dead signaller, `design.md` sets the app log to
    INFO, and the consequence here is the in-flight guard never clearing — a
    poll loop frozen for the life of the process, showing plausible data.
    """
    with caplog.at_level(logging.DEBUG, logger="lwsm.controller"):
        run_probe_whose_emit_raises(ValueError("boom"))

    assert [r for r in caplog.records if r.levelno >= logging.WARNING], [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]


def test_a_probe_abandoned_at_teardown_stays_below_it(caplog) -> None:
    """The expected case keeps its DEBUG line, or every quit warns."""
    with caplog.at_level(logging.DEBUG, logger="lwsm.controller"):
        run_probe_whose_emit_raises(RuntimeError("Signal source has been deleted"))

    assert not [r for r in caplog.records if r.levelno >= logging.WARNING], [
        (r.levelname, r.getMessage()) for r in caplog.records
    ]
    assert any("no live signaller" in r.getMessage() for r in caplog.records)


def test_a_stopped_controller_refuses_to_poll_again(controllers) -> None:
    """known-issue-009 (LWSM-1323): a restart that can observe nothing is refused.

    `poll_once` returns at once once `_stopped` is set, so a timer restarted
    on a stopped controller ticked forever and never observed anything.
    """
    controller = build(controllers, [], FakeProbe())
    controller.stop()
    with pytest.raises(RuntimeError, match="cannot poll again"):
        controller.start_polling()
    assert not controller._timer.isActive()


def test_a_restart_that_reaches_no_stop_is_not_left_pending(controllers) -> None:
    """known-issue-056 (LWSM-1323): an early return must clear the restart flag.

    Left set, some later ordinary Stop of that project turned into a restart.
    """
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    path = Path("/srv/a")
    controller.start_project(path)
    controller.restart_project(path)  # its stop has not ended
    controller.set_records([])  # the record goes away; the child does not
    assert path in controller._restarting, "precondition: a restart is pending"

    controller.stop_project(path)

    assert path not in controller._restarting


@pytest.mark.parametrize("restart", [False, True])
def test_a_stop_that_cannot_be_submitted_is_reported_and_leaves_no_overlay(
    qtbot, controllers, restart: bool
) -> None:
    """LWSM-1527 (1). `stop_async` raises `RuntimeError` once the supervisor's
    executor is shut down. Nothing caught it, so PySide6 swallowed it from the
    click, the row read `stopping` for the session and a restart's pending
    entry stayed, turning some later plain Stop into a restart."""
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    path = Path("/srv/a")
    controller.start_project(path)
    supervisor.stop_refusal = RuntimeError("cannot schedule new futures")

    with qtbot.waitSignal(controller.action_failed, timeout=2000) as caught:
        if restart:
            controller.restart_project(path)
        else:
            controller.stop_project(path)

    assert "cannot schedule new futures" in caught.args[1]
    assert not controller._overlays
    assert path not in controller._restarting


def test_a_stopped_controller_keeps_the_signaller_a_stop_reports_on(
    qtbot,
) -> None:
    """LWSM-1527 (3). `_report_stop` emits on `_action_signals` from the
    supervisor's executor, which `stop()` does not wait for. As a child of the
    controller it is destroyed with it, possibly mid-`emit()`: the
    use-after-free LWSM-1233 closed for the pools. Parentless, it lives as long
    as the Python reference the callback holds. Property asserted, not the
    race, as in the probe test above.

    Not registered with the `controllers` fixture, which would `stop()` a dead
    wrapper."""
    controller = ProjectController([record("a")], FakeProbe())
    signals = controller._action_signals

    controller.stop()
    assert isValid(signals), "alive while the controller is"

    controller.deleteLater()
    qtbot.waitUntil(lambda: not isValid(controller), timeout=5000)

    assert isValid(signals), "a stop in flight would emit on a destroyed object"


def test_a_finished_stop_is_reported_after_stop_project_returns(
    qtbot, controllers
) -> None:
    """known-issue-056 (LWSM-1323): never re-entrantly, inside the call.

    A future already done runs its callback inline, and the report used to be
    handled before the call returned — so a restart's second half, the start,
    ran inside `restart_project` itself.
    """
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller.start_project(Path("/srv/a"))
    supervisor.done_immediately = True

    controller.restart_project(Path("/srv/a"))

    assert len(supervisor.started) == 1, "the restart's start ran inside the call"
    qtbot.waitUntil(lambda: len(supervisor.started) == 2, timeout=2000)


# --- LWSM-1275: what a hand-edited name can do to the screen ------------------

HOSTILE_NAME = "evil\nsecond line\u2028third" + "x" * 500


def test_a_refusal_naming_a_project_carries_no_control_characters(
    controllers,
) -> None:
    controller = build(controllers, [record(HOSTILE_NAME)], FakeProbe())
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.start_project(Path(f"/srv/{HOSTILE_NAME}"))

    """A name is hand-editable and a directory name, and the controller's own
    refusals interpolated it raw (LWSM-1275): a newline forged a second line
    in the banner and a long name arrived whole. The window already cleaned
    the ROW's name through `display_text`; the messages bypassed it.
    """
    assert messages, "the launcher-less start was not refused"
    for text in messages:
        assert "\n" not in text and "\u2028" not in text, repr(text)
        assert len(text) < MAX_DISPLAY_NAME_CHARS + 80, len(text)


FOREIGN_TEXT = "oops\nforged line next‮evil"


def _assert_clean_line(text: str) -> None:
    assert "oops" in text, repr(text)
    for bad in ("\n", " ", "‮"):
        assert bad not in text, repr(text)


@pytest.mark.parametrize(
    "refusal",
    [
        None,
        OSError(FOREIGN_TEXT),
        RuntimeError(FOREIGN_TEXT),
    ],
    ids=["supervisor-error", "os-error", "anything-else"],
)
def test_a_start_refusal_carries_no_control_characters_from_its_text(
    controllers, refusal
) -> None:
    """The exception's text can hold a scanned path; the row and the status
    bar draw it as it is."""
    from lwsm.supervisor import SupervisorError

    exc = SupervisorError(FOREIGN_TEXT) if refusal is None else refusal
    controller = supervised(
        controllers, [startable("a", 4321)], FakeProbe(), FakeSupervisor(exc)
    )
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.start_project(Path("/srv/a"))

    assert len(messages) == 1, messages
    _assert_clean_line(messages[0])


def test_a_stop_that_cannot_start_carries_no_control_characters(controllers) -> None:
    supervisor = FakeSupervisor()
    supervisor.stop_refusal = RuntimeError(FOREIGN_TEXT)
    supervisor._running[Path("/srv/a")] = object()
    controller = supervised(
        controllers, [startable("a", 4321)], FakeProbe(), supervisor
    )
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.stop_project(Path("/srv/a"))

    assert len(messages) == 1, messages
    _assert_clean_line(messages[0])


def test_a_failed_stop_carries_no_control_characters_from_its_text(
    controllers,
) -> None:
    controller = supervised(
        controllers, [startable("a", 4321)], FakeProbe(), FakeSupervisor()
    )
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller._apply_stop_outcome(Path("/srv/a"), RuntimeError(FOREIGN_TEXT))

    assert len(messages) == 1, messages
    _assert_clean_line(messages[0])


def test_a_stop_warning_carries_no_control_characters(controllers) -> None:
    """The warning is composed in the supervisor from a project name and a
    straggler list, so it is cleaned where it is shown, and not clipped."""
    controller = supervised(
        controllers, [startable("a", 4321)], FakeProbe(), FakeSupervisor()
    )
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))
    tail = " 1234" * 60

    controller._apply_stop_outcome(
        Path("/srv/a"), StopOutcome(exit_code=0, warning=FOREIGN_TEXT + tail)
    )

    assert len(messages) == 1, messages
    _assert_clean_line(messages[0])
    assert messages[0].endswith("1234"), "a warning is cleaned, not cut"


def test_a_service_failure_carries_no_control_characters_from_its_reason(
    controllers,
) -> None:
    from lwsm.service import UnitOutcome

    controller = supervised(
        controllers, [startable("a", 4321)], FakeProbe(), FakeSupervisor()
    )
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller._on_service_done(
        Path("/srv/a"),
        UnitOutcome(ok=False, verb="stop", unit="a.service", reason=FOREIGN_TEXT),
    )

    assert len(messages) == 1, messages
    _assert_clean_line(messages[0])


# --- LWSM-1275: design.md's 250 ms snapshot budget, made observable -----------


def test_a_snapshot_over_budget_is_logged(
    qtbot, controllers, caplog, monkeypatch
) -> None:
    """`design.md § State management`: exceeding it is a regression.

    Nothing measured it, so a regression was unobservable. A timing TEST would
    be flaky on a loaded runner; a warning in the app log is what makes a real
    regression visible where it happens.
    """
    monkeypatch.setattr(controller_module, "SNAPSHOT_BUDGET_SECONDS", 0.0)
    controller = build(controllers, [record("a")], FakeProbe())

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()

    assert any("budget" in r.getMessage() for r in caplog.records), caplog.text


def test_a_snapshot_within_budget_logs_nothing(
    qtbot, controllers, caplog, monkeypatch
) -> None:
    # Not the shipped budget, which a busy machine can exceed with nothing wrong.
    monkeypatch.setattr(controller_module, "SNAPSHOT_BUDGET_SECONDS", 3600.0)
    controller = build(controllers, [record("a")], FakeProbe())

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()

    assert not any("budget" in r.getMessage() for r in caplog.records)


def test_the_supervised_refusals_carry_no_control_characters(controllers) -> None:
    """The same rule on the two refusals a supervised controller reaches.

    The unsupervised test stops at "nothing to start it with", so a mutant
    dropping `display_text` from these two survived it.
    """
    bare = replace(record(HOSTILE_NAME), path=Path("/srv/bare"))
    first = replace(startable("first", 6006), name=HOSTILE_NAME)
    first = replace(first, added="2026-01-01T00:00:00Z")
    second = replace(startable("second", 6006), added="2026-06-01T00:00:00Z")
    controller = supervised(
        controllers, [bare, first, second], FakeProbe(), FakeSupervisor()
    )
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.start_project(Path("/srv/bare"))
    controller.start_project(Path("/srv/second"))

    assert len(messages) == 2, messages
    for text in messages:
        assert "\n" not in text and " " not in text, repr(text)
        assert len(text) < MAX_DISPLAY_NAME_CHARS + 120, len(text)


def test_a_running_row_this_session_did_not_start_has_its_log_capped(
    qtbot, controllers
) -> None:
    """review-code 2026-10-01 L3-M5, the caller half: a server still running
    from an earlier session is `running` here but not in `running()`, and only
    the latter was ever rotated. Its log is now rotated by path."""

    class Supervisor:
        def __init__(self) -> None:
            self.by_path: list[tuple[Path, str]] = []

        def running(self):
            return {}

        def exited(self, project):
            return False

        def owns_pid(self, project, pid):
            return False

        def is_stopping(self, project):
            return False

        def rotate_if_needed(self, project: Path) -> bool:
            return False

        def rotate_log_at(self, project: Path, name: str) -> bool:
            self.by_path.append((project, name))
            return False

    supervisor = Supervisor()
    controller = build(
        controllers, [record("b", 5005), record("c", 6006)], FakeProbe(5005)
    )
    controller._supervisor = supervisor

    # The first poll classifies the rows; the next one's upkeep rotates, on
    # its own pool since LWSM-1401, so this waits for that pool.
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.waitUntil(lambda: not controller._in_flight, timeout=2000)
    controller.poll_once()
    assert controller._upkeep_pool.waitForDone(3000), "the upkeep never finished"

    assert supervisor.by_path == [(Path("/srv/b"), "b")], (
        "only the running row's log is a candidate, and it must be asked"
    )


def test_a_service_task_with_a_deleted_signaller_does_not_raise() -> None:
    """A task abandoned by `stop()` can outlive its signaller, and `emit` then
    raises `RuntimeError`. PySide6 swallows what escapes `run()`, so the
    docstring's "wrapped whole" has to be true (2026-10-01 review, L6-L1).

    Dies on moving the emit back outside its `try`.
    """
    from lwsm.controller import _ServiceTask

    class DeadSignal:
        def emit(self, *args):
            raise RuntimeError("Signal source has been deleted")

    class DeadSignals:
        done = DeadSignal()

    task = _ServiceTask(Path("/srv/a"), "frobnicate", "a.service", DeadSignals())
    task.run()


def test_a_foreign_stop_is_refused_when_the_holder_changed_after_disclosure(
    qtbot, controllers, monkeypatch
) -> None:
    """The disclosure is modal and polls go on under it. A Yes given about PID
    1290 must not stop whatever holds the port now (2026-10-01 review, L6-L5;
    ADR-0004: a set that changed during the dialog is asked again).

    Dies on removing the `holder_changed` check from `stop_project`.
    """
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "other.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 7777}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.stop_project(Path("/srv/a"), disclosed_holder=(1290, None))

    assert drive.calls == []
    assert messages and "changed while you were deciding" in messages[0]


def test_a_foreign_restart_is_refused_when_the_holder_changed_after_disclosure(
    qtbot, controllers, monkeypatch
) -> None:
    """Restart's foreign branch, for the same reason.

    Dies on removing the `holder_changed` check from `restart_project`.
    """
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "other.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 7777}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.restart_project(Path("/srv/a"), disclosed_holder=(1290, None))

    assert not controller._overlays, "the restart went ahead on a new holder"


# --------------------------------------------------------------------------
# LWSM-1028 — a unit-bound record, and the drop-in around its verbs
# --------------------------------------------------------------------------


def unit_record(name: str = "a", port: int | None = 4321) -> ProjectRecord:
    """A project the scanner bound to a user unit: no argv, by design."""
    return ProjectRecord(
        path=Path(f"/srv/{name}"), name=name, port=port, unit=f"{name}.service"
    )


def test_a_unit_bound_project_starts_through_systemd_with_its_drop_in(
    qtbot, controllers, monkeypatch, reloads
) -> None:
    """Never seen running this session, so nothing was adopted; the record's
    own unit is what makes it service-managed. PORT and LWSM_MANAGED reach it
    through the drop-in, written and reloaded BEFORE the verb."""
    from lwsm.service import drop_in_path

    drive = RecordingDrive()
    seen: list[str] = []
    reloaded: list[str] = []

    def drive_and_look(verb: str, unit: str, **kwargs: object):
        seen.append(drop_in_path(unit).read_text(encoding="utf-8"))
        reloaded.extend(reloads)
        return drive(verb, unit)

    monkeypatch.setattr(controller_module, "drive_unit", drive_and_look)
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [unit_record()], FakeProbe(), supervisor)

    controller.start_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(drive.calls), timeout=2000)

    assert drive.calls == [("start", "a.service")]
    assert supervisor.started == [], "systemd owns it, so nothing is spawned"
    assert "Environment=PORT=4321" in seen[0]
    assert "Environment=LWSM_MANAGED=1" in seen[0]
    assert reloaded == ["daemon-reload"]


@pytest.mark.parametrize(("port", "passed"), [(1023, False), (1024, True)])
def test_a_unit_is_not_given_a_port_no_launcher_accepts(
    qtbot, controllers, monkeypatch, reloads, port: int, passed: bool
) -> None:
    """LWSM-1640 (review 22.6): ADR-0002's bound held for a server the app launches,
    and not for a service."""
    from lwsm.service import drop_in_path

    seen: list[str] = []

    def drive(verb: str, unit: str, **kwargs: object):
        seen.append(drop_in_path(unit).read_text(encoding="utf-8"))
        return RecordingDrive()(verb, unit)

    monkeypatch.setattr(controller_module, "drive_unit", drive)
    controller = supervised(
        controllers, [unit_record(port=port)], FakeProbe(), FakeSupervisor()
    )

    controller.start_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(seen), timeout=2000)

    assert ("PORT=" in seen[0]) is passed
    assert "LWSM_MANAGED=1" in seen[0]


@pytest.mark.parametrize("verb", ["start", "restart"])
def test_a_started_unit_loses_its_drop_in_straight_away(
    qtbot, controllers, monkeypatch, reloads, verb
) -> None:
    """LWSM-1387: systemd read the drop-in when the unit started, so removing it
    then keeps the running server's port and leaves the next logon start the
    unit's own — even when the app quits with the server still running."""
    from lwsm.service import drop_in_path

    drive = RecordingDrive()
    if verb == "start":
        monkeypatch.setattr(controller_module, "drive_unit", drive)
        controller = supervised(
            controllers, [unit_record()], FakeProbe(), FakeSupervisor()
        )
    else:
        adopted(monkeypatch, drive, "a.service")
        controller = supervised(
            controllers, [unit_record()], HoldingProbe({4321: 1290}), FakeSupervisor()
        )
        with qtbot.waitSignal(controller.projects_changed, timeout=2000):
            controller.poll_once()

    if verb == "start":
        controller.start_project(Path("/srv/a"))
    else:
        controller.restart_project(Path("/srv/a"), disclosed_holder=(1290, None))
    qtbot.waitUntil(lambda: len(reloads) == 2, timeout=2000)

    assert drive.calls == [(verb, "a.service")]
    assert not drop_in_path("a.service").exists()


@pytest.mark.parametrize("timed_out", [True, False], ids=["timed out", "no answer"])
def test_a_start_that_timed_out_keeps_its_drop_in(
    qtbot, controllers, monkeypatch, reloads, timed_out: bool
) -> None:
    """A failure systemd did not answer keeps it (user, 2026-10-07): systemd may
    still be starting a unit whose `systemctl start` timed out here, and that
    start reads the drop-in.

    Any other failure but a refusal keeps it too; a refusal has its own test below
    (user, 2026-10-10, L05-M3)."""
    from lwsm.service import drop_in_path

    drive = RecordingDrive(ok=False, reason="no answer", timed_out=timed_out)
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "activating")
    controller = supervised(controllers, [unit_record()], FakeProbe(), FakeSupervisor())
    path = Path("/srv/a")
    messages = told(controller)

    controller.start_project(path)
    # A timed-out start is watched, and any other failure is said.
    qtbot.waitUntil(
        lambda: path in controller._watched_units if timed_out else bool(messages),
        timeout=5000,
    )

    assert drop_in_path("a.service").exists()
    assert reloads == ["daemon-reload"]


@pytest.mark.parametrize(
    ("state", "said"),
    [("activating", []), ("failed", ["a did not stay up: its service is failed"])],
)
def test_a_service_start_longer_than_our_wait_is_not_a_failed_one(
    qtbot, controllers, monkeypatch, reloads, state, said
) -> None:
    """The row read `stopped`, with Start offered, while systemd was still
    starting it (LWSM-1667). ADR-0004: slowness is not failure; the unit's own
    state decides."""
    drive = RecordingDrive(ok=False, reason="no answer", timed_out=True)
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    asked: list[str] = []

    def fake_state(unit: str) -> str:
        asked.append(unit)
        return state

    monkeypatch.setattr(controller_module, "unit_state", fake_state)
    controller = supervised(controllers, [unit_record()], FakeProbe(), FakeSupervisor())
    path = Path("/srv/a")
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))
    controller.start_project(path)
    qtbot.waitUntil(lambda: path in controller._watched_units, timeout=2000)
    assert controller._status_of(path) is ProjectStatus.STARTING

    controller.poll_once()
    qtbot.waitUntil(lambda: bool(asked), timeout=2000)
    qtbot.waitUntil(lambda: not controller._unit_checks_in_flight, timeout=2000)

    assert messages == said
    assert (path in controller._overlays) is not bool(said)


class UnreadSocketProbe(FakeProbe):
    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        return replace(super().snapshot(sockets), sockets_read=False)


@pytest.mark.parametrize("socket", [None, "/run/a.sock"], ids=["no port", "unread"])
@pytest.mark.parametrize("timed_out", [True, False], ids=["timed out", "accepted"])
@pytest.mark.parametrize(
    ("state", "said"),
    [
        ("active", []),
        (None, []),
        ("failed", ["a did not stay up: its service is failed"]),
        ("inactive", ["a did not stay up: its service is inactive"]),
    ],
)
def test_a_service_start_no_poll_can_see_ends_on_the_unit_s_state(
    qtbot, controllers, monkeypatch, reloads, socket, timed_out, state, said
) -> None:
    """LWSM-1693. The first poll ended the row's `starting`, so a service slower
    than our wait was called failed while systemd was still starting it.

    Dies on ending it with the poll, and on never ending it."""
    drive = HeldDrive(not timed_out, True)
    drive.timed_out = timed_out
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    now: list[str | None] = ["activating"]
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: now[0])
    unseen = replace(unit_record(port=None), socket_path=socket)
    controller = supervised(
        controllers, [unseen], UnreadSocketProbe(), FakeSupervisor()
    )
    messages = told(controller)

    def poll() -> None:
        controller.poll_once()
        qtbot.waitUntil(
            lambda: not controller._in_flight and not controller._unit_checks_in_flight,
            timeout=5000,
        )

    try:
        controller.start_project(PROJECT_A)
        poll()
        poll()
        assert controller._status_of(PROJECT_A) is ProjectStatus.STARTING
    finally:
        drive.release.set()
    qtbot.waitUntil(lambda: PROJECT_A in controller._watched_units, timeout=5000)
    poll()
    poll()
    assert controller._status_of(PROJECT_A) is ProjectStatus.STARTING

    now[0] = state
    poll()

    assert controller._status_of(PROJECT_A) is ProjectStatus.UNKNOWN
    assert messages == said


def test_a_slow_start_whose_server_already_answers_says_nothing(
    qtbot, controllers
) -> None:
    """The port can be bound before `systemctl start` returns: the row reads
    `running`, and a message beside it said that it could not start."""
    from lwsm.service import UnitOutcome

    controller = supervised(
        controllers, [unit_record()], FakeProbe(4321), FakeSupervisor()
    )
    path = Path("/srv/a")
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller._status_of(path) is not ProjectStatus.STOPPED, "the fixture"
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller._on_service_done(
        path, UnitOutcome(ok=False, verb="start", unit="a.service", timed_out=True)
    )

    assert messages == []


def test_a_slow_restart_is_not_settled_by_the_server_it_is_stopping(
    qtbot, controllers, monkeypatch
) -> None:
    """The old server still held the port after our wait, so the row read
    `running` and the unit's failure a moment later was never said."""
    drive = RecordingDrive(ok=False, reason="no answer", timed_out=True)
    adopted(monkeypatch, drive, "a.service")
    state = "deactivating"
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: state)
    controller = supervised(
        controllers, [unit_record()], HoldingProbe({4321: 1290}), FakeSupervisor()
    )
    path = Path("/srv/a")
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    def poll() -> None:
        controller.poll_once()
        qtbot.waitUntil(
            lambda: not controller._in_flight and not controller._unit_checks_in_flight,
            timeout=2000,
        )

    poll()
    controller.restart_project(path)
    qtbot.waitUntil(lambda: path in controller._watched_units, timeout=2000)

    poll()
    poll()
    assert controller._status_of(path) is ProjectStatus.STARTING

    state = "failed"
    poll()
    assert messages == ["a did not stay up: its service is failed"]

    # One that comes up again settles as it always did.
    state = "active"
    controller.restart_project(path)
    qtbot.waitUntil(lambda: path in controller._watched_units, timeout=2000)
    poll()
    poll()
    assert path not in controller._overlays
    assert len(messages) == 1


def test_a_start_systemd_rejected_loses_its_drop_in(
    qtbot, controllers, monkeypatch, reloads
) -> None:
    """L05-M3 (user, 2026-10-10): `systemctl start` answered non-zero, so no
    start is in progress to read the file. Left in place, the unit's next
    logon start would take the app's port."""
    from lwsm.service import drop_in_path

    drive = RecordingDrive(ok=False, reason="Job failed", rejected=True)
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    controller = supervised(controllers, [unit_record()], FakeProbe(), FakeSupervisor())

    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        controller.start_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: len(reloads) == 2, timeout=2000)

    assert not drop_in_path("a.service").exists()


def test_a_stop_from_the_app_removes_the_drop_in(
    qtbot, controllers, monkeypatch, reloads
) -> None:
    """User, 2026-10-02: the next logon start is the unit's own default."""
    from lwsm.service import drop_in_path

    drive = RecordingDrive()
    adopted(monkeypatch, drive, "a.service")
    controller = supervised(
        controllers, [unit_record()], HoldingProbe({4321: 1290}), FakeSupervisor()
    )
    drop_in = drop_in_path("a.service")
    drop_in.parent.mkdir(parents=True)
    drop_in.write_text("[Service]\nEnvironment=LWSM_MANAGED=1\n", encoding="utf-8")
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.stop_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: bool(reloads), timeout=2000)

    assert drive.calls == [("stop", "a.service")]
    assert not drop_in.exists()


def test_a_drop_in_that_cannot_be_written_stops_the_start(
    qtbot, controllers, monkeypatch, reloads
) -> None:
    """Started without it, the unit would run on its own port while the row
    claims the override — ADR-0002's silent no-op."""
    from lwsm.service import drop_in_path

    drive = RecordingDrive()
    monkeypatch.setattr(controller_module, "drive_unit", drive)
    target = drop_in_path("a.service")
    target.parent.mkdir(parents=True)
    target.symlink_to(target.parent / "elsewhere.conf")
    controller = supervised(controllers, [unit_record()], FakeProbe(), FakeSupervisor())

    with qtbot.waitSignal(controller.action_failed, timeout=2000) as caught:
        controller.start_project(Path("/srv/a"))

    assert drive.calls == []
    assert reloads == []
    assert "could not start" in caught.args[1]


def test_forgetting_trust_revokes_it(qtbot, controllers) -> None:
    """LWSM-1319: the controller hands the withdrawal to the trust store."""
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)

    controller.forget_trust(Path("/srv/a"))

    assert supervisor.trust.revoked == [Path("/srv/a")]


@pytest.mark.parametrize("unit", [None, "a.service"])
def test_only_a_start_that_needs_a_yes_asks_whether_it_is_saved(
    qtbot, controllers, unit
) -> None:
    """LWSM-1698. systemd starts a unit, so the tick needs no yes to it."""
    supervisor = FakeSupervisor()
    supervisor.trust.save_again = lambda _project: "disk full"
    ours = replace(startable(), unit=unit)
    controller = supervised(controllers, [ours], FakeProbe(), supervisor)

    said = controller.why_login_yes_is_unsaved(ours.path)

    assert said == (None if unit else "disk full")


def test_forgetting_trust_passes_on_a_withdrawal_that_was_not_saved(
    qtbot, controllers
) -> None:
    """LWSM-1474: the window words its banner from this answer."""
    supervisor = FakeSupervisor()
    supervisor.trust.revoke = lambda _project: "not saved: disk full"
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)

    assert controller.forget_trust(Path("/srv/a")) == "not saved: disk full"

    # With no supervisor no store is in reach and `trust.json` is untouched,
    # so the answer is a reason too, never a silent success.
    alone = build(controllers, [startable()], FakeProbe())
    assert alone.forget_trust(Path("/srv/a"))


@pytest.mark.parametrize(
    ("done", "signal", "text"),
    [
        ("clean", "action_done", None),
        ("left", "action_failed", "10000 were still running afterwards"),
        # LWSM-1655: the set ended, and its master, outside it, kept the port.
        (
            "held",
            "action_failed",
            "could not stop a: port 4321 is still in use, so part of the server "
            "may still be running",
        ),
    ],
)
def test_a_confirmed_foreign_set_is_stopped_on_a_worker_and_reported(
    qtbot, controllers, monkeypatch, done, signal, text
) -> None:
    """LWSM-1301: the controller runs the window's confirmed set through
    `foreign.stop_tree` and reports it as a service stop reads."""
    from lwsm.foreign import Member, Tree, TreeOutcome

    outcome = (
        TreeOutcome(terminated=(9999,), left=(10000,))
        if done == "left"
        else TreeOutcome(terminated=(9999,))
    )
    stopped: list = []
    threads: list[int] = []
    probe = HoldingProbe({4321: 9999})

    def stop_tree(tree):
        stopped.append(tree)
        threads.append(threading.get_ident())
        if done == "clean":
            probe.holders = {}
        return outcome

    monkeypatch.setattr(controller_module, "stop_tree", stop_tree)
    controller = supervised(
        controllers, [startable("a", 4321)], probe, FakeSupervisor()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    tree = Tree(members=(Member(pid=9999, started=1.0),), handles=())

    with qtbot.waitSignal(getattr(controller, signal), timeout=2000) as caught:
        controller.stop_foreign_tree(
            Path("/srv/a"), tree, disclosed_holder=(9999, None)
        )

    assert stopped == [tree]
    assert threads != [threading.get_ident()], "the window froze for the grace"
    if text is not None:
        assert text in caught.args[1]


SOCKET = "/run/a.sock"


@pytest.mark.parametrize(
    ("record", "declared", "after", "expected"),
    [
        (startable("a", 4321), False, PortSnapshot(frozenset()), None),
        (startable("a", 4321), False, PortSnapshot(frozenset({4321})), "port 4321"),
        # On an address localhost does not reach: another server's.
        (
            startable("a", 4321),
            False,
            PortSnapshot(frozenset({4321}), local=frozenset()),
            None,
        ),
        (
            replace(startable("a", 4321), port_override=5999),
            True,
            PortSnapshot(frozenset({4321})),
            "port 4321",
        ),
        (
            replace(startable("a", 4321), port_override=5999),
            False,
            PortSnapshot(frozenset({4321})),
            None,
        ),
        (
            replace(startable("a"), socket_path=SOCKET),
            False,
            PortSnapshot(frozenset(), sockets=frozenset({SOCKET})),
            SOCKET,
        ),
        (
            replace(startable("a"), socket_path=SOCKET),
            False,
            PortSnapshot(frozenset({5005})),
            None,
        ),
    ],
)
def test_what_a_finished_foreign_stop_left_held_is_the_servers_own(
    record, declared, after, expected
) -> None:
    """LWSM-1655. A table nobody can read is not evidence of it either."""

    class Probe:
        def snapshot(self, sockets=()):
            assert tuple(sockets) == (
                () if record.socket_path is None else (record.socket_path,)
            )
            return after

    class Unreadable:
        def snapshot(self, sockets=()):
            raise ProbeError("no table")

    said = controller_module._still_held(Probe(), record, declared)
    tail = " is still in use, so part of the server may still be running"
    assert said == (None if expected is None else expected + tail)
    assert controller_module._still_held(Unreadable(), record, declared) is None


# --- LWSM-1011: one case per row of ADR-0004's table (testing-overrides § T7) ---

OURS, STRANGER = 4100, 4200


@pytest.mark.parametrize(
    ("case", "held", "child", "reaped", "plausible", "unit", "expected"),
    [
        (
            "managed: our child holds it",
            {5005: OURS},
            "live",
            False,
            False,
            None,
            "RUNNING",
        ),
        (
            "managed: the project's own unit",
            {5005: STRANGER},
            None,
            False,
            True,
            "p.service",
            "RUNNING",
        ),
        (
            "wrong port: our child holds another",
            {6006: OURS},
            "live",
            False,
            False,
            None,
            "RUNNING_WRONG_PORT",
        ),
        (
            "starting: our child holds nothing",
            {},
            "live",
            False,
            False,
            None,
            "STARTING",
        ),
        (
            "foreign beside our live child",
            {5005: STRANGER},
            "live",
            False,
            True,
            None,
            "RUNNING_FOREIGN",
        ),
        (
            "failed: port taken after pre-flight",
            {5005: STRANGER},
            "live",
            False,
            False,
            None,
            "FAILED",
        ),
        ("failed: exited on its own", {}, None, True, False, None, "FAILED"),
        # LWSM-1054: project-e's Restart spawns a detached copy and exits 0.
        # A clean exit with a plausible holder on the port respawned.
        (
            "foreign: exited, and a copy of it holds the port",
            {5005: STRANGER},
            None,
            True,
            True,
            None,
            "RUNNING_FOREIGN",
        ),
        (
            "foreign: started by hand",
            {5005: STRANGER},
            None,
            False,
            True,
            None,
            "RUNNING_FOREIGN",
        ),
        (
            "blocked: an unrelated holder",
            {5005: STRANGER},
            None,
            False,
            False,
            None,
            "PORT_BLOCKED",
        ),
        # The project's own unit is the stronger evidence: its process need
        # not look like the project (ADR-0004's service row).
        (
            "managed: the project's unit, implausible process",
            {5005: STRANGER},
            None,
            False,
            False,
            "p.service",
            "RUNNING",
        ),
        # Terminals run as user services on this machine (measured
        # 2026-10-02), so a unit that is not the project's makes no claim.
        (
            "foreign: inside a terminal's unit",
            {5005: STRANGER},
            None,
            False,
            True,
            "terminal.service",
            "RUNNING_FOREIGN",
        ),
        (
            "blocked: a holder we cannot name",
            {5005: None},
            None,
            False,
            True,
            None,
            "PORT_BLOCKED",
        ),
        ("stopped: nothing holds it", {}, None, False, True, None, "STOPPED"),
    ],
    ids=lambda value: value if isinstance(value, str) and " " in value else None,
)
def test_each_derived_state_has_its_row(
    controllers, monkeypatch, case, held, child, reaped, plausible, unit, expected
) -> None:
    """Each case is one row of ADR-0004's table. `looks_like` and the holder's
    unit are forced, so a case states its premise rather than inheriting the
    module's default holder."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: plausible)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: unit)
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda u, project: u == "p.service"
    )
    supervisor = FakeSupervisor()
    path = Path("/srv/a")
    if child == "live":
        supervisor._running[path] = object()
        supervisor.child_pids[path] = OURS
    controller = supervised(
        controllers, [startable("a", 5005)], FakeProbe(), supervisor
    )
    if reaped:
        controller._reaped.add(path)
    snapshot = PortSnapshot(
        frozenset(held), {port: pid for port, pid in held.items() if pid is not None}
    )
    spawning = path in controller._spawning_paths()
    # What the poll's snapshot task resolves on its own thread (LWSM-1401).
    resolved = controller._resolve_here(snapshot)
    controller._units = resolved.units
    controller._looks = resolved.looks
    controller._unit_binding.update(resolved.bindings)

    status = controller._classify(
        controller._record(path),
        snapshot,
        spawning,
        controller._our_ports(path, snapshot),
    )

    assert status is ProjectStatus[expected], case


def test_the_state_table_has_a_case_for_every_derived_state() -> None:
    """`stopping` derives nothing, and `unknown` has tests of its own."""
    (table,) = (
        mark
        for mark in test_each_derived_state_has_its_row.pytestmark
        if mark.name == "parametrize"
    )
    assert {ProjectStatus[case[-1]] for case in table.args[1]} == set(ProjectStatus) - {
        ProjectStatus.UNKNOWN,
        ProjectStatus.STOPPING,
    }


@pytest.mark.parametrize("port", [5005, 5999], ids=["its own port", "another port"])
def test_our_child_bound_only_off_localhost_is_on_the_wrong_port(
    controllers, port
) -> None:
    """LWSM-1500 (LWSM-1462 c). Our child listening only on a LAN address read
    `starting` for ever: the status asks what `localhost` reaches (LWSM-1232),
    so nothing saw it bind. It has bound, just not where Open looks, which is
    ADR-0004's `running (wrong port)`."""
    supervisor = FakeSupervisor()
    path = Path("/srv/a")
    supervisor._running[path] = object()
    supervisor.child_pids[path] = OURS
    controller = supervised(
        controllers, [startable("a", 5005)], FakeProbe(), supervisor
    )
    lan_only = PortSnapshot(
        frozenset({port}), {}, frozenset(), elsewhere={port: frozenset({OURS})}
    )

    controller._on_snapshot(lan_only)

    assert controller.rows()[0].status is ProjectStatus.RUNNING_WRONG_PORT


@pytest.mark.parametrize(
    ("held", "elsewhere", "expected"),
    [
        ({5999}, set(), 5999),
        ({5998, 5999}, set(), None),
        (set(), {5999}, None),
    ],
    ids=["one port held", "two ports held", "only off localhost"],
)
def test_a_wrong_port_row_names_the_port_open_can_use(
    controllers, held, elsewhere, expected
) -> None:
    """LWSM-1519: `open_port` is the port Open goes to. On a wrong-port row it
    is the one port our group holds where `localhost` reaches it, and None
    when no single such port can be named, rather than the effective port,
    which is the one the server did not bind."""
    supervisor = FakeSupervisor()
    path = Path("/srv/a")
    supervisor._running[path] = object()
    supervisor.child_pids[path] = OURS
    stubborn = replace(startable("a", 5000), port_override=5005)
    controller = supervised(controllers, [stubborn], FakeProbe(), supervisor)
    snapshot = PortSnapshot(
        frozenset(held | elsewhere),
        {port: OURS for port in held},
        frozenset(held),
        elsewhere={port: frozenset({OURS}) for port in elsewhere},
    )

    controller._on_snapshot(snapshot)

    row = controller.rows()[0]
    assert row.status is ProjectStatus.RUNNING_WRONG_PORT
    assert row.effective_port == 5005
    assert row.open_port == expected


def test_a_stranger_bound_only_off_localhost_leaves_our_child_starting(
    controllers,
) -> None:
    """The other side of LWSM-1500: a LAN-only listener that is not our child
    says nothing about it, so a slow start still reads `starting`."""
    supervisor = FakeSupervisor()
    path = Path("/srv/a")
    supervisor._running[path] = object()
    supervisor.child_pids[path] = OURS
    controller = supervised(
        controllers, [startable("a", 5005)], FakeProbe(), supervisor
    )
    lan_only = PortSnapshot(
        frozenset({5005}), {}, frozenset(), elsewhere={5005: frozenset({STRANGER})}
    )

    controller._on_snapshot(lan_only)

    assert controller.rows()[0].status is ProjectStatus.STARTING


@pytest.mark.parametrize(
    ("port", "pids", "expected", "managed"),
    [
        (5005, {OURS, OURS + 1}, ProjectStatus.RUNNING, True),
        (5005, {OURS, STRANGER}, ProjectStatus.FAILED, False),
        (5999, {OURS, OURS + 1}, ProjectStatus.RUNNING_WRONG_PORT, False),
        (5999, {OURS, STRANGER}, ProjectStatus.STARTING, False),
    ],
    ids=["ours", "one is not", "ours, another port", "another port, one is not"],
)
def test_a_port_our_processes_share_is_ours_only_when_all_of_them_are(
    controllers, monkeypatch, port, pids, expected, managed
) -> None:
    """LWSM-1694. A healthy Bun cluster read `failed`: each worker listens on a
    socket of its own and their parent on none, so the port had no holder. Dies on
    `any` for `all`, which would call a stranger's port ours."""
    supervisor = FakeSupervisor()
    path = Path("/srv/a")
    supervisor._running[path] = object()
    monkeypatch.setattr(
        supervisor, "owns_pid", lambda project, pid: pid in {OURS, OURS + 1}
    )
    asked = replace(startable("a", 5000), port_override=5005)
    controller = supervised(controllers, [asked], FakeProbe(), supervisor)

    controller._on_snapshot(
        PortSnapshot(frozenset({port}), shared={port: frozenset(pids)})
    )

    row = controller.rows()[0]
    assert row.status is expected
    assert row.managed is managed
    assert row.holder_pid is None


def test_a_project_with_no_port_is_unknown(controllers) -> None:
    controller = supervised(
        controllers, [startable("a", None)], FakeProbe(), FakeSupervisor()
    )

    status = controller._classify(
        controller._record(Path("/srv/a")), PortSnapshot(frozenset())
    )

    assert status is ProjectStatus.UNKNOWN


def test_a_stop_with_the_table_unreadable_ends_on_unknown_not_stopping(
    qtbot, controllers
) -> None:
    """LWSM-1372: a stop that finished cannot settle on `stopped` when no poll
    can read the port table, so the row read `stopping` for ever. With nothing
    observable, the honest answer is the held status, `unknown`."""
    supervisor = FakeSupervisor()
    supervisor.done_immediately = True
    controller = supervised(controllers, [startable()], FailingProbe(), supervisor)
    controller.poll_once()
    qtbot.waitUntil(lambda: controller._last_error is not None, timeout=2000)
    controller.start_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STARTING

    controller.stop_project(Path("/srv/a"))
    qtbot.waitUntil(lambda: not controller._overlays, timeout=2000)

    assert controller.rows()[0].status is ProjectStatus.UNKNOWN


def test_a_start_whose_child_dies_with_the_table_unreadable_stops_starting(
    qtbot, controllers
) -> None:
    """LWSM-1452, the start side of LWSM-1372. Only a snapshot settled the
    overlay, so with the port table unreadable a child that died on its own
    left the row reading `starting`, its timer rising, although the upkeep's
    reap is ADR-0004's evidence that it failed.

    Dies on settling the start only from `_on_snapshot`."""

    class ReapingSupervisor(FakeSupervisor):
        def __init__(self) -> None:
            super().__init__()
            self.died: set[Path] = set()

        def reap_exited(self):
            reaped = {path: None for path in self.died if path in self._running}
            for path in reaped:
                del self._running[path]
            return reaped

    supervisor = ReapingSupervisor()
    probe = FailingProbe()
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.poll_once()
    qtbot.waitUntil(lambda: controller._last_error is not None, timeout=2000)
    controller.start_project(Path("/srv/a"))
    assert controller.rows()[0].status is ProjectStatus.STARTING

    supervisor.died.add(Path("/srv/a"))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    qtbot.waitUntil(lambda: probe.calls == 2, timeout=2000)

    assert not controller._overlays
    assert controller.rows()[0].status is not ProjectStatus.STARTING
    assert controller.rows()[0].starting_for is None


def test_a_wrapper_that_exits_before_its_server_binds_is_still_starting(
    qtbot, controllers
) -> None:
    """LWSM-1389: ADR-0004's "own child" is the group. A `start.sh` that forks
    a slow server and exits leaves the group alive and nothing bound, which is
    `starting` — not `failed`, and not `stopped` with a Start that the
    supervisor would refuse as already running."""

    class WrapperSupervisor(FakeSupervisor):
        def group_alive(self, project):
            return project in self._running

    supervisor = WrapperSupervisor()
    probe = FakeProbe()
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.start_project(Path("/srv/a"))
    supervisor.exited_projects.add(Path("/srv/a"))  # the launcher is gone

    for polls in (1, 2):
        controller.poll_once()
        qtbot.waitUntil(
            lambda polls=polls: probe.calls == polls and not controller._in_flight,
            timeout=2000,
        )

    assert controller._overlays, "the start was settled by the launcher"
    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert controller._spawning_paths() == {Path("/srv/a")}


# --- LWSM-1038: the port a project was seen running on ------------------------


def ours_holding(*ports: int) -> tuple[FakeSupervisor, PortSnapshot]:
    """A supervisor whose child for /srv/a holds `ports`, and that snapshot."""
    supervisor = FakeSupervisor()
    supervisor._running[Path("/srv/a")] = object()
    supervisor.child_pids[Path("/srv/a")] = OURS
    return supervisor, PortSnapshot(frozenset(ports), dict.fromkeys(ports, OURS))


@pytest.mark.parametrize(
    ("override", "held", "expected"),
    [
        (5999, (5999, 24678), 5999),
        (5999, (5005, 24678), 5005),
        (5999, (5005, 5999), 5999),
        (None, (6006,), 6006),
        (None, (6006, 7007), None),
    ],
    ids=[
        "the effective port among two",
        "the declared port when the effective is not held",
        "the effective port before the declared one",
        "a single unrelated port",
        "two unrelated ports",
    ],
)
def test_our_group_confirms_by_the_order_and_never_guesses(
    controllers, override, held, expected
) -> None:
    """INV-5. Dies on `min(our_ports)` or the first port iterated: those pass
    the single-port case and fail the ambiguous one."""
    supervisor, snapshot = ours_holding(*held)
    record = replace(startable("a", 5005), port_override=override)
    controller = supervised(controllers, [record], FakeProbe(), supervisor)

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port == expected


def started_on_an_override(
    controllers, declared: int | None, *held: int
) -> tuple[ProjectController, FakeSupervisor, PortSnapshot]:
    """/srv/a started by us on the override 5999, its group holding `held`."""
    supervisor = FakeSupervisor()
    record = replace(startable("a", declared), port_override=5999)
    controller = supervised(controllers, [record], FakeProbe(), supervisor)
    assert controller.start_project(record.path)
    supervisor.child_pids[record.path] = OURS
    return (
        controller,
        supervisor,
        PortSnapshot(frozenset(held), dict.fromkeys(held, OURS)),
    )


@pytest.mark.parametrize(
    ("declared", "override"),
    [(5005, None), (5005, 6001), (None, None)],
    ids=["cleared", "changed", "cleared with no port of its own"],
)
def test_an_override_the_user_took_back_is_not_learned_from_the_server_still_on_it(
    qtbot, controllers, declared, override
) -> None:
    """LWSM-1629: learned, it outlived the override as the project's own port,
    and the next start asked for it though the server would bind another. Until
    that start the row says where the server is, and Open goes there."""
    controller, supervisor, snapshot = started_on_an_override(
        controllers, declared, 5999
    )
    controller._on_snapshot(snapshot)
    controller.set_records(
        [with_port_override(r, override) for r in controller.records()]
    )

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port is None
    row = controller.rows()[0]
    assert row.status is ProjectStatus.RUNNING_WRONG_PORT
    assert row.open_port == 5999
    assert row.supervised, "Stop is not offered for our own server"
    controller.restart_project(row.path)
    supervisor.futures[-1].set_result(StopOutcome(exit_code=0))
    qtbot.waitUntil(lambda: len(supervisor.started) == 2)
    assert supervisor.started[-1][2] == (override or declared)


@pytest.mark.parametrize(
    ("declared", "held", "take_back"),
    [(5005, 5999, False), (5005, 6006, True), (5999, 5999, True)],
    ids=["the override still set", "a port the server chose", "its declared port"],
)
def test_a_port_no_withdrawn_override_explains_is_still_learned(
    controllers, declared, held, take_back
) -> None:
    """The other side of the test above."""
    controller, _, snapshot = started_on_an_override(controllers, declared, held)
    if take_back:
        controller.set_records(
            [with_port_override(r, None) for r in controller.records()]
        )

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port == held


def test_a_start_without_an_override_forgets_the_one_before_it(controllers) -> None:
    """LWSM-1629: a server that binds the old override's port by itself, on a
    start that did not ask for it, chose it."""
    controller, supervisor, snapshot = started_on_an_override(controllers, 5005, 5999)
    controller.set_records([with_port_override(r, None) for r in controller.records()])
    supervisor._running.clear()
    assert controller.start_project(Path("/srv/a"))

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port == 5999


@pytest.mark.parametrize("moved_to", [4000, None], ids=["another", "none named"])
def test_a_port_the_project_s_files_moved_away_from_is_not_learned_again(
    controllers, moved_to
) -> None:
    """LWSM-1635: a rescan clears the confirmed port when the declared one changes
    (LWSM-1038 § 4.4). The server still running on the old one put it back at the
    next poll, and it then outranked the new port at every start."""
    supervisor, snapshot = ours_holding(3000)
    controller = supervised(
        controllers, [startable("a", 3000)], FakeProbe(), supervisor
    )
    assert controller.start_project(PROJECT_A)
    controller._on_snapshot(snapshot)
    assert controller.records()[0].confirmed_port == 3000
    controller.set_records([replace(startable("a", moved_to), confirmed_port=None)])

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port is None
    assert controller.rows()[0].status is ProjectStatus.RUNNING_WRONG_PORT

    # A start that did not ask for it, and the server binds it all the same.
    supervisor._running.clear()
    assert controller.start_project(PROJECT_A)
    controller._on_snapshot(snapshot)
    assert controller.records()[0].confirmed_port == 3000


def test_a_port_passed_with_the_declared_one_unmoved_is_still_learned(
    controllers,
) -> None:
    """The user set an override and took it back while the server ran on the port
    it was last seen on. Nothing in the project's files says that port is old."""
    supervisor, snapshot = ours_holding(5002)
    seen = replace(startable("a", 3000), confirmed_port=5002)
    controller = supervised(controllers, [seen], FakeProbe(), supervisor)
    assert controller.start_project(PROJECT_A)
    for override in (6001, None):
        controller.set_records(
            [with_port_override(r, override) for r in controller.records()]
        )
    assert controller.records()[0].confirmed_port is None

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port == 5002


def test_a_project_with_no_port_is_managed_in_the_poll_its_group_binds_one(
    controllers,
) -> None:
    """INV-6, the `project-e` case. Dies on confirming after `_classify`, which
    returns UNKNOWN for a record with no effective port."""
    supervisor, snapshot = ours_holding(5002)
    controller = supervised(
        controllers, [startable("a", None)], FakeProbe(), supervisor
    )

    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port == 5002
    assert controller.rows()[0].status is ProjectStatus.RUNNING


STRANGER_PID = 4200


@pytest.mark.parametrize(
    ("override", "plausible", "reaped", "expected"),
    [(5999, True, False, 5005), (None, False, False, None), (None, False, True, None)],
    ids=[
        "a look-alike on the declared port, the effective one free",
        "an unrelated holder on the effective port",
        "our child exited and an unrelated holder",
    ],
)
def test_a_server_we_did_not_start_confirms_only_when_it_is_plausibly_the_project(
    controllers, monkeypatch, override, plausible, reaped, expected
) -> None:
    """INV-7. `port blocked` and `failed` exist because an unrelated process on
    the port is not the project (ADR-0004). Dies on confirming from any
    holder of the effective port."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: plausible)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    record = replace(startable("a", 5005), port_override=override)
    controller = supervised(controllers, [record], FakeProbe(), FakeSupervisor())
    if reaped:
        controller._reaped.add(Path("/srv/a"))

    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: STRANGER_PID}))

    assert controller.records()[0].confirmed_port == expected


def test_a_poll_that_sees_nothing_keeps_the_confirmed_port(controllers) -> None:
    """INV-8. A stopped project keeps its port, and so does a poll that could
    not read the table. Dies on writing what the poll saw, including None."""
    record = replace(startable("a", 5005), confirmed_port=5002)
    controller = supervised(controllers, [record], FakeProbe(), FakeSupervisor())
    fired: list[bool] = []
    controller.confirmed_ports_changed.connect(lambda: fired.append(True))

    controller._on_snapshot(PortSnapshot(frozenset()))
    controller._on_probe_error(ProbeError("socket table unavailable"))

    assert controller.records()[0].confirmed_port == 5002
    assert fired == []


def test_a_probe_failure_banner_carries_no_control_characters(controllers) -> None:
    """The failure text is an arbitrary exception's, so it is cleaned like every
    other message that reaches the banner (review-code 2026-11-15 07.4)."""
    controller = supervised(controllers, [startable("a", 5005)], FakeProbe(), None)
    seen: list[tuple[object, str]] = []
    controller.action_failed.connect(lambda path, text: seen.append((path, text)))

    controller._on_probe_error(ProbeError("bad\x1b[31m table\nline"))

    assert len(seen) == 1
    assert seen[0][0] is None
    assert "\x1b" not in seen[0][1] and "\n" not in seen[0][1], seen[0][1]
    assert seen[0][1].startswith("port status unavailable: ")


def test_a_confirmed_port_never_makes_a_server_ours(controllers, monkeypatch) -> None:
    """INV-11, the trust boundary. ADR-0004 calls "looks like" a display
    heuristic with no security value, and `chdir()` is free, so a confirmed
    port may choose which port is probed but never whether a holder is ours."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: True)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    controller = supervised(
        controllers, [startable("a", 5005)], FakeProbe(), FakeSupervisor()
    )
    snapshot = PortSnapshot(frozenset({5005}), {5005: STRANGER_PID})

    controller._on_snapshot(snapshot)
    controller._on_snapshot(snapshot)

    assert controller.records()[0].confirmed_port == 5005
    (row,) = controller.rows()
    assert row.status is ProjectStatus.RUNNING_FOREIGN
    assert row.managed is False


# --- LWSM-1034: the health check --------------------------------------------


class FakeAsk:
    """Stands in for `health.ask`: records each call, answers `code` over http.

    `gate`, when set, holds every call open until released, so a test can act
    while a check is still out. `raise_first` makes the first call raise
    something `ask` never raises, the INV-8 case.
    """

    def __init__(self, code: int | None = 200) -> None:
        self.code = code
        self.calls: list[tuple[int, str]] = []
        self.gate: threading.Event | None = None
        self.started = threading.Event()
        self.returned = threading.Event()
        self.raise_first = False

    def __call__(self, port: int, path: str, **_kwargs: object) -> object:
        self.calls.append((port, path))
        self.started.set()
        try:
            if self.gate is not None:
                self.gate.wait(timeout=5)
            if self.raise_first:
                self.raise_first = False
                raise RuntimeError("a defect inside ask")
            return controller_module.health.Reply(self.code, False)
        finally:
            self.returned.set()


@pytest.fixture
def fake_ask(monkeypatch) -> FakeAsk:
    fake = FakeAsk()
    monkeypatch.setattr(controller_module.health, "ask", fake)
    return fake


def checked(name: str, port: int = 5005, **changes: object) -> ProjectRecord:
    return replace(record(name, port), health_check=True, **changes)


def polled(qtbot, controllers, records, *listening: int) -> ProjectController:
    controller = build(controllers, records, FakeProbe(*listening))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return controller


def ask_and_settle(qtbot, controller: ProjectController) -> None:
    """One round of checks, every call finished and every answer delivered."""
    controller.check_health_once()
    assert controller._health_pool.waitForDone(3000), "a check never finished"
    qtbot.wait(50)


def test_only_a_running_project_with_its_check_on_is_asked(
    qtbot, controllers, fake_ask
) -> None:
    """INV-5 of LWSM-1034. `b` runs with its check off; `c` has it on and is
    stopped; `d` has it on, runs, and asks for its own page."""
    controller = polled(
        qtbot,
        controllers,
        [
            checked("a", 5005),
            record("b", 5006),
            checked("c", 5007),
            checked("d", 5008, health_path="/health"),
        ],
        5005,
        5006,
        5008,
    )

    ask_and_settle(qtbot, controller)

    assert sorted(fake_ask.calls) == [(5005, "/"), (5008, "/health")]


@pytest.mark.parametrize("status", list(ProjectStatus))
def test_only_the_derived_running_state_is_asked(
    qtbot, controllers, fake_ask, status
) -> None:
    """INV-5 of LWSM-1034, over every state: `running (wrong port)` is not on
    the port asked about, and `running (foreign)` is not this app's to vouch
    for (§ 3)."""
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    controller._statuses[Path("/srv/a")] = status

    ask_and_settle(qtbot, controller)

    assert bool(fake_ask.calls) is (status is ProjectStatus.RUNNING)


def test_a_running_project_under_a_stopping_overlay_is_still_asked(
    qtbot, controllers, fake_ask
) -> None:
    """INV-5 of LWSM-1034: the ask reads the DERIVED status, not `_status_of`."""
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    controller._set_overlay(Path("/srv/a"), ProjectStatus.STOPPING)

    ask_and_settle(qtbot, controller)

    assert fake_ask.calls == [(5005, "/")]


def test_a_project_still_waiting_is_not_asked_again(
    qtbot, controllers, fake_ask
) -> None:
    """INV-5 of LWSM-1034: skipped, not queued, while its last call is out."""
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    fake_ask.gate = threading.Event()

    controller.check_health_once()
    assert fake_ask.started.wait(3), "the first check never started"
    controller.check_health_once()
    fake_ask.gate.set()
    assert controller._health_pool.waitForDone(3000)
    qtbot.wait(50)

    assert fake_ask.calls == [(5005, "/")]
    assert controller.rows()[0].health == controller_module.HealthAnswer(200)


@pytest.mark.parametrize(
    "change",
    [
        {"health_path": "/other"},
        {"port_override": 8080},
        {"health_check": False},
    ],
)
def test_an_answer_for_an_old_port_or_page_is_not_shown(
    qtbot, controllers, fake_ask, change
) -> None:
    """INV-6 of LWSM-1034: the record changed while its check was out."""
    controller = polled(qtbot, controllers, [checked("a")], 5005, 8080)
    fake_ask.gate = threading.Event()
    controller.check_health_once()
    assert fake_ask.started.wait(3)

    controller.set_records([replace(controller.records()[0], **change)])
    # On its new port it runs too, so only the port tells the answer is old.
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.RUNNING
    fake_ask.gate.set()
    assert controller._health_pool.waitForDone(3000)
    qtbot.wait(50)

    assert controller.rows()[0].health is None
    assert controller._health == {}


def test_an_answer_is_dropped_once_a_poll_says_the_project_stopped(
    qtbot, controllers, fake_ask
) -> None:
    """INV-6 of LWSM-1034."""
    probe = FakeProbe(5005)
    controller = build(controllers, [checked("a")], probe)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    ask_and_settle(qtbot, controller)
    assert controller.rows()[0].health == controller_module.HealthAnswer(200)

    probe.listening.clear()
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    assert controller.rows()[0].status is ProjectStatus.STOPPED
    assert controller.rows()[0].health is None
    assert controller._health == {}


def test_an_answer_is_hidden_under_an_overlay_and_shown_after_it(
    qtbot, controllers, fake_ask
) -> None:
    """INV-6 of LWSM-1034: `rows` reads `_status_of`, so a `stopping` row shows
    no health line, and the same stored answer shows again once it clears."""
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    ask_and_settle(qtbot, controller)
    path = Path("/srv/a")

    controller._set_overlay(path, ProjectStatus.STOPPING)
    assert controller.rows()[0].health is None

    controller._clear_overlay(path)
    assert controller.rows()[0].health == controller_module.HealthAnswer(200)


def test_no_answer_is_delivered_after_stop(qtbot, controllers, fake_ask) -> None:
    """INV-7 of LWSM-1034, LWSM-1005 INV-16's shape: the call COMPLETES before
    stop(), so its emission is already posted when stop() returns."""
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    emissions: list[int] = []
    controller.projects_changed.connect(lambda: emissions.append(1))

    controller.check_health_once()
    assert fake_ask.returned.wait(3), "the check never ran"
    time.sleep(0.05)
    controller.stop()
    qtbot.wait(200)

    assert emissions == [], "an answer arrived after stop() returned"
    assert controller._health == {}


def test_stop_is_bounded_when_a_health_check_never_returns(
    qtbot, controllers, fake_ask, monkeypatch
) -> None:
    """INV-7 of LWSM-1034: the health pool's wait is bounded like the others."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    gate = threading.Event()
    fake_ask.gate = gate
    controller.check_health_once()
    assert fake_ask.started.wait(3)

    try:
        with waits_recorded(controller._health_pool) as given:
            controller.stop()
        assert given == [controller_module.STOP_WAIT_MS]
        assert not fake_ask.returned.is_set(), "stop() waited for the worker after all"
    finally:
        gate.set()
        controller_module.wait_for_abandoned_pools(2000)


def test_stop_is_bounded_when_a_systemctl_verb_never_returns(
    qtbot, controllers, monkeypatch
) -> None:
    """INV-16 of LWSM-1005, the service pool's wait (LWSM-1398). `stop()` waits
    on that pool too, and a `systemctl` verb can wait out a unit's whole
    `TimeoutStopSec`, so a quit must not wait with it."""
    from lwsm.service import UnitOutcome

    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    gate = threading.Event()
    entered = threading.Event()
    left = threading.Event()

    def hanging_drive(verb: str, unit: str, **kwargs: object) -> UnitOutcome:
        entered.set()
        gate.wait(5)
        left.set()
        return UnitOutcome(ok=True, verb=verb, unit=unit, reason="")

    adopted(monkeypatch, hanging_drive, "ants-stats.service")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    controller.restart_project(Path("/srv/a"))
    assert entered.wait(3)

    try:
        with waits_recorded(controller._service_pool) as given:
            controller.stop()
        assert given == [controller_module.STOP_WAIT_MS]
        assert not left.is_set(), "stop() waited for the worker after all"
    finally:
        gate.set()
        controller_module.wait_for_abandoned_pools(2000)


@pytest.mark.integration
def test_the_process_exits_promptly_when_a_health_check_hangs(tmp_path) -> None:
    """INV-7 of LWSM-1034, measured on the PROCESS for LWSM-1100's reason: a
    `stop()` that never waited on the health pool still returns at once, and the
    hang moves to `~QThreadPool` at exit. Only the process shows it."""
    script = tmp_path / "hang_a_health_check.py"
    script.write_text(
        textwrap.dedent(
            """
            import os, sys, threading, time
            os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
            from pathlib import Path
            from PySide6.QtCore import QCoreApplication
            from lwsm import controller as cm
            from lwsm.controller import ProjectController, ProjectStatus
            from lwsm.ports import PortSnapshot
            from lwsm.registry import ProjectRecord

            cm.STOP_WAIT_MS = 100

            asked = threading.Event()

            def hanging_ask(port, path, **kwargs):
                asked.set()
                time.sleep(30)
                return 200

            cm.health.ask = hanging_ask

            class IdleProbe:
                def snapshot(self, sockets=()):
                    return PortSnapshot(frozenset())

            app = QCoreApplication([])
            record = ProjectRecord(
                path=Path("/srv/a"), name="a", port=5005, health_check=True
            )
            controller = ProjectController([record], IdleProbe())
            controller._statuses[record.path] = ProjectStatus.RUNNING
            controller.check_health_once()
            assert asked.wait(20), "no health check was begun"
            controller.stop()        # bounded at 100 ms, abandons the pool
            cm.exit_without_waiting_for_abandoned_pools(0)
            sys.exit(0)              # only reached when nothing was abandoned
            """
        )
    )

    started = time.perf_counter()
    proc = subprocess.run(
        [sys.executable, str(script)],
        capture_output=True,
        text=True,
        timeout=90,
        env=importing_this_tree(),
    )
    elapsed = time.perf_counter() - started

    assert proc.returncode == 0, proc.stderr
    assert elapsed < 10.0, (
        f"the process took {elapsed:.2f}s to exit behind a hung health check"
    )


def test_a_defect_inside_ask_leaves_the_project_checkable(
    qtbot, controllers, fake_ask
) -> None:
    """INV-8 of LWSM-1034: an exception escaping `run()` would be swallowed by
    PySide6 and leave the in-flight mark set, so the project is never asked
    again."""
    controller = polled(qtbot, controllers, [checked("a")], 5005)
    fake_ask.raise_first = True

    ask_and_settle(qtbot, controller)
    assert controller.rows()[0].health is None
    ask_and_settle(qtbot, controller)

    assert len(fake_ask.calls) == 2, "the second tick did not ask"
    assert controller.rows()[0].health == controller_module.HealthAnswer(200)


class _HeldBy:
    """A probe whose one port is held by `pid`, a process that really runs: its
    start time is half of what tells one server from the next."""

    def __init__(self, port: int, pid: int | None) -> None:
        self.port = port
        self.pid = pid

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        held = {} if self.pid is None else {self.port: self.pid}
        return PortSnapshot(frozenset({self.port}), held)


def https_project(qtbot, controllers, monkeypatch, port: int, pid: int | None):
    """A project with its check on, reading `running`, whoever holds its port."""
    monkeypatch.setattr(
        ProjectController,
        "_classify",
        lambda self, *args, **kwargs: ProjectStatus.RUNNING,
    )
    probe = _HeldBy(port, pid)
    controller = build(controllers, [checked("a", port)], probe)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return controller, probe


@pytest.mark.integration
def test_a_server_that_speaks_only_https_is_asked_over_https(
    qtbot, controllers, monkeypatch, asks_the_server, tls_server
) -> None:
    """LWSM-1632: the check read `no response`. The server's kind is remembered,
    so its log gains one plain request and not one at every check."""
    controller, _ = https_project(
        qtbot, controllers, monkeypatch, tls_server.port, os.getpid()
    )
    ask_and_settle(qtbot, controller)
    ask_and_settle(qtbot, controller)

    assert controller.rows()[0].health == controller_module.HealthAnswer(200)
    assert tls_server.pages == ["/", "/"]
    assert tls_server.plain == 1


@pytest.mark.integration
def test_another_server_on_the_port_is_asked_again(
    qtbot, controllers, monkeypatch, asks_the_server, tls_server
) -> None:
    """LWSM-1632: what one server spoke says nothing about the next."""
    controller, probe = https_project(
        qtbot, controllers, monkeypatch, tls_server.port, os.getpid()
    )
    path = Path("/srv/a")
    ask_and_settle(qtbot, controller)
    assert controller.known_https(path, tls_server.port) is True
    assert controller.known_https(path, tls_server.port + 1) is None

    probe.pid = os.getppid()
    controller.poll_once()
    qtbot.waitUntil(lambda: controller.rows()[0].holder_pid == probe.pid)

    assert controller.known_https(path, tls_server.port) is None
    ask_and_settle(qtbot, controller)
    assert tls_server.plain == 2


@pytest.mark.integration
def test_a_server_that_cannot_be_named_is_not_remembered(
    qtbot, controllers, monkeypatch, asks_the_server, tls_server
) -> None:
    """LWSM-1632: nothing would show that another had taken its place."""
    controller, _ = https_project(
        qtbot, controllers, monkeypatch, tls_server.port, None
    )
    ask_and_settle(qtbot, controller)

    assert controller.rows()[0].health == controller_module.HealthAnswer(200)
    assert controller.known_https(Path("/srv/a"), tls_server.port) is None


@pytest.mark.integration
@pytest.mark.parametrize("tls_server", ["400"], indirect=True)
def test_a_server_that_gave_no_clear_answer_is_asked_again(
    qtbot, controllers, monkeypatch, asks_the_server, tls_server
) -> None:
    """LWSM-1632: a server busy at the first Open was remembered as http, and
    every later Open showed its 400 page."""
    tls_server.stalls = 1
    port, path = tls_server.port, Path("/srv/a")
    controller, _ = https_project(qtbot, controllers, monkeypatch, port, os.getpid())

    with qtbot.waitSignal(controller.scheme_found, timeout=5000):
        controller.ask_https(path, port)
    assert controller.known_https(path, port) is None

    with qtbot.waitSignal(controller.scheme_found, timeout=5000):
        controller.ask_https(path, port)
    assert controller.known_https(path, port) is True


def test_a_defect_while_asking_for_https_still_answers_open(
    qtbot, controllers, monkeypatch, asks_the_server
) -> None:
    """LWSM-1632: Open is waiting, and PySide6 swallows what escapes `run()`."""

    def broken(port: int) -> bool:
        raise RuntimeError("a defect inside speaks_https")

    monkeypatch.setattr(controller_module.health, "speaks_https", broken)
    controller = polled(qtbot, controllers, [record("a", 5005)], 5005)

    with qtbot.waitSignal(controller.scheme_found, timeout=3000) as answered:
        controller.ask_https(Path("/srv/a"), 5005)

    assert answered.args == [Path("/srv/a"), 5005, None]


def test_polling_arms_the_health_check_every_ten_seconds(
    qtbot, controllers, fake_ask
) -> None:
    """LWSM-1034 § 4.2: without this the feature asks nothing in the real app."""
    controller = build(controllers, [checked("a")], FakeProbe(5005))
    with qtbot.waitSignal(controller.projects_changed, timeout=5000):
        controller.start_polling()

    assert controller._health_timer.isActive()
    assert controller._health_timer.interval() == 10_000

    controller._health_timer.setInterval(1)
    qtbot.waitUntil(lambda: bool(fake_ask.calls), timeout=5000)


# --- review-code 2026-10-08, lane 02 (LWSM-1408) -------------------------------


class HoldingThenFailingProbe(HoldingProbe):
    """`HoldingProbe` until `failing` is set, then the socket table is gone."""

    failing = False

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        if self.failing:
            raise ProbeError("socket table unavailable")
        return super().snapshot(sockets)


def test_a_service_stop_with_the_table_unreadable_does_not_stay_stopping(
    qtbot, controllers, monkeypatch
) -> None:
    """L02-L1: LWSM-1372's rule reached the managed stop only. A systemd stop
    that worked while no poll can read the port table left `stopping` on the
    row for ever, since only a poll settles it."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "a.service")
    controller = supervised(
        controllers, [unit_record()], FailingProbe(), FakeSupervisor()
    )
    controller.poll_once()
    qtbot.waitUntil(lambda: controller._last_error is not None, timeout=2000)

    with qtbot.waitSignal(controller.action_done, timeout=2000):
        controller.stop_project(Path("/srv/a"))

    assert drive.calls == [("stop", "a.service")]
    assert not controller._overlays
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN


def test_a_disclosed_foreign_stop_during_an_outage_says_the_table_is_unreadable(
    qtbot, controllers, monkeypatch
) -> None:
    """L02-L3: the outage empties `_holders`, so every disclosed holder
    compared unequal and the refusal said the server had changed, which
    nothing observed. It is still refused, for the true reason."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "a.service")
    probe = HoldingThenFailingProbe({4321: 1290})
    controller = supervised(controllers, [unit_record()], probe, FakeSupervisor())
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    probe.failing = True
    controller.poll_once()
    qtbot.waitUntil(lambda: controller._last_error is not None, timeout=2000)
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.stop_project(Path("/srv/a"), disclosed_holder=(1290, None))

    assert drive.calls == []
    assert messages and "cannot be read" in messages[0]
    assert "changed while" not in messages[0]


def test_a_record_whose_port_moved_drops_what_the_old_port_said(
    qtbot, controllers
) -> None:
    """L02-L4: `set_records` kept the status and holder found on the OLD port,
    so a rescan that moved the port showed `running` on evidence nobody had
    checked. Nothing has looked at the new port yet, which is `unknown`."""
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.rows()[0].status is ProjectStatus.RUNNING
    controller._managed.add(Path("/srv/a"))  # as if our child held the old port

    controller.set_records([startable("a", 5005)])

    assert controller.rows()[0].status is ProjectStatus.UNKNOWN
    assert Path("/srv/a") not in controller._holders
    assert Path("/srv/a") not in controller._managed


def test_a_record_whose_port_stayed_keeps_its_status(qtbot, controllers) -> None:
    """L02-L4's other side: `set_records` keeps every status it can (§ O5)."""
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    controller.set_records([startable("a", 4321)])

    assert controller.rows()[0].status is ProjectStatus.RUNNING
    assert controller._holders.get(Path("/srv/a")) == 1290


class _Recorded:
    def __init__(self) -> None:
        self.emitted: list[tuple] = []

    def emit(self, *args) -> None:
        self.emitted.append(args)


class _StubSignals:
    def __init__(self) -> None:
        self.done = _Recorded()
        self.state = _Recorded()


@pytest.mark.parametrize("task", ["service", "unit_state", "tree_stop"])
def test_a_task_that_raises_logs_the_traceback(monkeypatch, caplog, task) -> None:
    """L02-L2: these three caught everything and logged nothing — one did not
    log at all — where every other task handler logs a warning with the
    traceback. The row shows the failure; the log is where its cause lives."""

    def explode(*args, **kwargs):
        raise RuntimeError("kaboom")

    signals = _StubSignals()
    if task == "service":
        monkeypatch.setattr(controller_module, "drive_unit", explode)
        runnable = controller_module._ServiceTask(
            Path("/srv/a"), "stop", "a.service", signals
        )
    elif task == "unit_state":
        monkeypatch.setattr(controller_module, "unit_state", explode)
        runnable = controller_module._UnitStateTask(
            Path("/srv/a"), "a.service", signals
        )
    else:
        monkeypatch.setattr(controller_module, "stop_tree", explode)
        runnable = controller_module._TreeStopTask(Path("/srv/a"), None, signals)

    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        runnable.run()

    warnings = [r for r in caplog.records if r.levelno == logging.WARNING]
    assert warnings and warnings[0].exc_info is not None
    assert signals.done.emitted or signals.state.emitted, "nothing was reported"


# --- LWSM-1041: "what's using this port?" --------------------------------------


def test_the_lookup_says_when_nothing_is_listening(qtbot, controllers) -> None:
    controller = build(controllers, [record("a")], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: os.getpid()}))

    assert controller.port_lookup(8080) == "Nothing is listening on port 8080."


def test_the_lookup_names_the_holder_and_its_project(qtbot, controllers) -> None:
    """The holder of a project's port is named as that project's server.

    This test's own PID, so `describe_holder` reads a real program path."""
    import psutil

    me = os.getpid()
    controller = build(controllers, [record("a")], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: me}))

    answer = controller.port_lookup(5005)

    assert psutil.Process(me).exe() in answer, answer
    assert f"PID {me}" in answer, answer
    assert answer.endswith(", the server of a."), answer


def test_the_lookup_names_a_holder_that_is_no_project(qtbot, controllers) -> None:
    """Any port, not only a project's: the stranger is named, with no project."""
    me = os.getpid()
    controller = build(controllers, [record("a")], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({9000}), {9000: me}))

    answer = controller.port_lookup(9000)

    assert f"PID {me}" in answer, answer
    assert "server of" not in answer, answer


def test_the_lookup_says_when_the_holder_cannot_be_named(qtbot, controllers) -> None:
    """ADR-0004: a holder the kernel will not name is not given an owner."""
    controller = build(controllers, [record("a")], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({5005})))

    answer = controller.port_lookup(5005)

    assert "cannot be inspected" in answer, answer
    assert "server of" not in answer, answer


def test_the_lookup_invents_no_owner_for_a_network_only_listener(
    qtbot, controllers
) -> None:
    """`holders` only covers addresses `localhost` reaches, so a LAN-only
    listener has no holder for a different reason than another user's — and
    calling it another user's would be inventing an owner (design.md)."""
    controller = build(controllers, [record("a")], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {}, local=frozenset()))

    answer = controller.port_lookup(5005)

    assert "another user" not in answer, answer
    assert "other than localhost" in answer, answer


def test_the_lookup_answers_nothing_before_the_first_poll(qtbot, controllers) -> None:
    controller = build(controllers, [record("a")], FakeProbe())

    assert "not been read yet" in controller.port_lookup(5005)


def test_the_lookup_stops_answering_when_the_table_is_lost(qtbot, controllers) -> None:
    """A failed probe drops the snapshot, so the answer is never a stale one."""
    controller = build(controllers, [record("a")], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: os.getpid()}))
    controller._on_probe_error(ProbeError("socket table unavailable"))

    assert controller.port_lookup(5005) == "Port status cannot be read right now."


# --- LWSM-1037: suggesting a free port ------------------------------------------


def test_the_row_carries_the_detected_port_beside_an_override(
    qtbot, controllers
) -> None:
    """LWSM-1288: the row shows the difference for as long as it lasts, so it
    reads the record on every view rather than a rescan's one report."""
    overridden = replace(record("a", 3000), port_override=5999)
    controller = build(controllers, [overridden], FakeProbe())

    (row,) = controller.rows()

    assert row.effective_port == 5999
    assert row.detected_port == 3000


def test_the_suggestion_skips_a_project_that_is_not_running(qtbot, controllers) -> None:
    """The socket table cannot see a project that has not started, so its port
    is taken from the records. Its own port is not offered back."""
    records = [record("a", 3000), record("b", 3001)]
    controller = build(controllers, records, FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset({3002})))

    assert controller.suggested_port(records[0].path) == 3003


def test_the_suggestion_skips_what_an_override_claims(qtbot, controllers) -> None:
    """A project's effective port is what it will ask for, not its declared one."""
    other = replace(record("b", 9000), port_override=3001)
    mine = record("a", 3000)
    controller = build(controllers, [mine, other], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset()))

    assert controller.suggested_port(mine.path) == 3002


def test_the_suggestion_has_a_starting_point_for_a_project_with_no_port(
    qtbot, controllers
) -> None:
    mine = record("a", None)
    controller = build(controllers, [mine], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset()))

    assert controller.suggested_port(mine.path) == 8000


def test_no_suggestion_when_every_port_is_taken(qtbot, controllers) -> None:
    mine = record("a", 3000)
    controller = build(controllers, [mine], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset(range(1024, 65536))))

    assert controller.suggested_port(mine.path) is None


def test_no_suggestion_before_the_first_poll(qtbot, controllers) -> None:
    """§ O5: a port never seen free is not called free."""
    mine = record("a", 3000)
    controller = build(controllers, [mine], FakeProbe())

    assert controller.suggested_port(mine.path) is None


def test_no_suggestion_when_the_table_is_lost(qtbot, controllers) -> None:
    mine = record("a", 3000)
    controller = build(controllers, [mine], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset()))
    controller._on_probe_error(ProbeError("socket table unavailable"))

    assert controller.suggested_port(mine.path) is None


def test_no_suggestion_for_a_project_no_longer_listed(
    qtbot, controllers, tmp_path
) -> None:
    controller = build(controllers, [record("a", 3000)], FakeProbe())
    controller._on_snapshot(PortSnapshot(frozenset()))

    assert controller.suggested_port(tmp_path / "gone") is None


# --- LWSM-1454: three paths an unexpected exception escaped unreported -------


class _BrokenSignal:
    def emit(self, *args: object) -> None:
        raise ValueError("emit failed some other way")


class _BrokenSignals:
    done = _BrokenSignal()
    state = _BrokenSignal()
    stopped = _BrokenSignal()

    def setParent(self, parent: object) -> None:  # `stop()` detaches it
        pass


@pytest.mark.parametrize("task", ["service", "unit state", "tree stop"])
def test_a_worker_whose_emit_fails_otherwise_still_reports_it(
    monkeypatch, caplog, task
) -> None:
    """LWSM-1454 (a). The snapshot, upkeep and health tasks end in a clause
    for anything the emit raises besides `RuntimeError` (LWSM-1251); these
    three did not, so the failure escaped `run()`, which PySide6 swallows.

    Called directly, so an escape raises here. Dies on removing the clause."""
    path = Path("/srv/a")
    monkeypatch.setattr(controller_module, "drive_unit", RecordingDrive())
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "active")
    monkeypatch.setattr(
        controller_module, "stop_tree", lambda tree: controller_module.TreeOutcome()
    )
    signals = _BrokenSignals()
    runnable = {
        "service": lambda: controller_module._ServiceTask(
            path, "stop", "a.service", signals
        ),
        "unit state": lambda: controller_module._UnitStateTask(
            path, "a.service", signals
        ),
        "tree stop": lambda: controller_module._TreeStopTask(path, None, signals),
    }[task]()

    with caplog.at_level("WARNING"):
        runnable.run()

    assert "without reporting" in caplog.text


def test_a_stop_report_whose_emit_fails_otherwise_still_reports_it(
    controllers, caplog
) -> None:
    """LWSM-1454 (a), the fourth site: `_report_stop` runs as a future's
    done-callback, where `concurrent.futures` drops whatever escapes."""
    controller = supervised(controllers, [startable()], FakeProbe(), FakeSupervisor())
    controller._action_signals = _BrokenSignals()
    done: Future = Future()
    done.set_result(StopOutcome(exit_code=0))

    with caplog.at_level("WARNING"):
        controller._report_stop(Path("/srv/a"), done)

    assert "without reporting" in caplog.text


def test_an_upkeep_whose_running_raises_keeps_the_reap() -> None:
    """LWSM-1454 (b). `running()` sat outside every `try` in `_do_upkeep`, so
    a raise after `reap()` released slots replaced the result and lost the
    reap -- after which `exited()` answers False and a `starting` overlay
    never settles (the L6-H1 shape).

    Dies on leaving any `running()` call uncontained."""

    class Raising(FakeSupervisor):
        def reap_exited(self):
            return {Path("/srv/a"): None}

        def rotate_if_needed(self, project):
            return False

        def running(self):
            raise RuntimeError("the registry lock is broken")

    upkeep = controller_module._do_upkeep(Raising(), ())

    assert upkeep.reaped == frozenset({Path("/srv/a")})


def test_a_start_that_raises_something_unexpected_is_reported(
    qtbot, controllers
) -> None:
    """LWSM-1454 (c). `start_project` caught four named exceptions. Anything
    else escaped a slot Qt invoked, which PySide6 swallows, so the user was
    told nothing. Called directly, so an escape raises here."""
    supervisor = FakeSupervisor(refusal=ValueError("an argv the code never met"))
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)

    with qtbot.waitSignal(controller.action_failed, timeout=2000) as caught:
        controller.start_project(Path("/srv/a"))

    assert "an argv the code never met" in caught.args[1]
    assert not controller._overlays


# --- LWSM-1015: where the log panel reads a project's output from --------------


class LoggingSupervisor:
    """Holds a child for the paths it is given, and names a log file for any."""

    def __init__(self, running=()) -> None:
        self._running = {Path(path): object() for path in running}

    def running(self) -> dict:
        return dict(self._running)

    def owns_pid(self, project: Path, pid: int) -> bool:
        return Path(project) in self._running and pid == HOLDER_PID

    def exited(self, project: Path) -> bool:
        return False

    def is_stopping(self, project: Path) -> bool:
        return False

    def log_path_for(self, project: Path, name: str) -> Path:
        return Path("/state/logs") / f"{name}.log"


def logging_controller(controllers, records, probe, running=()) -> ProjectController:
    controller = ProjectController(records, probe, LoggingSupervisor(running))
    controllers.append(controller)
    return controller


def test_a_server_of_ours_is_read_from_its_log_file(qtbot, controllers) -> None:
    """ADR-0003's logs row, process-managed column. Ours even where the
    holder sits in the project's own unit: that unit is the autouse fixture's
    answer for every holder, and the output of THIS server is in the file."""
    controller = logging_controller(
        controllers,
        [replace(record("a"), unit="a.service")],
        FakeProbe(5005),
        running=["/srv/a"],
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.unit is None
    assert source.file == Path("/state/logs/a.log")
    assert source.output_unavailable is False


def test_a_project_run_by_its_own_unit_is_read_from_the_journal(
    qtbot, controllers
) -> None:
    """ADR-0003's logs row, service-managed column (handed over by LWSM-1028):
    the holder is in the project's own unit, and we hold no child."""
    controller = logging_controller(controllers, [record("a")], FakeProbe(5005))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.unit == SERVICE_HOLDER_UNIT
    assert source.file is None


def test_a_stopped_bound_unit_is_still_read_from_the_journal(
    qtbot, controllers
) -> None:
    """Nothing holds the port, so no holder names a unit; the scanner's
    binding still does, and the journal keeps the unit's last run."""
    controller = logging_controller(
        controllers, [replace(record("a"), unit="a.service")], FakeProbe()
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.unit == "a.service"


def test_a_holder_in_someone_elses_unit_is_not_read_from_that_journal(
    qtbot, controllers, monkeypatch
) -> None:
    """Terminals run as user services here: a server started in one sits in
    the terminal's unit, and that journal is not the project's output. It is
    `running (foreign)`, so the source says the output is unavailable."""
    monkeypatch.setattr(
        controller_module, "unit_for_pid", lambda pid: "app-terminal@1.service"
    )
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: False
    )
    controller = logging_controller(controllers, [record("a")], FakeProbe(5005))
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.row(Path("/srv/a")).status is ProjectStatus.RUNNING_FOREIGN

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.unit is None
    assert source.file == Path("/state/logs/a.log")
    assert source.output_unavailable is True


def test_a_foreign_holder_hides_the_bound_units_journal(
    qtbot, controllers, monkeypatch
) -> None:
    """LWSM-1527 (2). A project bound to a unit but now run from a terminal:
    the holder is named and sits in the terminal's unit, so the bound unit's
    journal is a stopped service's, not this server's output. The source says
    the output is unavailable, as the `running (foreign)` row does."""
    monkeypatch.setattr(
        controller_module, "unit_for_pid", lambda pid: "app-terminal@1.service"
    )
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: False
    )
    controller = logging_controller(
        controllers, [replace(record("a"), unit="a.service")], FakeProbe(5005)
    )
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    assert controller.row(Path("/srv/a")).status is ProjectStatus.RUNNING_FOREIGN

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.unit is None
    assert source.output_unavailable is True


def test_a_stopped_project_of_ours_keeps_its_file(qtbot, controllers) -> None:
    """The file outlives the server, which is what makes a crash readable
    afterwards (design.md § Observability)."""
    controller = logging_controller(controllers, [record("a")], FakeProbe())
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    source = controller.log_source(Path("/srv/a"))

    assert source is not None
    assert source.file == Path("/state/logs/a.log")
    assert source.output_unavailable is False


def test_an_unknown_project_has_no_log_source(controllers) -> None:
    controller = logging_controller(controllers, [record("a")], FakeProbe())
    assert controller.log_source(Path("/srv/nobody")) is None


# --- LWSM-1035: restore last session, and stop all ----------------------------


def test_the_first_poll_offers_what_it_does_not_find_running(
    qtbot, controllers
) -> None:
    """Of what the last session left, one answering on its port needs no start,
    and one no longer listed has no row. One with no port can never read
    `stopped`, so it is offered too (LWSM-1675). Once, in list order, and never
    again on later polls."""
    records = [record("a"), record("b", 5006), record("c", None), record("d", 5007)]
    probe = FakeProbe(5006)
    controller = build(controllers, records, probe)
    offers: list[tuple[Path, ...]] = []
    controller.restore_offered.connect(offers.append)
    controller.offer_restore(
        [
            Path("/srv/d"),
            Path("/srv/b"),
            Path("/srv/c"),
            Path("/srv/gone"),
            Path("/srv/a"),
        ]
    )

    drain(qtbot, controller, probe, 2)

    assert offers == [(Path("/srv/a"), Path("/srv/c"), Path("/srv/d"))]


def test_a_project_with_no_port_that_this_app_runs_is_not_offered(
    qtbot, controllers
) -> None:
    supervisor = FakeSupervisor()
    probe = FakeProbe()
    controller = supervised(
        controllers, [startable("a", None), startable("b", None)], probe, supervisor
    )
    supervisor._running[Path("/srv/a")] = object()
    offers: list[object] = []
    controller.restore_offered.connect(offers.append)
    controller.offer_restore([Path("/srv/a"), Path("/srv/b")])

    drain(qtbot, controller, probe, 1)

    assert offers == [(Path("/srv/b"),)]


def test_nothing_is_offered_when_nothing_was_left(qtbot, controllers) -> None:
    probe = FakeProbe()
    controller = build(controllers, [record("a")], probe)
    offers: list[object] = []
    controller.restore_offered.connect(offers.append)
    controller.offer_restore([])

    drain(qtbot, controller, probe, 1)

    assert offers == []


# --- LWSM-1027: start at login, per project -----------------------------------


def at_login(name: str, port: int | None = 5005) -> ProjectRecord:
    return replace(startable(name, port), start_at_login=True)


def test_a_login_launch_starts_only_ticked_projects_the_first_poll_reads_stopped(
    qtbot, controllers
) -> None:
    """Ticked and stopped: started. Ticked but already answering on its port:
    left alone. Not ticked: left alone. Once, by the first poll only."""
    supervisor = FakeSupervisor()
    probe = FakeProbe(5006)
    records = [
        at_login("a"),
        at_login("b", 5006),
        startable("c", 5007),
        at_login("d", 5008),
    ]
    controller = supervised(controllers, records, probe, supervisor)
    controller.request_login_starts()

    drain(qtbot, controller, probe, 2)

    assert [started[0] for started in supervisor.started] == [
        Path("/srv/a"),
        Path("/srv/d"),
    ]


@pytest.mark.parametrize("running", [False, True])
def test_a_login_launch_starts_a_ticked_project_with_no_port(
    qtbot, controllers, running: bool
) -> None:
    """Nothing can say that such a project is stopped, so its row reads `unknown`:
    the box promised a start that never came, and nothing said so.

    Dies on asking for `stopped` alone, and on starting beside a child of ours."""
    supervisor = FakeSupervisor()
    probe = FakeProbe()
    path = Path("/srv/a")
    if running:
        supervisor._running[path] = object()
    controller = supervised(controllers, [at_login("a", None)], probe, supervisor)
    controller.request_login_starts()

    drain(qtbot, controller, probe, 2)

    assert [one[0] for one in supervisor.started] == ([] if running else [path])


def test_a_launch_not_at_login_starts_nothing(qtbot, controllers) -> None:
    supervisor = FakeSupervisor()
    probe = FakeProbe()
    controller = supervised(controllers, [at_login("a")], probe, supervisor)

    drain(qtbot, controller, probe, 2)

    assert supervisor.started == []


def test_a_login_start_never_asks_about_an_unconfirmed_launcher(
    qtbot, controllers
) -> None:
    """Nobody is there to answer at login: the row says why, the missed
    project is named once, and nothing is confirmed on the user's behalf."""
    refusal = LauncherUntrusted(Path("/srv/a/start.sh"), ("./start.sh",), "abc123")
    supervisor = FakeSupervisor(refusal=refusal)
    probe = FakeProbe()
    controller = supervised(controllers, [at_login("a")], probe, supervisor)
    asked: list[object] = []
    controller.confirmation_required.connect(lambda p, r: asked.append(p))
    failures: list[tuple[Path, str]] = []
    controller.action_failed.connect(lambda path, text: failures.append((path, text)))
    missed: list[object] = []
    controller.login_start_missed.connect(missed.append)
    controller.request_login_starts()

    drain(qtbot, controller, probe, 2)

    assert asked == []
    assert supervisor.trust.confirmed == []
    assert [path for path, _text in failures] == [Path("/srv/a")]
    assert "press Start" in failures[0][1]
    assert missed == [("a",)]
    assert controller.login_missed == ("a",), "kept for a tray that comes later"


def test_a_login_start_is_not_also_offered_for_restore(qtbot, controllers) -> None:
    """What a login launch tried is not asked about a second time; the rest of
    what the last session left still is."""
    supervisor = FakeSupervisor()
    probe = FakeProbe()
    controller = supervised(
        controllers, [at_login("a"), startable("b", 5006)], probe, supervisor
    )
    offers: list[object] = []
    controller.restore_offered.connect(offers.append)
    controller.offer_restore([Path("/srv/a"), Path("/srv/b")])
    controller.request_login_starts()

    drain(qtbot, controller, probe, 1)

    assert offers == [(Path("/srv/b"),)]


@pytest.mark.parametrize(
    ("refusal", "expected"),
    [
        (None, None),
        (LauncherUntrusted(Path("/srv/a/start.sh"), ("./start.sh",), "f"), "refusal"),
        (LauncherRefused("start.sh is unreadable"), "start.sh is unreadable"),
    ],
)
def test_launcher_check_says_what_ticking_must_settle(
    controllers, refusal, expected
) -> None:
    supervisor = FakeSupervisor()
    supervisor.launcher_refusal = refusal
    controller = supervised(controllers, [startable("a")], FakeProbe(), supervisor)

    answer = controller.launcher_check(Path("/srv/a"))

    if expected == "refusal":
        assert answer is refusal
    elif expected is None:
        assert answer is None
    else:
        assert isinstance(answer, str) and expected in answer


def test_launcher_check_refuses_a_port_another_project_claims(controllers) -> None:
    """A tick must not promise a start every login would refuse (ADR-0005)."""
    controller = supervised(
        controllers, [startable("a"), startable("b")], FakeProbe(), FakeSupervisor()
    )

    answer = controller.launcher_check(Path("/srv/b"))

    assert isinstance(answer, str) and "claimed by a" in answer


def test_launcher_check_reports_an_unexpected_error_instead_of_raising(
    controllers,
) -> None:
    supervisor = FakeSupervisor()
    supervisor.launcher_refusal = RuntimeError("boom")
    controller = supervised(controllers, [startable("a")], FakeProbe(), supervisor)

    answer = controller.launcher_check(Path("/srv/a"))

    assert isinstance(answer, str) and "boom" in answer


def test_launcher_check_refuses_a_project_with_no_launcher(controllers) -> None:
    record_ = replace(startable("a"), argv=())
    controller = supervised(controllers, [record_], FakeProbe(), FakeSupervisor())

    answer = controller.launcher_check(Path("/srv/a"))

    assert isinstance(answer, str) and "Rescan" in answer


def test_stop_all_stops_what_the_app_runs_and_leaves_the_rest(
    qtbot, controllers, monkeypatch
) -> None:
    """A server this app started is stopped; one it did not start is named
    as left running and is not touched, by the split or by `stop_all`."""
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda unit, project: False
    )
    supervisor = FakeSupervisor()
    probe = FakeProbe(5005, 5006)
    controller = supervised(
        controllers, [startable("a"), startable("b", 5006)], probe, supervisor
    )
    controller.start_project(Path("/srv/a"))
    supervisor.child_pids[Path("/srv/a")] = HOLDER_PID
    drain(qtbot, controller, probe, 1)

    ours, left = controller.stop_all_split()
    assert [row.name for row in ours] == ["a"]
    assert [row.name for row in left] == ["b"]
    assert left[0].status is ProjectStatus.RUNNING_FOREIGN

    messages = told(controller)
    # `b` last, so a stop attempted on it would hold the one overlay slot.
    controller.stop_all([Path("/srv/a"), Path("/srv/b")])

    assert supervisor.stopped == [Path("/srv/a")]
    assert controller.row(Path("/srv/b")).status is ProjectStatus.RUNNING_FOREIGN
    assert len(messages) == 1 and "b was not stopped" in messages[0]


# --- LWSM-1556: each running row carries its server's CPU and memory ----------


class FakeSampler:
    """Answers with set figures, and records the thread it was asked on."""

    def __init__(self, figures: dict[int, Usage]) -> None:
        self.figures = figures
        self.threads: list[int] = []
        self.fail = False

    def sample(self, roots):
        self.threads.append(threading.get_ident())
        if self.fail:
            raise OSError("no /proc")
        return {pid: self.figures[pid] for pid in roots if pid in self.figures}


def build_sampled(controllers, records, probe, sampler) -> ProjectController:
    controller = ProjectController(records, probe, usage_sampler=sampler)
    controllers.append(controller)
    return controller


def test_a_running_row_carries_its_servers_usage(qtbot, controllers) -> None:
    """Sampled on the poll's pool thread, like every other `/proc` read in a
    tick (LWSM-1401)."""
    figure = Usage(cpu_percent=3.0, rss_bytes=142_000_000)
    sampler = FakeSampler({HOLDER_PID: figure})
    controller = build_sampled(controllers, [record("a")], FakeProbe(5005), sampler)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    (row,) = controller.rows()
    assert row.status is ProjectStatus.RUNNING
    assert row.usage == figure
    assert sampler.threads
    assert threading.get_ident() not in sampler.threads


def test_a_row_not_running_shows_no_usage(qtbot, controllers, monkeypatch) -> None:
    """A `port blocked` row names a holder, but it is not this project's
    server, so its figure would describe a stranger."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    sampler = FakeSampler({HOLDER_PID: Usage(cpu_percent=3.0, rss_bytes=1)})
    controller = build_sampled(controllers, [record("a")], FakeProbe(5005), sampler)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    (row,) = controller.rows()
    assert row.status is ProjectStatus.PORT_BLOCKED
    assert row.holder_pid == HOLDER_PID
    assert row.usage is None


def test_a_changed_figure_alone_is_rendered(qtbot, controllers) -> None:
    """The window renders on `projects_changed` alone, so a figure that moves
    while every status stands still must emit, and one that does not, not."""
    sampler = FakeSampler({HOLDER_PID: Usage(cpu_percent=3.0, rss_bytes=1)})
    controller = build_sampled(controllers, [record("a")], FakeProbe(5005), sampler)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    sampler.figures[HOLDER_PID] = Usage(cpu_percent=90.0, rss_bytes=1)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    with qtbot.assertNotEmitted(controller.projects_changed, wait=300):
        controller.poll_once()


def test_a_failing_sampler_costs_only_the_figure(qtbot, controllers) -> None:
    sampler = FakeSampler({HOLDER_PID: Usage(cpu_percent=3.0, rss_bytes=1)})
    sampler.fail = True
    controller = build_sampled(controllers, [record("a")], FakeProbe(5005), sampler)

    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()

    (row,) = controller.rows()
    assert row.status is ProjectStatus.RUNNING
    assert row.usage is None


# --- LWSM-1029: custom commands -------------------------------------------------


def _with_command(name: str = "a") -> ProjectRecord:
    action = canonical_json(
        {"label": "Refresh", "kind": "run_command", "argv": ["python3", "refresh.py"]}
    )
    return replace(startable(name), actions=(action,))


def _confirmed(supervisor: FakeSupervisor, record: ProjectRecord) -> None:
    supervisor.trust.confirm_command(
        record.path.resolve(),
        command_fingerprint(record.path.resolve(), ("python3", "refresh.py")),
    )


def test_a_second_command_is_refused_until_the_first_ends(qtbot, controllers) -> None:
    """INV-8 of LWSM-1029."""
    supervisor = FakeSupervisor()
    record = _with_command()
    _confirmed(supervisor, record)
    controller = supervised(controllers, [record], FakeProbe(), supervisor)

    assert controller.run_action(record.path, 0)
    assert controller.row(record.path).action_running
    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        assert not controller.run_action(record.path, 0)
    assert len(supervisor.commands) == 1, "two commands of one project ran at once"

    on_done = supervisor.commands[0][3]
    with qtbot.waitSignal(controller.command_finished, timeout=2000) as finished:
        threading.Thread(target=on_done, args=(ActionOutcome(0),)).start()
    assert finished.args[1] == "Refresh"
    assert not controller.row(record.path).action_running

    assert controller.run_action(record.path, 0), (
        "still blocked after the command ended"
    )
    assert len(supervisor.commands) == 2


def test_an_unconfirmed_command_asks_and_starts_nothing(qtbot, controllers) -> None:
    """INV-9's controller half: the question, never the run."""
    supervisor = FakeSupervisor()
    record = _with_command()
    controller = supervised(controllers, [record], FakeProbe(), supervisor)

    with qtbot.waitSignal(
        controller.command_confirmation_required, timeout=2000
    ) as asked:
        assert not controller.run_action(record.path, 0)

    assert supervisor.commands == []
    path, index, fingerprint = asked.args
    assert (path, index) == (record.path, 0)
    controller.confirm_command(path, fingerprint)
    assert controller.run_action(record.path, 0)


def test_a_command_index_that_is_not_a_command_is_refused(qtbot, controllers) -> None:
    supervisor = FakeSupervisor()
    record = replace(startable(), actions=("not json",))
    controller = supervised(controllers, [record], FakeProbe(), supervisor)

    with qtbot.waitSignal(controller.action_failed, timeout=2000):
        assert not controller.run_action(record.path, 0)
    assert supervisor.commands == []


def test_the_row_carries_the_stored_actions(qtbot, controllers) -> None:
    """§ 4.5: `RowView.actions` is the record's stored strings."""
    record = _with_command()
    controller = supervised(controllers, [record], FakeProbe(), FakeSupervisor())

    assert controller.row(record.path).actions == record.actions


# --- LWSM-1403: a start of ours teaches the project its usual time ------------

PROJECT_A = Path("/srv/a")


def _comes_up(controller, now: list[float], seconds: float) -> None:
    """Start the project, let `seconds` pass, and poll it up by our child."""
    controller.start_project(PROJECT_A)
    now[0] += seconds
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: HOLDER_PID}))
    assert controller.rows()[0].status is ProjectStatus.RUNNING


def test_a_start_of_ours_teaches_its_usual_time(controllers, monkeypatch) -> None:
    """INV-4. The first start stores what it measured; the next stores the
    mean of the two, rounded up. Dies on keeping only the latest measurement
    (the second reads 61), and on measuring from the poll rather than from
    the row's own start."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    now = [1000.0]
    supervisor = FakeSupervisor()
    supervisor.child_pids[PROJECT_A] = HOLDER_PID
    controller = clocked(controllers, [startable()], FakeProbe(), supervisor, now)

    _comes_up(controller, now, 40)
    assert controller.records()[0].usual_start_seconds == 40

    supervisor._running.pop(PROJECT_A)
    controller._on_snapshot(PortSnapshot(frozenset()))
    _comes_up(controller, now, 61)

    assert controller.records()[0].usual_start_seconds == 51
    assert controller.rows()[0].usual_start_seconds == 51
    assert drive.calls == [], "both starts were our own child's"


@pytest.mark.parametrize(
    ("change", "learned"),
    [
        ({"launcher_override": "npm run dev"}, None),
        ({"argv": ("./serve.sh",)}, None),
        ({"unit": "a.service"}, None),
        ({"notes": "Site"}, 40),
    ],
    ids=[
        "the user's command",
        "a rescan's command",
        "a rescan's unit",
        "another field",
    ],
)
def test_a_start_whose_command_changed_meanwhile_teaches_nothing(
    controllers, monkeypatch, change, learned
) -> None:
    """LWSM-1635: the old command's time was saved against the new command."""
    adopted(monkeypatch, RecordingDrive(), None)
    now = [1000.0]
    supervisor = FakeSupervisor()
    supervisor.child_pids[PROJECT_A] = HOLDER_PID
    controller = clocked(controllers, [startable()], FakeProbe(), supervisor, now)
    controller.start_project(PROJECT_A)
    now[0] += 40
    controller.set_records([replace(r, **change) for r in controller.records()])

    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: HOLDER_PID}))

    assert controller.rows()[0].status is ProjectStatus.RUNNING
    assert controller.records()[0].usual_start_seconds == learned


@pytest.mark.parametrize(
    "case",
    [
        "failed",
        "running (foreign)",
        "adopted at launch",
        "unit restart",
        "past an hour",
    ],
)
def test_only_a_start_of_ours_that_comes_up_is_measured(
    qtbot, controllers, monkeypatch, case
) -> None:
    """INV-5. Each case leaves the row's `starting` with time on the clock,
    so a controller that measured every exit from `starting`, or any of
    `RUNNING_STATES`, would move the stored 40. `running (foreign)` is in
    `RUNNING_STATES` and is not `RUNNING`, which is what isolates the second."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "project-a.service" if case == "unit restart" else None)
    now = [1000.0]
    supervisor = FakeSupervisor()
    supervisor.child_pids[PROJECT_A] = HOLDER_PID
    learned = replace(startable(), usual_start_seconds=40)
    held = PortSnapshot(frozenset({5005}), {5005: HOLDER_PID})

    if case == "adopted at launch":
        # `supervisor.adopt()` took a live child back: no overlay of ours.
        supervisor._running[PROJECT_A] = object()
        controller = clocked(controllers, [learned], FakeProbe(), supervisor, now)
        controller._on_snapshot(PortSnapshot(frozenset()))
        assert controller.rows()[0].starting_for == 0
        now[0] += 20
        controller._on_snapshot(held)
        expected = ProjectStatus.RUNNING
    elif case == "unit restart":
        stranger = PortSnapshot(frozenset({5005}), {5005: STRANGER_PID})
        controller = clocked(controllers, [learned], FakeProbe(), supervisor, now)
        controller._on_snapshot(stranger)
        assert controller.rows()[0].status is ProjectStatus.RUNNING
        with qtbot.waitSignal(controller.action_done, timeout=2000):
            controller.restart_project(PROJECT_A)
        assert drive.calls == [("restart", "project-a.service")]
        now[0] += 20
        controller._on_snapshot(stranger)
        expected = ProjectStatus.RUNNING
    else:
        controller = clocked(controllers, [learned], FakeProbe(), supervisor, now)
        controller.start_project(PROJECT_A)
        now[0] += 3601 if case == "past an hour" else 20
        if case == "failed":
            supervisor._running.pop(PROJECT_A)
            controller._reaped.add(PROJECT_A)
            controller._on_snapshot(PortSnapshot(frozenset()))
            expected = ProjectStatus.FAILED
        elif case == "running (foreign)":
            controller._on_snapshot(
                PortSnapshot(frozenset({5005}), {5005: STRANGER_PID})
            )
            expected = ProjectStatus.RUNNING_FOREIGN
        else:
            controller._on_snapshot(held)
            expected = ProjectStatus.RUNNING

    row = controller.rows()[0]
    assert row.status is expected
    assert row.starting_for is None, "the row must have left `starting`"
    assert controller.records()[0].usual_start_seconds == 40


# --- LWSM-1314: a start runs the command the user chose -----------------------


def test_a_start_runs_the_users_command_in_place_of_the_detected_one(
    qtbot, controllers
) -> None:
    supervisor = FakeSupervisor()
    chosen = replace(startable(), launcher_override='python3 -m http.server "8 0"')
    controller = supervised(controllers, [chosen], FakeProbe(), supervisor)

    assert controller.start_project(Path("/srv/a"))

    assert supervisor.started == [
        (Path("/srv/a"), ("python3", "-m", "http.server", "8 0"), 5005)
    ]


def test_a_start_command_that_cannot_be_split_refuses_and_names_the_project(
    qtbot, controllers
) -> None:
    """Never a silent fall-back to the detected launcher, which the user
    replaced; the login check refuses it the same way."""
    supervisor = FakeSupervisor()
    broken = replace(startable(), launcher_override='run "oops')
    controller = supervised(controllers, [broken], FakeProbe(), supervisor)
    failures: list[str] = []
    controller.action_failed.connect(lambda _path, text: failures.append(text))

    assert not controller.start_project(Path("/srv/a"))

    assert supervisor.started == []
    assert len(failures) == 1
    assert failures[0].startswith("a was not started: its start command")
    assert "cannot be read" in failures[0]
    assert "Start command…" in failures[0]
    assert controller.rows()[0].status is not ProjectStatus.STARTING
    assert controller.launcher_check(Path("/srv/a")) == failures[0]


def test_a_users_command_starts_a_project_with_no_detected_launcher(
    qtbot, controllers
) -> None:
    supervisor = FakeSupervisor()
    bare = ProjectRecord(
        path=Path("/srv/a"), name="a", port=5005, launcher_override="./go.sh"
    )
    controller = supervised(controllers, [bare], FakeProbe(), supervisor)

    assert controller.start_project(Path("/srv/a"))
    assert supervisor.started[0][1] == ("./go.sh",)


@pytest.mark.parametrize(
    ("record_with", "chosen"),
    [({}, False), ({"confirmed_port": 5006}, False), ({"port_override": 5999}, True)],
    ids=["detected", "observed", "override"],
)
def test_only_an_override_is_started_as_a_port_the_user_chose(
    qtbot, controllers, record_with, chosen
) -> None:
    """LWSM-1629: a detected or observed port may be a wrong guess, and passed
    as an argument it would move a server that works. A restart goes the same
    way as a start."""
    supervisor = FakeSupervisor()
    record = replace(startable(), **record_with)
    controller = supervised(controllers, [record], FakeProbe(), supervisor)

    assert controller.start_project(record.path)
    controller.restart_project(record.path)
    supervisor.futures[-1].set_result(StopOutcome(exit_code=0))
    qtbot.waitUntil(lambda: len(supervisor.started) == 2)

    assert supervisor.ports_chosen == [chosen, chosen]


def test_the_login_check_vets_the_users_command(qtbot, controllers) -> None:
    """Ticking start-at-login asks about the command a login start will run."""

    class CheckingSupervisor(FakeSupervisor):
        def __init__(self) -> None:
            super().__init__()
            self.checked: list[tuple[str, ...]] = []

        def check_launcher(self, resolved_project, argv, chosen_port=None):
            self.checked.append(tuple(argv))

    supervisor = CheckingSupervisor()
    chosen = replace(startable(), launcher_override="node app.js")
    controller = supervised(controllers, [chosen], FakeProbe(), supervisor)

    assert controller.launcher_check(Path("/srv/a")) is None
    assert supervisor.checked == [("node", "app.js")]


@pytest.mark.parametrize(
    ("changes", "asked"),
    [
        ({"port_override": 8123}, 8123),
        ({}, None),
        ({"port_override": 8123, "socket_path": "/run/a.sock"}, None),
    ],
    ids=["override", "detected", "socket"],
)
def test_ticking_vets_the_port_a_start_would_ask_for(
    controllers, changes, asked
) -> None:
    """LWSM-1628 § 4.1: the login question and a Start's name one port."""
    supervisor = FakeSupervisor()
    chosen = replace(startable("a"), **changes)
    controller = supervised(controllers, [chosen], FakeProbe(), supervisor)

    assert controller.launcher_check(Path("/srv/a")) is None
    assert supervisor.vetted_ports == [asked]
    assert controller.start_project(Path("/srv/a"))
    assert supervisor.ports_chosen == [asked is not None]


def test_a_new_start_command_is_asked_about_though_the_detected_one_is_trusted(
    qtbot, controllers, tmp_path
) -> None:
    """A real `Supervisor` and trust store: the yes given to `./start.sh`
    does not cover the user's command, so the first Start asks about exactly
    that argv and spawns nothing."""
    project = tmp_path / "site"
    project.mkdir()
    launcher = project / "start.sh"
    launcher.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    launcher.chmod(0o700)
    (project / "serve.py").write_text("print('hi')\n", encoding="utf-8")
    supervisor = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    chosen = ProjectRecord(
        path=project,
        name="site",
        argv=("./start.sh",),
        launcher_override="python3 serve.py",
    )
    controller = supervised(controllers, [chosen], FakeProbe(), supervisor)
    asked: list[LauncherUntrusted] = []
    controller.confirmation_required.connect(lambda _p, refusal: asked.append(refusal))
    failures: list[str] = []
    controller.action_failed.connect(lambda _p, text: failures.append(text))
    try:
        assert not controller.start_project(project)
        assert failures == []

        assert [refusal.argv for refusal in asked] == [("python3", "serve.py")]
        assert not supervisor.running(), "nothing spawned before the yes"
    finally:
        for path in list(supervisor.running()):
            supervisor.stop(path, grace=0.5)
        supervisor.close()


# --- LWSM-1020: a project on a unix socket ------------------------------------

SOCKET = "/run/user/1000/site.sock"
LOOKALIKE = 4301


def on_socket(name: str = "a", port: int | None = 5005, **changes) -> ProjectRecord:
    """A startable project tracked by its socket, its port kept and unused."""
    return replace(startable(name, port), socket_path=SOCKET, **changes)


def reading(
    ports: dict[int, int | None] | None = None,
    held: bool = False,
    holder: int | None = None,
) -> PortSnapshot:
    """A snapshot: who holds each TCP port, and whether SOCKET is held."""
    ports = ports or {}
    return PortSnapshot(
        frozenset(ports),
        {port: pid for port, pid in ports.items() if pid is not None},
        sockets=frozenset({SOCKET} if held or holder is not None else ()),
        socket_holders={} if holder is None else {SOCKET: holder},
    )


class SocketProbe:
    """Answers one snapshot, and records which sockets each call asked for."""

    def __init__(self, snapshot: PortSnapshot) -> None:
        self.answer = snapshot
        self.asked: list[tuple[str, ...]] = []

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.asked.append(tuple(sockets))
        return self.answer


# (what it is, the snapshot, our child live, reaped, plausible, unit, expected).
# Every TCP half would derive some other answer from the port, 5005.
SOCKET_ROWS = [
    (
        "managed: our child holds the socket",
        reading({5005: STRANGER}, holder=OURS),
        True,
        False,
        False,
        None,
        "RUNNING",
    ),
    (
        "managed: our child holds the socket and a TCP port",
        reading({5005: STRANGER, 6006: OURS}, holder=OURS),
        True,
        False,
        False,
        None,
        "RUNNING",
    ),
    (
        "wrong port: our child holds a TCP port alone",
        reading({5005: OURS}),
        True,
        False,
        False,
        None,
        "RUNNING_WRONG_PORT",
    ),
    (
        "starting: our child holds nothing",
        reading({5005: STRANGER}),
        True,
        False,
        False,
        None,
        "STARTING",
    ),
    (
        "foreign: a look-alike holds the socket",
        reading({5005: OURS}, holder=STRANGER),
        False,
        False,
        True,
        None,
        "RUNNING_FOREIGN",
    ),
    (
        "managed: the project's own unit holds the socket",
        reading(holder=STRANGER),
        False,
        False,
        False,
        "p.service",
        "RUNNING",
    ),
    (
        "failed: the socket was taken after the pre-flight",
        reading(holder=STRANGER),
        True,
        False,
        False,
        None,
        "FAILED",
    ),
    (
        "failed: exited on its own",
        reading({5005: STRANGER}),
        False,
        True,
        True,
        None,
        "FAILED",
    ),
    (
        "blocked: an unrelated holder",
        reading(holder=STRANGER),
        False,
        False,
        False,
        None,
        "PORT_BLOCKED",
    ),
    (
        "blocked: a holder nobody can name",
        reading(held=True),
        False,
        False,
        True,
        None,
        "PORT_BLOCKED",
    ),
    (
        "stopped: the socket is free, the port is not",
        reading({5005: STRANGER}),
        False,
        False,
        True,
        None,
        "STOPPED",
    ),
]


def test_the_socket_table_covers_every_derived_state() -> None:
    """INV-6 of LWSM-1020, § T7: the seven states ADR-0004 derives. The others
    are an overlay's or need no snapshot."""
    not_derived = {"UNKNOWN", "STOPPING", "RESTARTING"}
    assert {case[-1] for case in SOCKET_ROWS} == {
        status.name for status in ProjectStatus
    } - not_derived


@pytest.mark.parametrize(
    ("case", "snapshot", "live", "reaped", "plausible", "unit", "expected"),
    SOCKET_ROWS,
    ids=[case[0] for case in SOCKET_ROWS],
)
def test_each_derived_state_has_its_socket_row(
    controllers, monkeypatch, case, snapshot, live, reaped, plausible, unit, expected
) -> None:
    """INV-6 of LWSM-1020: the socket alone decides. Dies on `_classify`
    reading the port."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: plausible)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: unit)
    monkeypatch.setattr(
        controller_module, "unit_belongs_to", lambda u, project: u == "p.service"
    )
    supervisor = FakeSupervisor()
    path = Path("/srv/a")
    if live:
        supervisor._running[path] = object()
    supervisor.child_pids[path] = OURS
    controller = supervised(controllers, [on_socket()], FakeProbe(), supervisor)
    if reaped:
        controller._reaped.add(path)

    controller._on_snapshot(snapshot)

    assert controller.rows()[0].status is ProjectStatus[expected], case


def test_only_the_socket_paths_some_project_has_are_asked_for(
    qtbot, controllers
) -> None:
    """INV-4 of LWSM-1020, the caller's half: none for a user with no such
    project."""
    probe = SocketProbe(reading())
    controller = build(controllers, [record("a"), record("b", 5006)], probe)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    controller.set_records([record("a"), replace(record("b"), socket_path=SOCKET)])
    controller.poll_once()
    qtbot.waitUntil(lambda: len(probe.asked) == 2, timeout=2000)

    assert probe.asked == [(), (SOCKET,)]


@pytest.mark.parametrize(
    ("snapshot", "ours", "expected"),
    [
        (reading({6006: OURS}), True, ProjectStatus.RUNNING_WRONG_PORT),
        (reading({5005: OURS}, holder=OURS), True, ProjectStatus.RUNNING),
        (reading(holder=STRANGER), False, ProjectStatus.RUNNING_FOREIGN),
    ],
    ids=["our child on a port", "our child on both", "a foreign server"],
)
def test_a_socket_project_learns_no_port(
    controllers, monkeypatch, snapshot, ours, expected
) -> None:
    """INV-7 of LWSM-1020: neither a port our child holds nor the one a foreign
    server was seen beside becomes the project's own."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: True)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    supervisor = FakeSupervisor()
    if ours:
        supervisor._running[Path("/srv/a")] = object()
        supervisor.child_pids[Path("/srv/a")] = OURS
    controller = supervised(controllers, [on_socket()], FakeProbe(), supervisor)

    controller._on_snapshot(snapshot)

    row = controller.rows()[0]
    assert row.status is expected
    assert controller.records()[0].confirmed_port is None
    assert row.open_port is None, "Open has no address to give a browser"
    assert row.effective_port is None
    assert row.socket_path == SOCKET


@pytest.mark.parametrize("override", [None, 5999], ids=["detected", "an old override"])
def test_a_socket_project_starts_without_port(controllers, override) -> None:
    """INV-8 of LWSM-1020, the controller's half: no port is handed over, so
    none is passed to the server or checked. An override left from before the
    socket was set asks for nothing, and is not remembered as a start's
    (LWSM-1629)."""
    supervisor = FakeSupervisor()
    project = on_socket(port_override=override)
    controller = supervised(controllers, [project], FakeProbe(5005), supervisor)

    assert controller.start_project(project.path)

    assert supervisor.started == [(project.path, ("./start.sh",), None)]
    assert supervisor.sockets == [SOCKET]
    assert supervisor.ports_chosen == [False]
    assert controller._started_on == {}


@pytest.mark.integration
def test_a_socket_start_is_told_no_port(qtbot, controllers, tmp_path) -> None:
    """INV-8 of LWSM-1020, down to the child. Its old override would be both
    `PORT` and an argument for this launcher, which ignores `PORT`
    (LWSM-1629)."""
    project = tmp_path / "site"
    project.mkdir()
    manage = project / "manage.py"
    manage.write_text(
        "import os, pathlib, sys\n"
        "told = f\"{os.environ.get('PORT')} {sys.argv[1:]}\"\n"
        "pathlib.Path('part').write_text(told)\n"
        "os.replace('part', 'told')\n",
        encoding="utf-8",
    )
    argv = ("python3", "manage.py", "runserver")
    supervisor = Supervisor(probe=SocketProbe(reading()), log_dir=tmp_path / "logs")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    path = project.resolve()
    told = project / "told"

    def start(record: ProjectRecord) -> str:
        controller = supervised(
            controllers, [record], SocketProbe(reading()), supervisor
        )
        assert controller.start_project(path)
        qtbot.waitUntil(told.exists, timeout=10_000)
        supervisor.stop(path)
        text = told.read_text("utf-8")
        told.unlink()
        return text

    on_port = replace(startable("a"), path=path, argv=argv, port_override=5999)
    try:
        assert start(on_port) == "5999 ['runserver', '5999']"
        assert start(replace(on_port, socket_path=SOCKET)) == "None ['runserver']"
    finally:
        supervisor.close()


def test_a_port_project_starts_with_no_socket(controllers) -> None:
    """The other side of the test above."""
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)

    assert controller.start_project(Path("/srv/a"))

    assert supervisor.sockets == [None]


def test_a_held_socket_is_reported_as_a_socket(controllers) -> None:
    """INV-8 of LWSM-1020. `port_taken` offers *Change port…*, which would do
    nothing for this project, so it is not emitted."""
    supervisor = FakeSupervisor(SocketAlreadyBound(SOCKET, None))
    controller = supervised(controllers, [on_socket()], FakeProbe(), supervisor)
    messages: list[str] = []
    taken: list[Path] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))
    controller.port_taken.connect(taken.append)

    assert not controller.start_project(Path("/srv/a"))

    assert messages == [
        f"a: {SOCKET} is in use by a process that cannot be inspected — "
        "free it, or change this project's socket"
    ]
    assert taken == []


def test_a_claimed_socket_refuses_the_later_start(controllers) -> None:
    """INV-14 of LWSM-1020: ADR-0005's claim, read off the socket. The two
    records' ports differ, and the first's is claimed by nobody."""
    first = on_socket("first", 5005, added="2026-01-01T00:00:00Z")
    second = on_socket("second", 5006, added="2026-06-01T00:00:00Z")
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [first, second], FakeProbe(), supervisor)
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    controller.start_project(Path("/srv/second"))

    assert messages == [
        f"second: socket {SOCKET} is claimed by first — change one of their "
        "sockets first"
    ]
    assert not supervisor.started
    assert controller.start_project(Path("/srv/first"))


def test_a_socket_projects_holder_is_its_sockets(controllers, monkeypatch) -> None:
    """INV-16 of LWSM-1020. A foreign Stop signals `_holders`' process, so
    this one read off the port would stop a stranger's server."""
    monkeypatch.setattr(
        controller_module, "looks_like", lambda pid, path: pid == LOOKALIKE
    )
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    controller = supervised(controllers, [on_socket()], FakeProbe(), FakeSupervisor())

    controller._on_snapshot(reading({5005: STRANGER}, holder=LOOKALIKE))
    assert controller._holders[Path("/srv/a")] == LOOKALIKE
    assert controller.rows()[0].status is ProjectStatus.RUNNING_FOREIGN

    controller._on_snapshot(reading({5005: STRANGER}))
    assert controller._holders.get(Path("/srv/a")) is None


def test_a_moved_socket_drops_what_was_read_off_the_old_one(controllers) -> None:
    """Setting or clearing the socket moves the project as a new port does, so
    its row waits for a poll of the new place."""
    controller = supervised(controllers, [on_socket()], FakeProbe(), FakeSupervisor())
    controller._on_snapshot(reading())
    assert controller.rows()[0].status is ProjectStatus.STOPPED

    controller.set_records([on_socket(notes="unrelated")])
    assert controller.rows()[0].status is ProjectStatus.STOPPED
    controller.set_records([startable()])
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN


def test_a_socket_projects_check_asks_its_socket(
    qtbot, controllers, fake_ask, monkeypatch
) -> None:
    """INV-10 of LWSM-1020, the caller's half: the port is never asked."""
    calls: list[tuple[str, str]] = []

    def fake_ask_socket(socket_path: str, page: str, **_kwargs: object) -> int:
        calls.append((socket_path, page))
        return 503

    monkeypatch.setattr(controller_module.health, "ask_socket", fake_ask_socket)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: True)
    project = on_socket(health_check=True, health_path="/up")
    controller = build(controllers, [project], FakeProbe())
    controller._on_snapshot(reading({5005: STRANGER}, holder=STRANGER))

    ask_and_settle(qtbot, controller)

    assert calls == [(SOCKET, "/up")]
    assert fake_ask.calls == []
    assert controller.rows()[0].health == controller_module.HealthAnswer(503)


@pytest.mark.parametrize("live", [False, True], ids=["no child", "our live child"])
def test_a_socket_project_is_unknown_while_no_socket_can_be_read(
    controllers, monkeypatch, live
) -> None:
    """INV-4 of LWSM-1020. Nobody looked, so it is not `stopped`, and a start's
    overlay ends rather than waiting for a state no poll can report. The
    project on a port beside it is read as ever."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, path: True)
    supervisor = FakeSupervisor()
    controller = supervised(
        controllers, [on_socket(), startable("b", 5006)], FakeProbe(), supervisor
    )
    if live:
        assert controller.start_project(Path("/srv/a"))
        supervisor.child_pids[Path("/srv/a")] = OURS
    snapshot = replace(reading({5006: STRANGER, 6006: OURS}), sockets_read=False)

    controller._on_snapshot(snapshot)

    on_a_socket, on_a_port = controller.rows()
    assert on_a_socket.status is ProjectStatus.UNKNOWN
    assert on_a_socket.supervised is live
    assert on_a_port.status is ProjectStatus.RUNNING


def test_a_socket_folder_that_does_not_answer_is_its_own_project_s(controllers) -> None:
    """LWSM-1638. One dead mount made every project on a socket unknown."""
    dead = on_socket()
    other = replace(dead, path=Path("/srv/c"), name="c", socket_path="/run/c.sock")
    controller = supervised(controllers, [dead, other], FakeProbe(), FakeSupervisor())
    assert dead.socket_path is not None

    controller._on_snapshot(
        replace(reading(), sockets_unanswered=frozenset({dead.socket_path}))
    )

    assert [row.status for row in controller.rows()] == [
        ProjectStatus.UNKNOWN,
        ProjectStatus.STOPPED,
    ]


@pytest.mark.parametrize("own", [True, False], ids=["its folder", "no socket"])
def test_a_holder_nobody_can_look_for_is_not_called_changed(
    controllers, own: bool
) -> None:
    """LWSM-1020: as when the whole table cannot be read, the disclosed holder
    may well still be there."""
    record = on_socket()
    controller = supervised(controllers, [record], FakeProbe(), FakeSupervisor())
    assert record.socket_path is not None
    unread = replace(reading(), sockets_read=False)
    if own:
        unread = replace(reading(), sockets_unanswered=frozenset({record.socket_path}))
    controller._on_snapshot(unread)
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))

    assert controller.holder_changed(Path("/srv/a"), (STRANGER, None))

    assert "the socket table cannot be read right now" in messages[0], messages


# --- Docker Compose projects (LWSM-1628) ---------------------------------------


class DockerHeldProbe(FakeProbe):
    """Ports held by a process this user cannot name, as Docker's forwarder is."""

    def __init__(self) -> None:
        super().__init__()
        # Held, but not where `localhost` reaches.
        self.lan_only: set[int] = set()
        # Held by a process that can be named.
        self.named: dict[int, int] = {}
        self.sockets: set[str] = set()

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        found = super().snapshot()
        return replace(
            found,
            listening=found.listening | self.lan_only,
            holders=self.named,
            local=found.listening,
            sockets=frozenset(self.sockets) & frozenset(sockets),
        )


@dataclass
class ComposeWorld:
    """One Compose project on port 8080, a docker and a supervisor that start
    nothing, and a clock the test moves."""

    qtbot: object
    folder: Path
    controller: ProjectController
    docker: FakeDocker
    supervisor: FakeSupervisor
    probe: DockerHeldProbe
    now: list[float]
    said: list[str] = field(default_factory=list)

    def has(self, *containers: dict, held: Collection[int] = ()) -> None:
        """What Docker now holds for the project, and which ports are held."""
        self.docker.containers = [
            container(self.folder, number, **one)
            for number, one in enumerate(containers, 1)
        ]
        self.probe.listening = set(held)
        self.docker.on_stop = self.probe.listening.clear

    def settle(self) -> None:
        """Poll once, then wait for that poll and any reading it led to."""
        self.controller.poll_once()
        self.wait(self.idle)

    def later(self) -> None:
        """The next poll at which a repeated reading is due."""
        self.now[0] += 5
        self.settle()

    def idle(self) -> bool:
        one = self.controller
        if not one._in_flight and (one._compose_answer or one._compose_ready):
            # It came while a snapshot was out, and waits for the app's next tick.
            one.poll_once()
        return not (
            one._in_flight
            or one._compose._out
            or one._compose_answer
            or one._compose_ready
        )

    def wait(self, true) -> None:
        self.qtbot.waitUntil(true, timeout=5000)

    def quiet(self) -> None:
        """Wait until no worker of a Start or Stop has anything left to do."""
        assert self.controller._compose_pool.waitForDone(5000)
        self.qtbot.wait(1)
        self.wait(self.idle)

    @property
    def status(self) -> ProjectStatus:
        return self.controller.rows()[0].status

    def asked(self, verb: str) -> list[tuple[str, ...]]:
        return [argv for argv in self.docker.asked if verb in argv]

    def start(self) -> None:
        """Press Start, and wait for `up` to begin."""
        self.controller.start_project(self.folder)
        assert self.said == []
        self.wait(lambda: self.folder in self.supervisor.ups)

    def finish(self, exit_code: int = 0) -> None:
        """`up` ends by itself, and what a poll and a reading then find is applied."""
        self.supervisor.ups.pop(self.folder)(ComposeOutcome(exit_code))
        self.wait(lambda: self.controller._compose.seen_since_ended(self.folder))
        self.wait(self.idle)


@pytest.fixture
def compose_world(qtbot, controllers, tmp_path):
    def build_one(
        port: int | None = 8080, argv: tuple[str, ...] = UP, **more
    ) -> ComposeWorld:
        folder = tmp_path / "site"
        folder.mkdir()
        (folder / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
        now = [100.0]
        docker, supervisor, probe = FakeDocker(), FakeSupervisor(), DockerHeldProbe()
        controller = ProjectController(
            [ProjectRecord(path=folder, name="site", port=port, argv=argv, **more)],
            probe,
            supervisor,
            clock=lambda: now[0],
            docker=docker,
        )
        controllers.append(controller)
        world = ComposeWorld(qtbot, folder, controller, docker, supervisor, probe, now)
        controller.action_failed.connect(lambda _path, said: world.said.append(said))
        return world

    return build_one


WEB: dict = {}
DATABASE = {"image": "postgres:17", "ports": "0.0.0.0:5432->5432/tcp"}


def test_idle_compose_projects_ask_docker_nothing(
    qtbot, controllers, compose_world
) -> None:
    """INV-9 of LWSM-1628. Where systemd starts Docker on demand, asking would
    start it. A held port is asked about once, then every five seconds."""
    docker = FakeDocker()
    plain = ProjectController([startable()], FakeProbe(5005), docker=docker)
    controllers.append(plain)
    with qtbot.waitSignal(plain.projects_changed, timeout=2000):
        plain.poll_once()
    assert docker.asked == [], "no Compose project"

    world = compose_world()
    for _ in range(3):
        world.later()
    assert world.docker.asked == [], "its port is free"
    assert world.status is ProjectStatus.STOPPED

    world.has(WEB, held={8080})
    world.settle()
    assert len(world.docker.asked) == 1, "its port is held"
    world.settle()
    assert len(world.docker.asked) == 1, "asked again on the next poll"
    world.later()
    assert len(world.docker.asked) == 2


RUNNING = ProjectStatus.RUNNING
WRONG_PORT = ProjectStatus.RUNNING_WRONG_PORT


@pytest.mark.parametrize(
    ("containers", "held", "expected"),
    [
        pytest.param([WEB], {8080}, RUNNING, id="its port"),
        pytest.param([WEB, DATABASE], {8080, 5432}, RUNNING, id="with a database"),
        pytest.param(
            [{"state": "paused"}, DATABASE], {8080, 5432}, RUNNING, id="paused"
        ),
        # Not one other port alone: that is learned as the project's (LWSM-1038).
        pytest.param(
            [{"ports": "0.0.0.0:9000->80/tcp, 0.0.0.0:9443->443/tcp"}],
            {9000, 9443, 8080},
            WRONG_PORT,
            id="other ports",
        ),
        # The effective port is the database's: the project is not on it.
        pytest.param(
            [{"image": "postgres:17", "ports": "0.0.0.0:8080->5432/tcp"}],
            {8080},
            ProjectStatus.PORT_BLOCKED,
            id="the database on its port",
        ),
        pytest.param(
            [{"state": "restarting", "ports": ""}, DATABASE],
            {8080, 5432},
            ProjectStatus.FAILED,
            id="a crash loop",
        ),
        pytest.param([], {8080}, ProjectStatus.PORT_BLOCKED, id="a stranger's port"),
        pytest.param(
            [{"state": "exited", "ports": ""}],
            {8080},
            ProjectStatus.PORT_BLOCKED,
            id="ended",
        ),
    ],
)
def test_compose_states(compose_world, containers, held, expected) -> None:
    """INV-10 of LWSM-1628: § 4.6's table, one case a row."""
    world = compose_world()
    world.has(*containers, held=held)

    world.settle()

    assert world.status is expected
    row = world.controller.rows()[0]
    up = any(one.get("state", "running") != "exited" for one in containers)
    assert row.managed is (expected in (RUNNING, WRONG_PORT))
    assert row.supervised is up


@pytest.mark.parametrize(
    ("port", "containers", "held", "lan_only"),
    [
        (8080, [{"ports": "192.168.1.9:8080->80/tcp"}], (), {8080}),
        (
            None,
            [{"ports": "0.0.0.0:8080->80/tcp, 0.0.0.0:8443->443/tcp"}],
            {8080, 8443},
            (),
        ),
    ],
    ids=["not on localhost", "several, none known"],
)
def test_a_compose_server_off_its_known_port_reads_wrong_port(
    compose_world, port, containers, held, lan_only
) -> None:
    """INV-10 of LWSM-1628, the row's other causes. A Start here is what makes
    Docker be asked where no port is known."""
    world = compose_world(port)
    world.start()
    world.has(*containers, held=held)
    world.probe.lan_only = set(lan_only)
    world.finish()

    assert world.status is ProjectStatus.RUNNING_WRONG_PORT
    assert world.said == []


def test_a_compose_project_whose_web_container_ended_failed_only_after_a_start(
    compose_world,
) -> None:
    """INV-10 of LWSM-1628: the database is up and the web container has exited.
    With a Start last that is `failed`; without, somebody runs only the database."""
    world = compose_world()
    world.has(WEB, DATABASE, held={8080, 5432})
    world.settle()
    ended = [{"state": "exited", "ports": ""}, DATABASE]
    world.has(*ended, held={5432})
    world.later()
    assert world.status is ProjectStatus.STOPPED

    world.start()
    world.finish()
    world.later()

    assert world.status is ProjectStatus.FAILED
    assert world.said == ["site did not stay up: its log says why"]


def test_a_reading_that_timed_out_changes_nothing_and_a_refused_one_clears(
    compose_world, caplog
) -> None:
    """INV-10 of LWSM-1628, § 4.5's failure rules, the cause logged once."""
    world = compose_world()
    world.has(WEB, held={8080})
    world.settle()

    world.docker.fails["ps"] = subprocess.TimeoutExpired("docker", 5)
    world.later()
    assert len(world.docker.asked) == 2
    assert world.status is ProjectStatus.RUNNING, "a timeout cleared the reading"

    world.docker.fails["ps"] = NO_DAEMON
    with caplog.at_level(logging.WARNING, logger="lwsm.controller"):
        world.later()
        world.later()
    assert world.status is ProjectStatus.PORT_BLOCKED
    told = [one for one in caplog.records if "is not running" in one.getMessage()]
    assert len(told) == 1

    world.probe.listening = set()
    world.later()
    assert world.status is ProjectStatus.STOPPED


def test_a_due_reading_keeps_the_state(compose_world) -> None:
    """INV-11 of LWSM-1628: the port is taken before Docker has been asked who by.

    The row keeps `starting`, and a row with no state of its own reads `unknown`:
    `port blocked` would blame a stranger for the project's own server.
    """
    world = compose_world()
    world.settle()
    world.start()
    world.has(WEB, held={8080})
    world.docker.gate.clear()
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))

    for _ in range(2):
        calls = world.probe.calls
        world.controller.poll_once()
        world.wait(
            lambda calls=calls: (
                world.probe.calls > calls and not world.controller._in_flight
            )
        )
        assert world.status is ProjectStatus.STARTING

    world.docker.gate.set()
    world.wait(world.idle)
    assert world.status is ProjectStatus.RUNNING
    assert ProjectStatus.PORT_BLOCKED not in seen


def test_a_first_reading_not_back_reads_unknown(compose_world) -> None:
    """INV-11 of LWSM-1628, on relaunch: there is no earlier state to keep."""
    world = compose_world()
    world.has(WEB, held={8080})
    world.docker.gate.clear()
    with world.qtbot.waitSignal(world.controller.projects_changed, timeout=2000):
        world.controller.poll_once()
    assert world.status is ProjectStatus.UNKNOWN

    world.docker.gate.set()
    world.wait(world.idle)
    assert world.status is ProjectStatus.RUNNING


def test_a_reading_sent_before_a_command_ended_does_not_settle_the_row(
    compose_world,
) -> None:
    """LWSM-1628 § 4.7: `up` ends while a reading is out. What that reading saw is
    from before the end, so the row waits for the next one."""
    world = compose_world()
    world.start()
    world.has({"ports": ""}, held={8080})
    world.docker.gate.clear()
    world.controller.poll_once()
    world.wait(lambda: len(world.asked("ps")) == 2)

    # The reading out saw no port; the server then binds and `up` ends.
    world.supervisor.ups.pop(world.folder)(ComposeOutcome(0))
    world.wait(lambda: world.controller._compose._projects[world.folder].ended)
    world.has(WEB, held={8080})
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))
    world.docker.gate.set()
    world.wait(world.idle)

    assert world.status is ProjectStatus.RUNNING
    assert set(seen) <= {ProjectStatus.STARTING, ProjectStatus.RUNNING}
    assert world.said == []


def test_a_compose_start_shows_starting_until_docker_shows_the_server(
    compose_world,
) -> None:
    """LWSM-1628 § 4.7: checks, then `up`, and no usual start time is learned.
    Stop is offered from the first moment, before any child exists."""
    world = compose_world()
    world.settle()

    world.controller.start_project(world.folder)
    row = world.controller.rows()[0]
    assert row.status is ProjectStatus.STARTING and row.service_start
    world.wait(lambda: world.folder in world.supervisor.ups)
    assert [argv[1:3] for argv in world.docker.asked] == [
        ("compose", "version"),
        ("compose", "--file"),
        ("ps", "--all"),
    ]
    assert world.supervisor.up_ports == [None], "a detected port is not passed on"
    assert world.supervisor.started == []

    # The server comes up while `up` still works on the rest.
    world.has(WEB, held={8080})
    world.settle()
    row = world.controller.rows()[0]
    assert row.status is ProjectStatus.RUNNING and row.managed and row.supervised
    assert row.holder_pid is None
    world.finish()
    assert world.status is ProjectStatus.RUNNING
    assert world.said == []
    assert world.controller._records[0].usual_start_seconds is None


def test_a_compose_start_passes_on_a_port_the_user_chose(compose_world) -> None:
    """LWSM-1628 § 4.7: `PORT` beats `.env`, so only an override is passed."""
    world = compose_world(port_override=8123)
    world.start()
    assert world.supervisor.up_ports == [8123]
    assert world.docker.ports == [None, 8123, None]


def test_a_row_reads_starting_while_up_still_works(compose_world) -> None:
    """LWSM-1628 § 4.6: the web container came and went while `up` waits for the
    rest. Stop stays the way out, a second Start leaves the first alone, and what
    the first came to is told once."""
    world = compose_world()
    world.start()
    world.has(WEB, held={8080})
    world.settle()
    assert world.status is ProjectStatus.RUNNING

    world.has({"state": "exited", "ports": ""})
    world.settle()
    world.later()
    row = world.controller.rows()[0]
    assert row.status is ProjectStatus.STARTING and row.supervised

    assert world.controller.start_project(world.folder) is False
    assert world.said == ["site: it is already being started"]
    world.finish()
    world.later()
    assert world.status is ProjectStatus.STOPPED
    assert world.said[1:] == ["site did not stay up: its log says why"]


@pytest.mark.parametrize("port", [None, 8080], ids=["none known", "its port free"])
def test_a_start_whose_containers_publish_nothing_did_not_fail(
    compose_world, port
) -> None:
    """LWSM-1628 § 4.6: they are up, and whether anything answers a browser is not
    known. The row says that and no more, and Stop reaches them."""
    world = compose_world(port)
    world.start()
    world.has({"ports": ""}, DATABASE, held={5432})
    world.finish()

    row = world.controller.rows()[0]
    assert row.status is ProjectStatus.UNKNOWN
    assert row.supervised and row.in_docker
    assert world.said == []

    world.controller.stop_project(world.folder)
    world.wait(lambda: not world.controller._compose_stopping)
    (stop,) = world.asked("stop")
    assert len(stop) == 4


def test_a_server_that_ends_after_its_start_is_named_once(compose_world) -> None:
    """LWSM-1628 § 4.6: as a process of ours that exits is. Not where a Stop here
    ended it, nor where Docker can no longer say."""
    world = compose_world()
    stopped: list[object] = []
    world.controller.stopped_on_its_own.connect(stopped.append)
    ended = {"state": "exited", "ports": ""}

    def run() -> None:
        world.start()
        world.has(WEB, held={8080})
        world.finish()
        assert world.status is ProjectStatus.RUNNING

    run()
    world.has(ended)
    world.settle()
    world.later()
    assert stopped == [("site",)]
    assert world.status is ProjectStatus.STOPPED

    run()
    world.controller.stop_project(world.folder)
    world.wait(lambda: not world.controller._compose_stopping)
    world.later()
    assert world.status is ProjectStatus.STOPPED

    run()
    world.docker.fails["ps"] = NO_DAEMON
    world.has(ended)
    world.settle()
    world.later()
    assert world.status is ProjectStatus.STOPPED

    # Started and ended elsewhere, with a Stop the last thing done here.
    world.docker.fails.clear()
    run()
    world.controller.stop_project(world.folder)
    world.wait(lambda: not world.controller._compose_stopping)
    world.has(WEB, held={8080})
    world.later()
    world.has(ended)
    world.later()
    assert stopped == [("site",)] and world.said == []


def test_a_held_port_is_told_with_why_docker_could_not_be_asked(
    compose_world,
) -> None:
    """LWSM-1628 § 4.7: the server on the port may well be the project's own, so
    what kept Docker from saying so comes first, and no new port is offered."""
    world = compose_world()
    offered: list[Path] = []
    world.controller.port_taken.connect(offered.append)
    world.has(WEB, held={8080})
    world.supervisor.refusal = PortAlreadyBound(8080)
    world.docker.fails["ps"] = NO_PERMISSION
    world.settle()

    world.controller.start_project(world.folder)

    (said,) = world.said
    assert said.startswith("Your account may not use Docker. ")
    assert said.endswith(
        "site: port 8080 is in use by a process that cannot be inspected — free it, or "
        "change this project's port"
    )
    assert offered == []

    world.docker.fails.clear()
    world.later()
    world.controller.start_project(world.folder)
    assert world.said[1].startswith("site: port 8080 is in use")
    assert offered == [world.folder]


@pytest.mark.parametrize("stopping", [False, True], ids=["undecided", "being stopped"])
def test_a_compose_row_teaches_no_port_while_it_lets_go(
    compose_world, stopping
) -> None:
    """LWSM-1628 § 4.6: a server seen on 9000 stops. Nothing was seen on the
    detected 8080, nor is 9443 the project's for outliving 9000 by a second."""
    world = compose_world(None if stopping else 8080)
    if stopping:
        world.start()
    both = "0.0.0.0:9000->80/tcp" + (", 0.0.0.0:9443->443/tcp" if stopping else "")
    world.has({"ports": both}, held={9000, 9443} if stopping else {8080, 9000})
    if stopping:
        world.finish()
    else:
        world.probe.listening = {8080}
        world.settle()
        world.probe.listening = {9000}
        world.later()
        world.later()  # at which 9000 is one of the ports it is known by
    before = world.controller._records[0].confirmed_port
    assert before == (None if stopping else 9000)

    world.docker.gate.clear()
    try:
        world.controller.stop_project(world.folder)
        world.probe.listening = {9443} if stopping else set()
        calls = world.probe.calls
        world.controller.poll_once()
        world.wait(
            lambda: world.probe.calls > calls and not world.controller._in_flight
        )
        assert world.controller._records[0].confirmed_port == before
    finally:
        world.docker.gate.set()
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)
    assert world.controller._records[0].confirmed_port == before


def test_a_failed_up_says_so_and_shows_its_own_log(compose_world, tmp_path) -> None:
    """LWSM-1628 § 4.7: the log file says why, not the containers of a run before."""
    world = compose_world()
    world.supervisor.log_path_for = lambda path, name: tmp_path / "site.log"
    world.has({"state": "exited", "ports": ""})
    world.start()
    world.finish(1)

    assert world.status is ProjectStatus.STOPPED
    assert world.said == ["site did not stay up: its log says why"]
    source = world.controller.log_source(world.folder)
    assert source.file == tmp_path / "site.log"
    assert source.compose_project is None

    # Put right and started elsewhere: the failure's log is about the past.
    world.has(WEB, held={8080})
    world.settle()
    assert world.status is ProjectStatus.RUNNING
    assert world.controller.log_source(world.folder).compose_project == "site"


def test_a_start_docker_could_not_be_asked_about_is_not_called_a_failure(
    compose_world,
) -> None:
    """`up` worked and the reading after it failed: nobody saw the server stop,
    and its log has nothing to say. What kept Docker from answering is told.

    Dies on judging a failed reading as one that shows no containers."""
    world = compose_world()
    world.start()
    world.docker.fails["ps"] = NO_DAEMON
    world.finish()

    assert world.said == ["Docker is not running. Start it, then try again."]


def test_each_run_of_a_compose_project_has_its_number(compose_world) -> None:
    """LWSM-1628 § 4.7: how an open log panel knows that containers whose output
    ended are up again. Its `up` working on, or another poll, is no new run."""
    world = compose_world()
    world.supervisor.log_path_for = lambda path, name: None

    def run() -> int:
        return world.controller.log_source(world.folder).run

    world.has(WEB, held={8080})
    world.settle()
    first = run()
    world.later()
    assert run() == first
    world.has({"state": "exited", "ports": ""})
    world.settle()
    assert run() == first
    world.has(WEB, held={8080})
    world.settle()
    assert run() == first + 1


def test_a_running_compose_project_shows_its_containers_output(compose_world) -> None:
    """LWSM-1628 § 4.7: the name comes from the containers' label."""
    world = compose_world()
    world.supervisor.log_path_for = lambda path, name: None
    world.has({"project": "renamed"}, held={8080})
    world.settle()
    assert world.controller.log_source(world.folder).compose_project == "renamed"

    world.controller.restart_project(world.folder)
    world.wait(lambda: world.folder in world.supervisor.ups)
    assert world.controller.log_source(world.folder).compose_project is None


def test_a_compose_stop_stops_its_own_containers_and_nothing_else(
    compose_world,
) -> None:
    """LWSM-1628 § 4.7, and INV-7 through the controller."""
    world = compose_world()
    world.has(WEB, DATABASE, held={8080, 5432})
    others = container("/srv/other/site", 9)
    world.docker.containers.append(others)
    world.settle()

    world.controller.stop_project(world.folder)
    assert world.status is ProjectStatus.STOPPING
    assert world.controller.rows()[0].stopping
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)

    (stop,) = world.asked("stop")
    assert stop[2:] == (f"{1:064x}", f"{2:064x}")
    assert others[1] == "running"
    assert world.status is ProjectStatus.STOPPED
    assert world.supervisor.stopped == [] and world.said == []


def test_a_compose_start_can_be_stopped_while_it_works(compose_world) -> None:
    """LWSM-1628 § 4.7: our `up` ends first. Its end is not the Start's failure."""
    world = compose_world()
    world.start()

    world.controller.stop_project(world.folder)
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)

    assert world.supervisor.ups_stopped == [world.folder]
    assert world.asked("stop") == [], "it had no container up"
    assert world.status is ProjectStatus.STOPPED
    assert world.said == []


def test_a_stop_during_the_checks_begins_no_up(compose_world) -> None:
    """The checks may take a minute; a Stop pressed in them wins."""
    world = compose_world()
    world.docker.gate.clear()
    world.controller.start_project(world.folder)
    world.wait(lambda: len(world.asked("ps")) == 1)

    world.controller.stop_project(world.folder)
    world.docker.gate.set()
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)

    assert world.supervisor.up_ports == []
    assert world.status is ProjectStatus.STOPPED


def test_another_folder_s_containers_of_the_same_name_begin_no_up(
    compose_world,
) -> None:
    """INV-8 of LWSM-1628, through the controller."""
    world = compose_world()
    world.docker.containers = [container("/srv/other/site", 9, state="exited")]
    world.controller.start_project(world.folder)
    world.wait(lambda: bool(world.said))
    world.settle()

    assert "/srv/other/site" in world.said[0]
    assert world.supervisor.up_ports == []
    assert world.status is ProjectStatus.STOPPED


def test_a_compose_restart_is_a_stop_then_a_start(compose_world) -> None:
    """LWSM-1628 § 4.7: so that an edited Compose file takes effect."""
    world = compose_world()
    world.has(WEB, held={8080})
    world.settle()

    world.controller.restart_project(world.folder)
    world.wait(lambda: world.folder in world.supervisor.ups)
    assert len(world.asked("stop")) == 1
    assert world.status is ProjectStatus.STARTING

    world.has(WEB, held={8080})
    world.finish()
    assert world.status is ProjectStatus.RUNNING


@pytest.mark.parametrize("press", ["start", "stop"])
def test_a_docker_problem_is_told_beside_the_row(compose_world, press) -> None:
    """LWSM-1628 § 4.8: at Start and at Stop, and the row is not left waiting."""
    world = compose_world()
    if press == "stop":
        world.has(WEB, held={8080})
        world.settle()
    world.docker.fails["ps"] = NO_DAEMON

    if press == "stop":
        world.controller.stop_project(world.folder)
    else:
        world.controller.start_project(world.folder)
    world.wait(lambda: bool(world.said))
    world.settle()

    assert world.said == ["Docker is not running. Start it, then try again."]
    assert world.supervisor.ups == {}
    assert world.status not in (ProjectStatus.STARTING, ProjectStatus.STOPPING)


def test_a_compose_file_edited_during_the_checks_is_asked_about(
    compose_world,
) -> None:
    """INV-6 of LWSM-1628: `up` asks the gate again, and the window its question."""
    world = compose_world()
    asked: list[object] = []
    world.controller.confirmation_required.connect(lambda _path, why: asked.append(why))
    refusal = LauncherUntrusted("changed", UP, "abc")
    world.docker.gate.clear()
    world.controller.start_project(world.folder)
    world.supervisor.launcher_refusal = refusal
    world.docker.gate.set()

    world.wait(lambda: bool(asked))
    assert asked == [refusal]
    assert world.status is not ProjectStatus.STARTING


def test_a_login_start_docker_refuses_is_a_missed_one(compose_world) -> None:
    """LWSM-1628 § 4.9: Docker may come up after the user's session."""
    world = compose_world(start_at_login=True)
    missed: list[object] = []
    world.controller.login_start_missed.connect(missed.append)
    world.docker.fails["ps"] = NO_DAEMON

    world.controller.request_login_starts()
    world.controller.poll_once()
    world.wait(lambda: bool(missed))

    assert missed == [("site",)]
    assert world.controller.login_missed == ("site",)
    assert world.said == ["Docker is not running. Start it, then try again."]


def test_a_login_start_waits_for_docker_to_say_who_holds_a_port(
    compose_world,
) -> None:
    """LWSM-1628 § 4.9: a stranger on the detected port makes the first poll's
    state unknown, though the port the user set is free."""
    world = compose_world(start_at_login=True, port_override=8123)
    world.probe.listening = {8080}
    world.docker.gate.clear()
    world.controller.request_login_starts()
    with world.qtbot.waitSignal(world.controller.projects_changed, timeout=2000):
        world.controller.poll_once()
    assert world.status is ProjectStatus.UNKNOWN

    world.docker.gate.set()
    world.wait(lambda: world.folder in world.supervisor.ups)
    assert world.supervisor.up_ports == [8123]
    assert world.controller.login_missed == ()


@pytest.mark.parametrize("own", [False, True], ids=["left alone", "started by hand"])
def test_a_login_start_docker_never_decides_is_a_missed_one(compose_world, own) -> None:
    """LWSM-1628 § 4.9: named once, and never started later behind the user's
    back. One the user has seen to is not named."""
    world = compose_world(start_at_login=True, port_override=8123)
    missed: list[object] = []
    world.controller.login_start_missed.connect(missed.append)
    world.probe.listening = {8080}
    world.docker.fails["ps"] = subprocess.TimeoutExpired("docker", 5)
    world.controller.request_login_starts()
    world.settle()
    assert missed == []
    if own:
        world.controller.start_project(world.folder)
        world.wait(lambda: bool(world.said))

    for _ in range(8):
        world.later()
    assert missed == ([] if own else [("site",)])

    world.docker.fails.clear()
    world.later()
    assert world.status is ProjectStatus.STOPPED
    assert world.supervisor.up_ports == []


def test_a_compose_project_on_a_unix_socket(compose_world, tmp_path) -> None:
    """LWSM-1628 § 4.6: Docker does not say who serves on a socket, so a web
    container up beside a held one is the server; a database alone is not."""
    path = str(tmp_path / "site.sock")
    world = compose_world(None, socket_path=path)
    world.start()
    world.has(DATABASE, held={5432})
    world.probe.sockets = {path}
    world.finish()
    assert world.status is not ProjectStatus.RUNNING

    world.has({"ports": ""}, DATABASE, held={5432})
    world.later()
    assert world.status is ProjectStatus.RUNNING


def test_a_changed_start_command_does_not_leave_a_compose_row_starting(
    compose_world,
) -> None:
    """The row's overlay waits for Docker; once its command is no longer Docker's,
    nothing would come."""
    world = compose_world()
    world.start()
    rows = [replace(one, argv=("./start.sh",)) for one in world.controller._records]
    world.controller.set_records(rows)
    world.settle()
    world.settle()
    assert world.status is ProjectStatus.STOPPED


@pytest.mark.parametrize("busy", ["a reading", "a start's checks", "an up", "a stop"])
def test_quitting_with_docker_at_work_neither_waits_nor_reports(
    compose_world, busy, monkeypatch
) -> None:
    """LWSM-1628 § 4.9. `up` is left to finish; nothing begins or reports later."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    world = compose_world()
    if busy in ("a reading", "a stop"):
        world.has(WEB, held={8080})
    if busy == "a stop":
        world.settle()
    if busy == "an up":
        world.start()
    before = len(world.asked("ps"))
    world.docker.gate.clear()
    try:
        if busy == "a reading":
            world.controller.poll_once()
        elif busy == "a start's checks":
            world.controller.start_project(world.folder)
        elif busy == "a stop":
            world.controller.stop_project(world.folder)
        if busy != "an up":
            world.wait(lambda: len(world.asked("ps")) > before)
        changed: list[int] = []
        world.controller.projects_changed.connect(lambda: changed.append(1))

        begun = time.monotonic()
        world.controller.stop()
        # Every pool at work is waited for at most `STOP_WAIT_MS`, 0.1 s here.
        assert time.monotonic() - begun < 2
    finally:
        world.docker.gate.set()
    if busy == "an up":
        world.supervisor.ups[world.folder](ComposeOutcome(1))
    controller_module.wait_for_abandoned_pools(5000)
    world.qtbot.wait(50)

    assert changed == [] and world.said == []
    assert world.supervisor.ups_stopped == []
    assert world.supervisor.up_ports == ([None] if busy == "an up" else [])


SCRIPT = ("./start.sh",)
PORT_BLOCKED = ProjectStatus.PORT_BLOCKED
FAILED = ProjectStatus.FAILED


def run_script(world: ComposeWorld) -> None:
    """Press Start on a script project whose script then runs."""
    world.settle()
    world.controller.start_project(world.folder)
    world.settle()
    assert world.status is ProjectStatus.STARTING


def end_script(world: ComposeWorld) -> None:
    """The script ends by itself, and the next poll's upkeep reaps it."""
    del world.supervisor._running[world.folder]
    ended = [{world.folder: 0}]
    world.supervisor.reap_exited = lambda: ended.pop() if ended else {}


@pytest.mark.parametrize("installed", [True, False], ids=["docker", "no docker"])
@pytest.mark.parametrize(
    ("argv", "live", "compose_file", "named", "held", "expected"),
    [
        pytest.param(SCRIPT, True, False, {}, True, FAILED, id="no Compose file"),
        pytest.param(SCRIPT, False, False, {}, True, PORT_BLOCKED, id="and ended"),
        pytest.param(
            SCRIPT, True, True, {}, False, ProjectStatus.STARTING, id="port free"
        ),
        pytest.param(SCRIPT, True, True, {8080: 7}, True, RUNNING, id="its own server"),
        pytest.param(
            SCRIPT, False, True, {8080: 4}, True, PORT_BLOCKED, id="a named stranger"
        ),
        pytest.param(
            ("npm", "run", "dev"), False, True, {}, True, PORT_BLOCKED, id="no script"
        ),
        pytest.param(
            (".venv/bin/python", "app.py"), True, True, {}, True, FAILED, id="Python"
        ),
    ],
)
def test_an_ordinary_project_asks_docker_nothing(
    compose_world,
    monkeypatch,
    installed,
    argv,
    live,
    compose_file,
    named,
    held,
    expected,
) -> None:
    """INV-17 of LWSM-1628: no docker command for a script project without a
    Compose file, or whose port is free or held by a process that can be named, nor
    for any other kind. Its row reads what it always did."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    world = compose_world(argv=argv)
    if not installed:
        world.docker.fails["ps"] = FileNotFoundError("docker")
    if not compose_file:
        (world.folder / "compose.yaml").unlink()
    if live:
        run_script(world)
        world.supervisor.child_pids[world.folder] = 7
    world.probe.named = named
    world.probe.listening = {8080} if held else set()
    for _ in range(3):
        world.later()

    assert world.docker.asked == []
    assert world.status is expected
    assert world.said == []


@pytest.mark.parametrize("more", [{"unit": "site.service"}, {"socket_path": "/x.sock"}])
def test_a_script_run_by_systemd_or_on_a_socket_asks_docker_nothing(
    compose_world, more
) -> None:
    """INV-17 of LWSM-1628: systemd stops the first, and Docker names no container
    for the second."""
    world = compose_world(argv=SCRIPT, **more)
    world.has(WEB, held={8080})
    world.later()
    assert world.docker.asked == []


@pytest.mark.parametrize("ends", [False, True], ids=["foreground", "detached"])
def test_a_start_script_s_containers_are_its_server(compose_world, ends) -> None:
    """INV-18 of LWSM-1628: the port is Docker's, and the label names the folder. The
    row goes from `starting` to `running`, ours, whether the script waits for its
    containers or leaves them."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    stopped: list[object] = []
    world.controller.stopped_on_its_own.connect(stopped.append)
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))

    world.has(WEB, DATABASE, held={8080, 5432})
    if ends:
        end_script(world)
    world.settle()

    row = world.controller.rows()[0]
    assert row.status is RUNNING
    assert row.managed and row.supervised
    assert set(seen) <= {ProjectStatus.STARTING, RUNNING}
    assert (stopped, world.said) == ([], [])

    # They end by themselves, or somebody stops them.
    world.supervisor._running.clear()
    world.has({"state": "exited", "ports": ""})
    world.later()
    assert world.status is ProjectStatus.STOPPED
    asked = len(world.docker.asked)
    world.later()
    assert len(world.docker.asked) == asked, "asked about a project with none up"


def test_a_start_script_s_containers_are_found_on_relaunch(compose_world) -> None:
    """LWSM-1628 § 4.10: nothing is remembered; the label is enough."""
    world = compose_world(argv=("bash", "up.sh"))
    world.has(WEB, held={8080})
    world.settle()
    assert world.status is RUNNING
    assert world.controller.rows()[0].managed


def test_a_start_script_s_containers_off_the_chosen_port(compose_world) -> None:
    """The user set 8123; the file has a fixed 8080, which was the detected port."""
    world = compose_world(argv=SCRIPT, port_override=8123)
    run_script(world)
    world.has(WEB, held={8080})
    world.settle()
    row = world.controller.rows()[0]
    assert (row.status, row.open_port) == (WRONG_PORT, 8080)


@pytest.mark.parametrize("live", [True, False], ids=["running", "ended"])
@pytest.mark.parametrize(
    "containers",
    [
        pytest.param([], id="none"),
        pytest.param([DATABASE], id="only a database"),
        pytest.param([{"ports": "0.0.0.0:9999->80/tcp"}], id="another port"),
        pytest.param([{"oneoff": True}], id="a one-off task"),
        pytest.param([{"state": "exited", "ports": ""}], id="stopped"),
    ],
)
def test_a_held_port_that_is_not_the_script_s_reads_as_before(
    compose_world, live, containers
) -> None:
    """INV-18 of LWSM-1628: asked, and none of its containers serves on the port.
    A database it started gives the row no Stop it did not have."""
    world = compose_world(argv=SCRIPT)
    if live:
        run_script(world)
    world.has(*containers, held={8080})
    world.settle()
    world.later()

    row = world.controller.rows()[0]
    assert row.status is (FAILED if live else PORT_BLOCKED)
    assert not row.managed
    assert row.supervised is live

    world.controller.stop_project(world.folder)
    world.quiet()
    assert world.supervisor.stopped == ([world.folder] if live else [])
    assert world.asked("stop") == []


def test_another_folder_s_containers_are_not_the_script_s(compose_world) -> None:
    """LWSM-1628 § 4.10: Compose run in a subfolder labels its containers so."""
    world = compose_world(argv=SCRIPT)
    world.has(held={8080})
    world.docker.containers = [container(world.folder / "docker")]
    world.settle()
    assert world.status is PORT_BLOCKED


def test_a_script_that_ends_waits_for_docker_to_say_whose_port_it_is(
    compose_world,
) -> None:
    """The script's end is remembered until the reading is in, so a port that is a
    stranger's after all still reads `failed` once, and is told."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    stopped: list[object] = []
    world.controller.stopped_on_its_own.connect(stopped.append)
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))
    world.has(held={8080})
    world.docker.gate.clear()
    end_script(world)
    for _ in range(2):
        world.controller.poll_once()
        world.wait(lambda: not world.controller._in_flight)
        assert world.status is ProjectStatus.STARTING
    world.docker.gate.set()
    world.wait(world.idle)
    world.settle()

    assert FAILED in seen
    assert stopped == [("site",)]
    assert world.status is PORT_BLOCKED


@pytest.mark.parametrize("ends", [False, True], ids=["foreground", "detached"])
def test_stopping_a_script_stops_its_own_containers(compose_world, ends) -> None:
    """INV-19 of LWSM-1628: the script first, with `docker stop`'s time; then what
    is still up of its own, by id. Not another Compose project of the folder."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, DATABASE, held={8080, 5432})
    others = container("/srv/other/site", 9)
    another = container(world.folder, 8, image="redis", ports="", project="tools")
    world.docker.containers += [others, another]
    if ends:
        end_script(world)
    world.settle()

    world.controller.stop_project(world.folder)
    assert world.status is ProjectStatus.STOPPING
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)
    world.settle()

    assert world.supervisor.stopped_with == [world.folder]
    ids = [one[0] for one in world.docker.containers]
    assert world.asked("stop") == [("docker", "stop", *ids[:2])]
    assert others[1] == another[1] == "running"
    assert world.status is ProjectStatus.STOPPED
    assert world.said == []


def test_a_script_is_stopped_with_its_containers_before_docker_has_answered(
    compose_world,
) -> None:
    """INV-19 of LWSM-1628: the port is held and nobody has said by whom."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, held={8080})
    world.docker.gate.clear()
    world.controller.poll_once()
    world.wait(lambda: bool(world.asked("ps")))
    world.controller.stop_project(world.folder)
    world.docker.gate.set()
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)
    world.settle()
    assert len(world.asked("stop")) == 1
    assert world.status is ProjectStatus.STOPPED


def test_restarting_a_script_stops_its_containers_first(compose_world) -> None:
    """And the new start reads `starting`, though the last reading, from before the
    stop, still shows the old containers up."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, held={8080})
    end_script(world)
    world.settle()

    def let_go() -> None:
        world.probe.listening.clear()
        world.docker.gate.clear()

    world.docker.on_stop = let_go
    world.controller.restart_project(world.folder)
    world.wait(lambda: len(world.supervisor.started) == 2)
    assert len(world.asked("stop")) == 1
    world.wait(lambda: not world.controller._in_flight)
    world.controller.poll_once()
    world.wait(lambda: not world.controller._in_flight)
    assert world.status is ProjectStatus.STARTING

    world.docker.gate.set()
    world.wait(world.idle)
    assert world.status is ProjectStatus.STARTING


@pytest.mark.parametrize("press", ["restart", "stop"])
@pytest.mark.parametrize("argv", [UP, SCRIPT], ids=["compose file", "script"])
def test_a_quit_in_a_docker_restart_names_the_project(
    compose_world, press: str, argv
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1642). A Compose file's project has no entry of
    its own, since Docker holds its server, and is left stopped all the same."""
    world = compose_world(argv=argv)
    left: list[object] = []
    world.supervisor.freeze_started_record = lambda restarting=(): left.extend(
        restarting
    )
    world.has(WEB, held={8080})
    world.settle()
    release = threading.Event()
    world.docker.on_stop = lambda: release.wait(30)

    getattr(world.controller, f"{press}_project")(world.folder)
    world.wait(lambda: len(world.asked("stop")) == 1)
    release.set()
    world.controller.stop()
    world.controller.freeze_started_record()

    assert left == ([(world.folder, "site", 8080)] if press == "restart" else [])


@pytest.mark.parametrize(
    ("press", "checks", "offered"),
    [
        ("restart", "held", True),
        ("restart", "passed", False),
        ("restart", "failed", False),
        ("restart, then stop", "held", False),
        ("start", "held", False),
    ],
)
def test_a_quit_at_the_checks_of_a_docker_restart_names_the_project(
    compose_world, monkeypatch, press: str, checks: str, offered: bool
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1657). The stop had ended, and `up` never came."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 50)
    release, asked = threading.Event(), threading.Event()

    def start_checks(*args, **kwargs) -> None:
        asked.set()
        if checks == "failed":
            raise controller_module.compose.DockerError("Docker is not running")
        assert checks == "passed" or release.wait(30)

    monkeypatch.setattr(controller_module.compose, "start_checks", start_checks)
    world = compose_world()
    left: list[object] = []
    world.supervisor.freeze_started_record = lambda restarting=(): left.extend(
        restarting
    )
    try:
        if press != "start":
            world.has(WEB, held={8080})
            world.settle()
            world.controller.restart_project(world.folder)
        else:
            world.controller.start_project(world.folder)
        world.wait(asked.is_set)
        if checks == "failed":
            world.wait(lambda: bool(world.said))
        if checks == "passed":
            world.wait(lambda: world.folder in world.supervisor.ups)
            assert world.controller._compose_pool.waitForDone(5000)
        if press == "restart, then stop":
            world.controller.stop_project(world.folder)
        world.controller.stop()
        world.controller.freeze_started_record()
    finally:
        release.set()
        assert controller_module.wait_for_abandoned_pools(5000) == 0

    assert left == ([(world.folder, "site", 8080)] if offered else [])
    assert bool(world.supervisor.ups) is (checks == "passed")


def test_a_script_s_row_reads_stopping_until_docker_is_done(compose_world) -> None:
    """Its server lets go of the port first, while a database still stops."""
    world = compose_world(argv=SCRIPT)
    world.has(WEB, DATABASE, held={8080, 5432})
    world.settle()
    done = threading.Event()

    def web_only() -> None:
        world.probe.listening.clear()
        assert done.wait(30)

    world.docker.on_stop = web_only
    world.controller.stop_project(world.folder)
    try:
        world.wait(lambda: not world.probe.listening)
        for _ in range(3):
            world.later()
            assert world.status is ProjectStatus.STOPPING
    finally:
        done.set()
    world.wait(lambda: not world.controller._compose_stopping)
    world.wait(world.idle)
    world.settle()
    assert world.status is ProjectStatus.STOPPED


def test_what_a_script_s_stop_could_not_do_is_told(compose_world) -> None:
    """A process that would not end is a warning, and Docker's refusal a failure."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, held={8080})
    world.settle()
    world.supervisor.stop_warning = "site stopped, but one process would not"
    world.controller.stop_project(world.folder)
    world.wait(lambda: not world.controller._compose_stopping)
    assert world.said == ["site stopped, but one process would not"]
    world.wait(world.idle)

    world.said.clear()
    world.supervisor.stop_warning = None
    world.has(WEB, held={8080})
    world.later()
    world.docker.fails["stop"] = NO_DAEMON
    world.controller.stop_project(world.folder)
    world.wait(lambda: not world.controller._compose_stopping)
    assert world.said == ["Docker is not running. Start it, then try again."]


def test_docker_not_installed_leaves_a_script_s_row_as_it_was(compose_world) -> None:
    """A Compose file beside the script, a port nobody can be named for, no docker."""
    world = compose_world(argv=SCRIPT)
    world.docker.fails["ps"] = FileNotFoundError("docker")
    world.has(WEB, held={8080})
    world.settle()
    assert world.status is PORT_BLOCKED
    assert world.said == []


def stop_before_an_answer(world: ComposeWorld, *, restart: bool = False) -> None:
    """Press Stop, or Restart, while the first reading is out."""
    world.docker.gate.clear()
    world.controller.poll_once()
    world.wait(lambda: bool(world.asked("ps")))
    if restart:
        world.controller.restart_project(world.folder)
    else:
        world.controller.stop_project(world.folder)


def test_a_database_that_is_not_the_script_s_outlives_its_stop(compose_world) -> None:
    """INV-19 of LWSM-1628: the user started it by hand, and nothing of the folder
    serves on the port. A Stop before the first reading is an ordinary one."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(DATABASE, held={8080, 5432})
    stop_before_an_answer(world)
    world.docker.gate.set()
    world.wait(lambda: bool(world.supervisor.stopped or world.supervisor.stopped_with))
    assert world.supervisor.stopped == [world.folder]
    world.probe.listening = {8080, 5432}
    world.supervisor.futures[-1].set_result(
        StopOutcome(port_still_bound=True, warning="site stopped, but port 8080")
    )
    world.quiet()
    world.later()

    assert world.asked("stop") == []
    assert world.said == ["site stopped, but port 8080"]
    assert world.status is PORT_BLOCKED


def test_a_script_that_ends_its_web_container_leaves_no_database(compose_world) -> None:
    """INV-19 of LWSM-1628: whose they are is asked before the script is ended."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, DATABASE, held={8080, 5432})
    database = world.docker.containers[1]

    def web_ends() -> None:
        world.docker.containers[0][1:4:2] = ["exited", ""]
        world.probe.listening.discard(8080)

    world.supervisor.on_stopped = web_ends
    stop_before_an_answer(world)
    world.docker.gate.set()
    world.quiet()
    world.settle()
    assert world.asked("stop") == [("docker", "stop", database[0])]
    assert world.status is ProjectStatus.STOPPED


NEVER = subprocess.TimeoutExpired("docker", 5)


def test_a_script_that_crashes_while_docker_never_answers(compose_world) -> None:
    """LWSM-1628 § 4.10: no container of its ever counted, so no answer means none."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    stopped: list[object] = []
    world.controller.stopped_on_its_own.connect(stopped.append)
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))
    world.docker.fails["ps"] = NEVER
    world.has(held={8080})
    end_script(world)
    world.settle()
    world.settle()
    world.settle()

    assert FAILED in seen
    assert stopped == [("site",)]
    assert world.status is PORT_BLOCKED


@pytest.mark.parametrize("answered", [False, True], ids=["at once", "after a while"])
@pytest.mark.parametrize("restart", [False, True], ids=["stop", "restart"])
def test_stopping_a_script_while_docker_never_answers(
    compose_world, restart, answered
) -> None:
    """The ordinary Stop, with nothing said of Docker; a Restart starts again."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.docker.fails["ps"] = NEVER
    world.has(held={8080})
    if answered:
        world.settle()
        world.settle()
        assert world.status is FAILED
    stop_before_an_answer(world, restart=restart)
    world.docker.gate.set()
    world.wait(lambda: bool(world.supervisor.stopped or world.supervisor.stopped_with))
    assert world.supervisor.stopped == [world.folder]
    world.probe.listening = set()
    world.supervisor.futures[-1].set_result(StopOutcome(exit_code=0))
    world.quiet()
    world.later()

    assert world.said == []
    assert len(world.supervisor.started) == (2 if restart else 1)
    expected = ProjectStatus.STARTING if restart else ProjectStatus.STOPPED
    assert world.status is expected


def test_a_script_starts_at_login_while_docker_never_answers(compose_world) -> None:
    """A stranger on the detected port; the one the user set is free."""
    world = compose_world(argv=SCRIPT, start_at_login=True, port_override=8123)
    world.probe.listening = {8080}
    world.docker.fails["ps"] = NEVER
    world.controller.request_login_starts()
    for _ in range(3):
        world.later()
    assert [port for _, _, port in world.supervisor.started] == [8123]
    assert world.controller.login_missed == ()


def test_docker_is_not_asked_for_ever_about_a_stranger_s_port(compose_world) -> None:
    """INV-17 of LWSM-1628: twice, since a port may be taken just before its container
    counts as up; then not until the port changes hands. The row never reads
    `unknown` first."""
    world = compose_world(argv=SCRIPT)
    world.has(held={8080})
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))
    for _ in range(6):
        world.later()
    assert len(world.asked("ps")) == 2
    assert set(seen) == {PORT_BLOCKED}

    world.probe.listening = set()
    world.later()
    world.has(WEB, held={8080})
    world.settle()
    assert world.status is RUNNING


def test_a_script_that_runs_is_asked_about_until_its_server_is_up(
    compose_world,
) -> None:
    """A container's port may be held long before Docker calls it up."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has({"state": "created", "ports": ""}, held={8080})
    for _ in range(4):
        world.later()
    world.has(WEB, held={8080})
    world.later()
    assert world.status is RUNNING


@pytest.mark.parametrize("ends", [False, True], ids=["foreground", "detached"])
def test_a_script_s_database_left_up_is_still_its_own(compose_world, ends) -> None:
    """LWSM-1628 § 4.10: its web server has ended and its database has not. The row
    reads `failed`, as a Compose project's does, and Stop ends the database."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, DATABASE, held={8080, 5432})
    if ends:
        end_script(world)
    world.settle()
    world.has({"state": "exited", "ports": ""}, DATABASE, held={5432})
    for _ in range(3):
        world.later()
    row = world.controller.rows()[0]
    assert row.status is FAILED
    assert row.supervised

    # The Stop ends the claim: a database started again right after it is not the
    # script's.
    database = world.docker.containers[1]
    world.docker.on_stop = lambda: database.__setitem__(1, "running")
    world.controller.stop_project(world.folder)
    world.quiet()
    world.later()
    assert world.asked("stop") == [("docker", "stop", database[0])]
    assert world.status is ProjectStatus.STOPPED
    assert not world.controller.rows()[0].supervised


def test_a_failed_script_that_ends_is_named_once(compose_world) -> None:
    """Its end is a reason to ask Docker again, and the row reads `failed` before
    the answer and after it."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(held={8080})
    world.settle()
    assert world.status is FAILED
    stopped: list[object] = []
    world.controller.stopped_on_its_own.connect(stopped.append)
    asked = len(world.asked("ps"))
    end_script(world)
    world.settle()
    world.settle()
    assert len(world.asked("ps")) == asked + 1
    assert stopped == [("site",)]
    assert world.status is PORT_BLOCKED


def test_an_ordinary_stop_ends_where_a_stranger_keeps_the_port(compose_world) -> None:
    """The port could not be checked after the Stop, so only a poll can say."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(held={8080})
    stop_before_an_answer(world)
    world.docker.gate.set()
    world.wait(lambda: bool(world.supervisor.stopped))
    world.supervisor.futures[-1].set_result(StopOutcome(exit_code=0))
    world.quiet()
    world.later()
    world.later()
    assert world.status is PORT_BLOCKED


def test_docker_gone_since_a_script_s_containers_counted_is_told(
    compose_world,
) -> None:
    """LWSM-1628 § 4.10: they may still be up, so this Stop is no ordinary one."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, held={8080})
    world.settle()
    world.docker.fails["ps"] = NO_DAEMON
    world.later()
    assert world.status is FAILED
    world.controller.stop_project(world.folder)
    world.quiet()
    assert world.supervisor.stopped_with == [world.folder]
    assert world.said == ["Docker is not running. Start it, then try again."]


def test_a_warning_and_docker_s_refusal_are_both_told(compose_world) -> None:
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, held={8080})
    world.settle()
    world.supervisor.stop_warning = "site stopped, but one process would not"
    world.docker.fails["stop"] = NO_DAEMON
    world.controller.stop_project(world.folder)
    world.quiet()
    assert world.said == [
        "site stopped, but one process would not. "
        "Docker is not running. Start it, then try again."
    ]


# --- LWSM-1635: an action, and the evidence that is about it --------------------

A_UNIT = "ants-stats.service"


class HeldProbe(HoldingProbe):
    """Reads the table at once and hands it over only when let go, so that an
    action can come between the reading and its use."""

    def __init__(self, holders: dict[int, int], sockets: Collection[str] = ()) -> None:
        super().__init__(holders)
        self.bound = frozenset(sockets)
        self.error: str | None = None
        self.read = threading.Event()
        self.gate = threading.Event()
        self.gate.set()

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        found = replace(super().snapshot(), sockets=self.bound & frozenset(sockets))
        error = self.error
        self.read.set()
        assert self.gate.wait(10), "the test never let the reading go"
        if error is not None:
            raise ProbeError(error)
        return found

    def hold(self, qtbot, controller) -> None:
        """Take a reading now, and keep it."""
        self.read.clear()
        self.gate.clear()
        controller.poll_once()
        qtbot.waitUntil(self.read.is_set, timeout=5000)

    def deliver(self, qtbot, controller) -> None:
        self.gate.set()
        qtbot.waitUntil(lambda: not controller._in_flight, timeout=5000)


def one_poll(qtbot, controller) -> None:
    qtbot.waitUntil(lambda: not controller._in_flight, timeout=5000)
    controller.poll_once()
    qtbot.waitUntil(lambda: not controller._in_flight, timeout=5000)


class HeldDrive(RecordingDrive):
    """A `systemctl` that ends only when the test lets it, with `outcomes` in
    turn: True where the verb worked."""

    def __init__(self, *outcomes: bool) -> None:
        super().__init__()
        self.outcomes = list(outcomes)
        self.release = threading.Event()

    def __call__(self, verb: str, unit: str, **kwargs: object):
        outcome = super().__call__(verb, unit, **kwargs)
        assert self.release.wait(10), "the test never let the verb end"
        ok = self.outcomes.pop(0)
        return replace(outcome, ok=ok, reason="" if ok else "Job canceled")


def told(controller) -> list[str]:
    messages: list[str] = []
    controller.action_failed.connect(lambda _path, text: messages.append(text))
    return messages


def test_the_port_lookup_never_calls_a_stranger_the_project_s_server(
    qtbot, controllers, monkeypatch
) -> None:
    """A holder is recorded for every row, a stranger's too: the row reads `port
    blocked` and the lookup said the stranger was the project's server.

    Dies on naming a project whatever its row reads."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    controller = build(controllers, [record("a")], HoldingProbe({5005: 4242}))
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.PORT_BLOCKED

    assert "server of" not in controller.port_lookup(5005)

    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: True)
    one_poll(qtbot, controller)
    assert controller.port_lookup(5005).endswith("the server of a.")


def test_a_unit_restart_reads_starting_until_systemd_has_done_it(
    qtbot, controllers, monkeypatch
) -> None:
    """The old server still holds the port while systemd stops it. A poll then said
    `running` with every button live, and the restart was never watched, so a
    unit that failed to come back read `stopped` with nothing said.

    Dies on settling on a snapshot from before the verb ended."""
    drive = HeldDrive(True)
    adopted(monkeypatch, drive, A_UNIT)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "failed")
    probe = HeldProbe({4321: 1290})
    controller = supervised(
        controllers, [startable("a", 4321)], probe, FakeSupervisor()
    )
    messages = told(controller)
    one_poll(qtbot, controller)

    controller.restart_project(PROJECT_A)
    for _ in range(2):
        one_poll(qtbot, controller)
        assert controller.rows()[0].status is ProjectStatus.STARTING
    # Read before the verb ends, and delivered after it.
    probe.hold(qtbot, controller)
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        drive.release.set()
    probe.deliver(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STARTING

    probe.holders = {}
    one_poll(qtbot, controller)
    qtbot.waitUntil(lambda: bool(messages), timeout=5000)
    assert messages == ["a did not stay up: its service is failed"]


def test_a_unit_restart_settles_on_the_first_poll_after_it(
    qtbot, controllers, monkeypatch
) -> None:
    drive = HeldDrive(True)
    adopted(monkeypatch, drive, A_UNIT)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "active")
    controller = supervised(
        controllers,
        [startable("a", 4321)],
        HoldingProbe({4321: 1290}),
        FakeSupervisor(),
    )
    one_poll(qtbot, controller)
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        controller.restart_project(PROJECT_A)
        drive.release.set()
    assert controller.rows()[0].status is ProjectStatus.STARTING
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.RUNNING


def test_a_reading_from_before_a_start_does_not_settle_it(qtbot, controllers) -> None:
    """The server a reading saw had gone by the click, or the pre-flight would have
    refused it. Settling on it said `running (foreign)` of a start in progress.

    Dies on taking any snapshot that arrives after the click."""
    probe = HeldProbe({5005: 4242})
    controller = supervised(controllers, [startable()], probe, FakeSupervisor())
    probe.hold(qtbot, controller)
    probe.holders = {}
    controller.start_project(PROJECT_A)
    probe.deliver(qtbot, controller)

    assert controller._overlays == {PROJECT_A: ProjectStatus.STARTING}


def test_a_stop_ends_at_the_first_poll_after_it_whatever_that_shows(
    qtbot, controllers, monkeypatch
) -> None:
    """Something took the port between the stop's own check and the poll, so
    `stopped` is never read. The row said `stopping` for the session.

    Dies on waiting for `stopped` once the stop has reported."""
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    supervisor = FakeSupervisor()
    supervisor.child_pids[PROJECT_A] = 1290
    probe = HeldProbe({5005: 1290})
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.start_project(PROJECT_A)
    one_poll(qtbot, controller)
    controller.stop_project(PROJECT_A)
    # Seen before the stop ended: no evidence of what it left.
    probe.hold(qtbot, controller)
    supervisor.futures[0].set_result(StopOutcome(exit_code=0))
    probe.deliver(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    probe.holders = {5005: 4242}
    one_poll(qtbot, controller)

    assert controller.rows()[0].status is ProjectStatus.RUNNING_FOREIGN


@pytest.mark.parametrize("worked", [True, False], ids=["done", "failed"])
def test_a_verb_that_ends_after_the_next_click_says_nothing_about_it(
    qtbot, controllers, monkeypatch, worked: bool
) -> None:
    """The result of a `systemctl stop` ended the `starting` of a start asked for
    meanwhile, or put its failure on the row of that start.

    Dies on applying a verb's result to whatever overlay is there."""
    drive = HeldDrive(worked, True)
    adopted(monkeypatch, drive, A_UNIT)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "activating")
    probe = HeldProbe({4321: 1290})
    controller = supervised(
        controllers, [startable("a", 4321)], probe, FakeSupervisor()
    )
    messages = told(controller)
    done: list[str] = []
    controller.action_done.connect(lambda _path, verb: done.append(verb))
    one_poll(qtbot, controller)
    controller.stop_project(PROJECT_A)
    probe.holders = {}
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    controller.start_project(PROJECT_A)
    drive.release.set()
    qtbot.waitUntil(lambda: "start" in done, timeout=5000)
    one_poll(qtbot, controller)

    assert drive.calls == [("stop", A_UNIT), ("start", A_UNIT)]
    assert done == ["start"]
    assert messages == []
    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert controller._adopted_units == {PROJECT_A: A_UNIT}


@pytest.mark.parametrize("route", ["child", "unit"])
def test_a_finished_stop_does_not_read_stopping_through_an_outage(
    qtbot, controllers, monkeypatch, route: str
) -> None:
    """The stop ended, and the port table became unreadable before a poll could say
    so. Only an outage that was there first was looked for.

    Dies on ending the overlay only where the outage came first."""
    adopted(monkeypatch, RecordingDrive(), A_UNIT if route == "unit" else None)
    supervisor = FakeSupervisor()
    probe = HeldProbe({5005: 1290})
    controller = supervised(controllers, [startable()], probe, supervisor)
    if route == "child":
        supervisor.child_pids[PROJECT_A] = 1290
        controller.start_project(PROJECT_A)
    done: list[str] = []
    controller.action_done.connect(lambda _path, verb: done.append(verb))
    one_poll(qtbot, controller)
    controller.stop_project(PROJECT_A)
    probe.error = "socket table unavailable"
    if route == "child":
        # One failed reading from before the end is no outage yet.
        probe.hold(qtbot, controller)
        with qtbot.waitSignal(controller.projects_changed, timeout=5000):
            supervisor.futures[0].set_result(StopOutcome(exit_code=0))
        probe.deliver(qtbot, controller)
        controller._last_error = None
    else:
        qtbot.waitUntil(lambda: done == ["stop"], timeout=5000)
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    one_poll(qtbot, controller)

    assert controller._overlays == {}


def test_a_restart_whose_start_is_refused_in_an_outage_ends(qtbot, controllers) -> None:
    """The start returned before the rule for an unreadable table was reached.

    Dies on returning whether or not the start began."""
    supervisor = FakeSupervisor()
    probe = HeldProbe({})
    controller = supervised(controllers, [startable()], probe, supervisor)
    controller.start_project(PROJECT_A)
    probe.error = "socket table unavailable"
    one_poll(qtbot, controller)
    controller.restart_project(PROJECT_A)
    supervisor.refusal = PortAlreadyBound(5005)
    messages = told(controller)
    supervisor.futures[0].set_result(StopOutcome(exit_code=0))
    qtbot.waitUntil(lambda: bool(messages), timeout=5000)

    assert controller._overlays == {}


def test_an_exit_is_judged_by_a_reading_from_after_it(
    qtbot, controllers, monkeypatch
) -> None:
    """The upkeep runs while a reading is out. That one still showed the dead
    server's port, and used up the news of its end: the row went to `stopped`
    and nobody was told.

    Dies on judging an exit by a snapshot sent before it was known."""
    adopted(monkeypatch, RecordingDrive(), None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    supervisor = FakeSupervisor()
    supervisor.child_pids[PROJECT_A] = 1290
    probe = HeldProbe({5005: 1290})
    controller = supervised(controllers, [startable()], probe, supervisor)
    gone: list[object] = []
    controller.stopped_on_its_own.connect(gone.append)
    controller.start_project(PROJECT_A)
    one_poll(qtbot, controller)

    probe.hold(qtbot, controller)
    probe.holders = {}
    supervisor._running.clear()
    supervisor.child_pids.clear()
    controller._on_upkeep(
        controller_module._Upkeep(reaped=frozenset({PROJECT_A})), False
    )
    probe.deliver(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.RUNNING
    assert gone == []

    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.FAILED
    assert gone == [("a",)]


def test_a_reading_asked_before_a_socket_was_set_says_nothing_of_it(
    qtbot, controllers
) -> None:
    """The reading did not look at the socket, and `not looked at` read as `nobody
    listens`: `stopped`, with Start offered, for a server that runs.

    Dies on classifying a record by a snapshot sent before its endpoint."""
    probe = HeldProbe({}, sockets=["/run/a.sock"])
    controller = supervised(controllers, [startable()], probe, FakeSupervisor())
    probe.hold(qtbot, controller)
    controller.set_records([replace(startable(), socket_path="/run/a.sock")])
    probe.deliver(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN

    one_poll(qtbot, controller)
    # Somebody listens there, and nobody names who.
    assert controller.rows()[0].status is ProjectStatus.PORT_BLOCKED


@pytest.mark.parametrize("verb", ["start", "stop"])
def test_a_finished_docker_command_does_not_wait_out_an_outage(
    compose_world, verb: str
) -> None:
    """The same outage, second, where Docker's reading waits for a poll.

    Dies on ending the overlay only where the outage came first."""
    world = compose_world()
    if verb == "stop":
        world.has(WEB, held={8080})
        world.settle()
    else:
        world.start()

    def unreadable(sockets: Collection[str] = ()) -> PortSnapshot:
        raise ProbeError("socket table unavailable")

    world.probe.snapshot = unreadable
    if verb == "stop":
        world.controller.stop_project(world.folder)
    else:
        world.supervisor.ups.pop(world.folder)(ComposeOutcome(0))
    assert world.controller._overlays

    world.wait(lambda: not world.controller._overlays)


def test_a_docker_restart_whose_start_is_refused_in_an_outage_ends(
    compose_world,
) -> None:
    world = compose_world()
    world.has(WEB, held={8080})
    world.settle()
    world.supervisor.refusal = PortAlreadyBound(8080)
    world.controller.restart_project(world.folder)

    def unreadable(sockets: Collection[str] = ()) -> PortSnapshot:
        raise ProbeError("socket table unavailable")

    world.probe.snapshot = unreadable
    world.controller._on_probe_error(ProbeError("socket table unavailable"))
    assert world.status is ProjectStatus.STOPPING
    world.said.clear()

    world.wait(lambda: bool(world.said))

    assert world.controller._overlays == {}


# --- LWSM-1628 § 4.6: a start that has just ended may not have settled ---------

GONE = {"state": "exited", "ports": ""}


def soon(world: ComposeWorld) -> None:
    """The next poll, a second on."""
    world.now[0] += 1
    world.settle()


def test_a_web_container_that_exits_at_once_never_reads_running(compose_world) -> None:
    """INV-22 of LWSM-1628. The reading after `up` caught it alive with its port
    let go already: `running (wrong port)`, with Open enabled, for five seconds.

    Dies on believing that reading."""
    world = compose_world()
    ended: list[object] = []
    world.controller.stopped_on_its_own.connect(ended.append)
    world.start()
    world.has(WEB)
    world.finish()
    assert world.status is ProjectStatus.STARTING
    assert not world.controller.rows()[0].managed
    assert world.said == []

    world.has(GONE)
    soon(world)

    assert world.status is ProjectStatus.STOPPED
    assert world.said == ["site did not stay up: its log says why"]
    assert ended == [], "told twice"


@pytest.mark.parametrize(
    ("containers", "expected"),
    [([WEB], WRONG_PORT), ([GONE, DATABASE], ProjectStatus.FAILED)],
    ids=["its port never held", "its web container ended"],
)
def test_a_start_that_does_not_settle_is_told_after_a_few_seconds(
    compose_world, containers, expected
) -> None:
    """INV-22 of LWSM-1628: `starting` is not for ever, and nor is the faster
    pace. Dies on doubting without end, and on doubting anew each time."""
    world = compose_world()
    world.start()
    world.has(*containers)
    world.finish()
    asked = len(world.asked("ps"))
    for second in range(1, compose.COMPOSE_SETTLE_SECONDS):
        soon(world)
        assert world.status is ProjectStatus.STARTING, second
        assert len(world.asked("ps")) == asked + second
    soon(world)
    assert world.status is expected
    assert world.said == (
        [] if expected is WRONG_PORT else ["site did not stay up: its log says why"]
    )

    asked = len(world.asked("ps"))
    for _ in range(4):
        soon(world)
        assert world.status is expected
    assert len(world.asked("ps")) <= asked + 1, "still asked every second"


def test_a_server_on_another_port_it_holds_is_believed_at_once(compose_world) -> None:
    """INV-22 of LWSM-1628: nothing passing there, so nothing is waited for."""
    world = compose_world(port_override=8123)
    world.start()
    world.has(WEB, held={8080})
    world.finish()
    assert world.status is WRONG_PORT


@pytest.mark.parametrize("comes_up", [True, False], ids=["comes up", "does not"])
def test_a_script_whose_containers_are_not_up_yet_is_not_failed(
    compose_world, comes_up: bool
) -> None:
    """INV-22 of LWSM-1628. Docker takes the port before it calls the container up,
    and until then the ones from last time read `exited`: the port was held, by
    nobody that could be named, beside a live script. That read `failed` until the
    next reading, five seconds on, of a start that was well.

    Dies on believing that reading."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(GONE, GONE | {"image": "postgres:17"}, held={8080})
    world.settle()
    assert world.status is ProjectStatus.STARTING

    if comes_up:
        world.has(WEB, DATABASE, held={8080, 5432})
        soon(world)
        assert world.status is RUNNING
        asked = len(world.asked("ps"))
        for _ in range(4):
            soon(world)
        assert len(world.asked("ps")) == asked, "still asked every second"
        return
    for _ in range(compose.COMPOSE_SETTLE_SECONDS):
        soon(world)
    assert world.status is FAILED


@pytest.mark.parametrize("comes_up", [True, False], ids=["comes up", "does not"])
def test_a_script_that_ends_before_its_containers_are_up_has_not_failed_yet(
    compose_world, comes_up: bool
) -> None:
    """INV-22 of LWSM-1628, for `up --detach`: its end is kept in mind while the
    start settles, and Docker is asked for as long as that, not twice."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    stopped: list[object] = []
    world.controller.stopped_on_its_own.connect(stopped.append)
    seen: list[ProjectStatus] = []
    world.controller.projects_changed.connect(lambda: seen.append(world.status))
    world.has(GONE, held={8080})
    end_script(world)
    world.settle()
    for second in range(compose.COMPOSE_SETTLE_SECONDS):
        assert world.status is ProjectStatus.STARTING
        if comes_up and second == 2:
            world.has(WEB, held={8080})
            soon(world)
            break
        soon(world)

    if comes_up:
        assert set(seen) <= {ProjectStatus.STARTING, RUNNING}
        assert (world.status, stopped) == (RUNNING, [])
    else:
        assert FAILED in seen
        assert (world.status, stopped) == (PORT_BLOCKED, [("site",)])


# --- LWSM-1635: a project listed through a link --------------------------------


class ResolvingSupervisor(FakeSupervisor):
    """Keyed as the real one is: by the project's resolved folder."""

    def start(self, project, *args, **kwargs):
        return super().start(Path(project).resolve(), *args, **kwargs)

    def stop_async(self, project, **kwargs):
        return super().stop_async(Path(project).resolve(), **kwargs)

    def owns_pid(self, project, pid):
        return super().owns_pid(Path(project).resolve(), pid)

    def exited(self, project):
        return super().exited(Path(project).resolve())


@pytest.fixture
def linked(controllers, tmp_path, monkeypatch):
    """A project whose record goes through a link, its supervisor and probe."""
    adopted(monkeypatch, RecordingDrive(), None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    (tmp_path / "folder").mkdir()
    link = tmp_path / "link"
    link.symlink_to("folder")
    supervisor = ResolvingSupervisor()
    supervisor.child_pids[link.resolve()] = 1290
    probe = HeldProbe({})
    controller = supervised(
        controllers, [replace(startable(), path=link)], probe, supervisor
    )
    return controller, supervisor, probe


def test_a_project_listed_through_a_link_is_ours_to_stop(qtbot, linked) -> None:
    """The supervisor names a project by its resolved folder and the record by the
    path it was given, and the two were compared: the app's own server read as a
    stranger's, and Stop refused it.

    Dies on comparing them as they are."""
    controller, supervisor, probe = linked
    path = controller.records()[0].path
    controller.start_project(path)
    one_poll(qtbot, controller)
    controller._drop_overlay(path)
    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert controller.rows()[0].supervised

    probe.holders = {8123: 1290}
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.RUNNING, "its port not learned"
    assert controller.records()[0].confirmed_port == 8123
    assert [row.path for row in controller.stop_all_split()[0]] == [path]
    assert controller._adopted_logs() == (), "its log is rotated twice"

    controller.restart_project(path)
    probe.holders = {}
    supervisor.futures[0].set_result(StopOutcome(exit_code=0))
    qtbot.waitUntil(lambda: len(supervisor.started) == 2, timeout=5000)
    controller.stop_project(path)
    assert supervisor.stopped == [path.resolve()] * 2


@pytest.mark.parametrize("known_as", ["reaped", "gone"])
def test_a_linked_project_s_exit_is_judged(qtbot, linked, known_as: str) -> None:
    """Dies on taking the upkeep's paths for the records'."""
    controller, supervisor, _probe = linked
    path = controller.records()[0].path
    ended: list[object] = []
    controller.stopped_on_its_own.connect(ended.append)
    controller.start_project(path)
    one_poll(qtbot, controller)
    key = path.resolve()
    if known_as == "reaped":
        supervisor._running.clear()
        supervisor.reap_exited = lambda: {key: 0}
    else:
        supervisor.exited_projects = {key}
        supervisor.group_alive = lambda project: False
    one_poll(qtbot, controller)

    assert controller._overlays == {}
    if known_as == "reaped":
        assert ended == [("a",)]


def test_a_linked_project_is_offered_again(qtbot, linked) -> None:
    """The record of started servers holds resolved folders too."""
    controller, _supervisor, _probe = linked
    path = controller.records()[0].path
    offered: list[object] = []
    controller.restore_offered.connect(offered.append)
    controller.offer_restore([path.resolve()])
    one_poll(qtbot, controller)
    assert offered == [(path,)]


def test_a_linked_script_that_runs_is_asked_about_as_one(
    compose_world, monkeypatch, tmp_path
) -> None:
    """Of a script that no longer runs, Docker is asked twice about a held port."""
    world = compose_world(argv=SCRIPT)
    link = tmp_path / "link"
    link.symlink_to("site")
    world.controller.set_records(
        [replace(world.controller.records()[0], path=link, name="site")]
    )
    world.supervisor._running[world.folder] = object()
    world.has({"state": "created", "ports": ""}, held={8080})
    for _ in range(4):
        world.later()
    assert len(world.asked("ps")) == 4


def test_nothing_compares_the_supervisor_s_paths_with_the_records() -> None:
    """Every question goes through `_running`, or a linked project is missed there.

    `_do_upkeep` asks too: it hands those paths back to the supervisor, and its
    answer goes through `_records_of`. And `set_records` asks which of the folders
    it remembers for the records still have a child."""
    source = Path(controller_module.__file__).read_text(encoding="utf-8")
    askers = [
        function.name
        for function in ast.walk(ast.parse(source))
        if isinstance(function, ast.FunctionDef)
        for node in ast.walk(function)
        if isinstance(node, ast.Attribute)
        and node.attr == "running"
        and ast.unparse(node.value).endswith("supervisor")
    ]
    assert sorted(askers) == ["_do_upkeep", "_running", "set_records"]


def test_a_link_led_elsewhere_is_followed_after_a_rescan(linked, tmp_path) -> None:
    controller, _supervisor, _probe = linked
    path = controller.records()[0].path
    assert controller._records_of([tmp_path / "folder"]) == {path}
    (tmp_path / "next").mkdir()
    path.unlink()
    path.symlink_to("next")
    controller.set_records(controller.records())
    assert controller._records_of([tmp_path / "next"]) == {path}
    assert controller._records_of([tmp_path / "folder"]) == set()


# --- LWSM-1635: what a Start, a Restart and Stop all check first ---------------


@pytest.mark.parametrize("kind", ["child", "unit"])
def test_a_restart_onto_a_claimed_port_stops_nothing(
    qtbot, controllers, monkeypatch, kind: str
) -> None:
    """ADR-0005 refuses a later claimant's Start. A child's Restart stopped it and
    was refused then; a unit's was not refused at all.

    Dies on asking after the stop, or not for a unit."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, "project-a.service" if kind == "unit" else None)
    supervisor = FakeSupervisor()
    first = startable("first", 6006)
    ours = replace(startable(), unit="project-a.service" if kind == "unit" else None)
    probe = HoldingProbe({5005: 1290})
    controller = supervised(controllers, [first, ours], probe, supervisor)
    if kind == "child":
        controller.start_project(PROJECT_A)
    one_poll(qtbot, controller)
    controller.set_records([first, replace(ours, port_override=6006)])
    messages = told(controller)

    controller.restart_project(PROJECT_A)

    assert len(messages) == 1 and "is claimed by first" in messages[0]
    assert controller._service_pool.waitForDone(5000)
    assert (drive.calls, supervisor.stopped) == ([], [])


def test_stop_all_stops_what_has_not_come_up_yet(
    qtbot, controllers, monkeypatch
) -> None:
    """Our own server that was still starting, or whose port a stranger took, was
    neither stopped nor named: the user was told all were, and one came up later.

    Dies on looking at running rows alone."""
    adopted(monkeypatch, RecordingDrive(), None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    supervisor = FakeSupervisor()
    names = ["starting", "failed", "unseen", "stopping", "stopped", "blocked"]
    records = [startable(name, 5000 + n) for n, name in enumerate(names)]
    records[2] = replace(records[2], port=None)
    unit = replace(startable("unit", 5010), argv=(), unit="unit.service")
    probe = HoldingProbe({5001: 4242, 5005: 4242})
    controller = supervised(controllers, [*records, unit], probe, supervisor)
    for one in records[:4]:
        controller.start_project(one.path)
    controller.start_project(unit.path)
    one_poll(qtbot, controller)
    controller.stop_project(records[3].path)
    assert controller.rows()[1].status is ProjectStatus.FAILED
    assert controller.rows()[2].status is ProjectStatus.UNKNOWN

    ours, left = controller.stop_all_split()

    assert [row.name for row in ours] == ["starting", "failed", "unseen", "unit"]
    assert left == []
    supervisor.stopped.clear()
    controller.stop_all([row.path for row in controller.rows()])
    assert supervisor.stopped == [one.path for one in records[:3]]
    assert controller.rows()[-1].status is ProjectStatus.STOPPING


def test_a_held_login_start_whose_port_is_a_stranger_s_is_missed(
    compose_world,
) -> None:
    """LWSM-1628 § 4.9: it waits for Docker to say who holds the port, and is then
    a missed one. It was dropped with nothing said."""
    world = compose_world(start_at_login=True)
    world.has(held={8080})
    world.controller.request_login_starts()
    world.settle()
    world.settle()
    assert world.status is PORT_BLOCKED
    assert world.controller.login_missed == ("site",)


def test_stop_all_leaves_a_stop_at_work_alone(compose_world) -> None:
    """Its containers are up until Docker is done, so the row is still ours."""
    world = compose_world()
    world.has(WEB, held={8080})
    world.settle()
    assert len(world.controller.stop_all_split()[0]) == 1
    world.controller.stop_project(world.folder)
    assert world.controller.rows()[0].supervised
    assert world.controller.stop_all_split() == ([], [])
    world.wait(lambda: not world.controller._compose_stopping)


@pytest.mark.parametrize("ok", [True, False], ids=["done", "failed"])
def test_a_verb_given_to_systemd_is_in_the_log(monkeypatch, caplog, ok: bool) -> None:
    """design.md § Observability. Only a verb that raised was logged (LWSM-1635)."""
    with caplog.at_level("INFO", logger="lwsm.controller"):
        run_unit_task(monkeypatch, "stop", RecordingDrive(ok, "Job canceled"))
    assert "systemctl stop a.service for a: " + (
        "done" if ok else "failed, Job canceled"
    ) in [one.getMessage() for one in caplog.records]


def test_a_foreign_stop_names_its_project_in_the_log(monkeypatch, caplog) -> None:
    monkeypatch.setattr(
        controller_module, "stop_tree", lambda tree: controller_module.TreeOutcome()
    )
    with caplog.at_level("INFO", logger="lwsm.controller"):
        controller_module._TreeStopTask(PROJECT_A, None, _QuietSignals()).run()
    assert "stopping what holds the port of a, not started here" in caplog.text


# --- LWSM-1635: a quit while stops are at work ---------------------------------


def test_every_script_told_to_stop_is_the_supervisor_s_at_once(
    controllers, tmp_path
) -> None:
    """The supervisor's close waits for the stops it was given. A fifth script's was
    still in a queue of the controller's, behind four that waited for Docker, so a
    quit then left that script running with its row at `stopping`.

    Dies on handing the stop over from the queue."""
    docker, supervisor = FakeDocker(), FakeSupervisor()
    docker.gate.clear()
    names = [f"p{n}" for n in range(controller_module.COMPOSE_THREADS + 2)]
    records = [
        replace(startable(name, 6000 + n), path=tmp_path / name)
        for n, name in enumerate(names)
    ]
    controller = ProjectController(records, FakeProbe(), supervisor, docker=docker)
    controllers.append(controller)
    try:
        for one in records:
            controller.start_project(one.path)
            controller._script_containers[one.path] = frozenset({"site"})
            controller.stop_project(one.path)
        assert supervisor.stops_asked == [one.path for one in records]
    finally:
        docker.gate.set()
        assert controller._compose_pool.waitForDone(5000)


def test_a_script_stop_that_cannot_begin_is_told(compose_world) -> None:
    """As an ordinary one is: the executor refuses once it is shut down."""
    world = compose_world(argv=SCRIPT)
    run_script(world)
    world.has(WEB, held={8080})
    world.settle()
    world.supervisor.stop_refusal = RuntimeError("cannot schedule new futures")
    world.controller.stop_project(world.folder)
    world.wait(lambda: bool(world.said))
    assert "cannot schedule new futures" in world.said[0]
    assert world.status is not ProjectStatus.STOPPING


def test_a_quit_waits_for_every_foreign_stop(controllers, monkeypatch) -> None:
    """The user said yes to ending those processes. A quit gave them two seconds,
    less than the grace before SIGKILL, and a third had not begun.

    Dies on the shared wait, and on the shared queue."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 50)
    release, ended = threading.Event(), []

    def stop_tree(tree):
        assert release.wait(10)
        ended.append(tree)
        return controller_module.TreeOutcome()

    monkeypatch.setattr(controller_module, "stop_tree", stop_tree)
    names = ["a", "b", "c"]
    controller = supervised(
        controllers, [startable(name) for name in names], FakeProbe(), FakeSupervisor()
    )
    for name in names:
        controller.stop_foreign_tree(Path(f"/srv/{name}"), name)
    later = threading.Timer(0.3, release.set)
    later.start()
    try:
        controller.stop()
        assert sorted(ended) == names
    finally:
        later.cancel()
        release.set()
        controller_module.wait_for_abandoned_pools(5000)


def test_a_start_waits_for_the_stop_clicked_before_it_though_that_is_queued(
    qtbot, controllers, monkeypatch
) -> None:
    """With every stop thread busy, a Start overtook the Stop clicked before it, and
    that Stop then ended the server just started.

    Dies on counting a stop only once it is at work."""
    names = [f"p{n}" for n in range(controller_module.UNIT_STOP_THREADS + 1)]
    drive = HeldDrive(*[True] * (len(names) + 1))
    adopted(monkeypatch, drive, None)
    records = [
        replace(startable(name, 5000 + n), argv=(), unit=f"{name}.service")
        for n, name in enumerate(names)
    ]
    controller = supervised(controllers, records, FakeProbe(), FakeSupervisor())
    done: list[tuple[str, str]] = []
    controller.action_done.connect(lambda path, verb: done.append((path.name, verb)))
    for name in names:
        controller.stop_project(Path(f"/srv/{name}"))
    last = names[-1]
    controller.start_project(Path(f"/srv/{last}"))
    try:
        # The start has its thread by now, and may not use it yet.
        assert not controller._service_pool.waitForDone(200)
        assert ("start", f"{last}.service") not in drive.calls
        drive.release.set()
        qtbot.waitUntil(lambda: (last, "start") in done, timeout=5000)
    finally:
        drive.release.set()
    assert [verb for verb, unit in drive.calls if unit == f"{last}.service"] == [
        "stop",
        "start",
    ]


def test_a_quit_begins_the_queued_unit_stops_and_no_start(
    qtbot, controllers, monkeypatch
) -> None:
    """A Stop still waiting for its turn was lost with the app. A Start or Restart
    that has not begun is no longer wanted.

    Dies on leaving the queue as it is, and on beginning a start from it."""
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 200)
    names = [f"p{n}" for n in range(controller_module.UNIT_STOP_THREADS + 2)]
    drive = HeldDrive(*[True] * len(names))
    adopted(monkeypatch, drive, None)
    records = [
        replace(startable(name, 5000 + n), argv=(), unit=f"{name}.service")
        for n, name in enumerate(names)
    ]
    controller = supervised(controllers, records, FakeProbe(), FakeSupervisor())
    for name in names:
        controller.stop_project(Path(f"/srv/{name}"))
    # Each waits for its unit's Stop, which is at work.
    controller.start_project(Path("/srv/p0"))
    controller._run_service_verb(Path("/srv/p1"), "restart", "p1.service")
    try:
        controller.stop()
        begun = sorted(("stop", f"{name}.service") for name in names)
        # None has ended, so each began on a thread of its own. A busy machine may
        # take longer over that than the quit waits.
        qtbot.waitUntil(lambda: len(drive.calls) >= len(begun), timeout=5000)
        assert sorted(drive.calls) == begun
        drive.release.set()
        assert controller_module.wait_for_abandoned_pools(5000) == 0
        assert sorted(drive.calls) == begun
    finally:
        drive.release.set()


# --- LWSM-1635: what a cold review of the above found --------------------------

STRANGER = 4242


def unit_start_on_a_held_port(controllers, monkeypatch, refusal, **patches):
    """Start a project bound to `A_UNIT` where the pre-flight raises `refusal`."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "inactive")
    for name, answer in patches.items():
        monkeypatch.setattr(controller_module, name, answer, raising=False)
    bound = replace(startable(), argv=(), unit=A_UNIT)
    controller = supervised(
        controllers, [bound], FakeProbe(), FakeSupervisor(refusal=refusal)
    )
    return controller, drive, told(controller)


@pytest.mark.parametrize(
    ("refusal", "patches"),
    [
        (PortAlreadyBound(5005), {}),
        (ProbeError("no table"), {}),
        (
            PortAlreadyBound(5005, STRANGER),
            {"is_user_manager": lambda pid: pid == STRANGER},
        ),
        (
            SocketAlreadyBound("/run/a.sock", STRANGER),
            {"is_user_manager": lambda pid: pid == STRANGER},
        ),
        (
            PortAlreadyBound(5005, STRANGER),
            {
                "runs_in_unit": lambda pid, unit: unit == A_UNIT,
                "unit_state": lambda unit: "activating",
            },
        ),
        (PortAlreadyBound(5005, STRANGER), {"unit_state": lambda unit: "active"}),
        (PortAlreadyBound(5005, STRANGER), {"unit_state": lambda unit: "reloading"}),
    ],
    ids=[
        "nobody named",
        "no port table",
        "its own .socket unit, port",
        "its own .socket unit, socket",
        "its own process, slow to start",
        "already active",
        "reloading",
    ],
)
def test_systemd_decides_about_a_unit_s_start_unless_a_stranger_is_in_the_way(
    qtbot, controllers, monkeypatch, refusal, patches
) -> None:
    """A unit started by its own `.socket` unit has the user's service manager on
    its port before it runs, and was refused at every Start.

    Dies on refusing whatever holds the port."""
    controller, drive, messages = unit_start_on_a_held_port(
        controllers, monkeypatch, refusal, **patches
    )

    assert controller.start_project(PROJECT_A)

    qtbot.waitUntil(lambda: drive.calls == [("start", A_UNIT)], timeout=5000)
    assert messages == []


@pytest.mark.parametrize(
    ("refusal", "offers"),
    [
        (PortAlreadyBound(5005, STRANGER), [PROJECT_A]),
        (SocketAlreadyBound("/run/a.sock", STRANGER), []),
    ],
    ids=["port", "socket"],
)
def test_a_unit_s_start_names_the_stranger_in_its_way(
    qtbot, controllers, monkeypatch, refusal, offers
) -> None:
    """As every other Start does (design.md § Data flow): nothing is started, the
    holder is named, and another port is offered."""
    controller, drive, messages = unit_start_on_a_held_port(
        controllers, monkeypatch, refusal
    )
    taken: list[Path] = []
    controller.port_taken.connect(taken.append)

    controller.start_project(PROJECT_A)

    qtbot.waitUntil(lambda: bool(messages), timeout=5000)
    assert len(messages) == 1 and str(STRANGER) in messages[0]
    assert "could not start" not in messages[0]
    assert taken == offers
    assert controller._overlays == {}
    assert drive.calls == []


class GatedDrive(RecordingDrive):
    """A `systemctl` whose every call ends only when the test lets that one end."""

    def __init__(self) -> None:
        super().__init__()
        self.gates: list[threading.Event] = []
        self.over = False
        self.lock = threading.Lock()

    def __call__(self, verb: str, unit: str, **kwargs: object):
        gate = threading.Event()
        # The gate comes last: a test that sees it may read the call, or change
        # how the next one ends. Together, so that both lists have one order.
        with self.lock:
            outcome = super().__call__(verb, unit, **kwargs)
            self.gates.append(gate)
        if self.over:
            gate.set()
        assert gate.wait(10), "the test never let the verb end"
        return outcome

    def end(self, number: int) -> None:
        self.gates[number].set()


@pytest.fixture
def gated(controllers, monkeypatch):
    """A project bound to `A_UNIT`, and a `systemctl` that waits to be let go."""
    drive = GatedDrive()
    adopted(monkeypatch, drive, None)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "activating")
    bound = replace(startable(), argv=(), unit=A_UNIT)
    controller = supervised(controllers, [bound], FakeProbe(), FakeSupervisor())
    try:
        yield controller, drive
    finally:
        drive.over = True
        for gate in drive.gates:
            gate.set()
        controller._service_pool.waitForDone(5000)
        controller._unit_stop_pool.waitForDone(5000)


def test_a_unit_s_stop_does_not_wait_for_its_start(qtbot, gated) -> None:
    """Stop is the way out of a start that hangs. It stood behind that start's
    command instead, for up to its whole limit, and a Quit then lost it.

    And its `stopping` stands until the command is over: the port of a server that
    never came up is free from the first moment.

    Dies on one lock for all of a unit's verbs, and on settling by the port."""
    controller, drive = gated
    controller.start_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 1, timeout=5000)

    controller.stop_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 2, timeout=5000)
    assert drive.calls == [("start", A_UNIT), ("stop", A_UNIT)]
    one_poll(qtbot, controller)
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    # The start cleans up after itself first, and only then the stop after it.
    drive.end(1)
    qtbot.wait(100)
    assert len(drive.gates) == 2
    drive.end(0)
    qtbot.waitUntil(lambda: len(drive.gates) == 3, timeout=5000)
    assert drive.calls[2] == ("stop", A_UNIT), (
        "a start sent just after the stop runs on"
    )
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        drive.end(2)
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STOPPED


def test_a_unit_s_start_waits_for_its_stop_and_yields_to_a_later_one(
    qtbot, gated
) -> None:
    """Start, clicked while a Stop is at work, runs after it. A Stop clicked after
    that is the user's last word, so the waiting start is not made at all.

    Dies on starting beside a stop, and on starting after a later one."""
    controller, drive = gated
    controller.stop_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 1, timeout=5000)
    controller.start_project(PROJECT_A)
    qtbot.wait(100)
    assert drive.calls == [("stop", A_UNIT)]

    controller.stop_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 2, timeout=5000)
    drive.end(0)
    drive.end(1)
    assert controller._unit_stop_pool.waitForDone(5000)
    assert controller._service_pool.waitForDone(5000)
    assert drive.calls == [("stop", A_UNIT)] * 2

    controller.start_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 3, timeout=5000)
    assert drive.calls[-1] == ("start", A_UNIT)


def test_a_unit_with_no_known_port_reads_stopping_until_it_is_stopped(
    qtbot, gated
) -> None:
    """There is no port to wait for, but there is a command."""
    controller, drive = gated
    controller.set_records([replace(controller.records()[0], port=None)])
    controller.stop_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 1, timeout=5000)
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STOPPING

    with qtbot.waitSignal(controller.action_done, timeout=5000):
        drive.end(0)
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN


@pytest.mark.parametrize("asked", ["before the new start", "during the old one"])
def test_an_earlier_start_s_unit_watch_does_not_judge_the_next(
    qtbot, gated, monkeypatch, asked: str
) -> None:
    """The unit reads `inactive` until systemd gets to it. A watch, or a question
    still out, from the start before then called this one failed.

    Dies on keeping the watch, and on taking an answer to an earlier question."""
    controller, drive = gated
    answer, let_go = threading.Event(), threading.Event()

    def unit_state(unit: str) -> str:
        answer.set()
        assert let_go.wait(10)
        return "inactive"

    messages = told(controller)
    controller.start_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 1, timeout=5000)
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        drive.end(0)
    monkeypatch.setattr(controller_module, "unit_state", unit_state)
    if asked == "during the old one":
        controller._check_watched_unit()
        assert answer.wait(5)
    controller._clear_overlay(PROJECT_A)

    controller.start_project(PROJECT_A)
    controller._check_watched_unit()
    if asked == "during the old one":
        # Its command has ended, so this start is watched by now.
        qtbot.waitUntil(lambda: len(drive.gates) == 2, timeout=5000)
        with qtbot.waitSignal(controller.action_done, timeout=5000):
            drive.end(1)
    let_go.set()
    qtbot.waitUntil(lambda: not controller._unit_checks_in_flight, timeout=5000)

    assert controller.rows()[0].status is ProjectStatus.STARTING
    assert messages == []


def test_stop_all_leaves_a_row_that_reads_stopped(compose_world) -> None:
    """A database left up is the project's own, but its row reads `stopped` and
    offers no Stop, so Stop all must not take it down unseen.

    Dies on asking only whose the row is."""
    world = compose_world()
    world.has(DATABASE, WEB, held={8080, 5432})
    world.settle()
    world.has(DATABASE, held={5432})
    world.later()
    world.settle()
    row = world.controller.rows()[0]
    assert row.status is ProjectStatus.STOPPED and row.supervised

    assert world.controller.stop_all_split() == ([], [])
    world.controller.stop_all([row.path])
    world.quiet()
    assert world.asked("stop") == []


@pytest.mark.parametrize("rescan", [False, True], ids=["as listed", "after a rescan"])
def test_a_link_led_elsewhere_still_reaches_the_server_that_runs(
    qtbot, linked, tmp_path, rescan: bool
) -> None:
    """The supervisor holds the server under the folder the link named at the
    Start. Asked by the link, it looked in the new folder, found nothing, and the
    Stop ended as one that had worked.

    Dies on asking the supervisor by the record's own path."""
    controller, supervisor, probe = linked
    path = controller.records()[0].path
    controller.start_project(path)
    one_poll(qtbot, controller)
    probe.holders = {8123: 1290}
    (tmp_path / "next").mkdir()
    path.unlink()
    path.symlink_to("next")
    if rescan:
        controller.set_records(controller.records())
    one_poll(qtbot, controller)
    row = controller.rows()[0]
    assert row.status is ProjectStatus.RUNNING
    assert row.managed and row.supervised
    assert controller.records()[0].confirmed_port == 8123

    controller.stop_project(path)
    assert supervisor.stopped == [tmp_path / "folder"]
    probe.holders = {}
    supervisor.futures[-1].set_result(StopOutcome(exit_code=0))
    one_poll(qtbot, controller)

    # The next one runs in the folder the link names now.
    controller.start_project(path)
    assert controller._running() == {path}
    assert controller._held_as(path) == tmp_path / "next"


def test_the_upkeep_is_told_the_folder_a_link_s_log_belongs_to(linked) -> None:
    """It compares with the folders the supervisor holds by now."""
    controller, supervisor, _probe = linked
    path = controller.records()[0].path
    folder = path.resolve()
    assert controller._records_of([folder]) == {path}
    controller._statuses[path] = ProjectStatus.RUNNING_FOREIGN
    assert controller._adopted_logs() == ((folder, "a"),)


def test_an_exit_a_reading_could_not_judge_waits_for_the_next(
    qtbot, controllers, monkeypatch
) -> None:
    """The user changed the port while the reading was out, so it said nothing of
    the row, and the news of the exit was used up with it.

    Dies on dropping it whatever the row reads."""
    adopted(monkeypatch, RecordingDrive(), None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    probe = HeldProbe({})
    supervisor = FakeSupervisor()
    controller = supervised(controllers, [startable()], probe, supervisor)
    gone: list[object] = []
    controller.stopped_on_its_own.connect(gone.append)
    controller.start_project(PROJECT_A)
    controller._drop_overlay(PROJECT_A)
    supervisor._running.clear()
    controller._on_upkeep(
        controller_module._Upkeep(reaped=frozenset({PROJECT_A})), False
    )
    probe.hold(qtbot, controller)
    controller.set_records([replace(controller.records()[0], port_override=6006)])
    probe.deliver(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.UNKNOWN
    assert gone == []

    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.FAILED
    assert gone == [("a",)]


def test_a_quit_gives_every_foreign_stop_its_grace_at_once(
    controllers, monkeypatch
) -> None:
    """However many the user confirmed. Those behind the first few began theirs
    when the quit had already used its time.

    Dies on leaving the queue as it is."""
    names = [f"p{n}" for n in range(controller_module.TREE_STOP_THREADS + 2)]
    together = threading.Barrier(len(names))
    begun: list[str] = []

    def stop_tree(tree):
        together.wait(5)
        begun.append(tree)
        return controller_module.TreeOutcome()

    monkeypatch.setattr(controller_module, "stop_tree", stop_tree)
    controller = supervised(
        controllers, [startable(name) for name in names], FakeProbe(), FakeSupervisor()
    )
    for name in names:
        controller.stop_foreign_tree(Path(f"/srv/{name}"), name)
    controller.stop()
    assert sorted(begun) == sorted(names)


def test_a_quit_begins_every_queued_compose_stop_and_waits_for_none(
    controllers, monkeypatch, tmp_path
) -> None:
    """Stop all on more Compose projects than have a thread, then Quit: those still
    queued were never sent to Docker, and their containers ran on. And the app let
    go of its socket only after the waits, so opening it again did nothing.

    Dies on leaving the queue as it is, and on waiting in `begin_quit`."""
    count = controller_module.COMPOSE_THREADS + 2
    together = threading.Barrier(count + 1)
    monkeypatch.setattr(
        controller_module, "_compose_stop", lambda *_args: together.wait(10)
    )
    records = [
        ProjectRecord(path=tmp_path / f"p{n}", name=f"p{n}", port=5000 + n, argv=UP)
        for n in range(count)
    ]
    controller = supervised(controllers, records, FakeProbe(), FakeSupervisor())
    for one in records:
        controller._stop_compose(one)

    controller.begin_quit()

    # The last to arrive: every stop is at work now, and none had ended.
    together.wait(10)
    assert controller._compose_pool.waitForDone(5000)


@pytest.mark.parametrize("argv", [("./start.sh",), UP])
def test_a_start_on_a_dead_mount_is_refused_and_does_not_hang(
    controllers, dead_mount, argv
) -> None:
    """A Compose Start, a custom command and the look at a launcher ask on the
    window's own thread.

    Dies on a resolve with no limit in any of them."""
    path = Path(dead_mount.path) / "site"
    command = '{"label": "Go", "kind": "run_command", "argv": ["make"]}'
    one = ProjectRecord(
        path=path, name="site", port=5005, argv=argv, actions=(command,)
    )
    controller = supervised(controllers, [one], FakeProbe(), FakeSupervisor())
    messages = told(controller)
    refusal = "site: its folder did not answer in time"

    assert controller.launcher_check(path) == refusal
    assert not controller.run_action(path, 0)
    if argv == UP:
        assert not controller.start_project(path)
    assert set(messages) == {refusal}
    assert dead_mount.held == []


def test_a_command_naming_a_dead_mount_is_refused_and_does_not_hang(
    controllers, dead_mount, tmp_path
) -> None:
    """LWSM-1695. The project's folder answers; a folder the command names does not.

    Dies on a fingerprint with no limit."""
    command = (
        '{"label": "Copy", "kind": "run_command", '
        f'"argv": ["rsync", "-a", ".", "{dead_mount.path}/backup"]}}'
    )
    one = ProjectRecord(path=tmp_path, name="site", port=5005, actions=(command,))
    controller = supervised(controllers, [one], FakeProbe(), FakeSupervisor())
    messages = told(controller)

    assert not controller.run_action(tmp_path, 0)

    assert messages == ["site: a file or folder it uses did not answer in time"]
    assert dead_mount.held == []


# --- LWSM-1635: what a second review of the above found ------------------------


@pytest.mark.parametrize("state", ["activating", "deactivating", "failed", None])
def test_a_unit_not_up_is_not_started_beside_a_stranger(
    qtbot, controllers, monkeypatch, state
) -> None:
    """With `Restart=always` a unit whose port is taken waits for its next try,
    `activating`, and `systemctl start` answers 0: the user was told nothing.

    Dies on asking only whether the unit has ended."""
    controller, drive, messages = unit_start_on_a_held_port(
        controllers,
        monkeypatch,
        PortAlreadyBound(5005, STRANGER),
        unit_state=lambda unit: state,
    )
    controller.start_project(PROJECT_A)
    qtbot.waitUntil(lambda: bool(messages), timeout=5000)
    assert str(STRANGER) in messages[0] and drive.calls == []


@pytest.fixture
def unit_on_a_port(controllers, monkeypatch):
    """A project bound to `A_UNIT`, whose port process 1290 holds."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "active")
    probe = HoldingProbe({})
    bound = replace(startable(), argv=(), unit=A_UNIT)
    controller = supervised(controllers, [bound], probe, FakeSupervisor())
    return controller, drive, probe


@pytest.mark.parametrize("all_of_them", [False, True], ids=["Stop", "Stop all"])
def test_a_unit_whose_port_the_service_manager_holds_can_be_stopped(
    qtbot, monkeypatch, unit_on_a_port, all_of_them
) -> None:
    """Its `.socket` unit has systemd listen for it. That is no stranger, but Stop
    said the server was not a user service and did nothing.

    Dies on taking the service manager for a holder in no unit."""
    controller, drive, probe = unit_on_a_port
    monkeypatch.setattr(controller_module, "is_user_manager", lambda pid: pid == 1290)
    messages = told(controller)
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        controller.start_project(PROJECT_A)
    confirmed = [row.path for row in controller.stop_all_split()[0]]
    assert confirmed == [PROJECT_A]
    probe.holders = {5005: 1290}
    one_poll(qtbot, controller)
    assert controller._holders == {PROJECT_A: 1290}

    if all_of_them:
        controller.stop_all(confirmed)
    else:
        controller.stop_project(PROJECT_A)

    qtbot.waitUntil(lambda: drive.calls[1:] == [("stop", A_UNIT)], timeout=5000)
    assert messages == []


def test_a_stop_says_that_the_next_connection_starts_the_service_again(
    qtbot, monkeypatch, unit_on_a_port
) -> None:
    """ "Stopped" would be untrue: the port still answers, and the server is back
    with the next connection."""
    controller, drive, probe = unit_on_a_port
    probe.holders = {5005: None}
    monkeypatch.setattr(
        controller_module,
        "drive_unit",
        lambda verb, unit: replace(drive(verb, unit), listening=("a.socket",)),
    )
    messages, done = told(controller), []
    controller.action_done.connect(lambda _path, verb: done.append(verb))

    controller.stop_project(PROJECT_A)
    qtbot.waitUntil(lambda: bool(messages or done), timeout=5000)
    assert done == [] and len(messages) == 1
    assert "a.socket" in messages[0] and "next connection" in messages[0]
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.PORT_BLOCKED


@pytest.mark.parametrize("state", ["inactive", "active"])
def test_a_unit_gone_by_its_second_stop_was_stopped_by_the_first(
    qtbot, gated, monkeypatch, state
) -> None:
    """systemd forgets some units once they have stopped, and answers a second Stop
    with "not loaded" (seen 2026-12-22). A unit still up was not stopped.

    Dies on telling the second answer whatever the unit is."""
    controller, drive = gated
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: state)
    messages, done = told(controller), []
    controller.start_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 1, timeout=5000)
    controller.stop_project(PROJECT_A)
    qtbot.waitUntil(lambda: len(drive.gates) == 2, timeout=5000)
    controller.action_done.connect(lambda _path, verb: done.append(verb))

    drive.ok, drive.rejected, drive.reason = False, True, "Unit not loaded."
    for number in range(3):
        qtbot.waitUntil(lambda n=number: len(drive.gates) > n, timeout=5000)
        drive.end(number)
    qtbot.waitUntil(lambda: bool(messages or done), timeout=5000)
    if state == "inactive":
        assert (messages, done) == ([], ["stop"])
    else:
        assert len(messages) == 1 and "not loaded" in messages[0] and done == []


@pytest.mark.parametrize("port", [5005, None], ids=["on its port", "no port known"])
def test_stop_all_stops_a_unit_that_came_up_while_it_asked(
    qtbot, monkeypatch, unit_on_a_port, port
) -> None:
    """It was on the list the user said yes to, and is the project's own server.
    By then it ran, which only its own Stop covered, so it was left without a word.

    Dies on asking again what a Stop all would list."""
    controller, drive, probe = unit_on_a_port
    if port is None:
        controller.set_records([replace(controller.records()[0], port=None)])
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: A_UNIT)
    messages = told(controller)
    with qtbot.waitSignal(controller.action_done, timeout=5000):
        controller.start_project(PROJECT_A)
    confirmed = [row.path for row in controller.stop_all_split()[0]]
    assert confirmed == [PROJECT_A]
    probe.holders = {5005: 1290}
    one_poll(qtbot, controller)
    up = ProjectStatus.UNKNOWN if port is None else ProjectStatus.RUNNING
    assert controller.rows()[0].status is up

    controller.stop_all(confirmed)

    qtbot.waitUntil(lambda: drive.calls[1:] == [("stop", A_UNIT)], timeout=5000)
    assert messages == []


def test_stop_all_says_which_server_it_left(qtbot, unit_on_a_port) -> None:
    """A stranger took the port of a project on the list, and another project went
    from it. One that has stopped by itself needs no word."""
    controller, drive, probe = unit_on_a_port
    messages = told(controller)
    one_poll(qtbot, controller)
    assert controller.rows()[0].status is ProjectStatus.STOPPED
    controller.stop_all([PROJECT_A])
    assert messages == []

    probe.holders = {5005: 1290}
    one_poll(qtbot, controller)
    controller.stop_all([PROJECT_A, Path("/srv/gone")])
    assert [text.split(" was not stopped")[0] for text in messages] == ["a", "gone"]
    assert drive.calls == []


def test_a_unit_s_stop_does_not_queue_behind_slow_starts(
    qtbot, controllers, monkeypatch
) -> None:
    """Dies on one pool for both."""
    drive = GatedDrive()
    adopted(monkeypatch, drive, None)
    names = [f"p{n}" for n in range(controller_module.SERVICE_THREADS + 1)]
    records = [
        replace(startable(name, 5000 + n), argv=(), unit=f"{name}.service")
        for n, name in enumerate(names)
    ]
    controller = supervised(controllers, records, FakeProbe(), FakeSupervisor())
    try:
        for name in names[1:]:
            controller.start_project(Path(f"/srv/{name}"))
        qtbot.waitUntil(lambda: len(drive.calls) == len(names) - 1, timeout=5000)
        controller.stop_project(Path("/srv/p0"))
        qtbot.waitUntil(lambda: ("stop", "p0.service") in drive.calls, timeout=2000)
    finally:
        drive.over = True
        for gate in drive.gates:
            gate.set()
        controller._service_pool.waitForDone(5000)


# --- LWSM-1478: what the window is told can still be translated ----------------

# What a control character is cleaned to.
BAD = chr(0xFFFD)


@pytest.mark.parametrize(
    ("refusal", "drawn"),
    [
        (
            PortAlreadyBound(5005, holder=None),
            "«a: port 5005 is in use by «a process that cannot be inspected» — "
            "free it, or change this project's port»",
        ),
        (
            SocketAlreadyBound("/run/a\n.sock", 2**23),
            f"«a: /run/a{BAD}.sock is in use by «process 8388608, whose program "
            "could not be read» — free it, or change this project's socket»",
        ),
        # Cleaned, inside the message, and past a name's bound but not its own.
        (
            LauncherRefused(Message("run chmod on %1", "x\n" + "y" * 200)),
            f"«a: «run chmod on x{BAD}{'y' * 200}»»",
        ),
        (
            SupervisorError(Message("%1 gave up", "x" + chr(27))),
            f"«a: «x{BAD} gave up»»",
        ),
        (OSError(Message("no log for %1", "a")), "«a: «no log for a»»"),
        (RuntimeError("plain"), "«a: plain»"),
    ],
    ids=["port", "socket", "launcher", "supervisor", "os", "plain"],
)
def test_a_start_refusal_is_drawn_translated_and_stays_english(
    controllers, refusal: Exception, drawn: str
) -> None:
    controller = supervised(
        controllers, [startable()], FakeProbe(), FakeSupervisor(refusal)
    )
    said = told(controller)

    with marked():
        controller.start_project(Path("/srv/a"))

        assert [shown(text) for text in said] == [drawn]
    assert said == [unmarked(drawn)]


@pytest.mark.parametrize(
    ("error", "bound"),
    [
        (LauncherRefused(Message("run %1", "y" * 9000)), 1100),
        (SupervisorError(Message("run %1", "y" * 9000)), 200),
    ],
    ids=["launcher", "other"],
)
def test_a_reason_past_its_bound_is_cut_in_every_language(
    controllers, error: Exception, bound: int
) -> None:
    """The bound is for text from outside: a translation must not lift it."""
    controller = supervised(
        controllers, [startable()], FakeProbe(), FakeSupervisor(error)
    )
    said = told(controller)

    with marked():
        controller.start_project(Path("/srv/a"))

        assert len(shown(said[0])) < bound
    assert said[0].startswith("a: run yyy")


FIRST = replace(startable(), added="2026-01-01T00:00:00Z")
ON_SOCKET = replace(
    startable("s"), socket_path="/run/s.sock", added="2026-01-01T00:00:00Z"
)
SOCKET_LOSER = replace(
    startable("s2"), socket_path="/run/s.sock", added="2026-06-01T00:00:00Z"
)
PORT_LOSER = replace(startable("b"), added="2026-06-01T00:00:00Z")
NO_LAUNCHER = replace(startable("bare", 5006), argv=())
ANOTHER_HOLDER = (1290, None)


def _service_done(verb: str, reason: str = "", **more: object):
    from lwsm.service import UnitOutcome

    return lambda c: c._on_service_done(
        Path("/srv/a"),
        UnitOutcome(ok=not reason, verb=verb, unit="a.service", reason=reason, **more),
    )


def _restart_met_by_a_socket(controller) -> None:
    """LWSM-1672: the user's own command was to replace the service."""
    controller._restarting.add(Path("/srv/a"))
    _service_done("stop", listening=("a.socket",))(controller)


def _unit_ended(state: str):
    def say(controller) -> None:
        path = Path("/srv/a")
        controller._watched_units[path] = "a.service"
        controller._overlays[path] = ProjectStatus.STARTING
        controller._on_unit_state(path, state)

    return say


@pytest.mark.parametrize(
    ("say", "drawn"),
    [
        (
            lambda c: c.start_project(Path("/srv/gone")),
            "«cannot start gone: nothing to start it with»",
        ),
        (
            lambda c: c.start_project(Path("/srv/bare")),
            "«bare has no launcher recorded — run Rescan first»",
        ),
        (
            lambda c: c.start_project(Path("/srv/b")),
            "«b: port 5005 is claimed by a — change one of their ports first»",
        ),
        (
            lambda c: c.start_project(Path("/srv/s2")),
            "«s2: socket /run/s.sock is claimed by s — change one of their "
            "sockets first»",
        ),
        (
            lambda c: c._ask_about_launcher(
                startable(), LauncherUntrusted(None, ("x",), ""), unattended=True
            ),
            "«a was not started at login: its launcher is new or has changed — "
            "press Start to see it»",
        ),
        (
            lambda c: c.stop_project(Path("/srv/gone")),
            "«cannot stop gone: nothing is supervising it»",
        ),
        (
            lambda c: c.stop_project(Path("/srv/a")),
            "«a was not started by this manager and is not a systemd user "
            "service, so it cannot be stopped from here»",
        ),
        (
            lambda c: c.stop_foreign_tree(Path("/srv/gone"), None),
            "«cannot stop gone: it is no longer listed»",
        ),
        (
            lambda c: c.stop_all([Path("/srv/gone")]),
            "«gone was not stopped: it changed after Stop all asked»",
        ),
        (
            lambda c: c.run_action(Path("/srv/gone"), 0),
            "«cannot run a command for gone»",
        ),
        (
            lambda c: c.run_action(Path("/srv/a"), 0),
            "«a: that menu entry is not a command»",
        ),
        (
            lambda c: c.holder_changed(Path("/srv/a"), ANOTHER_HOLDER),
            "«the server holding a's port changed while you were deciding — "
            "nothing was done; try again»",
        ),
        (
            lambda c: c.holder_changed(Path("/srv/s"), ANOTHER_HOLDER),
            "«the server holding s's socket changed while you were deciding — "
            "nothing was done; try again»",
        ),
        (
            _service_done("start", Message("%1 gave up", "x\n")),
            f"«could not start a: «x{BAD} gave up»»",
        ),
        (
            _service_done("restart", "Job canceled"),
            "«could not restart a: Job canceled»",
        ),
        (_service_done("stop", "Job canceled"), "«could not stop a: Job canceled»"),
        (
            _service_done("stop", listening=("a.socket", "b.socket")),
            "«a has stopped, but a.socket, b.socket still listens for it, so the "
            "next connection starts it again»",
        ),
        (
            _restart_met_by_a_socket,
            "«a has stopped, but its start command was not run: a.socket still "
            "listens for its service, so the next connection starts the service "
            "again»",
        ),
        (
            lambda c: c._apply_stop_outcome(
                Path("/srv/a"), RuntimeError(Message("no %1", "thread"))
            ),
            "«could not stop a: «no thread»»",
        ),
        (
            lambda c: c._apply_stop_outcome(
                Path("/srv/a"),
                StopOutcome(warning=Message("left %1", "1234 " * 60)),
            ),
            f"«left {'1234 ' * 60}»",
        ),
        (_unit_ended("failed"), "«a did not stay up: its service is failed»"),
        (_unit_ended("inactive"), "«a did not stay up: its service is inactive»"),
        (
            lambda c: c._on_probe_error(ProbeError(Message("%1 is shut", "/proc"))),
            "«port status unavailable: «/proc is shut»»",
        ),
        (
            lambda c: c._say_docker_problem(
                Path("/srv/a"),
                compose.DockerError(Message("%1 is not running", "Docker")),
                Message("%1 is left", "x\n"),
            ),
            f"««x{BAD} is left». «Docker is not running»»",
        ),
        (
            lambda c: c._say_docker_problem(
                Path("/srv/a"), RuntimeError(Message("no %1", "x"))
            ),
            "«a: «no x»»",
        ),
    ],
)
def test_what_the_window_is_told_is_drawn_translated_and_stays_english(
    controllers, monkeypatch, say, drawn: str
) -> None:
    """One case for each sentence, or part of one, that is built from others."""
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    records = [FIRST, PORT_LOSER, ON_SOCKET, SOCKET_LOSER, NO_LAUNCHER]
    controller = supervised(controllers, records, FakeProbe(), FakeSupervisor())
    said = told(controller)

    with marked():
        say(controller)

        assert [shown(text) for text in said] == [drawn]
    assert said == [unmarked(drawn)]


@pytest.mark.parametrize(
    ("name", "drawn"),
    [
        (
            "a",
            "«the port table cannot be read right now, so the server holding a's "
            "port could not be checked again — nothing was done; try again»",
        ),
        (
            "s",
            "«the socket table cannot be read right now, so the server holding s's "
            "socket could not be checked again — nothing was done; try again»",
        ),
    ],
)
def test_a_holder_nobody_can_check_is_said_translated(
    controllers, name: str, drawn: str
) -> None:
    controller = supervised(
        controllers, [startable(), ON_SOCKET], FakeProbe(), FakeSupervisor()
    )
    controller._last_error = "shut"
    said = told(controller)

    with marked():
        assert controller.holder_changed(Path(f"/srv/{name}"), ANOTHER_HOLDER)

        assert [shown(text) for text in said] == [drawn]
    assert said == [unmarked(drawn)]


def test_a_start_met_by_a_held_port_docker_cannot_explain_is_translated(
    compose_world,
) -> None:
    world = compose_world()
    world.controller._on_compose_read(
        1, compose.DockerError(Message("%1 is not running.", "Docker\n"))
    )
    world.supervisor.refusal = PortAlreadyBound(8080)

    with marked():
        world.controller.start_project(world.folder)

        assert [shown(text) for text in world.said] == [
            f"««Docker{BAD} is not running.» «site: port 8080 is in use by «a process "
            "that cannot be inspected» — free it, or change this project's port»»"
        ]


def test_the_status_failures_and_their_ends_are_translated(
    controllers, monkeypatch
) -> None:
    controller = supervised(controllers, [startable()], FakeProbe(), FakeSupervisor())
    said = told(controller)
    empty = PortSnapshot(frozenset())

    def fails(*_args: object) -> None:
        raise ValueError("odd")

    with marked():
        with monkeypatch.context() as patch:
            patch.setattr(controller, "_apply_snapshot", fails)
            controller._on_snapshot(empty)
        controller._on_snapshot(empty)
        controller._on_probe_error(ProbeError("shut"))
        controller._on_snapshot(empty)

        assert [shown(text) for text in said] == [
            "«statuses could not be updated: ValueError: odd»",
            "«statuses are updating again»",
            "«port status unavailable: shut»",
            "«port status is readable again»",
        ]


@pytest.mark.parametrize(
    ("snapshot", "drawn"),
    [
        (None, "«Port status has not been read yet. Try again in a moment.»"),
        (PortSnapshot(frozenset()), "«Nothing is listening on port 5005.»"),
        (
            PortSnapshot(frozenset({5005})),
            "«Port 5005 is in use by «a process that cannot be inspected».»",
        ),
        (
            PortSnapshot(frozenset({5005}), {5005: 2**23}),
            "«Port 5005 is in use by «process 8388608, whose program could not "
            "be read», the server of a.»",
        ),
    ],
    ids=["unread", "free", "unnamed", "the project's"],
)
def test_the_port_lookup_is_drawn_translated_and_stays_english(
    controllers, snapshot: PortSnapshot | None, drawn: str
) -> None:
    controller = supervised(controllers, [startable()], FakeProbe(), FakeSupervisor())
    controller._snapshot = snapshot
    if snapshot is not None and snapshot.holder(5005) is not None:
        controller._holders[Path("/srv/a")] = 2**23
        controller._statuses[Path("/srv/a")] = ProjectStatus.RUNNING

    answer = controller.port_lookup(5005)

    with marked():
        assert shown(answer) == drawn
    assert answer == unmarked(drawn)


def test_a_foreign_stop_that_fell_short_is_drawn_translated() -> None:
    from lwsm.foreign import TreeOutcome

    outcome = controller_module._tree_outcome(TreeOutcome(refused=(1, 2), left=(3,)))

    with marked():
        assert shown(outcome.reason) == (
            "««process(es) 1, 2 could not be signalled»; "
            "«process(es) 3 were still running afterwards»»"
        )


def test_a_login_check_and_a_withdrawal_with_no_supervisor_are_translated(
    controllers,
) -> None:
    supervisor = FakeSupervisor()
    supervisor.launcher_refusal = LauncherRefused(Message("%1 is a link", "x"))
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    alone = build(controllers, [record("a")], FakeProbe())

    with marked():
        assert shown(controller.launcher_check(Path("/srv/a"))) == "«a: «x is a link»»"
        assert shown(alone.launcher_check(Path("/srv/a"))) == (
            "«cannot start a: nothing to start it with»"
        )
        assert shown(alone.forget_trust(Path("/srv/a"))) == (
            "«no trust store is open, so nothing was withdrawn»"
        )


NOT_IT = RuntimeError(Message("%1 is not one", "x\n"))
DRAWN_NOT_IT = f"«x{BAD} is not one»"


@pytest.mark.parametrize("said_by", ["start", "stop", "launcher check", "command"])
def test_a_call_that_raises_what_nobody_expected_is_said_translated(
    controllers, monkeypatch, said_by: str
) -> None:
    supervisor = FakeSupervisor(NOT_IT)
    supervisor.stop_refusal = supervisor.launcher_refusal = NOT_IT
    record = _with_command()
    supervisor._running[record.path] = object()
    _confirmed(supervisor, record)
    controller = supervised(controllers, [record], FakeProbe(), supervisor)
    said = told(controller)

    def refuse(*_args, **_kwargs) -> None:
        raise SupervisorError(why(NOT_IT))

    monkeypatch.setattr(supervisor, "run_action", refuse)

    with marked():
        if said_by == "start":
            controller.start_project(record.path)
        elif said_by == "stop":
            controller.stop_project(record.path)
        elif said_by == "command":
            controller.run_action(record.path, 0)
        else:
            said.append(controller.launcher_check(record.path))

        before = "«a: Refresh failed to start: " if said_by == "command" else "«a: "
        assert [shown(text) for text in said] == [f"{before}{DRAWN_NOT_IT}»"]


def test_a_start_command_that_cannot_be_split_is_said_translated() -> None:
    class Unsplittable:
        name = "a"

        @property
        def effective_argv(self) -> tuple[str, ...]:
            raise ValueError(Message("%1 is not closed", "a quote"))

    with marked():
        assert shown(controller_module._start_argv(Unsplittable())) == (
            "«a was not started: its start command cannot be used, because «a quote "
            "is not closed» — change it with Start command… in its menu»"
        )


def test_what_a_worker_raises_keeps_its_translation(monkeypatch) -> None:
    """Each worker turns an exception into a reason before the window sees it."""

    def raises(*_args, **_kwargs) -> None:
        raise NOT_IT

    path = Path("/srv/a")
    drawn = "«x\n is not one»"
    reasons: list[str] = []
    signals = controller_module._ServiceSignals()
    signals.done.connect(lambda _path, outcome, _action: reasons.append(outcome.reason))
    monkeypatch.setattr(controller_module, "drive_unit", raises)
    monkeypatch.setattr(controller_module, "stop_tree", raises)
    monkeypatch.setattr(controller_module, "unit_state", lambda _unit: "inactive")
    probe = FakeProbe()
    monkeypatch.setattr(probe, "snapshot", raises)
    failed: list[ProbeError] = []
    probing = controller_module._SnapshotSignals()
    probing.failed.connect(failed.append)

    controller_module._ServiceTask(path, "stop", "a.service", signals).run()
    controller_module._ServiceTask(
        path, "start", "a.service", signals, conflict=NOT_IT
    ).run()
    controller_module._TreeStopTask(path, None, signals).run()
    controller_module._SnapshotTask(probe, probing).run()

    with marked():
        assert [shown(reason) for reason in reasons] == [drawn] * 3
        assert [shown(why(exc)) for exc in failed] == [
            f"«the port probe failed: RuntimeError: {drawn}»"
        ]


# --- LWSM-1672: the low findings of a cold review -----------------------------


def test_a_login_launch_names_a_project_whose_port_a_stranger_has(
    qtbot, controllers, monkeypatch
) -> None:
    """Its start never came and nothing said so, unlike one that Docker had held."""
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    supervisor = FakeSupervisor()
    probe = FakeProbe(5005)
    controller = supervised(
        controllers, [at_login("a"), startable("b")], probe, supervisor
    )
    missed: list[object] = []
    controller.login_start_missed.connect(missed.append)
    controller.request_login_starts()

    drain(qtbot, controller, probe, 2)

    assert controller.rows()[0].status is ProjectStatus.PORT_BLOCKED
    assert supervisor.started == []
    assert missed == [("a",)]


@pytest.mark.parametrize(
    ("holder", "started"),
    [(1290, True), (None, True), (STRANGER, False)],
    ids=["the user's service manager", "nobody named", "a stranger"],
)
def test_a_login_launch_starts_a_service_its_socket_unit_listens_for(
    qtbot, controllers, monkeypatch, holder, started
) -> None:
    """LWSM-1693. The service manager holds the port of a service that its own
    `.socket` unit starts. It was taken for a stranger, and the project named as
    not started; a Start by hand worked.

    Dies on trying no blocked project, and on trying every one."""
    drive = RecordingDrive()
    adopted(monkeypatch, drive, None)
    monkeypatch.setattr(controller_module, "looks_like", lambda pid, project: False)
    monkeypatch.setattr(controller_module, "is_user_manager", lambda pid: pid == 1290)
    monkeypatch.setattr(controller_module, "unit_state", lambda unit: "active")
    supervisor = FakeSupervisor(refusal=PortAlreadyBound(5005, holder))
    ticked = replace(at_login("a"), argv=(), unit=A_UNIT)
    probe = FakeProbe(5005)
    controller = supervised(controllers, [ticked], probe, supervisor)
    missed: list[object] = []
    controller.login_start_missed.connect(missed.append)
    messages = told(controller)
    controller.request_login_starts()

    drain(qtbot, controller, probe, 2)
    if started:
        qtbot.waitUntil(lambda: bool(drive.calls), timeout=5000)

    assert drive.calls == ([("start", A_UNIT)] if started else [])
    assert missed == ([] if started else [("a",)])
    assert messages == []


@pytest.mark.parametrize(
    "say",
    [
        _service_done("start", "Job canceled"),
        _service_done("stop", listening=("a.socket",)),
        _unit_ended("failed"),
        lambda c: c._apply_stop_outcome(PROJECT_A, RuntimeError("no thread")),
        lambda c: c.holder_changed(PROJECT_A, ANOTHER_HOLDER),
        lambda c: c._say_docker_problem(PROJECT_A, RuntimeError("no answer")),
    ],
    ids=["failed", "listening", "ended", "stop raised", "holder", "docker"],
)
def test_a_failure_calls_a_project_what_its_row_does(
    controllers, monkeypatch, say
) -> None:
    """They named the folder, which a project the user renamed does not show."""
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    renamed = replace(startable(), name="My shop")
    controller = supervised(controllers, [renamed], FakeProbe(), FakeSupervisor())
    messages = told(controller)

    say(controller)

    (message,) = messages
    assert "My shop" in message


@pytest.mark.parametrize("holder", [STRANGER, OURS])
def test_a_wrong_port_row_shows_no_stranger_s_usage(controllers, holder: int) -> None:
    supervisor = FakeSupervisor()
    supervisor._running[PROJECT_A] = object()
    supervisor.child_pids[PROJECT_A] = OURS
    # The port was set by the user, so 5999 is not learned in its place.
    chosen = replace(startable(), port_override=5005)
    controller = supervised(controllers, [chosen], FakeProbe(), supervisor)
    held = {5005: holder, 5999: OURS}
    controller._on_snapshot(PortSnapshot(frozenset(held), held))
    figure = Usage(cpu_percent=3.0, rss_bytes=1)
    controller._usage = {STRANGER: figure, OURS: figure}

    (row,) = controller.rows()
    ours = holder == OURS
    assert (row.status is ProjectStatus.RUNNING_WRONG_PORT) is not ours
    assert row.usage == (figure if ours else None)


def test_an_outage_of_the_port_table_is_not_learned_as_start_time(
    controllers,
) -> None:
    now = [1000.0]
    supervisor = FakeSupervisor()
    supervisor.child_pids[PROJECT_A] = HOLDER_PID
    controller = clocked(controllers, [startable()], FakeProbe(), supervisor, now)
    controller.start_project(PROJECT_A)

    controller._on_probe_error(ProbeError("no table"))
    now[0] += 600
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: HOLDER_PID}))

    assert controller.rows()[0].status is ProjectStatus.RUNNING
    assert controller.records()[0].usual_start_seconds is None


def test_a_stop_of_our_own_server_just_gone_does_not_disown_it(
    controllers, monkeypatch
) -> None:
    """The click came between its end and the poll that shows it, and the pid that
    held its port names no unit any more."""
    monkeypatch.setattr(controller_module, "unit_for_pid", lambda pid: None)
    supervisor = FakeSupervisor()
    supervisor._running[PROJECT_A] = object()
    supervisor.child_pids[PROJECT_A] = OURS
    controller = supervised(controllers, [startable()], FakeProbe(), supervisor)
    controller._on_snapshot(PortSnapshot(frozenset({5005}), {5005: OURS}))
    del supervisor._running[PROJECT_A]
    messages = told(controller)

    controller.stop_project(PROJECT_A)

    assert messages == ["a had already stopped"]


@pytest.mark.parametrize("verb", ["start", "restart"])
def test_a_quit_while_a_drop_in_is_written_sends_no_start(monkeypatch, verb) -> None:
    """A copy opened after the quit sweeps the drop-in away, and the server would
    then come up without its port. The restart did not begin, so it is offered."""
    drive = RecordingDrive()
    quitting, begun = threading.Event(), threading.Event()
    run_unit_task(
        monkeypatch,
        verb,
        drive,
        quitting=quitting,
        begun=begun,
        on_drop_in=quitting.set,
    )

    assert drive.calls == []
    assert not begun.is_set()
