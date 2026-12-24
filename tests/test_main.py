"""Entry point — the `lwsm` console script and `python -m lwsm`.

Contract: `CLAUDE.md § Module map` — `main()` handles `--version`, configures
logging, prints where it is logging to, and (since LWSM-1005) opens the window.

These tests cover the two properties a bare `if "--version" in args` cannot
give: an unrecognised option must be refused rather than ignored, and a log
directory the app cannot use must not stop it starting. Both came out of the
2026-08-06 review. LWSM-1005 adds INV-14: `--version` must work with no
display at all.
"""

from __future__ import annotations

import json
import logging
import os
import signal
import subprocess
import sys
import tomllib
from collections.abc import Callable
from pathlib import Path
from subprocess import CompletedProcess
from typing import Any

import pytest

from banner import message_of
from core_translator import marked, unmarked
from lwsm import __main__ as entry
from lwsm import __version__, applog, configfile, placement, scanroots
from lwsm.__main__ import build_window, main
from lwsm.configfile import ConfigFileError
from lwsm.message import Message, shown
from lwsm.profile import folders_on_disk
from lwsm.settings import DEFAULT_ERROR_MARKERS
from theme_samples import harbour, theme_of, write_json


@pytest.fixture(autouse=True)
def _reset_logging():
    """Same process-global reset as `test_applog.py`.

    `main()` configures the real logger, so without this the first test here
    leaks a handler into every later one.
    """
    logger = logging.getLogger(applog.LOGGER_NAME)
    propagate = logger.propagate
    yield
    for handler in list(logger.handlers):
        handler.close()
        logger.removeHandler(handler)
    logger.setLevel(logging.NOTSET)
    logger.propagate = propagate


def test_version_is_reported_and_exits_clean(capsys):
    """`--version` is a documented surface, so it is pinned.

    `argparse`'s `action="version"` raises `SystemExit(0)` rather than
    returning, which is the conventional behaviour and what a shell `&&` chain
    expects.
    """
    with pytest.raises(SystemExit) as exit_info:
        main(["--version"])

    assert exit_info.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_an_unknown_option_is_refused(capsys):
    """A membership test accepted anything it did not recognise.

    Before the fix, `main(["--versoin", "--help", "junk"])` printed the startup
    banner and returned 0 — so a typo'd flag looked like it had been honoured,
    and `--help` did not exist at all. Verified 2026-08-06.
    """
    with pytest.raises(SystemExit) as exit_info:
        main(["--versoin"])

    assert exit_info.value.code == 2, "an unusable argument list must not be a success"
    assert "usage" in capsys.readouterr().err.lower()


class _UnusedSignal:
    def connect(self, _slot) -> None:
        return None


class _StandInWindow:
    """What `main` asks of any window beyond `show` and `shutdown`: the
    signals it connects, and the quit and Stop all it hands the tray (LWSM-1017,
    LWSM-1035). The stand-ins here never quit or stop, so each does nothing."""

    quit_requested = _UnusedSignal()
    first_hidden_to_tray = _UnusedSignal()

    def request_quit(self) -> None:
        return None

    def stop_all(self) -> None:
        return None

    def can_stop_all(self) -> bool:
        return False

    def set_bring_forward(self, _bring_forward) -> None:
        return None


@pytest.fixture
def _no_event_loop(monkeypatch):
    """Let `main()` return instead of blocking in `app.exec()`.

    Since LWSM-1005 `main` opens a window and runs the loop. The tests below
    are about what happens *before* that, so the loop is stubbed to exit
    immediately — the alternative is a test that never returns.
    """
    from PySide6.QtWidgets import QApplication

    monkeypatch.setattr(QApplication, "exec", lambda self: 0)


@pytest.fixture
def _run_may_set_path(monkeypatch) -> None:
    """`run()` rewrites `PATH` without its relative entries; undone afterwards."""
    monkeypatch.setenv("PATH", os.environ["PATH"])


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_starts_even_when_the_state_directory_is_unusable(
    monkeypatch, capsys, tmp_path: Path
):
    """A diagnostic log that cannot be written is a reason to warn, not to die.

    `configure_logging` raises `OSError` for a read-only filesystem, a full
    disk, an unwritable `~/.local/state` — and, since the 2026-08-06 hardening,
    for every hostile filesystem state it now refuses. Uncaught, that turned a
    log-integrity attack into a total-outage one: reproduced as an unhandled
    traceback and exit 1. Here the state path's parent is a regular file, so
    `mkdir` cannot succeed.
    """
    blocker = tmp_path / "blocker"
    blocker.write_text("not a directory\n")
    monkeypatch.setenv("XDG_STATE_HOME", str(blocker))
    # Keep the run off the real config directory too (§ T1).
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    from lwsm import mainwindow as mainwindow_module

    shown: list[object] = []
    monkeypatch.setattr(
        mainwindow_module.MainWindow, "show", lambda self: shown.append(self)
    )

    assert main([]) == 0, "an unusable log directory must not stop the app starting"

    # The stubbed loop returns 0 as an early exit would, so ask for the window.
    assert len(shown) == 1, "no window was shown"

    captured = capsys.readouterr()
    assert "log" in captured.err.lower(), (
        f"the failure was not reported to the user: {captured.err!r}"
    )


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_starts_even_when_there_is_no_home_directory(monkeypatch, capsys, tmp_path):
    """The same promise as the test above, by the one route that bypassed it.

    Drives the real mechanism rather than monkeypatching `Path.home`: with
    `HOME` unset, `posixpath.expanduser` falls back to the passwd entry, and
    with that gone too it returns `~` unexpanded, which `Path.expanduser` turns
    into `RuntimeError`. Measured on 3.13.14 before the fix — `main([])` died
    with `RuntimeError`, `caught by except OSError? False`.

    This asserts a **window**, not just a return code. `main` returning 0 is
    what the stubbed `exec` gives it either way, so a test that stopped there
    would stay green with the window never built.
    """
    import pwd

    def no_passwd_entry(uid: int) -> object:
        raise KeyError(f"no passwd entry for uid {uid}")

    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    # The config path has had this guard since LWSM-1026, so it raises
    # RegistryError and `build_window` turns it into an empty window (INV-15).
    # Left unset on purpose: the two halves of the XDG rule must both survive
    # having no home, and stubbing one of them out would hide half the path.
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.setattr(pwd, "getpwuid", no_passwd_entry)

    from lwsm import mainwindow as mainwindow_module

    # Recorded from inside `main`, not read back afterwards: `main`'s local
    # reference is the only one, so the window is destroyed the moment it
    # returns and `QApplication.topLevelWidgets()` comes back empty either way.
    shown: list[str] = []
    monkeypatch.setattr(
        mainwindow_module.MainWindow,
        "show",
        lambda self: shown.append(message_of(self)),
    )

    assert main([]) == 0, "a machine with no home directory must not stop the app"

    assert len(shown) == 1, "no window was shown"
    # INV-15's actual promise: the window opens *and says why it is empty*.
    # Asserting only that a window exists would stay green if the reason were
    # dropped, which is the LWSM-1113 shape this pass is closing.
    assert "home directory" in shown[0], shown[0]

    captured = capsys.readouterr()
    assert "log" in captured.err.lower(), (
        f"the failure was not reported to the user: {captured.err!r}"
    )


@pytest.mark.gui
def test_no_home_directory_offers_no_rescan_it_cannot_perform(
    qtbot, monkeypatch
) -> None:
    """With nowhere to save, Rescan and the profile entries must not appear.

    `RescanContext.projects_path` (now `ProjectsFile.path`) is typed `Path`
    and the dataclass checks nothing, so on the branch where
    `default_projects_path()` raises the context was still built — with
    `None` — and the window offered Rescan, Export and Import. All three end
    at a save to that path (LWSM-1210).

    Asserted on what a user can reach as well as on the attribute: the
    window's own rule is that a control it cannot honour is not offered, and
    that is the promise being kept.
    """
    import pwd

    from lwsm.__main__ import build_window

    def no_passwd_entry(uid: int) -> object:
        raise KeyError(f"no passwd entry for uid {uid}")

    monkeypatch.delenv("HOME", raising=False)
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)
    monkeypatch.delenv("XDG_STATE_HOME", raising=False)
    monkeypatch.setattr(pwd, "getpwuid", no_passwd_entry)

    window, controller = build_window()
    qtbot.addWidget(window)
    controller.stop()

    assert window._rescan is None, "a rescan context was built with no path to save to"
    assert window._rescan_button is None, "Rescan is offered and cannot work"
    assert window._export_action is None, "Export is offered and cannot work"
    assert window._import_action is None, "Import is offered and cannot work"


def test_the_console_script_names_run_not_main() -> None:
    """The process-ending exit lives in `run()`, and this pins it there.

    `run()` calls `exit_without_waiting_for_abandoned_pools`, which is an
    `os._exit` when a probe was abandoned (LWSM-1100). `main()` must stay free
    of it because tests call `main()` in-process: while the exit sat inside
    `main`, one abandoned probe earlier in the session ended the pytest run at
    40 % of the suite — **with exit code 0** and a truncated report that read
    as green. Moving it back is the regression this guards.
    """
    import importlib.metadata as metadata

    entry_points = [
        entry
        for entry in metadata.entry_points(group="console_scripts")
        if entry.dist and entry.dist.name == "localwebservermanager"
    ]
    assert [entry.value for entry in entry_points] == ["lwsm.__main__:run"]
    # The installed metadata can be older than the checkout.
    pyproject = Path(__file__).resolve().parent.parent / "pyproject.toml"
    declared = tomllib.loads(pyproject.read_text(encoding="utf-8"))["project"]
    assert declared["scripts"] == {"lwsm": "lwsm.__main__:run"}


