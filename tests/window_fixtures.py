"""What the window's tests and the row's tests both build on.

The fixtures these take, such as `built`, are in `conftest.py`.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Collection
from pathlib import Path

from PySide6.QtCore import (
    QPoint,
    Qt,
)
from PySide6.QtWidgets import QApplication

from lwsm import (
    browsers,
    mergetask,
    registry,
)
from lwsm.browsers import Browser
from lwsm.controller import (
    HealthAnswer,
    ProjectController,
    ProjectStatus,
)
from lwsm.mainwindow import MainWindow
from lwsm.ports import PortSnapshot
from lwsm.projectrow import ProjectRow
from lwsm.registry import (
    LauncherKind,
    ProjectRecord,
    RegistryMissing,
)
from lwsm.theme import (
    Theme,
)
from lwsm.usage import Usage

# The pid the fakes agree is "our child's group". Any value; what matters is
# that a test can name a DIFFERENT one and mean a stranger (LWSM-1167).
OUR_PID = 4242


class FakeProbe:
    def __init__(
        self,
        *ports: int,
        holder: int | None = OUR_PID,
        holders: dict[int, int] | None = None,
    ) -> None:
        self.listening = set(ports)
        # Who the socket table says holds each listening port. Defaults to us,
        # so the existing tests keep meaning what they meant; `holder=<other>`
        # is a stranger and `holder=None` is a holder the kernel will not name.
        # `holders=` sets them per port, which is what it takes to put one
        # managed row beside one foreign row in a single fixture.
        self.holder = holder
        self.holders = holders

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        if self.holders is not None:
            return PortSnapshot(frozenset(self.listening), dict(self.holders))
        found = {} if self.holder is None else {p: self.holder for p in self.listening}
        return PortSnapshot(frozenset(self.listening), found)


@dataclasses.dataclass(frozen=True)
class FakePortFinding:
    port: int
    # The merge stores all three since LWSM-1385; the defaults keep every
    # earlier test's one-argument form.
    rule: registry.PortRule = registry.PortRule.EXPLICIT
    source: str = "start.sh"


@dataclasses.dataclass(frozen=True)
class FakeDetected:
    """`scanner.DetectedProject` as `registry.merge` sees it (its Protocol)."""

    path: Path
    name: str
    kind: LauncherKind = LauncherKind.SHELL
    argv: tuple[str, ...] = ("./start.sh",)
    unit: str | None = None
    port: FakePortFinding | None = None
    port_conflicts: tuple[FakePortFinding, ...] = ()
    read_cleanly: bool = False  # `port=None` stays "could not tell" (LWSM-1309)


@dataclasses.dataclass(frozen=True)
class FakeScanResult:
    projects: tuple[FakeDetected, ...] = ()
    timed_out: bool = False
    unlistable_roots: tuple[Path, ...] = ()
    units_unavailable: bool = False
    skipped: tuple[str, ...] = ()


def record(name: str, port: int | None) -> ProjectRecord:
    return ProjectRecord(
        path=Path(f"/srv/{name}"), name=name, port=port, port_override=None
    )


def build_controller(
    built, records, probe, managed=None, *, supervisor=None, clock=None
) -> ProjectController:
    """A controller the `built` fixture will stop in teardown (§ T5, INV-16).

    `managed` names the projects the supervisor holds a handle for; None gives
    a controller supervising nothing, which is what most of these tests want.
    Since LWSM-1197 Stop and Restart are gated on ownership as Open already
    was, so a test about those three has to say who owns what. `supervisor`
    replaces that one outright, and `clock` is the controller's own.
    """
    if supervisor is None and managed is not None:
        supervisor = ManagingSupervisor(managed)
    controller = ProjectController(records, probe, supervisor, clock=clock)
    built.append(controller)
    return controller


def window_for(
    qtbot, built, records, probe, managed=None
) -> tuple[MainWindow, ProjectController]:
    controller = build_controller(built, records, probe, managed)
    window = MainWindow(controller, Theme.default(), [])
    qtbot.addWidget(window)
    with qtbot.waitSignal(controller.projects_changed, timeout=2000):
        controller.poll_once()
    return window, controller


def wait_for_first_poll(qtbot, controller: ProjectController) -> None:
    """Its answer moves every state on from "unknown", which clears a failure
    already on a row; on a slow machine it came in the middle of a test."""
    qtbot.waitUntil(
        lambda: all(
            row.status is not ProjectStatus.UNKNOWN for row in controller.rows()
        )
    )


def rows_of(window: MainWindow) -> list:
    return list(window._rows.values())


def shown(qtbot, window):
    with qtbot.waitExposed(window):
        window.show()
    return window


def changed_pixels(first, second) -> int:
    assert first.size() == second.size(), "compare like with like"
    return sum(
        1
        for y in range(first.height())
        for x in range(first.width())
        if first.pixel(x, y) != second.pixel(x, y)
    )


def focus_by_keyboard(qtbot, row) -> None:
    """Move focus onto `row` with a real Backtab from the next control.

    The ring is drawn only for keyboard focus (LWSM-1425), and Qt sets the
    window's `WA_KeyboardFocusChange` on a real Tab key, never on `setFocus`,
    whatever reason it is given (CLAUDE.md's `QStyleOption` trap).
    """
    after = row.nextInFocusChain()
    while not (after.focusPolicy() & Qt.FocusPolicy.TabFocus and after.isVisible()):
        after = after.nextInFocusChain()
    after.setFocus()
    qtbot.keyClick(after, Qt.Key.Key_Backtab)
    assert row.hasFocus(), "Backtab did not land on the row"


def accept_all(records, _skipped):
    """The first-run confirmation (LWSM-1008), answered Save with every box
    left ticked — what a rescan test written before that dialog assumed."""
    return list(records)


def rescan_window(
    qtbot,
    built,
    records,
    tmp_path: Path,
    scan_result,
    load=None,
    saves: list | None = None,
    browsers_available: tuple = (),
    browsers_refused: frozenset[str] = frozenset(),
    browsers_complete: bool = True,
    size: tuple[int, int] | None = None,
    confirm_first_run=accept_all,
    supervisor=None,
    clock=None,
) -> tuple[MainWindow, ProjectController]:
    """A window with a Rescan context whose scan and writer are both fakes.

    `testing-overrides.md § T1`: nothing here walks a real tree or reaches the real
    config. The scan is a value, not a directory.
    """
    controller = build_controller(
        built, list(records), FakeProbe(), supervisor=supervisor, clock=clock
    )

    def fake_save(path, merged, *, load) -> None:
        if saves is not None:
            saves.append((path, list(merged), load))

    files = registry.ProjectsFile(
        tmp_path / "projects.json",
        save=fake_save,
    )
    context = mergetask.RescanContext(
        roots=(tmp_path / "roots",),
        scan=lambda _roots: scan_result,
        now=lambda: "2026-08-14T09:00:00Z",
    )
    window = MainWindow(
        controller,
        Theme.default(),
        [],
        rescan=context,
        projects_file=files,
        size=size,
        load=load if load is not None else RegistryMissing("first run"),
        confirm_first_run=confirm_first_run,
        # Injected, never scanned: conftest points XDG_DATA_DIRS at an empty
        # directory so the real scan finds nothing, and a test that wants
        # browsers says which (`§ T1`).
        list_browsers=lambda: browsers.LoadResult(
            browsers=browsers_available,
            refused=browsers_refused,
            complete=browsers_complete,
        ),
    )
    qtbot.addWidget(window)
    return window, controller


def row_named(window, name: str) -> ProjectRow:
    return next(row for row in window._ordered_rows() if name in row._name.text())


class RecordingTrust:
    """`SupportsTrust`, recording what the window asked of it."""

    def __init__(self) -> None:
        self.revoked: list[Path] = []
        # Custom commands the window confirmed (LWSM-1029).
        self.commands: list[tuple[Path, str]] = []

    def confirm(self, project: Path, fingerprint: str) -> None:
        raise AssertionError("nothing in these tests confirms")

    def save_again(self, project: Path) -> str | None:
        return None

    def confirm_command(self, project: Path, fingerprint: str) -> str | None:
        self.commands.append((project, fingerprint))
        return None

    def is_command_confirmed(self, project: Path, fingerprint: str) -> bool:
        return (project, fingerprint) in self.commands

    def revoke(self, project: Path) -> None:
        self.revoked.append(project)


class ManagingSupervisor:
    """A supervisor that reports a chosen set of projects as ones IT spawned.

    `running()` is the whole surface `RowView.managed` reads, and since
    LWSM-1141 that is the difference between a server this manager can vouch for
    and one it merely observed on the socket table. A fake that always claimed
    everything could not express the hazard at all.
    """

    def __init__(self, managed=(), pids=None) -> None:
        self._running = {Path(path): object() for path in managed}
        self.trust = RecordingTrust()
        # Each project's own child, where a test needs two groups told apart;
        # OUR_PID otherwise. One PID owned by every project lets a project
        # claim another's port as its own group's (LWSM-1038 § 4.3 step 1).
        self._pids = {Path(path): pid for path, pid in (pids or {}).items()}

    def running(self) -> dict:
        return dict(self._running)

    def owns_pid(self, project: Path, pid: int) -> bool:
        """Ours only if we hold the project AND the pid is in our child's group.

        Both halves, so the fake can express the state LWSM-1167 was wrong
        about: an entry we hold, on a port somebody else is sitting on.
        """
        project = Path(project)
        return project in self._running and pid == self._pids.get(project, OUR_PID)

    def exited(self, project: Path) -> bool:
        return False

    def is_stopping(self, project: Path) -> bool:
        return False


def two_rows() -> list[ProjectRecord]:
    """Two, never one. A one-row fixture has hidden a per-row bug in this file
    twice, and a bar that is a window-level singleton is exactly the shape that
    reads as fine against a single row."""
    return [record("a", 5005), record("b", None)]


def tab_stops(window: MainWindow) -> list:
    """Every widget Tab lands on, in the order Tab reaches them.

    Walked with `nextInFocusChain` rather than by sending Tab keys: a key needs
    an active window, which an offscreen platform will not always give, and the
    chain is what Qt itself walks when the key arrives.
    """
    stops = []
    widget = window
    for _ in range(500):  # a cycle guard; the chain is circular by construction
        widget = widget.nextInFocusChain()
        if widget is window:
            break
        if (
            widget.isVisible()
            and widget.isEnabled()
            and widget.focusPolicy() & Qt.FocusPolicy.TabFocus
        ):
            stops.append(widget)
    return stops


BROWSERS = (
    Browser("firefox.desktop", "Firefox", ("/bin/firefox", "%u")),
    Browser("brave.desktop", "Brave", ("/bin/brave", "%u")),
)


def browser_window(qtbot, built, tmp_path, records, saves=None):
    """A writable window whose installed-browser list is injected, not scanned."""
    return rescan_window(
        qtbot,
        built,
        records,
        tmp_path,
        FakeScanResult(projects=()),
        saves=saves,
        browsers_available=BROWSERS,
    )


def with_browser(name: str, port: int | None, entry_id: str | None):
    return dataclasses.replace(record(name, port), browser=entry_id)


FIGURE = Usage(cpu_percent=3.0, rss_bytes=142_000_000)


def _starting(seconds: float, usual: int | None = None) -> dict:
    return {
        "status": ProjectStatus.STARTING,
        "starting_for": seconds,
        "usual_start_seconds": usual,
    }


# One project's first start and stop, as the row is given them (LWSM-1643). The
# port is confirmed by the server that comes up on it.
START_TO_STOP = (
    {"status": ProjectStatus.STOPPED},
    *(_starting(seconds) for seconds in (0.0, 9.0, 12.0, 30.0, 120.0, 3700.0)),
    *(_starting(seconds, 40) for seconds in (0.0, 12.0, 45.0, 60.0, 120.0)),
    *(_starting(seconds, 3600) for seconds in (5.0, 3599.0, 5400.0)),
    {"status": ProjectStatus.RUNNING, "port_confirmed": True},
    {"status": ProjectStatus.RUNNING, "port_confirmed": True, "usage": FIGURE},
    {"status": ProjectStatus.STOPPING, "port_confirmed": True},
    {"status": ProjectStatus.STOPPED, "port_confirmed": True},
)


# And the states it can be found in instead (LWSM-1659).
EVERY_STATE = (
    *START_TO_STOP,
    *({"status": status, "port_confirmed": True} for status in ProjectStatus),
)
# With the health check on, each wording of its answer.
EVERY_ANSWER = tuple(
    {
        "status": ProjectStatus.RUNNING,
        "port_confirmed": True,
        "health": HealthAnswer(code),
    }
    for code in (None, 204, 302, 403, 404, 500)
)


def cut_cells(row: ProjectRow) -> list[str]:
    """The row's state and port cells with less room than their text needs."""
    cut = []
    for cell, kept in ((row._state, 0), (row._port, row._port.usage_reserve())):
        metrics = cell.fontMetrics()
        lines = cell.text().split("\n")
        wide = max(metrics.horizontalAdvance(line) for line in lines)
        if (
            wide > cell.width() - kept
            or cell.height() < len(lines) * metrics.lineSpacing()
        ):
            cut.append(f"{cell.text()!r} in {cell.size()}")
    return cut


def assert_no_state_moves_a_button(
    window: MainWindow, monkeypatch, **fields: object
) -> None:
    """Take the first row, with `fields` set, through every state; every row's
    buttons keep their place, every row its height, and no word is cut."""
    first, *others = window._controller.rows()
    first = dataclasses.replace(first, **fields)
    # A row not yet polled says "unknown", which can be the widest word and
    # would then hold the column open for the first row.
    others = [dataclasses.replace(o, status=ProjectStatus.STOPPED) for o in others]

    def places(*, failed: bool) -> dict:
        found = {}
        for row in window._ordered_rows():
            name = row.shown_name()
            for button in (
                row.start_button,
                row.stop_button,
                row.restart_button,
                row.open_button,
            ):
                found[name, button.text()] = (
                    button.mapTo(window, QPoint(0, 0)).x(),
                    button.mapTo(row, QPoint(0, 0)).y(),
                )
            # "View output" stands under a failed row, which is taller for it.
            if not (failed and row is window._rows[first.path]):
                found[name] = row.height()
        return found

    changes = EVERY_STATE + (EVERY_ANSWER if first.health_check else ())
    before = None
    for change in changes:
        views = [dataclasses.replace(first, **change), *others]
        monkeypatch.setattr(window._controller, "rows", lambda views=views: views)
        window._controller.projects_changed.emit()
        # Each pass delivers the resize the one before it posted, from the row
        # out to the window; two passes read some places too early.
        for _ in range(10):
            QApplication.processEvents()
        seen = places(failed=change["status"] is ProjectStatus.FAILED)
        before = before or seen
        moved = {
            what: (before[what], at) for what, at in seen.items() if at != before[what]
        }
        assert not moved, f"at {change}: {moved}"
        cut = [cell for row in window._ordered_rows() for cell in cut_cells(row)]
        assert not cut, f"at {change}: {cut}"


def running_with(view, usage):
    return dataclasses.replace(view, status=ProjectStatus.RUNNING, usage=usage)


def _action_text(**fields: object) -> str:
    from lwsm.configfile import canonical_json

    return canonical_json(fields)


def _entries(row: ProjectRow) -> list:
    """The row's custom entries, in menu order: what a right-click shows."""
    return row.custom_entries()


SOCKET = "/run/user/1000/some/long/folder/for/a/site/site.sock"

# A name or a reason somebody else's tree can hold.
HOSTILE = "line one\nRescan: 12 new\n" + "x" * 4000