@pytest.mark.integration
def test_version_needs_no_display():
    """INV-14 — `--version` must not need a platform plugin.

    argparse handles it before any Qt import, so this passes only while the
    `QApplication` construction stays inside `main` and after `parse_args`.
    Run in a subprocess with the display variables stripped: an in-process test
    would inherit conftest.py's `QT_QPA_PLATFORM=offscreen` and prove nothing.
    """
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"QT_QPA_PLATFORM", "DISPLAY", "WAYLAND_DISPLAY"}
    }
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent / "src")

    result = subprocess.run(
        [sys.executable, "-m", "lwsm", "--version"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert __version__ in result.stdout


@pytest.mark.integration
def test_help_needs_no_display():
    """INV-14's other half — `--help` must not need a platform plugin either
    (LWSM-1398). The in-process `--help` test runs under conftest.py's offscreen
    platform, so only a subprocess with the display stripped can see this."""
    env = {
        k: v
        for k, v in os.environ.items()
        if k not in {"QT_QPA_PLATFORM", "DISPLAY", "WAYLAND_DISPLAY"}
    }
    env["PYTHONPATH"] = str(Path(__file__).resolve().parent.parent / "src")

    result = subprocess.run(
        [sys.executable, "-m", "lwsm", "--help"],
        capture_output=True,
        text=True,
        env=env,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr
    assert "usage:" in result.stdout


# --- LWSM-1113: the two shutdown promises, wired rather than assumed ----------


@pytest.mark.usefixtures("_run_may_set_path")
def test_run_bounds_the_process_exit(monkeypatch) -> None:
    """`run()` must actually call the bound, not merely be named in the metadata.

    `test_the_console_script_names_run_not_main` asserts the entry-point
    *string*, and `test_the_process_exits_promptly_when_a_probe_is_abandoned`
    calls `exit_without_waiting_for_abandoned_pools` directly in its subprocess
    script — so both pass while `run()` does nothing. Reducing `run()` to
    `code = main(); return code`, which deletes the whole of LWSM-1100, left all
    150 tests green (LWSM-1113).

    That call is the single line bounding process exit for the shipped command,
    because `stop()`'s budget covers only its own wait — see LWSM-1117.
    """
    from lwsm import controller as controller_module

    bounded: list[int] = []
    monkeypatch.setattr(entry, "main", lambda: 7)
    monkeypatch.setattr(
        controller_module,
        "exit_without_waiting_for_abandoned_pools",
        lambda code: bounded.append(code),
    )

    assert entry.run() == 7, "run() must return main()'s exit code unchanged"
    assert bounded == [7], (
        "run() returned without bounding the process exit — an abandoned probe "
        "would hold the process open for as long as it takes"
    )


@pytest.mark.usefixtures("_run_may_set_path")
@pytest.mark.parametrize(
    ("frozen", "original", "expected"),
    [
        # The AppImage: the bundle's path goes, the user's own value comes back.
        (True, "/user/lib", "/user/lib"),
        # The AppImage, launched with no library path of its own: none at all.
        (True, None, None),
        # A source run: the user's value is theirs, and nothing touches it.
        (False, None, "/bundle/_internal"),
    ],
)
def test_run_gives_children_the_library_path_the_app_was_launched_with(
    monkeypatch, frozen, original, expected
) -> None:
    """A frozen app must not hand its bundled libraries to the servers it starts.

    PyInstaller's bootloader points `LD_LIBRARY_PATH` at the bundle and saves the
    launch value in `LD_LIBRARY_PATH_ORIG`. Every server, browser and
    `systemctl` this app starts inherits the environment, so without the
    restore a project's `npm run dev` would load the bundle's libraries instead
    of the system's (LWSM-1021). Checked inside `main`, because the restore
    must come before anything is launched.
    """
    from lwsm import controller as controller_module

    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/bundle/_internal")
    if original is None:
        monkeypatch.delenv("LD_LIBRARY_PATH_ORIG", raising=False)
    else:
        monkeypatch.setenv("LD_LIBRARY_PATH_ORIG", original)
    seen: list[tuple[str | None, str | None]] = []

    def record_environment() -> int:
        environ = os.environ
        seen.append(
            (environ.get("LD_LIBRARY_PATH"), environ.get("LD_LIBRARY_PATH_ORIG"))
        )
        return 0

    monkeypatch.setattr(entry, "main", record_environment)
    monkeypatch.setattr(
        controller_module, "exit_without_waiting_for_abandoned_pools", lambda _: None
    )

    entry.run()

    # A frozen run also drops the saved copy, which no child should inherit.
    assert seen == [(expected, None if frozen else original)]


def test_run_drops_relative_path_entries_before_anything_is_launched(
    monkeypatch,
) -> None:
    """LWSM-1609 (review row 03.1). The scan runs `systemctl` by bare name, as
    `service`, `logbuffer` and the browser opener run theirs, and every one
    is looked up through the app's own PATH. An empty, `.` or other relative
    entry there names the directory the app was started from, so `cd
    ~/projects/foo && lwsm` and a Rescan ran a `systemctl` the project
    planted. `supervisor.build_child_env` already keeps only absolute entries
    for servers; this does it once for the app itself.

    Dies on `run()` handing `main` the PATH it was launched with."""
    from lwsm import controller as controller_module

    monkeypatch.setenv(
        "PATH", f"/usr/bin{os.pathsep}{os.pathsep}.{os.pathsep}bin{os.pathsep}/bin"
    )
    seen: list[str | None] = []

    def record_path() -> int:
        seen.append(os.environ.get("PATH"))
        return 0

    monkeypatch.setattr(entry, "main", record_path)
    monkeypatch.setattr(
        controller_module, "exit_without_waiting_for_abandoned_pools", lambda _: None
    )

    entry.run()

    assert seen == [f"/usr/bin{os.pathsep}/bin"]


class _LibraryPathsApp:
    """Stands in for QApplication's two library-path calls, and records the set."""

    def __init__(self) -> None:
        self.pinned: list[list[str]] = []

    def libraryPaths(self) -> list[str]:
        return ["/bundle/_internal/PySide6/Qt/plugins"]

    def setLibraryPaths(self, paths: list[str]) -> None:
        self.pinned.append(paths)


_BUNDLE_ENVIRONMENT = {
    "QT_PLUGIN_PATH": "/bundle/_internal/PySide6/Qt/plugins",
    "QML2_IMPORT_PATH": "/bundle/_internal/PySide6/Qt/qml",
    "APPDIR": "/run/appimage/mount",
    "APPIMAGE": "/home/u/LocalWebServerManager.AppImage",
    "ARGV0": "LocalWebServerManager.AppImage",
    "OWD": "/home/u",
    "_PYI_ARCHIVE_FILE": "/bundle/lwsm",
    "_PYI_PARENT_PROCESS_LEVEL": "1",
}


@pytest.mark.parametrize("frozen", [True, False])
def test_forget_bundle_environment_keeps_the_bundle_from_children(
    monkeypatch, frozen
) -> None:
    """A frozen app's children must not inherit the bundle's Qt and AppImage
    variables (LWSM-1021, review-code 2026-11-10).

    `kde-open`, which `xdg-open` runs on Plasma, would load the bundle's Qt
    plugins against its own Qt. A source run touches nothing.
    """
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/bundle/_internal", raising=False)
    for name, value in _BUNDLE_ENVIRONMENT.items():
        monkeypatch.setenv(name, value)
    app = _LibraryPathsApp()

    entry._forget_bundle_environment(app)  # type: ignore[arg-type]

    left = {name: os.environ.get(name) for name in _BUNDLE_ENVIRONMENT}
    if frozen:
        assert left == dict.fromkeys(_BUNDLE_ENVIRONMENT)
        # Pinned before the variable goes, so a plugin Qt loads later is found.
        assert app.pinned == [["/bundle/_internal/PySide6/Qt/plugins"]]
    else:
        assert left == _BUNDLE_ENVIRONMENT
        assert app.pinned == []


def test_forget_bundle_environment_keeps_a_qt_path_the_user_set(monkeypatch) -> None:
    """A Qt variable pointing outside the bundle is the user's, and stays."""
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(sys, "_MEIPASS", "/bundle/_internal", raising=False)
    monkeypatch.setenv("QT_PLUGIN_PATH", "/home/u/qt-plugins")
    monkeypatch.delenv("QML2_IMPORT_PATH", raising=False)

    entry._forget_bundle_environment(_LibraryPathsApp())  # type: ignore[arg-type]

    assert os.environ.get("QT_PLUGIN_PATH") == "/home/u/qt-plugins"


@pytest.mark.usefixtures("_run_may_set_path")
def test_run_bounds_the_exit_when_main_raises(monkeypatch) -> None:
    """known-issue-008 (LWSM-1323): an exception must not skip the bound.

    `main()`'s `finally` abandons the pool before the exception leaves it, so
    an unbounded exit then waits on the stuck probe — measured at 30 s.
    """
    from lwsm import controller as controller_module

    bounded: list[int] = []

    def failing_main() -> int:
        raise RuntimeError("the loop broke")

    monkeypatch.setattr(entry, "main", failing_main)
    monkeypatch.setattr(
        controller_module,
        "exit_without_waiting_for_abandoned_pools",
        lambda code: bounded.append(code),
    )

    with pytest.raises(RuntimeError, match="the loop broke"):
        entry.run()
    assert bounded == [1], "an exception out of main() skipped the bounded exit"


@pytest.mark.gui
@pytest.mark.usefixtures("qapp", "_run_may_set_path")
def test_what_a_slot_raises_reaches_the_app_log(monkeypatch, caplog) -> None:
    """LWSM-1640 (review 01.4). PySide6 prints it and goes on, on a stderr nobody
    sees where the app was started from a menu. The hook that was there still runs,
    and is there again afterwards."""
    from PySide6.QtCore import QObject, Signal

    from lwsm import controller as controller_module

    class Button(QObject):
        pressed = Signal()

    def broken() -> None:
        raise KeyError("no such row")

    def main() -> int:
        button = Button()
        button.pressed.connect(broken)
        button.pressed.emit()
        return 0

    passed_on: list[type[BaseException]] = []

    def before(kind, exc, trace) -> None:
        passed_on.append(kind)

    monkeypatch.setattr(sys, "excepthook", before)
    monkeypatch.setattr(entry, "main", main)
    monkeypatch.setattr(
        controller_module, "exit_without_waiting_for_abandoned_pools", lambda code: None
    )

    assert entry.run() == 0

    assert "an exception was not caught" in caplog.text
    assert "KeyError: 'no such row'" in caplog.text
    assert passed_on == [KeyError]
    assert sys.excepthook is before


@pytest.mark.usefixtures("_run_may_set_path")
@pytest.mark.parametrize("flag", ["--version", "--help"])
def test_version_and_help_print_no_crash_traceback(monkeypatch, caplog, flag) -> None:
    """argparse ends `--version` and `--help` by raising `SystemExit(0)`.

    `run()` caught it as a crash and logged it before any handler existed, so
    `logging.lastResort` printed "the app ended on an exception" and a
    traceback on every use of a documented flag (2026-10-01 review, L6-M1).
    The exit code and the bound are unchanged.

    Dies on removing the `SystemExit` branch from `run()`.
    """
    from lwsm import controller as controller_module

    bounded: list[int] = []
    monkeypatch.setattr(sys, "argv", ["lwsm", flag])
    monkeypatch.setattr(
        controller_module,
        "exit_without_waiting_for_abandoned_pools",
        lambda code: bounded.append(code),
    )

    with pytest.raises(SystemExit) as exited:
        entry.run()

    assert exited.value.code == 0
    # pytest's own handler replaces `lastResort`, so stderr cannot show it here;
    # the record is what reached stderr outside pytest.
    assert "the app ended on an exception" not in caplog.text
    assert bounded == [0], "the SystemExit path skipped the bounded exit"


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_main_stops_the_controller_when_the_loop_returns(
    monkeypatch, tmp_path: Path
) -> None:
    """`main`'s `finally: controller.stop()` is INV-16's production call site.

    `§ 6` states it as a contract — "without it a pool thread emits into a
    controller being torn down during interpreter shutdown" — and nothing
    observed it: removing the `finally`, and removing the `stop()` call
    outright, each left all 150 tests green (LWSM-1113).

    Fakes rather than the real window, deliberately: what is under test is that
    `main` calls `stop()` on whatever `build_window` handed it, and a real
    controller would make the assertion depend on a poll completing.
    """
    # `main` still configures the real logger and resolves the real config
    # path; both are redirected into tmp_path (§ T1).
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    stops: list[int] = []

    class SpyController:
        def begin_quit(self) -> None:
            return None

        def stop(self) -> None:
            stops.append(1)

        def close_supervisor(self) -> None:
            # ADR-0003 leaves the SERVERS running; what this releases is our own
            # descriptors and the stop worker (LWSM-1010).
            supervisor_closes.append(1)

        def freeze_started_record(self) -> None:
            return None

    shutdowns: list[int] = []
    supervisor_closes: list[int] = []

    class FakeWindow(_StandInWindow):
        def show(self) -> None:
            return None

        def shutdown(self) -> None:
            # The rescan pool is a second thread pool with the controller's
            # hazard (LWSM-1131 § 4.4), so `main` waits for it in the same
            # `finally` — and this double has to answer for it.
            shutdowns.append(1)

    # `_path=None` matches build_window's signature since LWSM-1116: `main`
    # calls it with no argument so the path resolution happens inside its catch.
    monkeypatch.setattr(
        entry, "build_window", lambda _path=None, **_kw: (FakeWindow(), SpyController())
    )
    # A window placed just before the quit: its script file is still waiting to
    # be deleted (LWSM-1654).
    scripts = tmp_path / "scripts"
    assert placement.run_kwin_script(
        "// js", scripts, lambda argv, **_kw: CompletedProcess(argv, 0, b"", b"")
    )
    assert list(scripts.iterdir()), "precondition: the script is still waiting"

    assert main([]) == 0
    assert list(scripts.iterdir()) == [], "main() left a placement script behind"
    assert stops == [1], "main() returned without stopping the controller"
    assert shutdowns == [1], "main() returned without waiting for the rescan pool"
    assert supervisor_closes == [1], "main() returned without closing the supervisor"


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_one_failed_shutdown_step_does_not_defeat_the_other_two(
    monkeypatch, tmp_path: Path
) -> None:
    """Three statements in one `finally` is one statement's worth of cleanup.

    If `controller.stop()` raises, `close_supervisor()` and `shutdown()` never
    run — and the rescan pool then falls to `~QThreadPool`'s UNBOUNDED join,
    which is the LWSM-1100/1139 hazard the block exists to prevent. The
    failure that skips them is exactly the kind of failure that makes the
    remaining two matter (LWSM-1211).

    Each is guarded now, and each failure is logged: a cleanup that could not
    run must not be indistinguishable from one that did.
    """
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    done: list[str] = []

    class FailingController:
        def begin_quit(self) -> None:
            return None

        def stop(self) -> None:
            raise RuntimeError("the pool would not settle")

        def close_supervisor(self) -> None:
            done.append("close_supervisor")

        def freeze_started_record(self) -> None:
            return None

    class FakeWindow(_StandInWindow):
        def show(self) -> None:
            return None

        def shutdown(self) -> None:
            done.append("shutdown")

    monkeypatch.setattr(
        entry,
        "build_window",
        lambda _path=None, **_kw: (FakeWindow(), FailingController()),
    )

    assert main([]) == 0
    # Rescan pool first, supervisor last (LWSM-1447).
    assert done == ["shutdown", "close_supervisor"], (
        f"a failing stop() skipped the rest of the shutdown: {done}"
    )
    # Read from the real log file, not `caplog`: `main` calls
    # `applog.configure_logging()`, which installs its own handler, so the
    # capture fixture sees nothing and an assertion against it would pass
    # against a swallowed exception.
    log_text = (tmp_path / "state" / "localwebservermanager" / "app.log").read_text(
        encoding="utf-8"
    )
    assert "the pool would not settle" in log_text, (
        "the failure was swallowed without a trace"
    )


# --- LWSM-1065: only one copy runs -----------------------------------------------


@pytest.mark.gui
def test_a_second_claim_wakes_the_first_instead_of_running(qtbot, tmp_path) -> None:
    """The user's decision: opening the app again shows the running copy.

    Two claims on one path, the way two launches meet. The first must win and
    keep a server; the second must lose, and its connection must reach the
    first as a request to come to the front.
    """
    path = str(tmp_path / "lwsm.sock")
    woken: list[str] = []
    first = entry.claim_single_instance(path, lambda _token: woken.append("first"))
    try:
        assert first.primary and first.server is not None, first
        second = entry.claim_single_instance(
            path, lambda _token: woken.append("second")
        )
        assert not second.primary, "a second copy claimed the socket too"
        qtbot.waitUntil(lambda: woken == ["first"], timeout=2000)
    finally:
        first.server.close()


@pytest.mark.gui
def test_the_probe_wakes_a_listener_and_reports_an_empty_path(qtbot, tmp_path) -> None:
    """`_wake_whoever_answers` is the one probe all three asks in
    `claim_single_instance` go through: True and a wake when a copy listens,
    False when nobody does."""
    path = str(tmp_path / "lwsm.sock")
    assert entry._wake_whoever_answers(path, None) is False

    woken: list[str | None] = []
    first = entry.claim_single_instance(path, woken.append)
    try:
        assert entry._wake_whoever_answers(path, "tok123") is True
        qtbot.waitUntil(lambda: woken == ["tok123"], timeout=2000)
    finally:
        assert first.server is not None
        first.server.close()


@pytest.mark.gui
def test_a_socket_left_by_a_crashed_copy_is_taken_over(tmp_path) -> None:
    """A socket file nobody answers on is a leftover, not a running copy.

    Made with the stdlib and closed without unlinking, which is what a copy
    killed by SIGKILL leaves behind. Treating it as a running copy would make
    the app refuse to start until the user deleted a file they cannot see.
    """
    import socket

    path = tmp_path / "lwsm.sock"
    leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leftover.bind(str(path))
    leftover.close()
    assert path.exists(), "the fixture did not leave a socket file behind"

    claim = entry.claim_single_instance(str(path), lambda _token: None)
    try:
        assert claim.primary and claim.server is not None, claim
    finally:
        if claim.server is not None:
            claim.server.close()


def _leave_a_dead_socket(path: Path) -> None:
    """A socket file with nobody behind it: what a SIGKILLed copy leaves."""
    import socket

    leftover = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    leftover.bind(str(path))
    leftover.close()


@pytest.mark.gui
def test_a_copy_that_wins_the_path_during_recovery_is_deferred_to(
    monkeypatch, tmp_path
) -> None:
    """A fresh launch can take the path between the removal and the re-listen.

    It finds no file, so it never reaches the lock. The recovering copy's listen
    then fails with `AddressInUseError`, and answering `primary=True` there ran
    two copies against one `app.log` (review-code 2026-10-08 L08-L1). The
    removal is patched to let the rival in at exactly that moment.
    """
    from PySide6.QtNetwork import QLocalServer

    path = tmp_path / "lwsm.sock"
    _leave_a_dead_socket(path)
    rival = QLocalServer()
    real_remove = QLocalServer.removeServer

    def remove_then_lose_the_race(name: str) -> bool:
        removed = real_remove(name)
        assert rival.listen(name), rival.errorString()
        return removed

    monkeypatch.setattr(QLocalServer, "removeServer", remove_then_lose_the_race)
    try:
        claim = entry.claim_single_instance(str(path), lambda _token: None)
        assert not claim.primary, "both copies ran: the rival won and so did this one"
    finally:
        rival.close()


@pytest.mark.gui
def test_a_path_lost_during_recovery_to_nobody_still_lets_the_app_run(
    monkeypatch, tmp_path
) -> None:
    """The other half: `AddressInUseError` with no listener is not a running copy.

    The re-listen fails, nobody answers the probe, so this copy runs unguarded
    and says why — the rule every other unguarded path here follows.
    """
    from PySide6.QtNetwork import QLocalServer

    path = tmp_path / "lwsm.sock"
    _leave_a_dead_socket(path)
    real_remove = QLocalServer.removeServer

    def remove_then_find_another_leftover(name: str) -> bool:
        removed = real_remove(name)
        _leave_a_dead_socket(Path(name))
        return removed

    monkeypatch.setattr(QLocalServer, "removeServer", remove_then_find_another_leftover)
    claim = entry.claim_single_instance(str(path), lambda _token: None)
    assert claim.primary, "a copy refused to run with nobody else running"
    assert claim.problem, "the missing guard was not explained"


@pytest.mark.gui
def test_bringing_a_maximised_window_to_the_front_keeps_it_maximised(qtbot) -> None:
    """`showNormal()` cleared maximised along with minimised.

    So a second launch un-maximised the running copy, and the next close saved
    `maximized=False` (review-code 2026-10-08 L08-L2). Only the minimised bit
    is the request.
    """
    from PySide6.QtCore import Qt
    from PySide6.QtWidgets import QWidget

    window = QWidget()
    qtbot.addWidget(window)
    window.setWindowState(
        Qt.WindowState.WindowMaximized | Qt.WindowState.WindowMinimized
    )

    entry._bring_to_front(window)

    assert window.windowState() & Qt.WindowState.WindowMaximized, "maximised was lost"
    assert not window.isMinimized(), "the window was left minimised"


@pytest.mark.gui
def test_bringing_a_window_hidden_in_the_tray_to_the_front_shows_it(qtbot) -> None:
    """A second launch is how a hidden window comes back without the tray
    (LWSM-1017); raising a hidden window shows nothing."""
    from PySide6.QtWidgets import QWidget

    window = QWidget()
    qtbot.addWidget(window)
    window.show()
    qtbot.waitExposed(window)
    window.hide()

    entry._bring_to_front(window)

    assert window.isVisible()


def test_the_bundled_icon_is_found_beside_a_frozen_build(tmp_path: Path) -> None:
    """The layout `scripts/_appimage-build.sh` makes: the program in
    `usr/lib/lwsm/`, the icon under `usr/share/icons/`."""
    program = tmp_path / "usr/lib/lwsm/lwsm"
    program.parent.mkdir(parents=True)
    program.touch()
    icon = (
        tmp_path
        / "usr/share/icons/hicolor/scalable/apps"
        / f"{entry.DESKTOP_FILE_NAME}.svg"
    )
    icon.parent.mkdir(parents=True)
    icon.touch()

    assert entry.bundled_icon(True, program, tmp_path / "unused.py") == icon


def test_a_checkout_finds_its_icon_in_packaging() -> None:
    found = entry.bundled_icon(False, Path(sys.executable), Path(entry.__file__))
    assert found is not None
    assert found.parent.name == "packaging"


def test_no_bundled_icon_is_none(tmp_path: Path) -> None:
    program = tmp_path / "usr/lib/lwsm/lwsm"
    program.parent.mkdir(parents=True)
    program.touch()
    assert entry.bundled_icon(True, program, tmp_path / "x.py") is None
    module = tmp_path / "src/lwsm/__main__.py"
    assert entry.bundled_icon(False, program, module) is None


@pytest.mark.gui
def test_with_a_tray_main_hides_on_close_and_quits_on_request(
    monkeypatch, tmp_path: Path
) -> None:
    """Where the desktop has a tray, closing the window no longer ends the app
    and `quit_requested` does (LWSM-1017)."""
    from PySide6.QtWidgets import QApplication

    from lwsm import tray

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    real_install = tray.install_tray
    monkeypatch.setattr(
        tray,
        "install_tray",
        lambda *args: real_install(*args, available=True),
    )
    windows = []
    real_build = entry.build_window

    def capture(*args, **kwargs):
        built = real_build(*args, **kwargs)
        windows.append(built[0])
        return built

    monkeypatch.setattr(entry, "build_window", capture)
    # On the class, before `main` connects `app.quit`.
    quits: list[int] = []
    monkeypatch.setattr(QApplication, "quit", staticmethod(lambda: quits.append(1)))
    notices: list[int] = []
    monkeypatch.setattr(tray.Tray, "say_still_running", lambda _self: notices.append(1))
    seen: dict[str, object] = {}

    def run_loop(app: QApplication) -> int:
        window = windows[0]
        seen["quits_on_last_close"] = app.quitOnLastWindowClosed()
        seen["closed"] = window.close()
        seen["visible"] = window.isVisible()
        window.request_quit()
        seen["quits"] = list(quits)
        return 0

    monkeypatch.setattr(QApplication, "exec", run_loop)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    try:
        assert main([]) == 0
    finally:
        app.setQuitOnLastWindowClosed(True)

    assert seen["quits_on_last_close"] is False
    assert seen["closed"] is False, "closing ended the window instead of hiding it"
    assert seen["visible"] is False
    assert seen["quits"] == [1], "Quit did not reach the app"
    assert notices == [1], "the first hide did not reach the tray's notice"


# --- LWSM-1521: the second launch's activation token ----------------------------


@pytest.mark.gui
@pytest.mark.parametrize("token", ["kwin-7c1e_0a.b", None], ids=["token", "none"])
def test_a_second_claim_hands_the_running_copy_its_activation_token(
    qtbot, tmp_path, token
) -> None:
    """Under Wayland a window takes focus only with an xdg-activation token,
    and the launcher gave it to the second copy, not the running one. So the
    second copy sends it; a launch with none still wakes the first."""
    path = str(tmp_path / "lwsm.sock")
    woken: list[object] = []
    first = entry.claim_single_instance(path, woken.append)
    try:
        second = entry.claim_single_instance(path, woken.append, token)
        assert not second.primary
        qtbot.waitUntil(lambda: woken == [token], timeout=2000)
    finally:
        first.server.close()


@pytest.mark.gui
def test_a_non_ascii_token_is_not_sent_in_an_altered_form(qtbot, tmp_path) -> None:
    """`encode("ascii", "replace")` turned `é` into `?`, a valid-looking token
    the compositor never issued. The running copy is still woken, with none."""
    path = str(tmp_path / "lwsm.sock")
    woken: list[object] = []
    first = entry.claim_single_instance(path, woken.append)
    try:
        second = entry.claim_single_instance(path, woken.append, "kwin-caf\u00e9")
        assert not second.primary
        qtbot.waitUntil(lambda: len(woken) == 1, timeout=2000)
        assert woken == [None], f"received {woken!r}"
    finally:
        first.server.close()


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (b"kwin-1234\n", "kwin-1234"),
        (b"kwin-1234", "kwin-1234"),
        (b"", None),
        (b"\n", None),
        (b"two words", None),
        (b"line\nbreak", None),
        (b"esc\x1b[2J", None),
        (b"caf\xc3\xa9", None),
        (
            b"x" * entry.MAX_ACTIVATION_TOKEN_BYTES,
            "x" * entry.MAX_ACTIVATION_TOKEN_BYTES,
        ),
        (b"x" * (entry.MAX_ACTIVATION_TOKEN_BYTES + 1), None),
    ],
)
def test_only_a_plausible_token_is_taken(data, expected) -> None:
    """Anything this user runs can connect, and the token goes into the
    environment every server and browser inherits while it is set, so a
    newline, a control character or an unbounded blob is refused."""
    assert entry.activation_token(data) == expected


@pytest.mark.gui
def test_a_caller_sending_junk_still_wakes_the_running_copy_with_no_token(
    qtbot, tmp_path
) -> None:
    from PySide6.QtNetwork import QLocalSocket

    path = str(tmp_path / "lwsm.sock")
    woken: list[object] = []
    first = entry.claim_single_instance(path, woken.append)
    caller = QLocalSocket()
    try:
        caller.connectToServer(path)
        assert caller.waitForConnected(1000)
        caller.write(b"y" * 4096 + b"\n")
        caller.waitForBytesWritten(1000)
        caller.disconnectFromServer()
        qtbot.waitUntil(lambda: woken == [None], timeout=2000)
    finally:
        first.server.close()


@pytest.mark.gui
def test_a_caller_that_never_closes_is_cut_off_and_still_wakes_it(
    qtbot, tmp_path, monkeypatch
) -> None:
    """Before tokens, any connection woke the window at once. Waiting for the
    caller to close must not let one that never does keep the window back."""
    from PySide6.QtNetwork import QLocalSocket

    monkeypatch.setattr(entry, "INSTANCE_CONNECT_MS", 50)
    path = str(tmp_path / "lwsm.sock")
    woken: list[object] = []
    first = entry.claim_single_instance(path, woken.append)
    caller = QLocalSocket()
    try:
        caller.connectToServer(path)
        assert caller.waitForConnected(1000)
        qtbot.waitUntil(lambda: len(woken) == 1, timeout=2000)
    finally:
        caller.abort()
        first.server.close()


@pytest.mark.gui
def test_the_token_is_in_the_environment_only_while_the_window_activates(
    qtbot, monkeypatch
) -> None:
    """Qt's xdg-shell plugin reads `XDG_ACTIVATION_TOKEN` when the window
    asks to be activated. Left set afterwards, every server and browser the
    app starts would inherit a spent token."""
    from PySide6.QtWidgets import QWidget

    monkeypatch.delenv(entry.ACTIVATION_VARIABLE, raising=False)
    window = QWidget()
    qtbot.addWidget(window)
    seen: list[object] = []
    window.activateWindow = lambda: seen.append(
        os.environ.get(entry.ACTIVATION_VARIABLE)
    )

    entry._bring_to_front(window, "kwin-42")

    assert seen == ["kwin-42"]
    assert entry.ACTIVATION_VARIABLE not in os.environ


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
@pytest.mark.parametrize("token", [None, "kwin-99"], ids=["terminal", "launcher"])
def test_a_second_launch_on_wayland_says_what_it_could_do(
    qtbot, monkeypatch, capsys, tmp_path: Path, token
) -> None:
    """From a terminal there is no token, and KWin only marks the window for
    attention, so "showing its window" would be false."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    if token is None:
        monkeypatch.delenv(entry.ACTIVATION_VARIABLE, raising=False)
    else:
        monkeypatch.setenv(entry.ACTIVATION_VARIABLE, token)
    woken: list[object] = []
    running = entry.claim_single_instance(entry.instance_socket_path(), woken.append)
    assert running.server is not None, running
    monkeypatch.setattr(entry, "build_window", lambda _path=None, **_kw: 1 / 0)
    try:
        assert main([]) == 0
        qtbot.waitUntil(lambda: woken == [token], timeout=2000)
    finally:
        running.server.close()
    out = capsys.readouterr().out
    assert "already running" in out
    if token is None:
        assert "showing its window" not in out, out
        assert "taskbar" in out
    else:
        assert "showing its window" in out


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_a_hidden_second_launch_leaves_the_running_window_alone(
    qtbot, monkeypatch, capsys, tmp_path: Path
) -> None:
    """The login entry runs `--hidden`; where a copy already runs (started by
    hand, or by session restore) it must not raise that copy's window
    (LWSM-1595, review row 01.3)."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(entry.ACTIVATION_VARIABLE, raising=False)
    woken: list[object] = []
    running = entry.claim_single_instance(entry.instance_socket_path(), woken.append)
    assert running.server is not None, running
    heard: list[int] = []
    running.server.newConnection.connect(lambda: heard.append(1))
    monkeypatch.setattr(entry, "build_window", lambda _path=None, **_kw: 1 / 0)
    try:
        assert main(["--hidden"]) == 0
        qtbot.waitUntil(lambda: heard == [1], timeout=2000)
        qtbot.wait(entry.INSTANCE_CONNECT_MS + 100)
    finally:
        running.server.close()
    assert woken == [], "a hidden launch brought the running window forward"
    assert "already running" in capsys.readouterr().out


@pytest.mark.gui
def test_a_socket_that_cannot_be_made_still_lets_the_app_run(tmp_path) -> None:
    """No guard is a reason to warn, never a reason not to start."""
    claim = entry.claim_single_instance(
        str(tmp_path / "no-such-dir" / "lwsm.sock"), lambda _token: None
    )
    assert claim.primary, "a copy with no guard refused to run"
    assert claim.server is None
    assert claim.problem, "the missing guard was not explained"


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_main_shows_the_running_copy_and_opens_nothing(
    qtbot, monkeypatch, capsys, tmp_path: Path
) -> None:
    """A second launch builds no window and never opens `app.log`.

    The log half is half of why only one copy runs: two rotating handlers on one
    file can discard a generation of it, so the check comes before logging.
    """
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    woken: list[int] = []
    running = entry.claim_single_instance(
        entry.instance_socket_path(), lambda _token: woken.append(1)
    )
    assert running.server is not None, running

    def must_not_build(_path=None, **_kw):
        raise AssertionError("a second copy built a window")

    monkeypatch.setattr(entry, "build_window", must_not_build)
    try:
        assert main([]) == 0
        qtbot.waitUntil(lambda: woken == [1], timeout=2000)
    finally:
        running.server.close()
    assert "already running" in capsys.readouterr().out
    assert not (tmp_path / "state" / "localwebservermanager" / "app.log").exists(), (
        "the second copy opened the running copy's log"
    )


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_main_releases_the_socket_when_it_exits(monkeypatch, tmp_path: Path) -> None:
    """The next launch must find no socket, not a leftover it has to recover."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    seen: list[bool] = []

    class Controller:
        def begin_quit(self) -> None:
            # Still inside main(): the socket is live while the app runs.
            seen.append(os.path.exists(entry.instance_socket_path()))

        def stop(self) -> None:
            return None

        def close_supervisor(self) -> None:
            return None

        def freeze_started_record(self) -> None:
            return None

    class Window(_StandInWindow):
        def show(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

    monkeypatch.setattr(
        entry, "build_window", lambda _path=None, **_kw: (Window(), Controller())
    )
    assert main([]) == 0
    assert seen == [True], "main() ran without claiming the socket"
    assert not os.path.exists(entry.instance_socket_path()), (
        "main() left its socket behind"
    )


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_main_lets_a_relaunch_in_before_it_waits_for_stops(
    monkeypatch, tmp_path: Path
) -> None:
    """LWSM-1447: stopping the controller and closing the supervisor wait for the
    stops in flight, and a relaunch in that time found the socket and did nothing.

    So the socket goes first, and the started record is frozen before it: once
    the socket is gone a relaunch may write that record, and a stop the quitting
    copy finishes must not overwrite it.
    """
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    events: list[tuple[str, bool]] = []

    def socket_live() -> bool:
        return os.path.exists(entry.instance_socket_path())

    class Controller:
        def begin_quit(self) -> None:
            events.append(("begin_quit", socket_live()))

        def stop(self) -> None:
            events.append(("stop", socket_live()))

        def freeze_started_record(self) -> None:
            events.append(("freeze", socket_live()))

        def close_supervisor(self) -> None:
            events.append(("close_supervisor", socket_live()))

    class Window(_StandInWindow):
        def show(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

    monkeypatch.setattr(
        entry, "build_window", lambda _path=None, **_kw: (Window(), Controller())
    )
    assert main([]) == 0
    assert events == [
        ("begin_quit", True),
        ("freeze", True),
        ("stop", False),
        ("close_supervisor", False),
    ], (
        f"the record must be frozen while the socket is held, and the socket "
        f"released before the stops are waited for: {events}"
    )


def test_a_lock_the_filesystem_refuses_degrades_to_the_unlocked_recovery(
    monkeypatch, tmp_path: Path
) -> None:
    """LWSM-1533: the lock file opened but `flock` itself failed (`ENOLCK` on
    NFS), and that `OSError` ended `main()` with a traceback before logging.
    The docstring promises the unlocked recovery, so the body must still run."""
    import errno
    import fcntl

    def refuse(_handle, _operation):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", refuse)
    ran: list[int] = []
    with entry._claim_lock(str(tmp_path / "lwsm.sock")):
        ran.append(1)
    assert ran == [1]


def test_an_error_in_the_locked_body_is_not_swallowed(
    monkeypatch, tmp_path: Path
) -> None:
    """The guard covers taking the lock only, never what runs under it."""
    import errno
    import fcntl

    def refuse(_handle, _operation):
        raise OSError(errno.ENOLCK, "No locks available")

    monkeypatch.setattr(fcntl, "flock", refuse)
    with pytest.raises(ZeroDivisionError):
        with entry._claim_lock(str(tmp_path / "lwsm.sock")):
            raise ZeroDivisionError


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
def test_a_second_launch_during_startup_is_acted_on_once_the_window_exists(
    monkeypatch, tmp_path: Path
) -> None:
    """LWSM-1533: the socket is claimed before `build_window`, which can sit in
    the restore dialog's nested loop. A second launch heard then found no window
    and was dropped, while that copy printed that it was showing the window.
    It is remembered and acted on, with its token, once the window is shown."""
    from PySide6.QtCore import QCoreApplication

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.delenv(entry.ACTIVATION_VARIABLE, raising=False)
    heard: list[str | None] = []
    real_token = entry.activation_token

    def spy(data: bytes) -> str | None:
        result = real_token(data)
        heard.append(result)
        return result

    monkeypatch.setattr(entry, "activation_token", spy)
    events: list[tuple[str, object]] = []

    class Controller:
        def begin_quit(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def close_supervisor(self) -> None:
            return None

        def freeze_started_record(self) -> None:
            return None

    class Window(_StandInWindow):
        def show(self) -> None:
            events.append(("show", None))

        def shutdown(self) -> None:
            return None

    def build(_path=None, **_kw):
        # What the restore dialog's nested loop lets happen: a second launch.
        second = entry.claim_single_instance(
            entry.instance_socket_path(), lambda _t: None, "tok-1"
        )
        assert not second.primary
        import time

        deadline = time.monotonic() + 3
        # Two checks of the one token: the second copy's `_wake` makes the
        # first, the first copy's `_hear` the second.
        while len(heard) < 2 and time.monotonic() < deadline:
            QCoreApplication.processEvents()
        assert heard == ["tok-1", "tok-1"], "the first copy never heard the second"
        return Window(), Controller()

    monkeypatch.setattr(entry, "build_window", build)
    monkeypatch.setattr(
        entry,
        "_bring_to_front",
        lambda window, token=None: events.append(("front", token)),
    )
    assert main([]) == 0
    assert events == [("show", None), ("front", "tok-1")]


# --- LWSM-1144: where to scan is configurable ---------------------------------


def test_scan_roots_fall_back_to_projects_when_no_config_exists(tmp_path) -> None:
    """The documented default, and the only behaviour that existed before."""
    absent = tmp_path / "scan-roots"
    assert scanroots.default_scan_roots(absent) == (Path.home() / "projects",)


def test_scan_roots_are_read_in_order_ignoring_comments_and_blanks(tmp_path) -> None:
    """One directory per line, so the file can explain itself to whoever edits
    it. Order is kept because it is the order the scan walks."""
    config = tmp_path / "scan-roots"
    config.write_text(
        "# where my projects live\n"
        "\n"
        "/srv/first\n"
        "   /srv/second   \n"
        "   # indented comment\n",
        encoding="utf-8",
    )
    assert scanroots.default_scan_roots(config) == (
        Path("/srv/first"),
        Path("/srv/second"),
    )


def test_a_scan_root_expands_a_leading_tilde(tmp_path) -> None:
    """`~/code` is what someone writes in a config file; `Path` alone treats it
    as a literal directory named `~`, which exists nowhere."""
    config = tmp_path / "scan-roots"
    config.write_text("~/code\n", encoding="utf-8")
    assert scanroots.default_scan_roots(config) == (Path.home() / "code",)


def test_a_tilde_naming_nobody_is_skipped_not_fatal(tmp_path) -> None:
    """review-code 2026-10-08 L04-M1. `~typo/projects` makes `expanduser`
    raise `RuntimeError`, outside the only handler, in code `main` runs before
    any window exists -- so a typo stopped the app opening, against this
    function's promise that a config the user cannot fix without a window is
    the worse failure. The line is skipped and the others kept.

    Dies on expanding without a handler.
    """
    config = tmp_path / "scan-roots"
    config.write_text("~no-such-user-here/projects\n/srv/real\n", encoding="utf-8")
    assert scanroots.default_scan_roots(config) == (Path("/srv/real"),)


def test_a_relative_scan_root_is_skipped_not_walked_from_the_working_directory(
    tmp_path,
) -> None:
    """LWSM-1465: `projects` on its own line was kept, and the scan then
    listed it relative to whatever directory the app was started from, so
    the same file scanned different folders from a terminal and from the
    menu. It is skipped the way a `~user` naming nobody is; `~/code` still
    expands to an absolute path and is kept.
    """
    config = tmp_path / "scan-roots"
    config.write_text("projects\n~/code\n/srv/real\n", encoding="utf-8")
    assert scanroots.default_scan_roots(config) == (
        Path.home() / "code",
        Path("/srv/real"),
    )


def test_a_config_with_nothing_in_it_falls_back_rather_than_scanning_nowhere(
    tmp_path,
) -> None:
    """Empty and comments-only mean "nothing was configured", not "scan
    nowhere" — the two are indistinguishable to whoever wrote the file, and
    silently scanning nothing is the failure this feature exists to fix."""
    config = tmp_path / "scan-roots"
    config.write_text("# I meant to fill this in\n\n", encoding="utf-8")
    assert scanroots.default_scan_roots(config) == (Path.home() / "projects",)


def test_an_unreadable_config_falls_back_instead_of_raising(tmp_path) -> None:
    """This runs before the window exists, so a config the user cannot fix
    without a window is a worse failure than scanning the default."""
    config = tmp_path / "scan-roots"
    config.mkdir()  # a directory where a file is expected: the read raises
    assert scanroots.default_scan_roots(config) == (Path.home() / "projects",)


# --- LWSM-1173: the scan-roots file gets the hardened reader too ---------------


def test_a_fifo_scan_roots_file_falls_back_rather_than_blocking(tmp_path) -> None:
    """This runs inside `build_window` before any window exists, so blocking
    here is the least debuggable failure the app can have: no window, no error,
    no log line, and the `except` never fires because nothing is raised.

    `_leading_comment_block` reads this same file through `read_bounded` and
    returns. Measured 2026-08-27: this one blocked until killed.

    Same alarm safety net as `test_registry.py`, so a regression fails here
    instead of hanging the suite. `_Blocked` derives from `BaseException`
    deliberately: a `TimeoutError` subclasses `OSError` and would be caught by
    the code under test.
    """
    config = tmp_path / "scan-roots"
    os.mkfifo(config)

    class _Blocked(BaseException):
        pass

    def _too_slow(_signum, _frame):
        raise _Blocked("default_scan_roots blocked on the FIFO")

    previous = signal.signal(signal.SIGALRM, _too_slow)
    signal.alarm(5)
    try:
        assert scanroots.default_scan_roots(config) == (Path.home() / "projects",)
    finally:
        signal.alarm(0)
        signal.signal(signal.SIGALRM, previous)


def test_an_oversized_scan_roots_file_falls_back_rather_than_being_read_whole(
    tmp_path,
) -> None:
    """Every line becomes a directory the scanner then walks, so an unbounded
    read is not just memory: measured 2026-08-27, a 2.4 MB file yielded 349,796
    roots at 145 MB RSS. The cap `configfile` already owns bounds both."""
    config = tmp_path / "scan-roots"
    config.write_bytes(b"/srv/x\n" * ((configfile.MAX_FILE_BYTES // 7) + 1))

    assert scanroots.default_scan_roots(config) == (Path.home() / "projects",)


def test_a_leading_bom_does_not_cost_the_first_folder(tmp_path) -> None:
    """Both readers of this file must agree on the decode. `U+FEFF` decodes fine
    and `lstrip()` leaves it alone, so under plain `utf-8` a folder on the first
    line reads as a relative path, which is skipped — LWSM-1182's class, on the
    one reader that sweep did not reach because it was scoped to `read_bounded`
    consumers."""
    config = tmp_path / "scan-roots"
    config.write_text("/srv/first\n/srv/second\n", encoding="utf-8-sig")

    assert scanroots.default_scan_roots(config) == (
        Path("/srv/first"),
        Path("/srv/second"),
    )


# --- LWSM-1031: the theme survives a restart ---------------------------------


@pytest.mark.gui
def test_the_stored_theme_is_the_one_the_window_opens_with(
    qtbot, tmp_path, monkeypatch
) -> None:
    """The whole round trip, through `build_window` rather than around it.

    The picker, the palette layer and the settings file are each tested on
    their own; this is the only test that proves they are CONNECTED. The
    window is built twice: once to choose, once to prove the choice came back
    — which is what "survives a restart" means and what a single build cannot
    show.
    """
    from lwsm.settings import default_settings_path
    from lwsm.theme import DEFAULT_THEME, THEMES

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    projects = tmp_path / "projects.json"

    first, controller = build_window(projects)
    qtbot.addWidget(first)
    try:
        assert first._theme is THEMES[DEFAULT_THEME], "a first run must be dark"
        first._theme_actions["parchment"].trigger()
    finally:
        controller.stop()

    assert default_settings_path().exists(), "the choice was not written anywhere"

    second, controller = build_window(projects)
    qtbot.addWidget(second)
    try:
        assert second._theme is THEMES["parchment"]
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_stored_theme_that_no_longer_exists_opens_the_default(
    qtbot, tmp_path, monkeypatch
) -> None:
    """An id naming nothing must not be a window that will not open.

    `settings.py` stores the id without checking membership — a core module
    may not import the theme layer — so this is the path where `theme_for_id`
    is the only thing standing between a removed palette and a `KeyError`
    during construction.
    """
    from lwsm.theme import DEFAULT_THEME, THEMES

    config = tmp_path / "config" / "localwebservermanager"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(
        '{"schema_version": 1, "theme": "retired-in-a-later-build"}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert window._theme is THEMES[DEFAULT_THEME]
        said = message_of(window)
        assert "theme you chose could not be used" in said
        assert "Choose another under Settings > Theme." in said
        # Not one the user could import again.
        assert "import it" not in said
    finally:
        controller.stop()


@pytest.mark.gui
@pytest.mark.parametrize(
    ("body", "expected"),
    [
        ('{"schema_version": 1, "theme": 7}\n', "theme"),
        # A file read forward carries a NOTE, not a reason (L5-H1), and the
        # note travels the same wire.
        ('{"theme": "midnight"}\n', "schema_version"),
    ],
)
def test_a_refused_settings_field_is_reported_and_not_silently_defaulted(
    qtbot, tmp_path, monkeypatch, body: str, expected: str
) -> None:
    """`load` returning the defaults is only half the contract.

    A preference that could not be read must not look the same as one that was
    never set — `controller._flush_repeated_error`'s rule, that silence and
    suppression must be distinguishable. So the reason travels from
    `settings.load` to the window, and this is what proves the wire exists: a
    mutant deleting those three lines survived every other test here.
    """
    config = tmp_path / "config" / "localwebservermanager"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(body, encoding="utf-8")
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    # A VALID project list, deliberately. With none, `build_window` ends by
    # calling `set_status_message(error)` for the missing registry, which
    # overwrites the notice summary — so a test without one asserts nothing
    # about settings and reads as a settings failure.
    projects = tmp_path / "projects.json"
    projects.write_text(
        '{"schema_version": 1, "projects": [{"path": "/srv/ok", "name": "ok"}]}\n',
        encoding="utf-8",
    )

    window, controller = build_window(projects)
    qtbot.addWidget(window)
    try:
        assert expected in message_of(window)
    finally:
        controller.stop()


@pytest.mark.gui
def test_the_stored_text_size_is_the_one_the_window_opens_with(
    qtbot, tmp_path, monkeypatch
) -> None:
    """The theme round trip's twin (LWSM-1032), and built twice for the same
    reason: a single build cannot show that a choice SURVIVED anything.

    The application font is process-wide, so it is restored here rather than
    left at whatever the last assertion needed.
    """
    from PySide6.QtWidgets import QApplication

    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    projects = tmp_path / "projects.json"
    app = QApplication.instance()
    assert app is not None
    original = app.font()

    try:
        first, controller = build_window(projects)
        qtbot.addWidget(first)
        try:
            assert first._text_scale == 100, "a first run is not magnified"
            first._text_size_actions[150].trigger()
        finally:
            controller.stop()

        assert load_settings(default_settings_path()).settings.text_scale == 150

        second, controller = build_window(projects)
        qtbot.addWidget(second)
        try:
            assert second._text_scale == 150
            assert second._text_size_actions[150].isChecked()
        finally:
            controller.stop()
    finally:
        app.setFont(original)


@pytest.mark.gui
def test_saving_one_setting_does_not_reset_the_other(
    qtbot, tmp_path, monkeypatch
) -> None:
    """The defect that arrives the moment a second field exists.

    `save_theme` built a fresh `Settings(theme=...)` and wrote it, which was
    correct while `theme` was the only field and silently reverts every other
    one now. It is the same shape as the merge writing `None` over a stored
    port — the one finding of the LWSM-1007 spec gate that implementation
    would not have produced — and it is invisible in any test that changes one
    setting and reads that setting back.

    So: change BOTH, in either order, and assert both survived.
    """
    from PySide6.QtWidgets import QApplication

    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    app = QApplication.instance()
    assert app is not None
    original = app.font()

    try:
        window, controller = build_window(tmp_path / "projects.json")
        qtbot.addWidget(window)
        try:
            window._text_size_actions[175].trigger()
            window._theme_actions["parchment"].trigger()
        finally:
            controller.stop()
    finally:
        app.setFont(original)

    stored = load_settings(default_settings_path()).settings
    assert (stored.theme, stored.text_scale) == ("parchment", 175)


@pytest.mark.gui
def test_a_settings_file_with_a_typo_is_not_overwritten_with_defaults(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1163 — the read-modify-write's read can fail wholesale.

    `save_field` re-reads before writing so a hand edit made while the app is
    open loses only the field being written. But `load()` never raises: a
    trailing comma comes back as `Settings()` plus a reason, and writing that
    "current" value out replaced every stored setting with a default AND
    destroyed the malformed text the user could have fixed.

    `registry.py` states the counter-argument in almost the same words it
    needed here — a gate that writes a fresh file over a hand-edited one that
    had only a JSON typo destroys a fully recoverable file.

    Driving the real writer rather than `save_field` directly, for LWSM-1136's
    reason: this defect is entirely about which caller reads what.
    """
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = default_settings_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.parent.chmod(0o700)
    malformed = (
        "{\n"
        '  "schema_version": 1,\n'
        '  "theme": "parchment",\n'
        '  "text_scale": 150,\n'
        '  "poll_interval_ms": 2500,\n'
        '  "log_max_mib": 42,\n'  # <- the trailing comma is the whole defect
        "}\n"
    )
    path.write_text(malformed, encoding="utf-8")

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._theme_actions["emerald"].trigger()
    finally:
        controller.stop()

    assert path.read_text(encoding="utf-8") == malformed


@pytest.mark.gui
def test_a_refused_settings_write_still_saves_the_scan_roots(
    qtbot, monkeypatch, tmp_path
) -> None:
    """Two independent files shared one `try`, so one refusal lost both.

    `save_field` raises whenever the re-read refused the whole document, which
    a single trailing comma is enough to cause (LWSM-1163) — and that is not
    exotic, it is the state any hand edit can leave. The scan roots were
    applied in memory, never written, and absent next launch, while the
    message spoke only of settings (LWSM-1212).

    The malformed file is the real trigger rather than a patched writer: what
    is under test is that a routine refusal of ONE file does not take the
    other with it.
    """
    from lwsm import settingsdialog as dialog_module
    from lwsm.scanroots import scan_roots_path
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings_path = default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.chmod(0o700)
    # The trailing comma is the whole trigger: `load()` reports the document
    # refused, and `save_field` then refuses to write a default over it.
    settings_path.write_text(
        '{\n  "schema_version": 1,\n  "poll_interval_ms": 2500,\n}\n',
        encoding="utf-8",
    )

    chosen = (Path("/srv/alpha"), Path("/srv/beta"))

    class AcceptingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **_kwargs) -> None:
            pass

        # A real QDialog has this and these did not, which is what let a
        # leaked dialog go unnoticed (LWSM-1276). A double that is missing
        # the method under test cannot fail the test.
        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return chosen, 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        # LWSM-1548: a checkout is not offered the update switch.
        def update_check(self) -> bool | None:
            return None

    monkeypatch.setattr(dialog_module, "SettingsDialog", AcceptingDialog)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
    finally:
        controller.stop()

    assert scan_roots_path().exists(), (
        "the scan roots were never written: a refused settings write took the "
        "healthy one with it"
    )
    written = scan_roots_path().read_text(encoding="utf-8")
    assert "/srv/alpha" in written and "/srv/beta" in written, written

    # And the refusal is SHOWN. `settings.py` records the shape: a version
    # that logged the reason and never displayed it survived every other test.
    message = message_of(window)
    assert "could not be saved" in message, message
    assert "settings.json" in message, message


@pytest.mark.gui
def test_the_registry_load_record_is_not_given_the_settings_reasons(
    qtbot, monkeypatch, tmp_path
) -> None:
    """`notices` aliased the registry `LoadResult`'s own list.

    `records, notices = loaded.records, loaded.reasons` handed out the list
    itself, and `build_window` then appends the SETTINGS reasons to `notices` —
    so a settings complaint ended up inside the record describing the project
    file (LWSM-1271).

    Harmless today, and asserted anyway: both write gates key on `rows_refused`
    and `document_refused` rather than on `reasons`, so nothing acts on the
    contamination. A mutation of somebody else's value that happens not to
    matter is one nobody will re-examine when it starts to.
    """
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings_path = default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.chmod(0o700)
    # One refused FIELD, so `load()` returns a reason for the settings file.
    settings_path.write_text(
        '{\n  "schema_version": 1,\n  "text_scale": "150"\n}\n', encoding="utf-8"
    )
    # A clean project list, so the registry's own record has nothing in it.
    projects = tmp_path / "projects.json"
    projects.write_text('{"schema_version": 1, "projects": []}\n', encoding="utf-8")

    window, controller = build_window(projects)
    qtbot.addWidget(window)
    try:
        assert window._load.reasons == [], (
            "a settings reason was appended into the registry load record: "
            f"{window._load.reasons}"
        )
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_refused_field_is_not_overwritten_with_its_default(
    qtbot, monkeypatch, tmp_path
) -> None:
    """A parseable file with one bad FIELD was silently corrected by destroying it.

    `save_field` refused to write when the re-read reported the whole DOCUMENT
    refused, and wrote happily when it reported a single field refused
    (LWSM-1271). A hand-typed `"text_scale": "150"` — a string where an int
    belongs — comes back defaulted with a reason, so the next write replaced the
    user's text with `100` and the thing they could have fixed was gone.

    That is this code's own argument at a smaller scale: LWSM-1163 refused the
    document case because "the malformed text the user could have fixed" goes
    with it. A field is the same loss, narrower.

    Driven through the window close, because `save_geometry` fires there and is
    the write the user is least likely to be expecting — so it is the one that
    would have destroyed the value while they were doing something else.
    """
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings_path = default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.chmod(0o700)
    # Parses as JSON; `text_scale` is the wrong TYPE. The document is fine and
    # one field is not, which is the case that had no guard.
    settings_path.write_text(
        '{\n  "schema_version": 1,\n  "theme": "midnight",\n  "text_scale": "150"\n}\n',
        encoding="utf-8",
    )

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window.close()
    finally:
        controller.stop()

    written = settings_path.read_text(encoding="utf-8")
    assert '"150"' in written, (
        "the user's text_scale was replaced by a default, so the value they "
        f"could have corrected is gone: {written}"
    )


@pytest.mark.gui
def test_a_file_read_forward_stays_writable(qtbot, monkeypatch, tmp_path) -> None:
    """Reading forward is a note, not a refusal (review-code 2026-10-01 L5-H1).

    A file with no `schema_version` line is read forward and every value kept
    (LWSM-1235). The note saying so was a `reason`, and `save_field` refuses on
    any reason (LWSM-1271) — so the file could never be saved again, and at the
    next schema bump every user's v1 file would have been locked the same way.
    """
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings_path = default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.chmod(0o700)
    settings_path.write_text('{\n  "theme": "midnight"\n}\n', encoding="utf-8")

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window.close()
    finally:
        controller.stop()

    written = json.loads(settings_path.read_text(encoding="utf-8"))
    assert written.get("schema_version") == 1, written
    assert written["theme"] == "midnight"


@pytest.mark.gui
@pytest.mark.parametrize("accepted", [True, False])
def test_the_settings_dialog_is_released_on_both_paths(
    qtbot, monkeypatch, tmp_path, accepted: bool
) -> None:
    """A parented dialog that is never deleted lives for the whole session.

    `SettingsDialog` is parented to the window and `exec()`d, so without a
    `deleteLater` every Preferences open leaves a dialog and its entire widget
    tree alive until the app exits (LWSM-1276). This is the one window a user
    opens repeatedly while trying a setting out.

    **Both paths, because Cancel returns early** and a `deleteLater` written
    after that return covers only the accepted one — which is the shape the fix
    has to avoid and the reason it is a `try/finally`.

    Not `WA_DeleteOnClose`, the usual answer: `values()` is read after `exec()`
    returns, and that attribute would destroy the widgets holding those values
    first.
    """
    from lwsm import settingsdialog as dialog_module

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    released: list[bool] = []

    class CountingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **_kwargs) -> None:
            pass

        def deleteLater(self) -> None:
            released.append(True)

        def exec(self):
            return self.DialogCode.Accepted if accepted else self.DialogCode.Rejected

        def values(self):
            return (), 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        # LWSM-1548: a checkout is not offered the update switch.
        def update_check(self) -> bool | None:
            return None

    monkeypatch.setattr(dialog_module, "SettingsDialog", CountingDialog)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
        window._settings_action.trigger()
    finally:
        controller.stop()

    assert released == [True, True], (
        f"{len(released)} of 2 dialogs were released with accepted={accepted}; "
        "a parented dialog that is not deleted outlives every later one"
    )


@pytest.mark.gui
def test_both_write_failures_are_named_not_just_the_first(
    qtbot, monkeypatch, tmp_path
) -> None:
    """The bullet asks for both to be collected, and one message can hide one.

    With only ever one file failing in a test, `"; ".join(failures)` and
    `failures[0]` are indistinguishable — a mutant reducing it to the first
    survived until this existed. Both are made to fail: the settings file by a
    trailing comma, the scan-roots path by being a directory.
    """
    from lwsm import settingsdialog as dialog_module
    from lwsm.scanroots import scan_roots_path
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    settings_path = default_settings_path()
    settings_path.parent.mkdir(parents=True, exist_ok=True)
    settings_path.parent.chmod(0o700)
    settings_path.write_text(
        '{\n  "schema_version": 1,\n  "poll_interval_ms": 2500,\n}\n',
        encoding="utf-8",
    )
    # A directory where the file goes: the write cannot succeed, and nothing
    # about it is exotic — an interrupted sync or a stray mkdir leaves this.
    roots_path = scan_roots_path()
    roots_path.parent.mkdir(parents=True, exist_ok=True)
    roots_path.mkdir()

    class AcceptingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **_kwargs) -> None:
            pass

        # A real QDialog has this and these did not, which is what let a
        # leaked dialog go unnoticed (LWSM-1276). A double that is missing
        # the method under test cannot fail the test.
        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return (Path("/srv/alpha"),), 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        # LWSM-1548: a checkout is not offered the update switch.
        def update_check(self) -> bool | None:
            return None

    monkeypatch.setattr(dialog_module, "SettingsDialog", AcceptingDialog)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
    finally:
        controller.stop()

    message = message_of(window)
    assert "settings.json" in message, message
    assert "scan-roots" in message, (
        f"the second failure is not in the message: {message}"
    )


@pytest.mark.gui
def test_clearing_every_scan_root_means_the_same_thing_after_a_restart(
    qtbot, monkeypatch, tmp_path
) -> None:
    """An empty list must not mean two different things.

    `default_scan_roots` ends in `return roots or fallback`, so a file naming
    nowhere means "scan the default" — but `set_scan_roots(())` set the
    session's roots to nothing at all. So clearing the list scanned nothing
    now and silently went back to `~/projects` on the next launch, re-adding
    the projects the user cleared the list to exclude (LWSM-1213).

    Asserted against what a FRESH READ of the file returns, not against a
    literal path: what is being pinned is that the two agree, and hard-coding
    the fallback here would pass even if both ends changed together.
    """
    from lwsm import settingsdialog as dialog_module
    from lwsm.scanroots import default_scan_roots

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    configured = tmp_path / "configured"
    configured.mkdir()
    scanroots.save_scan_roots((configured,))

    class ClearingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **_kwargs) -> None:
            pass

        # A real QDialog has this and these did not, which is what let a
        # leaked dialog go unnoticed (LWSM-1276). A double that is missing
        # the method under test cannot fail the test.
        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return (), 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        # LWSM-1548: a checkout is not offered the update switch.
        def update_check(self) -> bool | None:
            return None

    monkeypatch.setattr(dialog_module, "SettingsDialog", ClearingDialog)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert tuple(window.scan_roots()) == (configured,), "precondition"
        window._settings_action.trigger()
        after_restart = default_scan_roots()
        assert configured not in after_restart, "the cleared folder is still listed"
        assert tuple(window.scan_roots()) == tuple(after_restart), (
            f"this session scans {tuple(window.scan_roots())} and the next one "
            f"will scan {tuple(after_restart)}"
        )
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_settings_save_that_works_says_nothing(qtbot, monkeypatch, tmp_path) -> None:
    """The other half, and neither holds alone.

    An error banner on a successful save is its own defect, and a test that
    only ever drives the failing path cannot tell "reported when it failed"
    from "reported always" — a mutation making the message unconditional
    survived until this existed.
    """
    from lwsm import settingsdialog as dialog_module

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    chosen = (Path("/srv/only"),)

    class AcceptingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **_kwargs) -> None:
            pass

        # A real QDialog has this and these did not, which is what let a
        # leaked dialog go unnoticed (LWSM-1276). A double that is missing
        # the method under test cannot fail the test.
        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return chosen, 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        # LWSM-1548: a checkout is not offered the update switch.
        def update_check(self) -> bool | None:
            return None

    monkeypatch.setattr(dialog_module, "SettingsDialog", AcceptingDialog)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
    finally:
        controller.stop()

    assert scanroots.default_scan_roots() == chosen, "nothing was saved"
    assert "could not be saved" not in message_of(window)


@pytest.mark.gui
@pytest.mark.parametrize("which", ["settings", "scan_roots"])
def test_a_settings_save_written_but_not_made_durable_is_called_saved(
    qtbot, monkeypatch, tmp_path, which: str
) -> None:
    """The file WAS written; only the directory fsync failed (known-issue-047).

    Both writers have a type for that — `SettingsNotDurable` for
    `settings.json`, `ConfigFileNotDurable` for the scan-roots file — and the
    one handler caught them with real failures, telling the user a saved
    setting was not saved (review-code 2026-10-08 L08-L3; L07-M1's mechanism).
    """
    from lwsm import scanroots
    from lwsm import settings as settings_module
    from lwsm import settingsdialog as dialog_module
    from lwsm.configfile import ConfigFileNotDurable

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    class AcceptingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **_kwargs) -> None:
            pass

        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return (Path("/srv/only"),), 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        # LWSM-1548: a checkout is not offered the update switch.
        def update_check(self) -> bool | None:
            return None

    def not_durable_settings(*_args, **_kwargs) -> None:
        raise settings_module.SettingsNotDurable("fsync of the directory failed")

    def not_durable_roots(*_args, **_kwargs) -> None:
        raise ConfigFileNotDurable("fsync of the directory failed")

    monkeypatch.setattr(dialog_module, "SettingsDialog", AcceptingDialog)
    if which == "settings":
        monkeypatch.setattr(settings_module, "save", not_durable_settings)
    else:
        monkeypatch.setattr(scanroots, "save_scan_roots", not_durable_roots)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
    finally:
        controller.stop()

    message = message_of(window)
    assert "could not be saved" not in message, message
    assert "saved, but may not survive a crash" in message, message
    assert "fsync of the directory failed" in message, message


# --- LWSM-1018: the scan-roots file the dialog edits ---------------------------


def test_written_roots_are_read_back_in_order(tmp_path) -> None:
    """The writer and the reader agree, including on order.

    Order is the walk order, so a writer that sorted would silently change
    which of two overlapping roots claims a project.
    """
    from lwsm.scanroots import default_scan_roots, save_scan_roots

    config = tmp_path / "scan-roots"
    roots = (Path("/srv/z-last"), Path("/srv/a-first"))

    save_scan_roots(roots, config)

    assert default_scan_roots(config) == roots


def test_the_users_own_header_survives_a_save(tmp_path) -> None:
    """LWSM-1144 put comments in this file so it can explain itself.

    A dialog that erased them the first time it saved would take that away
    without asking. Dies on dropping `_leading_comment_block`.
    """
    from lwsm.scanroots import default_scan_roots, save_scan_roots

    config = tmp_path / "scan-roots"
    config.write_text(
        "# my machine keeps projects in two places\n\n/srv/one\n",
        encoding="utf-8",
    )

    save_scan_roots((Path("/srv/two"),), config)

    text = config.read_text(encoding="utf-8")
    assert "# my machine keeps projects in two places" in text
    assert default_scan_roots(config) == (Path("/srv/two"),)


def test_the_users_own_header_survives_a_save_through_a_bom(tmp_path) -> None:
    """The same header, behind an invisible character (LWSM-1182).

    A BOM does not fail to decode here — `U+FEFF` is a perfectly good
    character — so it survived into the first line, where `lstrip()` left it
    alone because it is not whitespace. `\ufeff# my header` is therefore not a
    comment, the loop breaks on line one, and the whole header was replaced by
    ours. `utf-8-sig` in the read is the fix, matching `registry` and
    `scanner`.

    The sibling above passes on the unfixed code, which is the point of having
    both: the defect is entirely in a character the assertion cannot show.
    """
    from lwsm.scanroots import default_scan_roots, save_scan_roots

    config = tmp_path / "scan-roots"
    config.write_text(
        "# my machine keeps projects in two places\n\n/srv/one\n",
        encoding="utf-8-sig",
    )

    save_scan_roots((Path("/srv/two"),), config)

    text = config.read_text(encoding="utf-8-sig")
    assert "# my machine keeps projects in two places" in text
    assert default_scan_roots(config) == (Path("/srv/two"),)


@pytest.mark.parametrize("hostile", ["undecodable", "unreadable"])
def test_a_scan_roots_file_that_cannot_be_read_is_not_written_over(
    tmp_path, hostile
) -> None:
    """LWSM-1163's shape on the third config file.

    `default_scan_roots` falls back and says nothing, so the dialog offers the
    DEFAULT as though it were the user's list — and that is the value the OK
    button hands back to `save_scan_roots`. `_leading_comment_block` fell back
    on the same input, so the header went with the roots. Measured before the
    fix: a two-line header and five roots became our header and `~/projects`.

    Both hostile states are driven because they are different arms:
    `UnicodeDecodeError` is not an `OSError`, and a fix that closed one left
    the other writing the file away. Only the first is converted, for that
    reason — the second is already a type the caller handles, so the assertion
    is `build_window`'s own handler tuple rather than one class. What is being
    pinned is that the save REFUSES and the bytes survive; which of the two it
    refuses with is the caller's business and is stated in the docstring.
    """
    if hostile == "unreadable" and os.geteuid() == 0:
        pytest.skip("root ignores the read bit, so 0o000 plants nothing")
    from lwsm.configfile import ConfigFileError
    from lwsm.scanroots import default_scan_roots, save_scan_roots

    config = tmp_path / "scan-roots"
    payload = b"# my own header\n# and its second line\n\n/srv/one\n/srv/two\n"
    if hostile == "undecodable":
        payload += b"/srv/three\xff\n"
    config.write_bytes(payload)
    if hostile == "unreadable":
        config.chmod(0o000)

    assert default_scan_roots(config) == (Path.home() / "projects",), (
        "precondition: the reader falls back, and says nothing about it"
    )

    with pytest.raises((ConfigFileError, OSError)):
        save_scan_roots(default_scan_roots(config), config)

    config.chmod(0o600)
    assert config.read_bytes() == payload


@pytest.mark.parametrize(
    "name",
    [
        "/srv/trailing ",
        "/srv/two\nlines",
        "/srv/tabbed\t",
        # review-code 2026-10-08 L04-M2: the reader's `splitlines()` also
        # splits on these, so the guard has to use the reader's own rule.
        "/srv/form\x0cfeed",
        "/srv/line\u2028separator",
        # A NUL fails the whole scan (L04-L2), and text that is not UTF-8
        # cannot be written at all (L04-L4).
        "/srv/nul\x00byte",
        "/srv/bad\udcff",
        # LWSM-1465: a relative root is walked from the process's working
        # directory, and one starting with `#` is read back as a comment.
        "projects",
        "#notes",
    ],
)
def test_a_root_the_file_cannot_represent_is_refused_not_silently_lost(
    tmp_path, name
) -> None:
    """The format is one path per line and the reader strips each line, so a
    name ending in whitespace or holding a newline cannot survive the round
    trip. Measured: `/srv/trailing ` came back stripped and therefore pointing
    at a directory that does not exist, and `/srv/two\\nlines` came back as TWO
    roots — the second of them relative, so the scan would walk it from the
    process's working directory.

    Refused at the writer rather than stripped at the chooser (LWSM-1179): the
    chooser is not the only way a root gets here, and a strip would change the
    directory the user picked without saying so. Nothing is written, so the
    previous list survives the refusal.
    """
    from lwsm.configfile import ConfigFileError
    from lwsm.scanroots import save_scan_roots

    config = tmp_path / "scan-roots"

    with pytest.raises(ConfigFileError):
        save_scan_roots((Path(name),), config)

    assert not config.exists(), "the refusal must come before any write"


def test_a_root_with_an_interior_space_still_saves(tmp_path) -> None:
    """The guard is about what the round trip loses, never about spaces.

    A directory called `my projects` is ordinary and round-trips exactly; a
    check written as "reject spaces" would reject it. Dies on widening the
    refusal above.
    """
    from lwsm.scanroots import default_scan_roots, save_scan_roots

    config = tmp_path / "scan-roots"
    roots = (Path("/srv/my projects"),)

    save_scan_roots(roots, config)

    assert default_scan_roots(config) == roots


def test_a_comment_between_roots_is_not_kept_and_that_is_the_contract(
    tmp_path,
) -> None:
    """The stated loss, pinned so it stays a decision rather than a surprise.

    Keeping an interleaved comment would mean deciding which surviving
    directory it belonged to, and one silently re-attached to the wrong line is
    worse than one that is gone. If this test is ever changed, the docstring on
    `save_scan_roots` has to change with it.
    """
    from lwsm.scanroots import save_scan_roots

    config = tmp_path / "scan-roots"
    config.write_text("/srv/one\n# about the next one\n/srv/two\n", encoding="utf-8")

    save_scan_roots((Path("/srv/one"), Path("/srv/two")), config)

    assert "# about the next one" not in config.read_text(encoding="utf-8")


def test_a_file_we_create_explains_itself(tmp_path) -> None:
    """A config file with no header is one the next reader has to guess at."""
    from lwsm.scanroots import default_scan_roots, save_scan_roots

    config = tmp_path / "scan-roots"

    save_scan_roots((Path("/srv/one"),), config)

    text = config.read_text(encoding="utf-8")
    assert text.startswith("#")
    assert default_scan_roots(config) == (Path("/srv/one"),)


# --- LWSM-1018: the dialog reaches the running app ----------------------------


@pytest.mark.gui
def test_stored_numbers_are_applied_at_startup(qtbot, tmp_path, monkeypatch) -> None:
    """A setting nothing reads is a setting that does not exist.

    LWSM-1136 is this project's record of what that looks like: a log cap that
    was implemented, unit-tested and green, and called by nothing outside its
    own test. So this drives `build_window` — the real caller — rather than
    asserting that the setters work.

    Dies on removing either apply line from `build_window`.
    """
    config = tmp_path / "config" / "localwebservermanager"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(
        '{"schema_version": 1, "poll_interval_ms": 4000, "log_max_mib": 32,'
        ' "single_key_shortcuts": false, "error_markers": ["panic:"]}\n',
        encoding="utf-8",
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert controller._timer.interval() == 4000
        assert controller._supervisor.max_log_bytes == 32 * 1024 * 1024
        # LWSM-1475: the stored "off" reaches the window at start.
        assert window.single_key_shortcuts() is False
        # LWSM-1036: the stored markers reach the log panel at start.
        assert window.error_markers() == ("panic:",)
    finally:
        controller.stop()


@pytest.mark.gui
def test_accepting_the_dialog_applies_and_persists_every_field(
    qtbot, tmp_path, monkeypatch
) -> None:
    """The whole seam, end to end, without a modal that would hang the run.

    `exec` and `values` are patched because a real `exec()` blocks the event
    loop with nothing to click it. What is NOT patched is everything this test
    is about: reading the current values, applying them to the live controller
    and supervisor, and writing both files.

    Dies on dropping `open_settings=` from the `MainWindow` call, on either
    apply line, and on either save.
    """
    from lwsm.scanroots import default_scan_roots
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings
    from lwsm.settingsdialog import SettingsDialog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    chosen_root = tmp_path / "elsewhere"
    chosen_root.mkdir()

    monkeypatch.setattr(
        SettingsDialog, "exec", lambda self: SettingsDialog.DialogCode.Accepted
    )
    monkeypatch.setattr(
        SettingsDialog, "values", lambda self: ((chosen_root,), 3000, 32)
    )
    # LWSM-1475. Off, because on is the default and would pass unapplied.
    monkeypatch.setattr(SettingsDialog, "single_key_shortcuts", lambda self: False)
    # LWSM-1036. Not the default set, which would pass unapplied.
    monkeypatch.setattr(SettingsDialog, "error_markers", lambda self: ("panic:",))

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._open_settings()

        # Applied to what is running now.
        assert controller._timer.interval() == 3000
        assert controller._supervisor.max_log_bytes == 32 * 1024 * 1024
        assert window.scan_roots() == (chosen_root,)

        # And remembered, in the two files that own them.
        stored = load_settings(default_settings_path()).settings
        assert stored.poll_interval_ms == 3000
        assert stored.log_max_mib == 32
        assert default_scan_roots() == (chosen_root,)
        assert window.single_key_shortcuts() is False
        assert stored.single_key_shortcuts is False
        assert window.error_markers() == ("panic:",)
        assert stored.error_markers == ("panic:",)
    finally:
        controller.stop()


@pytest.mark.gui
def test_the_dialog_opens_on_the_values_in_force(qtbot, tmp_path, monkeypatch) -> None:
    """Not a re-read of the file: a save refused by one bad field leaves the
    applied interval and cap only in memory, and the re-read offered the
    file's instead, so OK on an unrelated change reset them live."""
    from lwsm.settingsdialog import SettingsDialog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    seen: list[tuple] = []

    def exec_(self):
        seen.append(
            (*self.values()[1:], self.single_key_shortcuts(), self.error_markers())
        )
        return SettingsDialog.DialogCode.Rejected

    monkeypatch.setattr(SettingsDialog, "exec", exec_)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        controller.set_poll_interval_ms(3000)
        controller._supervisor.max_log_bytes = 32 * 1024 * 1024
        window.set_single_key_shortcuts(False)
        window.set_error_markers(("panic:",))

        window._open_settings()

        assert seen == [(3000, 32, False, ("panic:",))]
    finally:
        controller.stop()


@pytest.mark.gui
def test_cancelling_the_dialog_changes_nothing(qtbot, tmp_path, monkeypatch) -> None:
    """Reject must not apply, and must not write.

    Dies on dropping the `!= Accepted` early return.
    """
    from lwsm.settings import default_settings_path
    from lwsm.settingsdialog import SettingsDialog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(
        SettingsDialog, "exec", lambda self: SettingsDialog.DialogCode.Rejected
    )
    monkeypatch.setattr(
        SettingsDialog, "values", lambda self: ((Path("/never"),), 9999, 999)
    )

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        before = controller._timer.interval()

        window._open_settings()

        assert controller._timer.interval() == before
        assert window.scan_roots() != (Path("/never"),)
        assert not default_settings_path().exists()
        assert not scanroots.scan_roots_path().exists()
    finally:
        controller.stop()


@pytest.mark.gui
def test_the_window_reopens_where_it_was_closed(qtbot, tmp_path, monkeypatch) -> None:
    """LWSM-1033's round trip, through `build_window` rather than around it.

    The clamp, the placement, the `Settings` fields and `closeEvent` are each
    tested on their own; this is the only test that proves they are CONNECTED
    — that `build_window` reads the five values out of `settings.json`, hands
    them to the window, and wires the saver that puts them back. Built twice,
    for the same reason the theme round trip is: "survives a restart" is not
    something one build can show.

    Driven off Wayland, so the window really moves and the assertion is on
    where it ENDED UP (ADR-0007). The Wayland branch cannot move a window
    without a compositor, and `test_mainwindow.py` covers what it asks for.
    """
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    projects = tmp_path / "projects.json"

    first, controller = build_window(projects)
    qtbot.addWidget(first)
    try:
        with qtbot.waitExposed(first):
            first.show()
        first.resize(660, 460)
        first.move(90, 130)
        qtbot.wait(1)
        first.close()
    finally:
        controller.stop()

    stored = load_settings(default_settings_path()).settings
    assert (stored.x, stored.y) == (90, 130), "the position was not written"
    assert (stored.width, stored.height) == (660, 460)
    assert stored.maximized is False

    second, controller = build_window(projects)
    qtbot.addWidget(second)
    try:
        with qtbot.waitExposed(second):
            second.show()
        qtbot.wait(1)
        assert (second.pos().x(), second.pos().y()) == (90, 130)
        assert (second.width(), second.height()) == (660, 460)
    finally:
        controller.stop()


@pytest.mark.gui
def test_remembering_the_geometry_does_not_forget_the_theme(
    qtbot, tmp_path, monkeypatch
) -> None:
    """`save_field` read-modify-writes for exactly this reason.

    Writing geometry with a fresh `Settings` would put the theme back to its
    default on the way past — the data-loss shape LWSM-1032 found the first
    time and the one the merge writing `None` over a stored port is a cousin
    of. Five new fields written on every close is the most frequent writer in
    the app, so it is the one most likely to do it.
    """
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    projects = tmp_path / "projects.json"

    window, controller = build_window(projects)
    qtbot.addWidget(window)
    try:
        window._theme_actions["parchment"].trigger()
        with qtbot.waitExposed(window):
            window.show()
        window.resize(640, 480)
        qtbot.wait(1)
        window.close()
    finally:
        controller.stop()

    stored = load_settings(default_settings_path()).settings
    assert stored.theme == "parchment"
    assert (stored.width, stored.height) == (640, 480)


@pytest.mark.gui
def test_a_wayland_session_does_not_overwrite_a_stored_position(
    qtbot, tmp_path, monkeypatch
) -> None:
    """The saver's Wayland half, end to end through `build_window`.

    A Wayland client is never told where it is, so Qt answers 0,0 — and 0,0 is
    a real position, which would be written as though the user had put the
    window in the corner. `save_geometry` therefore writes the size and the
    maximised flag and leaves the coordinates exactly as they were, which only
    works because `save_field` is a read-modify-write.

    The position under test was recorded by some earlier X11 session, or typed
    into the file by hand. It has to survive a Wayland run, because a position
    that Wayland silently overwrites is one the file can never usefully hold —
    and ADR-0007's whole KWin path exists to restore it.

    `place_window` is replaced, or this test would ask the developer's own
    compositor to move a window (`§ T6`). Found by a mutation that survived the
    suite on 2026-08-21 — this half was asserted in a comment and by nothing
    else.
    """
    import json

    from lwsm import mainwindow as mw
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setattr(mw.placement, "place_window", lambda *a, **k: None)

    config = tmp_path / "config" / "localwebservermanager"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "theme": "midnight",
                "text_scale": 100,
                "poll_interval_ms": 1000,
                "log_max_mib": 5,
                "x": 305,
                "y": 255,
                "width": 700,
                "height": 500,
                "maximized": False,
            }
        ),
        encoding="utf-8",
    )

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        with qtbot.waitExposed(window):
            window.show()
        # Wait for the RESTORE before resizing. It is deferred to a tick after
        # the first expose, so a resize issued before it lands is undone by it
        # — and the test then measures the stored size rather than the chosen
        # one, which looks exactly like a saver that does not work.
        qtbot.wait(1)
        assert (window.width(), window.height()) == (700, 500)
        window.resize(820, 600)
        qtbot.wait(1)
        window.close()
    finally:
        controller.stop()

    stored = load_settings(default_settings_path()).settings
    assert (stored.x, stored.y) == (305, 255), "Wayland must not overwrite a position"
    assert (stored.width, stored.height) == (820, 600), "the size IS knowable there"


# --- LWSM-1236: a header that would cross the cap ------------------------------


def test_a_scan_roots_comment_block_that_would_cross_the_cap_is_refused(
    tmp_path: Path,
) -> None:
    """The reachable route the bullet names. `_leading_comment_block` re-emits
    the user's whole header, which `read_bounded` accepts up to the cap, so
    header plus body can cross it on WRITE. The file is then unreadable -- and
    since LWSM-1178 refuses to be overwritten when it cannot be read, it is
    unwritable as well (LWSM-1236)."""
    from lwsm.configfile import MAX_FILE_BYTES, ConfigFileError
    from lwsm.scanroots import save_scan_roots

    # `config` IS the file here, not a directory holding one.
    path = tmp_path / "scan-roots"
    header = "# " + "h" * 78 + "\n"
    comments = header * (MAX_FILE_BYTES // len(header))
    path.write_text(comments + "/srv/one\n", encoding="utf-8")
    assert path.stat().st_size <= MAX_FILE_BYTES, "the file must still be READABLE"
    before = path.read_bytes()

    # Longer roots than the one already there, so it is the WRITE that crosses
    # the cap and not the read.
    with pytest.raises(ConfigFileError) as caught:
        save_scan_roots((Path("/srv/" + "a" * 60), Path("/srv/" + "b" * 60)), path)

    assert "too large" in str(caught.value)
    assert path.read_bytes() == before, "the previous list survives"


@pytest.mark.gui
def test_a_trust_confirmation_survives_a_restart_of_the_app(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1046, through `build_window`: the store is tested on its own in
    `test_supervisor.py`, and this is what proves the app hands it a file."""
    from lwsm.stores import default_trust_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    projects = tmp_path / "projects.json"
    project = tmp_path / "site"
    project.mkdir()
    fingerprint = "c" * 64

    first, controller = build_window(projects)
    qtbot.addWidget(first)
    try:
        controller._supervisor.trust.confirm(project, fingerprint)
    finally:
        controller.stop()

    assert default_trust_path().exists(), "the confirmation was not written anywhere"

    second, controller = build_window(projects)
    qtbot.addWidget(second)
    try:
        assert controller._supervisor.trust.is_confirmed(project, fingerprint)
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_project_list_that_cannot_be_read_is_explained_in_the_list(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1331 (known-issue-012): the status bar cannot wrap, and the empty
    window opens narrow, so about a third of the reason was readable. The
    reason goes in the empty list area as well, wrapped, plain and
    selectable; the status-bar line stays (user decision, 2026-09-28).
    Rendered and looked at on 2026-10-01: the path wraps at its slashes."""
    from PySide6.QtCore import Qt

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    projects = tmp_path / "projects.json"
    projects.write_text("{ this is not json")

    window, controller = build_window(projects)
    qtbot.addWidget(window)
    try:
        label = window._load_error
        assert label is not None, "the error was left to the status bar alone"
        assert "not valid JSON" in label.text()
        assert label.wordWrap()
        assert label.textFormat() == Qt.TextFormat.PlainText
        assert (
            label.textInteractionFlags() & Qt.TextInteractionFlag.TextSelectableByMouse
        )
        assert "not valid JSON" in message_of(window)
    finally:
        controller.stop()


def test_a_relative_socket_name_runs_unguarded_rather_than_in_tmp() -> None:
    """Qt answers "" for the runtime location when it cannot make its private
    fallback, which turned the socket name relative, and `QLocalServer` puts a
    relative name in the shared `/tmp` (2026-10-01 review, L6-L2).

    Dies on removing the absolute-path check from `claim_single_instance`.
    """
    claim = entry.claim_single_instance(
        str(Path("") / entry.INSTANCE_SOCKET_NAME), lambda _token: None
    )
    try:
        assert claim.primary
        assert claim.server is None
        assert claim.problem
    finally:
        if claim.server is not None:
            claim.server.close()


def test_a_crashed_copys_socket_is_recovered(tmp_path: Path) -> None:
    """A socket file with no listener is a crashed copy's leftover: the next
    launch must run, not report "already running" (LWSM-1065). Exercises the
    locked recovery added for L6-L3; the two-launch race itself needs two
    processes interleaved inside one call and has no deterministic red run.
    """
    import socket

    path = str(tmp_path / entry.INSTANCE_SOCKET_NAME)
    stale = socket.socket(socket.AF_UNIX)
    stale.bind(path)
    stale.close()  # the file stays, with nobody behind it

    claim = entry.claim_single_instance(path, lambda _token: None)
    try:
        assert claim.primary
        assert claim.server is not None, claim.problem
    finally:
        if claim.server is not None:
            claim.server.close()


# --- LWSM-1039: a damaged registry with a backup asks before restoring --------


def _damaged_with_backup(tmp_path: Path) -> Path:
    projects = tmp_path / "projects.json"
    projects.with_name("projects.json.bak").write_text(
        '{"schema_version": 1, "projects": [{"path": "/srv/kept", "name": "kept"}]}\n',
        encoding="utf-8",
    )
    projects.write_text("{ not json", encoding="utf-8")
    return projects


@pytest.mark.gui
def test_a_damaged_list_with_a_backup_restores_it_when_the_user_agrees(
    qtbot, tmp_path
) -> None:
    projects = _damaged_with_backup(tmp_path)
    asked: list = []

    window, controller = build_window(
        projects, ask_restore=lambda saved_at: asked.append(saved_at) or True
    )
    qtbot.addWidget(window)
    try:
        assert len(asked) == 1 and asked[0] is not None
        assert [r.name for r in controller.records()] == ["kept"]
        assert list(tmp_path.glob("projects.json.damaged-*"))
        assert "backup" in message_of(window)
        # A file written by a newer version is not damaged, only unreadable.
        assert "could not be read" in message_of(window)
        assert "damaged" not in message_of(window)
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_list_from_a_newer_version_is_not_offered_a_restore(qtbot, tmp_path) -> None:
    """LWSM-1599 (02.1). A projects.json with a newer schema_version raised a
    plain RegistryError, so the startup offered a backup restore that would
    roll the newer file back.

    Dies on building the restore offer for any RegistryError.
    """
    projects = _damaged_with_backup(tmp_path)
    projects.write_text('{"schema_version": 2, "projects": []}', encoding="utf-8")
    asked: list = []

    window, controller = build_window(
        projects, ask_restore=lambda saved_at: asked.append(saved_at) or True
    )
    qtbot.addWidget(window)
    try:
        assert asked == []
        assert projects.read_text(encoding="utf-8") == (
            '{"schema_version": 2, "projects": []}'
        )
        assert not list(tmp_path.glob("projects.json.damaged-*"))
    finally:
        controller.stop()


@pytest.mark.gui
def test_the_restore_question_says_could_not_be_read_not_damaged(
    qtbot, monkeypatch
) -> None:
    """LWSM-1525 point 7: a file written by a newer version is unreadable, not
    damaged, and the question must not say the user's data is broken."""
    from datetime import UTC, datetime

    from PySide6.QtWidgets import QMessageBox

    asked: list[str] = []

    def question(_parent, title, text, *_rest):
        asked.append(f"{title} {text}")
        return QMessageBox.StandardButton.No

    monkeypatch.setattr(QMessageBox, "question", question)
    assert entry._ask_restore_dialog(datetime.now(UTC)) is False
    assert len(asked) == 1
    assert "could not be read" in asked[0]
    assert "damaged" not in asked[0]


@pytest.mark.gui
def test_declining_the_backup_keeps_todays_behaviour(qtbot, tmp_path) -> None:
    """No: an empty list, the warning, and nothing set aside."""
    projects = _damaged_with_backup(tmp_path)

    window, controller = build_window(projects, ask_restore=lambda saved_at: False)
    qtbot.addWidget(window)
    try:
        assert controller.records() == []
        assert projects.read_text(encoding="utf-8") == "{ not json"
        assert not list(tmp_path.glob("projects.json.damaged-*"))
        assert "projects.json" in message_of(window)
    finally:
        controller.stop()


@pytest.mark.gui
def test_no_backup_means_no_question(qtbot, tmp_path) -> None:
    projects = tmp_path / "projects.json"
    projects.write_text("{ not json", encoding="utf-8")

    def never(saved_at):
        raise AssertionError("asked with no backup to offer")

    window, controller = build_window(projects, ask_restore=never)
    qtbot.addWidget(window)
    controller.stop()


@pytest.mark.gui
def test_a_first_run_is_not_a_damaged_list(qtbot, tmp_path) -> None:
    projects = tmp_path / "projects.json"
    projects.with_name("projects.json.bak").write_text("{}", encoding="utf-8")

    def never(saved_at):
        raise AssertionError("a missing file is a first run, not damage")

    window, controller = build_window(projects, ask_restore=never)
    qtbot.addWidget(window)
    controller.stop()


# --- LWSM-1008: the first run --------------------------------------------------


def first_run_window(qtbot, tmp_path, monkeypatch, confirm=None):
    """A first-run window whose default scan folder does not exist.

    HOME is pointed at an empty directory, so `~/projects` is absent whatever
    the developer's machine holds (`testing-overrides.md § T1`), and the
    confirmation is injected: the real one is a modal nobody would click.
    """
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    monkeypatch.setattr(
        window,
        "_confirm_first_run",
        confirm if confirm is not None else (lambda records, _skipped: list(records)),
    )
    return window, controller


@pytest.mark.gui
def test_a_first_run_asks_for_a_folder_remembers_it_and_saves_what_it_finds(
    qtbot, tmp_path, monkeypatch
) -> None:
    projects = tmp_path / "work"
    site = projects / "site"
    site.mkdir(parents=True)
    (site / "start.sh").write_text("#!/bin/sh\nexec python3 -m http.server 8080\n")
    (site / "start.sh").chmod(0o755)
    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    try:
        assert window._load_error is None, "a first run is not an error"

        entry.start_first_run(window, choose_directory=lambda _window: str(projects))
        qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=10000)

        assert window.scan_roots() == (projects,)
        assert str(projects) in scanroots.scan_roots_path().read_text()
        saved = json.loads((tmp_path / "projects.json").read_text())
        assert [entry_["name"] for entry_ in saved["projects"]] == ["site"]
        assert not window.is_first_run()
    finally:
        controller.stop()
        window.shutdown()


@pytest.mark.gui
def test_a_first_run_keeps_the_folders_the_scan_roots_file_already_names(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1696. A hand-written folder on a drive not mounted now is not there to
    be seen, and the pick was written over it.

    Dies on replacing the list with the pick."""
    absent = (tmp_path / "drive" / "one", tmp_path / "drive" / "two")
    scanroots.save_scan_roots(absent)
    picked = tmp_path / "work"
    picked.mkdir()
    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    try:
        entry.start_first_run(window, choose_directory=lambda _window: str(picked))
        qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=60000)

        assert window.scan_roots() == (*absent, picked)
        assert scanroots.default_scan_roots() == (*absent, picked)
    finally:
        controller.stop()
        window.shutdown()


@pytest.mark.gui
def test_a_first_run_folder_written_but_not_made_durable_is_logged_as_remembered(
    qtbot, tmp_path, monkeypatch, caplog
) -> None:
    """L08-L3's mechanism at the one other `save_scan_roots` caller.

    The folder WAS written, so the log must not say the next start will ask
    again.
    """
    from lwsm.configfile import ConfigFileNotDurable

    projects = tmp_path / "work"
    projects.mkdir()

    def not_durable(*_args, **_kwargs) -> None:
        raise ConfigFileNotDurable("fsync of the directory failed")

    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    monkeypatch.setattr(scanroots, "save_scan_roots", not_durable)
    try:
        with caplog.at_level(logging.WARNING, logger="lwsm.__main__"):
            entry.start_first_run(
                window, choose_directory=lambda _window: str(projects)
            )
            qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=10000)
    finally:
        controller.stop()
        window.shutdown()

    text = caplog.text
    assert "could not be remembered" not in text, text
    assert "remembered but may not survive a crash" in text, text


@pytest.mark.gui
def test_a_first_run_folder_that_could_not_be_saved_says_so_in_the_banner(
    qtbot, tmp_path, monkeypatch
) -> None:
    """A failed save of the chosen folder reaches the user, not only the log.

    Otherwise the next start asks for the folder again with no reason given
    (`design.md § Error handling`: nothing is swallowed; review-code
    2026-11-04 L11-M3). Preferences already says so for the same save.
    """
    from lwsm.configfile import ConfigFileError

    projects = tmp_path / "work"
    projects.mkdir()

    def refused(*_args, **_kwargs) -> None:
        raise ConfigFileError("the folder is read-only")

    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    monkeypatch.setattr(scanroots, "save_scan_roots", refused)
    try:
        entry.start_first_run(window, choose_directory=lambda _window: str(projects))
        message = message_of(window)
        qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=10000)
        after_scan = message_of(window)
    finally:
        controller.stop()
        window.shutdown()

    assert "could not be remembered" in message, message
    assert "the folder is read-only" in message, message
    assert "could not be remembered" in after_scan, after_scan


@pytest.mark.gui
def test_a_first_run_with_no_folder_chosen_scans_nothing(
    qtbot, tmp_path, monkeypatch
) -> None:
    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    try:
        entry.start_first_run(window, choose_directory=lambda _window: None)

        assert not window._rescan_in_flight
        assert "No folder chosen" in message_of(window)
        assert window.is_first_run()
        assert not (tmp_path / "projects.json").exists()
    finally:
        controller.stop()
        window.shutdown()


@pytest.mark.gui
def test_a_first_run_on_a_dead_mount_does_not_hang_or_ask(
    qtbot, tmp_path, monkeypatch, dead_mount
) -> None:
    """LWSM-1695. The folder named in the scan-roots file may be there: no answer is
    not a reason to ask for another.

    Dies on a look with no limit, and on taking no answer for no."""
    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    window.set_scan_roots((Path(dead_mount.path) / "work",))
    asked: list = []
    scans: list = []
    # The scan would wait for the mount, on its worker: the window gives up on it.
    monkeypatch.setattr(window, "start_rescan", scans.append)
    try:
        entry.start_first_run(window, choose_directory=lambda w: asked.append(w))

        assert dead_mount.held == [], "the window's thread asked the dead mount"
        assert asked == []
        assert scans == [""]
    finally:
        controller.stop()
        window.shutdown()


@pytest.mark.gui
def test_a_saved_list_starts_no_first_run(qtbot, tmp_path, monkeypatch) -> None:
    (tmp_path / "projects.json").write_text('{"schema_version": 1, "projects": []}\n')
    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    asked: list = []
    try:
        entry.start_first_run(window, choose_directory=lambda w: asked.append(w))

        assert asked == []
        assert not window._rescan_in_flight
    finally:
        controller.stop()
        window.shutdown()


@pytest.mark.gui
@pytest.mark.usefixtures("_no_event_loop")
@pytest.mark.parametrize(
    ("frozen", "real_file", "appdir", "offered"),
    [
        (True, True, "mount", True),
        (False, True, "mount", False),
        (True, False, "mount", False),
        (True, True, "another-mount", False),
    ],
    ids=["appimage", "checkout", "missing-file", "inherited"],
)
def test_main_hands_the_window_builder_the_appimage(
    monkeypatch,
    tmp_path: Path,
    frozen: bool,
    real_file: bool,
    appdir: str,
    offered: bool,
) -> None:
    """LWSM-1548 INV-1: `APPIMAGE` is read before `_forget_bundle_environment`
    deletes it, and only a frozen build that runs from a real file's own mount is
    an AppImage."""
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    appimage = tmp_path / "LocalWebServerManager-0.5.1-x86_64.AppImage"
    if real_file:
        appimage.write_bytes(b"x")
    monkeypatch.setenv("APPIMAGE", str(appimage))
    monkeypatch.setenv("APPDIR", str(tmp_path / appdir))
    monkeypatch.setattr(sys, "executable", str(tmp_path / "mount/usr/lib/lwsm/lwsm"))
    monkeypatch.setattr(sys, "frozen", frozen, raising=False)
    received: list[object] = []

    class Controller:
        def begin_quit(self) -> None:
            return None

        def stop(self) -> None:
            return None

        def close_supervisor(self) -> None:
            return None

        def freeze_started_record(self) -> None:
            return None

    class Window(_StandInWindow):
        def show(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

    def build(_path=None, *, appimage=None, **_kw):
        received.append(appimage)
        return Window(), Controller()

    monkeypatch.setattr(entry, "build_window", build)
    assert main([]) == 0
    assert received == [str(appimage) if offered else None]


@pytest.mark.gui
@pytest.mark.parametrize("appimage", [True, False], ids=["appimage", "checkout"])
def test_preferences_offers_and_saves_the_update_switch_for_an_appimage_only(
    qtbot, monkeypatch, tmp_path, appimage: bool
) -> None:
    """LWSM-1548 § 4.8: the switch is shown to an AppImage, seeded from the
    stored value, and what the user chose reaches `settings.json`."""
    from lwsm import settingsdialog as dialog_module
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    offered: list[object] = []

    class AcceptingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **kwargs) -> None:
            offered.append(kwargs.get("update_check"))

        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return (Path("/srv/alpha"),), 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        def update_check(self) -> bool | None:
            return False if offered[-1] is not None else None

        # LWSM-1585: left as it was, so this test writes no login entry.
        def start_at_login(self) -> bool | None:
            return None

    monkeypatch.setattr(dialog_module, "SettingsDialog", AcceptingDialog)
    path = tmp_path / "LocalWebServerManager.AppImage"
    path.write_bytes(b"x")

    window, controller = build_window(
        tmp_path / "projects.json", appimage=str(path) if appimage else None
    )
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
        window._settings_action.trigger()
    finally:
        controller.stop()

    stored = load_settings(default_settings_path()).settings
    if appimage:
        # The second open is seeded from the first's choice, not the file.
        assert offered == [True, False]
        assert stored.update_check is False
    else:
        assert offered == [None, None]
        assert stored.update_check is True


@pytest.mark.gui
def test_a_server_the_last_session_left_that_is_gone_is_offered_again(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1035, through `build_window`: what adoption could not take back is
    what the first poll may offer to start."""
    import json
    import subprocess

    from lwsm.stores import default_started_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    finished = subprocess.Popen(["true"])
    finished.wait()
    record = default_started_path()
    record.parent.mkdir(parents=True)
    project = tmp_path / "site"
    record.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "started": [
                    {
                        "project": str(project),
                        "name": "site",
                        "pid": finished.pid,
                        "create_time": 1.0,
                        "port": None,
                    }
                ],
            }
        ),
        "utf-8",
    )

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert controller._restore_pending == frozenset({project})
    finally:
        controller.stop()


# --- LWSM-1585: start when I log in ------------------------------------------


@pytest.mark.gui
def test_preferences_writes_and_removes_the_login_entry_for_an_appimage(
    qtbot, monkeypatch, tmp_path
) -> None:
    """Ticking the switch writes an entry naming the AppImage hidden; the next
    open is seeded from the file; unticking removes it."""
    from lwsm import autostart
    from lwsm import settingsdialog as dialog_module

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    offered: list[object] = []
    choices = iter([True, False])

    class AcceptingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **kwargs) -> None:
            offered.append(kwargs.get("start_at_login"))

        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Accepted

        def values(self):
            return (Path("/srv/alpha"),), 1500, 7

        def single_key_shortcuts(self) -> bool:
            return True

        def error_markers(self) -> tuple[str, ...]:
            return DEFAULT_ERROR_MARKERS

        def update_check(self) -> bool | None:
            return True

        def start_at_login(self) -> bool | None:
            return next(choices)

    monkeypatch.setattr(dialog_module, "SettingsDialog", AcceptingDialog)
    appimage = tmp_path / "LocalWebServerManager.AppImage"
    appimage.write_bytes(b"x")
    entry_path = autostart.default_entry_path(entry.DESKTOP_FILE_NAME)

    window, controller = build_window(
        tmp_path / "projects.json", appimage=str(appimage)
    )
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
        written = entry_path.read_text(encoding="utf-8")
        window._settings_action.trigger()
    finally:
        controller.stop()

    assert offered == [False, True]
    assert f'Exec="{appimage}" {autostart.HIDDEN_OPTION}\n' in written
    assert not entry_path.exists(), "unticking left the entry in place"


@pytest.mark.gui
def test_the_window_can_read_and_turn_on_the_login_entry(
    qtbot, monkeypatch, tmp_path
) -> None:
    """LWSM-1676: what ticking a project uses. A checkout has no switch."""
    from lwsm import autostart

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    appimage = tmp_path / "LocalWebServerManager.AppImage"
    appimage.write_bytes(b"x")
    entry_path = autostart.default_entry_path(entry.DESKTOP_FILE_NAME)

    window, controller = build_window(
        tmp_path / "projects.json", appimage=str(appimage)
    )
    qtbot.addWidget(window)
    checkout, checkout_controller = build_window(tmp_path / "other.json")
    qtbot.addWidget(checkout)
    try:
        switch = window._login_switch
        assert switch is not None and not switch.is_on()
        switch.turn_on()
        assert switch.is_on()
        assert autostart.is_enabled(entry_path)
        assert checkout._login_switch is None
    finally:
        controller.stop()
        checkout_controller.stop()


@pytest.mark.gui
def test_preferences_leave_a_login_entry_the_desktop_removed_meanwhile(
    qtbot, monkeypatch, tmp_path
) -> None:
    """LWSM-1672. The switch was compared with the file as it was at OK, so one
    nobody touched put back an entry removed while Preferences was open."""
    from lwsm import autostart
    from lwsm.settingsdialog import SettingsDialog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    appimage = tmp_path / "LocalWebServerManager.AppImage"
    appimage.write_bytes(b"x")
    entry_path = autostart.default_entry_path(entry.DESKTOP_FILE_NAME)
    autostart.enable(entry_path, str(appimage), "LWSM", "icon")

    def removed_meanwhile(dialog: SettingsDialog):
        assert dialog.start_at_login()
        entry_path.unlink()
        return dialog.DialogCode.Accepted

    monkeypatch.setattr(SettingsDialog, "exec", removed_meanwhile)
    window, controller = build_window(
        tmp_path / "projects.json", appimage=str(appimage)
    )
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
    finally:
        controller.stop()

    assert not entry_path.exists()


@pytest.mark.gui
def test_a_checkout_is_not_offered_the_login_switch(
    qtbot, monkeypatch, tmp_path
) -> None:
    from lwsm import settingsdialog as dialog_module

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    offered: list[object] = []

    class RefusingDialog:
        DialogCode = dialog_module.SettingsDialog.DialogCode

        def __init__(self, **kwargs) -> None:
            offered.append(kwargs.get("start_at_login", "absent"))

        def deleteLater(self) -> None:
            pass

        def exec(self):
            return self.DialogCode.Rejected

    monkeypatch.setattr(dialog_module, "SettingsDialog", RefusingDialog)
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        window._settings_action.trigger()
    finally:
        controller.stop()
    assert offered == [None]


@pytest.mark.gui
@pytest.mark.parametrize(
    ("hidden", "tray_available", "shown"),
    [(True, True, False), (True, False, False), (False, True, True)],
    ids=["hidden-with-tray", "hidden-no-tray-yet", "normal"],
)
def test_main_hidden_starts_in_the_tray_only_where_there_is_one(
    monkeypatch, tmp_path: Path, hidden: bool, tray_available: bool, shown: bool
) -> None:
    """`--hidden`, as the login entry launches, leaves the window off screen and
    marked hidden in the tray, so a question brings it forward. With no tray
    yet it is held hidden while the tray may still appear (LWSM-1595); what
    happens when none does is `test_a_hidden_start_with_no_tray_ever_...`'s."""
    from PySide6.QtWidgets import QApplication

    from lwsm import tray

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    projects = tmp_path / "config" / "localwebservermanager" / "projects.json"
    projects.parent.mkdir(parents=True)
    projects.parent.chmod(0o700)
    projects.write_text('{"schema_version": 1, "projects": []}\n', encoding="utf-8")
    real_install = tray.install_tray
    monkeypatch.setattr(
        tray,
        "install_tray",
        lambda *args: real_install(*args, available=tray_available),
    )
    windows = []
    real_build = entry.build_window

    def capture(*args, **kwargs):
        built = real_build(*args, **kwargs)
        windows.append(built[0])
        return built

    monkeypatch.setattr(entry, "build_window", capture)
    # LWSM-1027: a login launch, and only one, starts the ticked projects.
    login_offers: list[int] = []
    from lwsm.controller import ProjectController

    monkeypatch.setattr(
        ProjectController, "request_login_starts", lambda _self: login_offers.append(1)
    )
    seen: dict[str, object] = {}

    def run_loop(_app: QApplication) -> int:
        window = windows[0]
        seen["visible"] = window.isVisible()
        seen["hidden_in_tray"] = window._hidden_in_tray
        window._quitting = True
        window.close()
        return 0

    monkeypatch.setattr(QApplication, "exec", run_loop)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    try:
        assert main(["--hidden"] if hidden else []) == 0
    finally:
        app.setQuitOnLastWindowClosed(True)

    assert seen["visible"] is shown
    assert seen["hidden_in_tray"] is (not shown)
    assert login_offers == ([1] if hidden else [])


def _main_with_a_late_tray(
    qtbot,
    monkeypatch,
    tmp_path: Path,
    args: list[str],
    tray_after: int | None,
    projects_text: str = '{"schema_version": 1, "projects": []}\n',
) -> dict[str, object]:
    """Run `main` where the desktop's tray answers "no" until the
    `tray_after`-th ask (None: never), as at login before the tray host has
    registered (LWSM-1595, review row 01.2). The loop waits for the outcome."""
    from PySide6.QtWidgets import QApplication

    from lwsm import tray

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(entry, "TRAY_POLL_MS", 10)
    monkeypatch.setattr(entry, "TRAY_WAIT_MS", 200)
    projects = tmp_path / "config" / "localwebservermanager" / "projects.json"
    projects.parent.mkdir(parents=True)
    projects.parent.chmod(0o700)
    projects.write_text(projects_text, encoding="utf-8")
    real_install = tray.install_tray
    asks: list[bool] = []

    def install(*args):
        available = tray_after is not None and len(asks) + 1 >= tray_after
        asks.append(available)
        return real_install(*args, available=available)

    monkeypatch.setattr(tray, "install_tray", install)
    windows = []
    real_build = entry.build_window

    def capture(*args, **kwargs):
        built = real_build(*args, **kwargs)
        windows.append(built[0])
        return built

    monkeypatch.setattr(entry, "build_window", capture)
    seen: dict[str, object] = {}

    def run_loop(app: QApplication) -> int:
        window = windows[0]
        if tray_after is None:
            qtbot.waitUntil(window.isVisible, timeout=3000)
        else:
            qtbot.waitUntil(lambda: len(asks) >= tray_after, timeout=3000)
        qtbot.wait(50)
        seen["asks"] = len(asks)
        seen["visible"] = window.isVisible()
        seen["hidden_in_tray"] = window._hidden_in_tray
        seen["quits_on_last_close"] = app.quitOnLastWindowClosed()
        window._quitting = True
        window.close()
        return 0

    monkeypatch.setattr(QApplication, "exec", run_loop)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    try:
        assert main(args) == 0
    finally:
        app.setQuitOnLastWindowClosed(True)
    return seen


@pytest.mark.gui
def test_a_hidden_start_waits_for_a_tray_that_appears_late(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    """At login the tray host can register after the app starts. Asked once,
    the app kept no tray all session and showed its window."""
    seen = _main_with_a_late_tray(qtbot, monkeypatch, tmp_path, ["--hidden"], 3)
    assert seen["visible"] is False, "the window was shown although a tray came"
    assert seen["hidden_in_tray"] is True
    assert seen["quits_on_last_close"] is False, "the late tray was not installed"
    assert seen["asks"] == 3, "the tray was asked for again after it appeared"


@pytest.mark.gui
def test_a_hidden_start_with_no_tray_ever_shows_the_window(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    """With no tray, a hidden window could not be reached, so once the wait
    runs out it is shown."""
    seen = _main_with_a_late_tray(qtbot, monkeypatch, tmp_path, ["--hidden"], None)
    assert seen["visible"] is True
    assert seen["hidden_in_tray"] is False
    assert seen["quits_on_last_close"] is True


@pytest.mark.gui
def test_a_hidden_start_shows_a_project_list_that_cannot_be_read(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    """LWSM-1638. Nothing is listed, so nothing starts and nothing is missed: the
    tray said "No projects running", and the reason sat in a hidden window."""
    seen = _main_with_a_late_tray(
        qtbot, monkeypatch, tmp_path, ["--hidden"], 1, projects_text="{ damaged"
    )
    assert seen["visible"] is True
    assert seen["hidden_in_tray"] is False


@pytest.mark.gui
def test_a_normal_start_takes_a_tray_that_appears_late(
    qtbot, monkeypatch, tmp_path: Path
) -> None:
    """Shown at once, as before, and the close button hides to the tray once
    there is one."""
    seen = _main_with_a_late_tray(qtbot, monkeypatch, tmp_path, [], 2)
    assert seen["visible"] is True
    assert seen["quits_on_last_close"] is False, "the late tray was not installed"


@pytest.mark.gui
@pytest.mark.parametrize("hidden", [False, True], ids=["normal", "hidden"])
def test_the_launch_token_is_kept_for_the_first_show_and_then_dropped(
    monkeypatch, tmp_path: Path, hidden: bool
) -> None:
    """Qt reads `XDG_ACTIVATION_TOKEN` inside `show()` and never unsets it,
    measured on a private KWin 2026-11-30 (LWSM-1577 row 01.2). Dropped any
    earlier, the window loses its focus at launch; kept, every server and
    browser the app starts inherits a spent token."""
    from PySide6.QtWidgets import QApplication

    from lwsm import tray

    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path / "state"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setenv(entry.ACTIVATION_VARIABLE, "kwin-7")
    projects = tmp_path / "config" / "localwebservermanager" / "projects.json"
    projects.parent.mkdir(parents=True)
    projects.parent.chmod(0o700)
    projects.write_text('{"schema_version": 1, "projects": []}\n', encoding="utf-8")
    real_install = tray.install_tray
    monkeypatch.setattr(
        tray, "install_tray", lambda *args: real_install(*args, available=True)
    )
    windows = []
    at_show: list[str | None] = []
    real_build = entry.build_window

    def capture(*args, **kwargs):
        built = real_build(*args, **kwargs)
        window = built[0]
        real_show = window.show

        def show() -> None:
            at_show.append(os.environ.get(entry.ACTIVATION_VARIABLE))
            real_show()

        window.show = show
        windows.append(window)
        return built

    monkeypatch.setattr(entry, "build_window", capture)
    in_loop: list[str | None] = []

    def run_loop(_app: QApplication) -> int:
        in_loop.append(os.environ.get(entry.ACTIVATION_VARIABLE))
        windows[0]._quitting = True
        windows[0].close()
        return 0

    monkeypatch.setattr(QApplication, "exec", run_loop)
    app = QApplication.instance()
    assert isinstance(app, QApplication)
    try:
        assert main(["--hidden"] if hidden else []) == 0
    finally:
        app.setQuitOnLastWindowClosed(True)

    assert at_show == ([] if hidden else ["kwin-7"])
    assert in_loop == [None]


# --- LWSM-1558: a profile's preferences and scan folders -----------------------


def _profile_extras_for(new_root: Path, preferences: dict | None):
    from lwsm.profile import ProfileExtras

    return ProfileExtras(preferences, (new_root,), ())


def _an_appimage(tmp_path: Path) -> Path:
    path = tmp_path / "LocalWebServerManager.AppImage"
    path.write_bytes(b"x")
    return path


PROFILE_VALUES = {
    "theme": "graphite",
    "text_scale": 150,
    "poll_interval_ms": 3000,
    "log_max_mib": 32,
    "single_key_shortcuts": False,
    "error_markers": ("panic:",),
    "update_check": False,
    "language": "de",
}


@pytest.mark.gui
def test_a_profiles_preferences_apply_only_on_yes(qtbot, tmp_path, monkeypatch) -> None:
    """LWSM-1558 INV-5, the entry point's half. On No (`apply_preferences`
    given `values=None`) no setting changes, live or on disk, while the new
    folder is still added and saved; on Yes every preference is applied and saved
    through one write."""
    from lwsm.scanroots import default_scan_roots
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    current = tmp_path / "current"
    current.mkdir()
    new_root = tmp_path / "from-profile"
    new_root.mkdir()
    scanroots.save_scan_roots((current,))
    # An AppImage, the one install Preferences offers `update_check` to.
    window, controller = build_window(
        tmp_path / "projects.json", appimage=str(_an_appimage(tmp_path))
    )
    qtbot.addWidget(window)
    try:
        extras = _profile_extras_for(new_root, PROFILE_VALUES)
        on_disk = folders_on_disk((current, new_root))

        said = window._apply_profile_extras(extras, False, on_disk)

        assert "Preferences not changed." in said
        assert "Scan folders added: 1." in said
        assert window.scan_roots() == (current, new_root)
        assert default_scan_roots() == (current, new_root)
        assert not default_settings_path().exists()
        assert controller._timer.interval() == 1000
        assert window.theme_id() != "graphite"
        assert window.single_key_shortcuts() is True

        said = window._apply_profile_extras(extras, True, on_disk)

        assert "Preferences loaded." in said
        # Already there, so nothing is added a second time.
        assert "Scan folders added" not in said
        assert window.scan_roots() == (current, new_root)
        stored = load_settings(default_settings_path()).settings
        for key, value in PROFILE_VALUES.items():
            assert getattr(stored, key) == value, key
        assert controller._timer.interval() == 3000
        assert controller._supervisor.max_log_bytes == 32 * 1024 * 1024
        assert window.theme_id() == "graphite"
        assert window.text_scale() == 150
        assert window.single_key_shortcuts() is False
        assert window.error_markers() == ("panic:",)
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_folder_that_did_not_answer_is_said_apart_from_a_missing_one(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1638: it may be healthy, on a disk that is asleep."""
    from lwsm.profile import ProfileExtras

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    asleep, gone = tmp_path / "asleep", tmp_path / "gone"
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        said = window._apply_profile_extras(
            ProfileExtras(None, (asleep, gone), ()), False, folders_on_disk((gone,))
        )
    finally:
        controller.stop()

    assert f"Not added, did not answer in time: '{asleep}'." in said
    assert f"Not added, missing here or unusable: '{gone}'." in said


@pytest.mark.gui
def test_applying_a_profile_never_trusts_or_starts_anything(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1558 INV-9: the real seam, given preferences and folders, reaches
    neither the trust store nor the supervisor's start."""
    from lwsm.stores import TrustStore
    from lwsm.supervisor import Supervisor

    calls: list[str] = []

    def recorder(name: str):
        def record(*_args, **_kwargs):
            calls.append(name)

        return record

    for name in ("start", "run_action"):
        monkeypatch.setattr(Supervisor, name, recorder(f"Supervisor.{name}"))
    for name in ("confirm", "confirm_command", "revoke"):
        monkeypatch.setattr(TrustStore, name, recorder(f"TrustStore.{name}"))
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    new_root = tmp_path / "from-profile"
    new_root.mkdir()
    # A project that Start would hand to the supervisor.
    site = {"path": str(tmp_path / "site"), "name": "site", "argv": ["./start.sh"]}
    window, controller = build_window(_project_list(tmp_path, "projects.json", [site]))
    qtbot.addWidget(window)
    try:
        assert [record.name for record in controller.records()] == ["site"]
        said = window._apply_profile_extras(
            _profile_extras_for(new_root, PROFILE_VALUES),
            True,
            folders_on_disk((new_root,)),
        )
    finally:
        controller.stop()

    assert "Preferences loaded." in said
    assert calls == []


@pytest.mark.gui
def test_an_export_carries_the_live_preferences_and_the_stored_theme_id(
    qtbot, tmp_path, monkeypatch
) -> None:
    """Spec § 4.4: live values, not a re-read of `settings.json`, and
    `follow-system` written as itself rather than the palette it resolves to."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    config = tmp_path / "config" / "localwebservermanager"
    config.mkdir(parents=True)
    (config / "settings.json").write_text(
        json.dumps({"schema_version": 1, "theme": "follow-system", "text_scale": 125}),
        encoding="utf-8",
    )
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        controller.set_poll_interval_ms(4000)

        pairs = dict(window._profile_extras())
    finally:
        controller.stop()

    preferences = json.loads(pairs["preferences"])
    assert preferences["theme"] == "follow-system"
    assert preferences["text_scale"] == 125
    assert preferences["poll_interval_ms"] == 4000
    assert json.loads(pairs["scan_roots"]) == [str(r) for r in window.scan_roots()]


def _applied_and_stored(qtbot, tmp_path, monkeypatch, preferences, **build):
    """The real seam given `preferences` and a Yes: what it said, the
    window, and the settings it saved."""
    from lwsm.profile import ProfileExtras
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    window, controller = build_window(tmp_path / "projects.json", **build)
    qtbot.addWidget(window)
    try:
        said = window._apply_profile_extras(
            ProfileExtras(preferences, None, ()), True, {}
        )
        exported = json.loads(dict(window._profile_extras())["preferences"])
    finally:
        controller.stop()
    return said, window, load_settings(default_settings_path()).settings, exported


@pytest.mark.gui
def test_an_unknown_profile_theme_is_saved_as_the_theme_it_applied(
    qtbot, tmp_path, monkeypatch
) -> None:
    """Review 2026-12-07 F1: a theme this version has no palette for is shown
    as the default, so the default is what is saved, as the theme menu would
    save it, and the message names the id that was not used."""
    from lwsm.theme import DEFAULT_THEME

    said, window, stored, _ = _applied_and_stored(
        qtbot, tmp_path, monkeypatch, {"theme": "from-a-newer-version"}
    )

    assert window.theme_id() == DEFAULT_THEME
    assert stored.theme == DEFAULT_THEME
    assert "from-a-newer-version" in said, said


@pytest.mark.gui
def test_a_text_size_the_desktop_refuses_is_not_saved(
    qtbot, tmp_path, monkeypatch
) -> None:
    """Review 2026-12-07 F2: `set_text_scale(..., remember=False)` changes
    nothing on a desktop it cannot scale, so the size is not saved, and the
    message says so where it said only "Preferences loaded."."""
    from lwsm import mainwindow
    from lwsm.profile import ProfileExtras
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "_base_point_size", 0)
    try:
        said = window._apply_profile_extras(
            ProfileExtras({"text_scale": 150, "poll_interval_ms": 3000}, None, ()),
            True,
            {},
        )
    finally:
        controller.stop()

    stored = load_settings(default_settings_path()).settings
    assert window.text_scale() == mainwindow.MIN_TEXT_SCALE
    assert stored.text_scale == mainwindow.MIN_TEXT_SCALE
    assert stored.poll_interval_ms == 3000
    assert "text size cannot be changed" in said, said


@pytest.mark.gui
@pytest.mark.parametrize("appimage", [True, False], ids=["appimage", "checkout"])
def test_a_profiles_update_switch_is_taken_by_an_appimage_only(
    qtbot, tmp_path, monkeypatch, appimage: bool
) -> None:
    """Review 2026-12-07 F6: Preferences offers `update_check` to an AppImage
    only (LWSM-1548), and an import applies preferences exactly as Preferences
    does (spec § 4.5), so a checkout keeps its own."""
    said, _, stored, exported = _applied_and_stored(
        qtbot,
        tmp_path,
        monkeypatch,
        {"update_check": False, "poll_interval_ms": 3000},
        appimage=str(_an_appimage(tmp_path)) if appimage else None,
    )

    assert "Preferences loaded." in said
    assert stored.poll_interval_ms == 3000
    assert stored.update_check is (not appimage)
    assert exported["update_check"] is (not appimage)


@pytest.mark.gui
def test_every_portable_key_survives_an_import_and_the_next_export(
    qtbot, tmp_path, monkeypatch
) -> None:
    """Review 2026-12-07 F9: a key in `PORTABLE_KEYS` that `read_fields`,
    `apply_preferences` or `profile_extras` does not handle comes back
    here as its default. Every value below differs from the default, so each
    key is seen."""
    from dataclasses import replace

    from lwsm.profile import read_extras
    from lwsm.settings import PORTABLE_KEYS, Settings, portable_payload

    assert set(PROFILE_VALUES) == set(PORTABLE_KEYS)
    written = portable_payload(replace(Settings(), **PROFILE_VALUES))
    defaults = portable_payload(Settings())
    assert all(written[key] != defaults.get(key) for key in PORTABLE_KEYS)
    extras = read_extras((("preferences", json.dumps(written)),))
    assert extras.reasons == ()
    assert extras.preferences == PROFILE_VALUES

    said, _, stored, exported = _applied_and_stored(
        qtbot,
        tmp_path,
        monkeypatch,
        extras.preferences,
        appimage=str(_an_appimage(tmp_path)),
    )

    assert "Preferences loaded." in said
    assert exported == written
    assert portable_payload(stored) == written


# --- LWSM-1630: the user's own themes -----------------------------------------


def _config_with_theme(monkeypatch, tmp_path: Path, folder: str, document: dict):
    """A config folder holding one imported theme, and settings that name it."""
    from lwsm.themefile import ThemeStore

    config = tmp_path / folder / "localwebservermanager"
    config.mkdir(parents=True)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / folder))
    theme = theme_of(document)
    ThemeStore(config / "themes").save(theme)
    (config / "settings.json").write_text(
        json.dumps({"schema_version": 1, "theme": theme.theme_id}), encoding="utf-8"
    )
    return config, theme


@pytest.mark.gui
def test_an_imported_theme_is_the_one_the_window_opens_with(
    qtbot, tmp_path, monkeypatch
) -> None:
    from lwsm.theme import imported_theme

    _config, theme = _config_with_theme(monkeypatch, tmp_path, "config", harbour())

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert window._theme == imported_theme(theme)
        assert window.theme_id() == theme.theme_id
        assert window._theme_actions[theme.theme_id].isChecked()
        assert message_of(window) == ""
    finally:
        controller.stop()


@pytest.mark.gui
@pytest.mark.parametrize("broken", ["deleted", "truncated", "renamed inside"])
def test_a_broken_imported_theme_opens_midnight_and_says_so(
    qtbot, tmp_path, monkeypatch, caplog, broken: str
) -> None:
    """INV-10. Dies on saying it in the log only, and on saving the fallback:
    a file that comes back is used at the next start."""
    from lwsm.theme import DEFAULT_THEME, THEMES

    config, theme = _config_with_theme(monkeypatch, tmp_path, "config", harbour())
    stored = config / "themes" / theme.file_name
    reason = ""
    if broken == "deleted":
        stored.unlink()
    elif broken == "truncated":
        stored.write_bytes(stored.read_bytes()[:40])
        reason = "typing mistake"
    else:
        write_json(stored, harbour(name="Another"))
        reason = "use Import a theme"
    before = (config / "settings.json").read_bytes()

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert window._theme is THEMES[DEFAULT_THEME]
        # One message, holding the reason its own file was refused for.
        said = [r.getMessage() for r in caplog.records if "themes: " in r.getMessage()]
        assert len(said) == 1, said
        assert message_of(window) == said[0].removeprefix("themes: ")
        assert "theme you chose could not be used, so Midnight is shown" in said[0]
        assert reason in said[0]
        assert said[0].endswith(
            "Choose another under Settings > Theme, or import it again."
        )
    finally:
        controller.stop()
    assert (config / "settings.json").read_bytes() == before


@pytest.mark.gui
def test_a_theme_file_that_is_not_used_is_named_at_start(
    qtbot, tmp_path, monkeypatch, caplog
) -> None:
    """§ 4.10, for a file other than the chosen one's: said, and nothing else."""
    from lwsm.themefile import MAX_STORED_THEMES

    config, theme = _config_with_theme(monkeypatch, tmp_path, "config", harbour())
    (config / "themes" / "a-broken.json").write_text("{", encoding="utf-8")
    for number in range(MAX_STORED_THEMES):
        (config / "themes" / f"zz{number}.json").write_text("{", encoding="utf-8")

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert window.theme_id() == theme.theme_id
        assert "“a-broken.json” is not used" in message_of(window)
        assert (
            "There are 22 theme files, and the app reads only 20. Remove some "
            "under Settings > Theme > Remove a theme"
        ) in caplog.text
    finally:
        controller.stop()


@pytest.mark.gui
def test_no_home_folder_means_no_import(qtbot, tmp_path, monkeypatch) -> None:
    """§ 4.7: nowhere to keep a theme, so neither Import nor Remove."""
    from lwsm import themefile
    from lwsm.registry import RegistryError

    def nowhere() -> Path:
        raise RegistryError("no home directory")

    monkeypatch.setattr(themefile, "default_themes_path", nowhere)

    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        assert window._import_theme_action is None
        assert window._remove_theme_menu is None
        with pytest.raises(ConfigFileError):
            window.add_theme(theme_of(harbour()))
    finally:
        controller.stop()


def _project_list(tmp_path: Path, name: str, projects: list[dict]) -> Path:
    path = tmp_path / name
    path.write_text(
        json.dumps({"schema_version": 1, "projects": projects}), encoding="utf-8"
    )
    return path


def _exported_profile(qtbot, tmp_path, monkeypatch) -> Path:
    """A profile exported on a computer whose theme is an imported one."""
    _config_with_theme(monkeypatch, tmp_path, "from", harbour())
    profile = tmp_path / "profile.json"
    window, controller = build_window(
        _project_list(tmp_path, "from.json", [{"path": "/srv/a", "name": "from-a"}])
    )
    qtbot.addWidget(window)
    window._choose_profile_to_save = lambda: str(profile)
    try:
        window._export_action.trigger()
    finally:
        controller.stop()
    return profile


def _import_profile_into(qtbot, tmp_path, monkeypatch, profile: Path, answer: bool):
    """A second computer importing `profile` through its own menu entry, with
    `answer` to the question about preferences. Graphite is chosen before."""
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "to"))
    window, controller = build_window(
        _project_list(tmp_path, "to.json", [{"path": "/srv/a", "name": "to-a"}])
    )
    qtbot.addWidget(window)
    window._choose_profile_to_open = lambda: str(profile)
    window._confirm_profile_preferences = lambda _extras: answer
    try:
        window.set_theme("graphite")
        window._import_action.trigger()
        qtbot.waitUntil(lambda: "Preferences" in message_of(window), timeout=3000)
    finally:
        controller.stop()
    assert [record.name for record in controller.records()] == ["from-a"]
    return window


@pytest.mark.gui
@pytest.mark.parametrize("answer", [True, False])
def test_a_profile_takes_its_theme_to_another_computer_on_yes(
    qtbot, tmp_path, monkeypatch, answer: bool
) -> None:
    """INV-13. Dies on applying the preferences before the theme is kept, and on
    keeping the theme whatever the answer."""
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings
    from lwsm.theme import THEMES, imported_theme

    profile = _exported_profile(qtbot, tmp_path, monkeypatch)
    theme = theme_of(harbour())
    themes = tmp_path / "to" / "localwebservermanager" / "themes"

    window = _import_profile_into(qtbot, tmp_path, monkeypatch, profile, answer)

    stored = load_settings(default_settings_path()).settings
    if answer:
        assert "Preferences loaded." in message_of(window)
        assert window._theme == imported_theme(theme)
        assert window._theme_actions[theme.theme_id].isChecked()
        assert stored.theme == theme.theme_id
        assert (themes / theme.file_name).exists()
    else:
        assert "Preferences not changed." in message_of(window)
        assert window._theme is THEMES["graphite"]
        assert stored.theme == "graphite"
        assert not themes.exists()


@pytest.mark.gui
def test_a_profile_theme_with_a_built_in_name_changes_no_theme(
    qtbot, tmp_path, monkeypatch
) -> None:
    """INV-13: only a hand edit makes one. The rest of the profile still loads,
    and the message says why the theme did not."""
    from lwsm.settings import default_settings_path
    from lwsm.settings import load as load_settings

    profile = _exported_profile(qtbot, tmp_path, monkeypatch)
    document = json.loads(profile.read_text(encoding="utf-8"))
    document["imported_theme"] = harbour(name="Midnight")
    document["preferences"] |= {
        "theme": theme_of(harbour(name="Midnight")).theme_id,
        "text_scale": 125,
    }
    write_json(profile, document)

    window = _import_profile_into(qtbot, tmp_path, monkeypatch, profile, True)

    assert "theme could not be stored" in message_of(window)
    assert "“Midnight” is the name of a theme that comes" in message_of(window)
    assert window.theme_id() == "graphite"
    stored = load_settings(default_settings_path()).settings
    assert (stored.theme, stored.text_scale) == ("graphite", 125)
    assert not (tmp_path / "to" / "localwebservermanager" / "themes").exists()


@pytest.mark.gui
def test_ok_leaves_a_hand_edited_scan_roots_file_alone_unless_the_list_changed(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1637: every OK wrote the list the app loaded at start over the file,
    so a folder or comment added by hand while it ran was erased."""
    from lwsm.scanroots import default_scan_roots, scan_roots_path
    from lwsm.settingsdialog import SettingsDialog

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = scan_roots_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text("/srv/one\n", encoding="utf-8")
    chosen: list[Path] = []
    real = SettingsDialog.values

    def values(self):
        roots, *numbers = real(self)
        return (tuple(chosen) or roots, *numbers)

    monkeypatch.setattr(SettingsDialog, "values", values)
    monkeypatch.setattr(
        SettingsDialog, "exec", lambda self: SettingsDialog.DialogCode.Accepted
    )
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        edited = "/srv/one\n# the work drive\n~/two\n"
        path.write_text(edited, encoding="utf-8")

        window._open_settings()
        assert path.read_text(encoding="utf-8") == edited

        # Not saved the first time, so asked again it is written, though the
        # list no longer differs from the one in force.
        chosen.append(Path("/srv/three"))
        path.unlink()
        path.mkdir()
        window._open_settings()
        assert "scan-roots" in message_of(window)
        path.rmdir()
        window._open_settings()
        assert default_scan_roots() == (Path("/srv/three"),)
    finally:
        controller.stop()


def _accept_roots(monkeypatch, change: Callable[[tuple[Path, ...]], object]) -> None:
    """Preferences answers OK, its folder list passed through `change`."""
    from lwsm.settingsdialog import SettingsDialog

    real = SettingsDialog.values

    def values(self):
        roots, *numbers = real(self)
        return (change(roots), *numbers)

    monkeypatch.setattr(SettingsDialog, "values", values)
    monkeypatch.setattr(
        SettingsDialog, "exec", lambda self: SettingsDialog.DialogCode.Accepted
    )


def _answer_preferences(monkeypatch, change: Callable[[Any], object]) -> None:
    """Preferences answers OK, once `change` has worked its controls."""
    from lwsm.settingsdialog import SettingsDialog

    def exec_(self):
        change(self)
        return SettingsDialog.DialogCode.Accepted

    monkeypatch.setattr(SettingsDialog, "exec", exec_)


def _settings_file(tmp_path: Path, monkeypatch, **values: object) -> Path:
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = default_settings_path()
    path.parent.mkdir(parents=True, mode=0o700)
    write_json(path, {"schema_version": 1, **values})
    return path


@pytest.mark.gui
def test_ok_saves_only_the_settings_the_user_changed(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1670: OK wrote every value the app held over the file, so a setting
    edited by hand while it ran was lost, and a marker lost its spaces."""
    path = _settings_file(tmp_path, monkeypatch, error_markers=[" FAIL"])
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        edited = {
            "schema_version": 1,
            "error_markers": [" FAIL"],
            "log_max_mib": 77,
            "single_key_shortcuts": False,
        }
        write_json(path, edited)
        _answer_preferences(monkeypatch, lambda dialog: dialog._poll.setValue(3000))

        window._open_settings()
    finally:
        controller.stop()

    assert controller.poll_interval_ms == 3000
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert {key: stored[key] for key in edited} == edited
    assert stored["poll_interval_ms"] == 3000


@pytest.mark.gui
def test_an_import_that_lands_while_preferences_is_open_is_kept(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1670: OK put the values Preferences had opened with back over the ones
    the user had just said yes to, and took the imported folder off the list."""
    from lwsm.profile import ProfileExtras
    from lwsm.scanroots import default_scan_roots

    path = _settings_file(tmp_path, monkeypatch)
    (tmp_path / "config/localwebservermanager/scan-roots").write_text(
        "/srv/one\n/srv/two\n", encoding="utf-8"
    )
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)

    def meanwhile(dialog) -> None:
        imported = {"poll_interval_ms": 4000, "log_max_mib": 77}
        window._apply_profile_extras(
            ProfileExtras(imported, (Path("/srv/imported"),), ()),
            True,
            {"/srv/imported": ("/srv/imported", True)},
        )
        dialog._log.setValue(33)
        dialog._roots.takeItem(0)
        dialog._roots.addItem("/srv/mine")

    _answer_preferences(monkeypatch, meanwhile)
    try:
        window._open_settings()
    finally:
        controller.stop()

    assert controller.poll_interval_ms == 4000
    stored = json.loads(path.read_text(encoding="utf-8"))
    assert (stored["poll_interval_ms"], stored["log_max_mib"]) == (4000, 33)
    folders = (Path("/srv/two"), Path("/srv/mine"), Path("/srv/imported"))
    assert window.scan_roots() == folders
    assert default_scan_roots() == folders


@pytest.mark.gui
def test_a_setting_that_could_not_be_saved_is_tried_again(
    qtbot, tmp_path, monkeypatch
) -> None:
    """It is in use, so Preferences opens on it and OK sees no change."""
    path = _settings_file(tmp_path, monkeypatch)
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        path.write_text("{,}", encoding="utf-8")
        _answer_preferences(monkeypatch, lambda dialog: dialog._poll.setValue(3000))
        window._open_settings()
        assert "could not be saved" in message_of(window)

        write_json(path, {"schema_version": 1, "log_max_mib": 77})
        _answer_preferences(monkeypatch, lambda _dialog: None)
        window._open_settings()
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert (stored["poll_interval_ms"], stored["log_max_mib"]) == (3000, 77)

        # Saved, so a later edit by hand is left alone again.
        write_json(path, {"schema_version": 1, "poll_interval_ms": 5000})
        window._open_settings()
        stored = json.loads(path.read_text(encoding="utf-8"))
        assert stored["poll_interval_ms"] == 5000
    finally:
        controller.stop()


@pytest.mark.gui
def test_a_first_run_folder_that_could_not_be_saved_is_tried_again(
    qtbot, tmp_path, monkeypatch
) -> None:
    """LWSM-1637: Preferences' OK saw a list no different from the one in use,
    so the folder was never written and the next start asked again."""
    from lwsm.configfile import ConfigFileError
    from lwsm.scanroots import default_scan_roots

    projects = tmp_path / "work"
    projects.mkdir()

    def refused(*_args, **_kwargs) -> None:
        raise ConfigFileError("the folder is read-only")

    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    _accept_roots(monkeypatch, lambda roots: roots)
    try:
        with monkeypatch.context() as broken:
            broken.setattr(scanroots, "save_scan_roots", refused)
            entry.start_first_run(
                window, choose_directory=lambda _window: str(projects)
            )
            qtbot.waitUntil(lambda: not window._rescan_in_flight, timeout=10000)

        window._open_settings()

        assert default_scan_roots() == (projects,)
    finally:
        controller.stop()
        window.shutdown()


@pytest.mark.gui
@pytest.mark.parametrize(
    ("by_hand", "kept", "said"),
    [
        ("/srv/one\n/srv/two\n/srv/hand\n", ("two", "new", "hand"), "/srv/hand"),
        ("/srv/one\n", ("new",), "/srv/two"),
        ("/srv/one\n/srv/two\n/srv/new\n", ("two", "new"), ""),
        ("/srv/one\n/srv/two\n", ("two", "new"), ""),
        (None, ("two", "new"), ""),
    ],
    ids=["added", "removed", "both added it", "untouched", "no file"],
)
def test_a_changed_folder_list_keeps_what_was_edited_by_hand(
    qtbot, tmp_path, monkeypatch, by_hand, kept, said
) -> None:
    """LWSM-1637: the window's list was written over the file, so a folder
    added to it by hand while the app ran was gone."""
    from lwsm.scanroots import default_scan_roots, scan_roots_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = scan_roots_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text("/srv/one\n/srv/two\n", encoding="utf-8")
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    # The user takes /srv/one off and adds /srv/new; then, the second time, last.
    edits = [lambda roots: (*roots[1:], Path("/srv/new"))]
    _accept_roots(monkeypatch, lambda roots: edits[-1](roots))
    try:
        if by_hand is None:
            path.unlink()
        else:
            path.write_text(by_hand, encoding="utf-8")

        window._open_settings()

        expected = tuple(Path("/srv") / name for name in kept)
        assert default_scan_roots() == expected
        assert window.scan_roots() == expected
        assert said in message_of(window)
        assert ("by hand" in message_of(window)) is bool(said)

        # What was written is now what the file is compared with, so the first
        # folder, taken off now, is not one somebody added by hand.
        edits.append(lambda roots: (*expected[1:], Path("/srv/last")))
        window.set_status_message("before")
        window._open_settings()
        assert default_scan_roots() == (*expected[1:], Path("/srv/last"))
        assert message_of(window) == "before"
    finally:
        controller.stop()


@pytest.mark.gui
@pytest.mark.parametrize("by_hand", ["/srv/one\n/srv/hand\n", ""], ids=["add", "off"])
def test_a_later_choice_wins_over_a_hand_edit_already_taken_in(
    qtbot, tmp_path, monkeypatch, by_hand
) -> None:
    """The save that took it in failed, so the same edit was found again, and
    undid what the user chose since."""
    from lwsm.configfile import ConfigFileError
    from lwsm.scanroots import default_scan_roots, scan_roots_path

    def refused(*_args, **_kwargs) -> None:
        raise ConfigFileError("the folder is read-only")

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = scan_roots_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text("/srv/one\n/srv/two\n", encoding="utf-8")
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    edits = [lambda roots: (*roots, Path("/srv/new"))]
    _accept_roots(monkeypatch, lambda roots: edits[-1](roots))
    try:
        path.write_text(by_hand or "/srv/one\n", encoding="utf-8")
        with monkeypatch.context() as broken:
            broken.setattr(scanroots, "save_scan_roots", refused)
            window._open_settings()
        assert (Path("/srv/hand") in window.scan_roots()) is bool(by_hand)
        assert Path("/srv/two") not in window.scan_roots()

        chosen = (Path("/srv/two"), Path("/srv/last"))
        edits.append(lambda _roots: chosen)
        window.set_status_message("before")
        window._open_settings()

        assert default_scan_roots() == window.scan_roots() == chosen
        assert message_of(window) == "before"
    finally:
        controller.stop()


def test_a_folder_written_twice_by_hand_is_listed_once(tmp_path) -> None:
    config = tmp_path / "scan-roots"
    config.write_text("/srv/one\n/srv/two\n/srv/one\n", encoding="utf-8")
    once = (Path("/srv/one"), Path("/srv/two"))

    assert scanroots.default_scan_roots(config) == once
    assert scanroots.with_hand_edit((), (), config).roots == once


@pytest.mark.gui
def test_a_file_that_names_no_folder_is_not_a_hand_edit(
    qtbot, tmp_path, monkeypatch
) -> None:
    """It means the usual folder, the one the list opened with."""
    from lwsm.scanroots import default_scan_roots, scan_root_fallback, scan_roots_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    path = scan_roots_path()
    path.parent.mkdir(parents=True, mode=0o700)
    path.write_text("# nothing yet\n", encoding="utf-8")
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    _accept_roots(monkeypatch, lambda roots: (*roots, Path("/srv/new")))
    try:
        window._open_settings()

        assert default_scan_roots() == (*scan_root_fallback(), Path("/srv/new"))
        assert "by hand" not in message_of(window)
    finally:
        controller.stop()


# --- LWSM-1478: what the window says at start and after Preferences ------------


@pytest.mark.gui
def test_the_restored_backup_is_said_translated_and_logged_in_english(
    qtbot, tmp_path, caplog
) -> None:
    projects = _damaged_with_backup(tmp_path)

    with marked(), caplog.at_level(logging.WARNING):
        window, controller = build_window(projects, ask_restore=lambda _saved_at: True)
        qtbot.addWidget(window)
        controller.stop()

        assert message_of(window) == (
            "«the project list could not be read, so its backup was restored; the "
            "file that could not be read was kept beside it»"
        )
    said = [record.getMessage() for record in caplog.records]
    assert (
        "project list: the project list could not be read, so its backup was "
        "restored; the file that could not be read was kept beside it"
    ) in said


@pytest.mark.gui
def test_why_the_list_or_its_backup_could_not_be_read_is_said_translated(
    qtbot, tmp_path, monkeypatch
) -> None:
    from lwsm import registry

    projects = _damaged_with_backup(tmp_path)

    def refuse(what: str) -> Callable[[Path], None]:
        def refused(_path: Path) -> None:
            raise registry.RegistryError(Message("%1 is damaged", what))

        return refused

    monkeypatch.setattr(registry, "load_projects", refuse("the list"))
    monkeypatch.setattr(registry, "restore_backup", refuse("the backup"))

    with marked():
        for agrees, what in ((True, "the backup"), (False, "the list")):
            window, controller = build_window(
                projects, ask_restore=lambda _at, yes=agrees: yes
            )
            qtbot.addWidget(window)
            controller.stop()
            assert message_of(window) == f"«{what} is damaged»"


@pytest.mark.gui
def test_what_applying_a_profile_did_is_said_translated(
    qtbot, tmp_path, monkeypatch, caplog
) -> None:
    """Every part of the sentence, with the settings file refusing the save."""
    from lwsm import profile
    from lwsm.profile import ProfileExtras
    from lwsm.settings import default_settings_path

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(profile, "MAX_PROFILE_SCAN_ROOTS", 2)
    write_json(default_settings_path(), {"schema_version": 1, "text_scale": "150"})
    asleep, gone = tmp_path / "asleep", tmp_path / "gone"
    there = [tmp_path / name for name in ("one", "two", "three", "four")]
    for folder in there:
        folder.mkdir()
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    window.set_scan_roots((there[0],))
    extras = ProfileExtras({"poll_interval_ms": 3000}, (asleep, gone, *there), ())
    try:
        with marked(None, "Core", "Startup"):
            said = window._apply_profile_extras(
                extras, True, folders_on_disk((gone, *there))
            )
    finally:
        controller.stop()

    assert "«Preferences loaded.»" in said
    assert f"«Not added, missing here or unusable: '{gone}'.»" in said
    assert f"«Not added, did not answer in time: '{asleep}'.»" in said
    assert "«Not added, past the limit of 2 scan folders: " in said
    assert "«Settings could not be saved: «refusing to overwrite the" in said
    # LWSM-1640 (review 01.2): in English, in the app log too.
    assert "a preference was not saved: refusing to overwrite the" in caplog.text
    assert unmarked(said).startswith("Preferences loaded. Scan folders added: ")


@pytest.mark.parametrize("count", [1, 2])
@pytest.mark.gui
def test_the_added_folders_are_counted_in_one_sentence(
    qtbot, tmp_path, monkeypatch, count: int
) -> None:
    """One wording for every count: some languages have more plurals than two."""
    from lwsm.profile import ProfileExtras

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    new = [tmp_path / f"new{number}" for number in range(count)]
    for folder in new:
        folder.mkdir()
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    try:
        with marked(None, "Startup"):
            said = window._apply_profile_extras(
                ProfileExtras(None, tuple(new), ()), False, folders_on_disk(new)
            )
    finally:
        controller.stop()

    assert said == f"«Scan folders added: {count}.»"


@pytest.mark.gui
def test_why_the_first_folder_was_not_remembered_is_said_translated(
    qtbot, tmp_path, monkeypatch
) -> None:
    chosen = tmp_path / "work"
    chosen.mkdir()
    window, controller = first_run_window(qtbot, tmp_path, monkeypatch)
    window.set_scan_roots((tmp_path / "nowhere",))

    def refuse() -> None:
        raise ConfigFileError(Message("%1 is full", "the disk"))

    monkeypatch.setattr(window, "save_scan_roots", refuse)
    notes: list[str] = []
    monkeypatch.setattr(window, "start_rescan", notes.append)
    try:
        with marked():
            entry.start_first_run(window, lambda _window: str(chosen))
    finally:
        controller.stop()

    assert notes[0].endswith("«the disk is full»")


def test_why_a_theme_file_is_not_used_is_said_translated() -> None:
    from types import SimpleNamespace

    def refused(name: str) -> SimpleNamespace:
        return SimpleNamespace(file_name=name, reason=Message("%1 has no name", name))

    store = SimpleNamespace(
        refused=[refused("imported-a.json"), refused("b.json")],
        not_read=[],
        unread=None,
        themes={},
    )

    with marked():
        chosen, other = entry._theme_notices(store, "imported-a")

        assert "«imported-a.json has no name»" in shown(chosen)
        assert "«b.json has no name»" in shown(other)
    for logged in (chosen, other):
        assert "«" not in logged, "the log gets English"


def test_a_themes_folder_that_cannot_be_read_is_told_at_the_start(
    tmp_path: Path,
) -> None:
    """LWSM-1640 (review 13.3). Its themes were gone from the list, and only the app
    log said why."""
    from lwsm.theme import DEFAULT_THEME
    from lwsm.themefile import ThemeStore

    not_a_folder = tmp_path / "themes"
    not_a_folder.write_text("", encoding="utf-8")

    with marked():
        (notice,) = entry._theme_notices(ThemeStore(not_a_folder), DEFAULT_THEME)
        assert shown(notice).startswith("«The folder of your own themes, ")
    assert notice == (
        f"The folder of your own themes, {not_a_folder}, could not be read, so they "
        "are not in the list: Not a directory"
    )
    assert entry._theme_notices(ThemeStore(tmp_path / "none"), DEFAULT_THEME) == []


@pytest.mark.gui
def test_why_a_profile_s_parts_were_not_kept_is_said_translated(
    qtbot, tmp_path, monkeypatch
) -> None:
    from types import SimpleNamespace

    from lwsm import scanroots
    from lwsm.configfile import ConfigFileNotDurable
    from lwsm.profile import ProfileExtras

    def refuse(*_args, **_kwargs) -> None:
        raise ConfigFileNotDurable(Message("%1 is full", "the disk"))

    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "config"))
    monkeypatch.setattr(scanroots, "save_scan_roots", refuse)
    new = tmp_path / "new"
    new.mkdir()
    window, controller = build_window(tmp_path / "projects.json")
    qtbot.addWidget(window)
    monkeypatch.setattr(window, "add_theme", refuse)
    extras = ProfileExtras({}, (new,), (), theme=SimpleNamespace(theme_id="x"))
    try:
        with marked():
            said = window._apply_profile_extras(extras, True, folders_on_disk((new,)))
    finally:
        controller.stop()

    assert "so yours was not changed: «the disk is full»" in said, said
    assert "may not survive a crash: «the disk is full»" in said, said
