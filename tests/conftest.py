"""Shared test setup.

`scripts/local-ci.sh` exports QT_QPA_PLATFORM=offscreen, but a bare `pytest`
does not — and a widget test that opens a real window on a developer's desktop
is the shape `docs/standards/testing-overrides.md § T6` forbids. So set it here when it
is unset, and leave an explicit choice alone.

`XDG_CONFIG_HOME` is pinned for the same reason and is stricter — unset, not
merely defaulted. Since LWSM-1031 `build_window` reads `settings.json`, so a
test that calls it would otherwise pick up the DEVELOPER'S OWN theme: three
tests in `test_mainwindow.py` call it with only `projects_path` pinned, and
they would pass or fail depending on which palette the author last chose in
the real app. `§ T1` calls that an injected seam's whole purpose; here the
seam is an environment variable, so it is pinned here rather than in each
test. A test that sets it itself still wins — `monkeypatch` is applied after
this fixture and undone before the next.

`XDG_SESSION_TYPE` is pinned for exactly that reason, and it was the third
variable to earn it (LWSM-1033). `placement.py` branches on it: a Wayland
session asks KWin to place the window and cannot read its own position back,
while every other session moves the window itself. This machine RUNS Wayland
and the CI runner has the variable unset, so an unpinned test asserting either
branch passes on one and fails on the other — the same two-machines-one-gate
split `CLAUDE.md` records for shellcheck versions and for the 24x24 target
floor. Pinned to `x11`, so the default is the branch that needs no compositor;
a test that wants the Wayland branch sets it itself.

`XDG_DATA_HOME` and `XDG_DATA_DIRS` are the fourth and fifth, and they are the
same argument a third time (LWSM-1187). `browsers.installed()` reads every
`.desktop` file those two name, and `MainWindow` calls it once per window. So
an unpinned test would build its dropdown from whichever browsers the author
happens to have installed — 3 on this machine, an unknown number on the runner
— and would also walk 381 files per window for an answer it does not use.
Pointed at an empty directory, so the default is a machine with no browsers and
every window gets the default ("Auto") entry alone. A test that wants browsers
injects them through `MainWindow`'s `list_browsers` seam, which is what `§ T1`
asks for.

`XDG_RUNTIME_DIR` is the sixth (LWSM-1065). `main()` claims the single-instance
socket there, so unpinned, a test calling `main()` while the developer has the
real app open would find it, ask it to come to the front, and return early —
and a test run would leave its own socket where the real app looks.

`XDG_STATE_HOME`, `XDG_CONFIG_DIRS` and `XDG_CURRENT_DESKTOP` complete the set:
every `XDG_*` variable `src/` reads is pinned here (LWSM-1330).

`DBUS_SESSION_BUS_ADDRESS` names a bus that is not there (LWSM-1710). A window
that follows the system's theme asks the desktop's settings portal through
`dbus-send`, and one under Wayland asks whether KWin runs, each for up to three
seconds. `XDG_ACTIVATION_TOKEN` is dropped: `main()` takes it out of the
environment, so a run started from a launcher read as a test that left it changed.
"""

from __future__ import annotations

import contextlib
import faulthandler
import gc
import glob
import os
import sys
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import psutil
import pytest

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# As the app does (`maincollect`): a collection on a pool thread, or on xdist's
# own, can deadlock against the test's Qt calls (LWSM-1580). Each teardown
# collects what is due instead.
gc.disable()


# How long a child the test already told to stop gets to finish going before it
# counts as left behind. A killed server is reaped a moment after the kill.
CHILD_EXIT_GRACE_SECONDS = 1.0


def _running(child: psutil.Process) -> bool:
    """Still running, and not a zombie waiting for its parent to collect it."""
    try:
        return child.status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


# pytest rewrites it at every phase of every test, so it is never a leak.
_PYTEST_OWNED_ENVIRON = frozenset({"PYTEST_CURRENT_TEST"})

_SHARED_STATE = pytest.StashKey[tuple[str, dict[str, str], set[int]]]()


def _environ() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k not in _PYTEST_OWNED_ENVIRON}


def _child_pids() -> set[int]:
    """This process's DIRECT children, read from `/proc`.

    Not `psutil.Process().children()`: that scans every process on the
    machine, 13 ms each with ~3400 running, which is a minute over a run at
    two calls per test (measured 2026-10-08). The kernel's own list costs
    0.07 ms. Direct children only: a grandchild whose parent died is no longer
    ours, and `_no_orphans_outlive_the_run` finds it by cwd. Where the kernel
    lacks the file (CONFIG_PROC_CHILDREN), psutil answers instead.
    """
    files = glob.glob(f"/proc/{os.getpid()}/task/*/children")
    if not files:
        return {child.pid for child in psutil.Process().children()}
    pids: set[int] = set()
    for name in files:
        with contextlib.suppress(OSError):  # a thread ended since the glob
            pids.update(int(pid) for pid in Path(name).read_text().split())
    return pids


# Longer than any test here needs, shorter than a hang anyone waits out.
TEST_DEADLINE_SECONDS = 180

_DEADLINE_DUMP = pytest.StashKey[object]()


def _deadline_dir(config) -> Path:
    return config.rootpath / ".pytest_cache" / "lwsm-deadline"


@pytest.hookimpl(wrapper=True)
def pytest_runtest_protocol(item, nextitem):
    """End a test that runs past `TEST_DEADLINE_SECONDS` (LWSM-1580).

    The suite deadlocked twice, freezing the pre-push gate for up to 80
    minutes with no test named. Past the deadline `faulthandler` writes every
    thread's stack to this process's file in `_deadline_dir` and exits, so
    xdist reports the worker crashed while running this test, and the
    summary prints the stacks. A file, because pytest has already redirected
    fd 2 when this module loads. Standard library only: the `pytest-timeout`
    plugin would add a pin for the same effect.
    """
    config = item.config
    if _DEADLINE_DUMP not in config.stash:
        folder = _deadline_dir(config)
        folder.mkdir(parents=True, exist_ok=True)
        dump = open(folder / f"{os.getpid()}.txt", "w")
        config.stash[_DEADLINE_DUMP] = dump
        config.add_cleanup(dump.close)
    faulthandler.dump_traceback_later(
        TEST_DEADLINE_SECONDS, exit=True, file=config.stash[_DEADLINE_DUMP]
    )
    try:
        return (yield)
    finally:
        faulthandler.cancel_dump_traceback_later()


def pytest_sessionstart(session):
    """Clear the last run's deadline dumps; the controller's job alone."""
    if not hasattr(session.config, "workerinput"):
        for old in _deadline_dir(session.config).glob("*.txt"):
            old.unlink(missing_ok=True)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_setup(item):
    """Snapshot the shared state before ANY fixture of this test is set up."""
    item.stash[_SHARED_STATE] = (os.getcwd(), _environ(), _child_pids())
    return (yield)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_teardown(item, nextitem):
    """Fail the test that left the process's shared state dirty (LWSM-1374).

    Shared testing.md § 7: where tests share a process, each asserts at
    teardown that it left that state clean, so the test that dirtied it fails
    rather than a later one. `pytest-randomly` shuffles the order on every
    run, so a later victim would be a different test each time.

    Three things every test here shares and no fixture restores:

    - **the working directory** — a stray `os.chdir` moves every relative path;
    - **`os.environ`**, written directly rather than through `monkeypatch`;
    - **child processes** still running, which a later test's port or process
      count then trips over. `_no_orphans_outlive_the_run` catches the same
      leak once per run; this names the test.

    A hook around setup and teardown rather than an autouse fixture: a fixture
    cannot be ordered after `monkeypatch`'s undo, so it reported every
    `monkeypatch.setenv` as a leak (measured while building this). Runs after
    every fixture is torn down. A strayed child is killed as well as reported,
    so one leak fails one test.
    """
    from lwsm.maincollect import collect_due

    result = yield
    collect_due()
    if _SHARED_STATE in item.stash:
        _assert_left_clean(*item.stash[_SHARED_STATE])
    return result


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    """Name the shuffle's seed after every run, `-q` included (LWSM-1399).

    pytest-randomly prints it in the header, which `-q` drops, and the gate
    runs `-q`: the first order-dependent CI failure could not be replayed.
    Then any deadline dump a worker left (LWSM-1580).
    """
    seed = getattr(config.option, "randomly_seed", None)
    if isinstance(seed, int):
        terminalreporter.write_line(
            f"test order shuffled with --randomly-seed={seed}; "
            "pass that to replay this order"
        )
    if not hasattr(config, "workerinput"):
        for dump in sorted(_deadline_dir(config).glob("*.txt")):
            text = dump.read_text(errors="replace").strip()
            if text:
                terminalreporter.write_line(
                    f"a test passed the {TEST_DEADLINE_SECONDS} s deadline "
                    f"(LWSM-1580); every thread's stack:\n{text}"
                )


def _assert_left_clean(cwd: str, environ: dict[str, str], children_before: set[int]):
    problems = []
    if os.getcwd() != cwd:
        problems.append(f"working directory moved to {os.getcwd()}")
        os.chdir(cwd)
    now = _environ()
    if now != environ:
        changed = sorted(
            key
            for key in environ.keys() | now.keys()
            if environ.get(key) != now.get(key)
        )
        problems.append(f"environment variables changed: {', '.join(changed)}")
        for key in changed:
            if key in environ:
                os.environ[key] = environ[key]
            else:
                os.environ.pop(key, None)
    new = []
    for pid in _child_pids() - children_before:
        with contextlib.suppress(psutil.Error):  # exited since the listing
            new.append(psutil.Process(pid))
    # Polled rather than `psutil.wait_procs`, which REAPS a finished child and
    # so takes its exit status from the `Popen` that owns it. A zombie has
    # exited; whoever started it collects it.
    deadline = time.monotonic() + CHILD_EXIT_GRACE_SECONDS
    alive = [child for child in new if _running(child)]
    while alive and time.monotonic() < deadline:
        time.sleep(0.05)
        alive = [child for child in alive if _running(child)]
    for child in alive:
        with contextlib.suppress(psutil.Error):
            problems.append(f"child process {child.pid} {child.cmdline()} running")
            child.kill()
    if problems:
        pytest.fail("test left shared state dirty: " + "; ".join(problems))


@pytest.fixture(autouse=True)
def _isolated_config_home(tmp_path_factory, monkeypatch):
    """Point XDG_CONFIG_HOME at a directory this test owns.

    A fresh one per test, so a test that WRITES a config cannot be seen by the
    next. Nothing is created here: the point is that the path exists nowhere
    until something makes it, which is what a first run looks like.
    """
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path_factory.mktemp("xdg-config")))
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    # Its companion since LWSM-1239: `on_wayland` reads this too, so an
    # unpinned one reintroduces the very split the paragraph above pins the
    # first against. This machine exports it and the runner does not, so a
    # test asserting either branch would pass on one and fail on the other.
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    empty = tmp_path_factory.mktemp("xdg-data")
    monkeypatch.setenv("XDG_DATA_HOME", str(empty))
    monkeypatch.setenv("XDG_DATA_DIRS", str(empty))
    # mktemp makes it 0700, which Qt requires of a runtime directory.
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path_factory.mktemp("xdg-rt")))
    # The rest of what `src/` reads (LWSM-1330). Unpinned, a run created
    # `localwebservermanager/` under the developer's real XDG_STATE_HOME
    # (measured with a sentinel), and `mimeapps_paths` read the host's
    # /etc/xdg and its desktop name.
    monkeypatch.setenv("XDG_STATE_HOME", str(tmp_path_factory.mktemp("xdg-state")))
    monkeypatch.setenv("XDG_CONFIG_DIRS", str(empty))
    monkeypatch.delenv("XDG_CURRENT_DESKTOP", raising=False)
    monkeypatch.delenv("XDG_ACTIVATION_TOKEN", raising=False)
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={empty / 'no-bus'}")


@pytest.fixture(autouse=True)
def _no_download(monkeypatch) -> Iterator[None]:
    """No test asks GitHub for a release: one did, on every run (LWSM-1712).

    The one place the app opens a connection (`test_layering.py`). Noted and
    failed at the end, because Qt swallows what a slot raises. A test may ask
    this machine, or replace `Download.start` itself.
    """
    from lwsm import update_fetch

    asked: list[str] = []
    start = update_fetch.Download.start

    def this_machine_only(download: update_fetch.Download) -> None:
        url = download._url
        if url.startswith("https://") and not url.startswith("https://127.0.0.1:"):
            asked.append(url)
        else:
            start(download)

    monkeypatch.setattr(update_fetch.Download, "start", this_machine_only)
    yield
    assert asked == [], "a test asked the network"


@pytest.fixture(autouse=True)
def _speaks_english(monkeypatch) -> None:
    """Offer none of the translations built beside the sources (LWSM-1710).

    `main()` speaks the system's language where one is there, and its translator
    outlives the test, so on a German machine every later sentence was German. A
    test of another language names a folder of its own.
    """
    from lwsm import language

    read = language.available

    def available(folder: Path = language.TRANSLATIONS_DIR) -> tuple[str, ...]:
        built_here = folder == language.TRANSLATIONS_DIR
        return (language.ENGLISH,) if built_here else read(folder)

    monkeypatch.setattr(language, "available", available)


@pytest.fixture(autouse=True)
def _pinned_umask() -> Iterator[None]:
    """Make every test's files with the same modes, whatever the login's umask.

    Under 002, which some systems give each login, a project folder and its
    files are group-writable, and the trust gate refuses them for that instead of
    for what the test is about (LWSM-1703).
    """
    before = os.umask(0o022)
    yield
    os.umask(before)


@pytest.fixture(autouse=True)
def reloads(monkeypatch) -> list[str]:
    """Replace `systemctl --user daemon-reload` for every test (LWSM-1028).

    A Start of a service-managed project writes its drop-in under the pinned
    XDG_CONFIG_HOME and then reloads the user's service manager. The write is
    already contained; the reload would reach the developer's REAL systemd, so
    it is a recorder here. A test asserting the reload reads this list.
    """
    from lwsm import service

    calls: list[str] = []

    def record(**_kwargs: object) -> service.UnitOutcome:
        calls.append("daemon-reload")
        return service.UnitOutcome(ok=True, verb="daemon-reload", unit="")

    monkeypatch.setattr(service, "reload_user_manager", record)
    # And the check after it that systemd read the drop-in (review-code
    # 2026-10-08 L05-L3), which would ask the same real manager.
    monkeypatch.setattr(service, "drop_in_seen", lambda unit, path: True)
    return calls


@pytest.fixture(autouse=True)
def _no_scopes(monkeypatch) -> None:
    """Launch every test's servers plainly, outside a systemd scope (LWSM-1420).

    In the app each server gets its own transient scope on the user's real
    manager. Here that would put a unit on the developer's systemd for every
    spawn in the suite, and make the suite's behaviour depend on whether the
    machine has a user manager at all — GitHub's runner may not. The scope is
    tested where it is the subject: `scope_prefix`'s own tests, and the
    desktop-unit test in `test_supervisor.py`, which runs its manager in a
    separate process this fixture does not reach.
    """
    from lwsm import supervisor

    monkeypatch.setattr(supervisor, "scope_prefix", lambda env: ())


# Programs that would reach past this machine, or change it, from a script under
# test. A test that needs an answer from one puts its own ahead of these.
SCRATCH_STAND_INS = (
    "curl",
    "docker",
    "gh",
    "gpg",
    "kbuildsycoca6",
    "podman",
    "quiet-machine",
    "ssh",
    "uv",
)


@pytest.fixture
def scratch_machine(tmp_path_factory, monkeypatch) -> Path:
    """Keep the scripts and the `git` a test runs off the user's own things.

    The home folder is empty and git reads no settings but a repository's own,
    so no signing key, no hook and no login of the user's is used. An inherited
    `GIT_DIR` is dropped, git may speak only to a path on disk, and each program
    in `SCRATCH_STAND_INS` fails instead of running (LWSM-1709). A test file that
    runs git or a project script takes this for every test, through its
    `pytestmark`. Returns the stand-ins' folder.
    """
    machine = tmp_path_factory.mktemp("machine")
    (machine / "home").mkdir()
    stand_ins = machine / "bin"
    stand_ins.mkdir()
    for name in SCRATCH_STAND_INS:
        stand_in = stand_ins / name
        stand_in.write_text(
            f"#!/bin/sh\necho 'test stand-in: {name} $*' >&2\nexit 97\n"
        )
        stand_in.chmod(0o755)
    for name in [name for name in os.environ if name.startswith("GIT_")]:
        monkeypatch.delenv(name)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    monkeypatch.setenv("HOME", str(machine / "home"))
    # Where the pre-push hook looks for the machine-wide one.
    monkeypatch.setenv("ANTS_GLOBAL_HOOKS", str(machine / "no-hooks"))
    monkeypatch.setenv("PATH", f"{stand_ins}{os.pathsep}{os.environ['PATH']}")
    return stand_ins


class _NoUsage:
    """A usage sampler that reads nothing and finds nothing."""

    def sample(self, roots):
        return {}


@pytest.fixture(autouse=True)
def _no_usage_sampling(monkeypatch) -> None:
    """Sample no real process's CPU and memory by default (LWSM-1556).

    The fakes name holder PIDs such as 4242, which on this machine may be any
    process at all, so the real sampler would put a stranger's figure on a
    row and make every poll differ. A test of the figure passes its own
    sampler to `ProjectController`; `test_usage.py` tests the real one.
    """
    from lwsm import controller

    monkeypatch.setattr(controller, "UsageSampler", _NoUsage)


@pytest.fixture(autouse=True)
def _no_placement_outlives_its_test() -> Iterator[None]:
    """Clear the KWin scripts a test placed with, as the app's quit does.

    Their cleanup is on a timer, seconds away, and would log into whichever
    test is running by then (LWSM-1654).
    """
    from lwsm import placement

    yield
    placement.drop_pending_scripts()


@pytest.fixture
def spoken(monkeypatch) -> list[str]:
    """Every announcement a screen reader is sent, in order (LWSM-1637).

    Patched on the class itself, so it hears whichever module raised it.
    """
    from PySide6.QtGui import QAccessible, QAccessibleAnnouncementEvent

    said: list[str] = []

    def update(event) -> None:
        if isinstance(event, QAccessibleAnnouncementEvent):
            said.append(event.message())

    monkeypatch.setattr(QAccessible, "updateAccessibility", update)
    return said


@pytest.fixture
def turn_wheel():
    """Turn the mouse wheel one notch down over a widget, as a user who scrolls
    a list with the pointer on it does (LWSM-1637).

    Through the window system: Qt offers a wheel event sent straight to a
    widget to that widget alone, never to the list behind it.
    """
    from PySide6.QtCore import QPoint
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QApplication

    def turn(widget) -> None:
        window = widget.window()
        at = widget.mapTo(window, widget.rect().center())
        QTest.wheelEvent(window.windowHandle(), at, QPoint(0, -120))
        QApplication.processEvents()

    return turn


@pytest.fixture
def asks_the_server() -> None:
    """Named by a test whose Open really asks its server (`_speaks_http`)."""


@pytest.fixture(autouse=True)
def _speaks_http(request, monkeypatch) -> None:
    """Every server is already known to speak http (LWSM-1632).

    Otherwise each Open in the suite would send a request to a port number that
    only a fake probe says is held, and that a real server on this machine may
    be using.
    """
    if "asks_the_server" in request.fixturenames:
        return
    from lwsm import controller

    monkeypatch.setattr(
        controller.ProjectController, "known_https", lambda self, path, port: False
    )


@pytest.fixture(scope="session")
def tls_certificate(tmp_path_factory) -> Path:
    from tls_server import make_certificate

    return make_certificate(tmp_path_factory.mktemp("tls"))


@pytest.fixture
def tls_server(tls_certificate, request):
    """A server that speaks only https; a parameter picks how it refuses http."""
    from tls_server import TlsServer

    server = TlsServer(tls_certificate, getattr(request, "param", "closed"))
    try:
        yield server
    finally:
        server.stop()


@pytest.fixture(scope="session", autouse=True)
def _reap_abandoned_pools():
    """Do not let the run end holding an abandoned pool (LWSM-1117).

    `~QThreadPool` joins its thread with **no timeout**, and that join happens
    after pytest has printed its report — so the cost is invisible to pytest's
    own number and shows up only as process wall time. Measured 2026-08-07:
    5.09 s reported against **7.67 s** wall, all 2.6 s of it here.

    2.6 s and not forever only because the fake probe that causes it carries a
    5 s timeout; against a probe that truly never returns the same shape hung
    the interpreter indefinitely. The entry point's escape is an `os._exit`,
    which a test process must never take — it would override pytest's exit code
    with this function's, which is exactly how LWSM-1100 produced a run
    truncated to 40 % and reported green. So the suite reaps instead.
    """
    yield
    from lwsm.controller import wait_for_abandoned_pools

    still_live = wait_for_abandoned_pools(5000)
    if still_live:  # pragma: no cover - a diagnosis, not a behaviour
        print(
            f"\n{still_live} abandoned probe pool(s) survived the run; "
            "the test that abandoned one did not release its fake probe.",
            file=sys.stderr,
        )


# The font every test measures in, on this machine and on CI alike (LWSM-1392).
# Unpinned, offscreen Qt takes fontconfig's default sans: Roboto here, DejaVu
# Sans on the ubuntu-24.04 runner. The lens test's row measured 558 px under one
# and 607 px under the other on 2026-10-07, so a width passed locally and failed
# in CI. DejaVu is the wider of the two, so it is the stricter one to hold.
TEST_FONT_FAMILY = "DejaVu Sans"


@pytest.fixture(scope="session", autouse=True)
def _pinned_test_font(qapp):
    """Create the application once, in `TEST_FONT_FAMILY`, before any test.

    Session-wide rather than per GUI test, so it cannot depend on which test
    happens to create the application first under a shuffled order. A missing
    font stops the run: fontconfig would substitute one silently, which is the
    very split this exists to close.
    """
    from PySide6.QtGui import QFont, QFontInfo

    font = QFont(qapp.font())
    font.setFamily(TEST_FONT_FAMILY)
    qapp.setFont(font)
    resolved = QFontInfo(qapp.font()).family()
    if resolved != TEST_FONT_FAMILY:
        pytest.exit(
            f"tests need the {TEST_FONT_FAMILY} font, but Qt resolved "
            f"{resolved!r}; install it (openSUSE: dejavu-fonts, Debian/Ubuntu: "
            "fonts-dejavu-core)",
            returncode=1,
        )


@pytest.fixture(autouse=True)
def _restore_application_appearance():
    """Undo per-test writes to the application's palette, font, language and
    layout direction.

    A `QApplication` is created once per session, so all outlive the window
    that set them:

    - `MainWindow` sets the application **palette** (LWSM-1118), so the one
      test that builds a dark theme would otherwise tint every later test —
      and since most assertions here compare colours *relatively*, that would
      surface somewhere unrelated rather than as an obvious failure.
    - The LWSM-1119 test sets the application **font**, which would leave every
      later render at double size and silently change every text metric the
      suite measures.
    - `main()` sets the number **locale** and the **layout direction** of the
      language it speaks (LWSM-1554), and both change how later windows draw.

    A no-op until a `QApplication` exists, which is the non-GUI tests.
    """
    from PySide6.QtCore import QLocale, Qt
    from PySide6.QtWidgets import QApplication

    from lwsm.message import read_right_to_left

    app = QApplication.instance()
    before = (app.palette(), app.font()) if app is not None else None
    numbers = QLocale()
    direction = QApplication.layoutDirection()
    yield
    if QLocale() != numbers:
        QLocale.setDefault(numbers)
    if QApplication.layoutDirection() != direction:
        QApplication.setLayoutDirection(direction)
    read_right_to_left(direction == Qt.LayoutDirection.RightToLeft)
    app = QApplication.instance()
    if app is not None and before is not None:
        app.setPalette(before[0])
        app.setFont(before[1])


@pytest.fixture
def dense_malformed_file(tmp_path: Path) -> Path:
    """A projects.json at `MAX_FILE_BYTES` holding as many rejectable elements
    as fit — the worst case LWSM-1115 bounds.

    The cheapest malformed element is a bare `1`, two bytes with its comma,
    yielding "not an object, skipped". Not contrived: nothing stops a user
    pointing the app at a JSON file that is not a project list at all.

    Shared rather than duplicated because two files assert against it from
    opposite ends — `test_registry.py` that the reason list is capped, and
    `test_mainwindow.py` that the cap actually reaches `build_window`, which is
    where the 8.7 s of no-window was spent.
    """
    from lwsm.registry import MAX_FILE_BYTES

    head, tail = '{"schema_version":1,"projects":[', "]}"
    count = (MAX_FILE_BYTES - len(head) - len(tail) + 1) // 2
    text = head + ",".join("1" for _ in range(count)) + tail
    while len(text.encode()) > MAX_FILE_BYTES:
        count -= 1
        text = head + ",".join("1" for _ in range(count)) + tail
    path = tmp_path / "projects.json"
    path.write_text(text, encoding="utf-8")
    return path


@pytest.fixture(scope="session", autouse=True)
def _no_orphans_outlive_the_run(tmp_path_factory):
    """Fail the run if a test left a process behind, and say which test.

    `CLAUDE.md` has asked a human to run this by hand since 2026-08-14 -- "the
    count before and after a full suite must be equal" -- and the answer was
    no for over a week (LWSM-1189). A check nobody runs is not a check.

    Matched by CWD under THIS run's own temporary directory, never by command
    line. A `pgrep sleep` cannot tell this project's orphan from another
    program's, and on a shared machine it will find both: matching the cwd
    makes every hit ours by construction, and it is also what makes a stray
    attributable to the test that leaked it, since the directory is named
    after it.

    Killed as well as reported. Leaving them running is the harm being
    guarded against, and the failure below is what stops the kill hiding it.
    """
    yield
    base = str(tmp_path_factory.getbasetemp())
    # Under the separator too: a parallel worker's base is `.../popen-gw1`,
    # and a bare prefix would claim worker 10's `.../popen-gw10` (LWSM-1329).
    within = base.rstrip(os.sep) + os.sep
    strays = []
    for proc in psutil.process_iter(["pid", "cmdline"]):
        try:
            cwd = proc.cwd()
        except (psutil.Error, OSError):
            # Gone between the listing and the question, or not ours to ask
            # about. Either way it is not evidence.
            continue
        if cwd != base and not cwd.startswith(within):
            continue
        strays.append(f"{proc.pid} {' '.join(proc.info['cmdline'] or [])} in {cwd}")
        with contextlib.suppress(psutil.Error, OSError):
            proc.kill()
    if strays:
        pytest.fail(
            "tests left "
            + str(len(strays))
            + " process(es) running:\n  "
            + "\n  ".join(strays)
        )


class DeadMount:
    """What `dead_mount` gives a test. `held` names each path the test's own
    thread asked the disk about, which would have held the app's."""

    path = "/mnt/dead-mount-of-a-test"

    def __init__(self) -> None:
        self.held: list[str] = []


@pytest.fixture
def dead_mount(monkeypatch):
    """A folder on a network share whose server is down: `realpath`, `stat`,
    `lstat` and `open` below it block until the test ends. On the test's own thread they
    fail at once instead and are recorded, so a missing time limit is a failed
    assertion and not a hang."""
    from lwsm import boundedpath

    mount = DeadMount()
    caller = threading.current_thread()
    release = threading.Event()

    inside = threading.local()

    def blocking(real, follows: bool = True):
        """`real`, blocked where its path leads to the dead mount, links
        followed; the last one too, unless the call does not follow it."""

        def call(path, *args, **kwargs):
            if getattr(inside, "looking", False) or not isinstance(path, str | Path):
                return real(path, *args, **kwargs)
            folder = os.path.dirname(os.fspath(path))
            inside.looking = True
            try:
                followed = follows and kwargs.get("follow_symlinks", True)
                leads_to = resolve(path if followed else folder)
            finally:
                inside.looking = False
            if not leads_to.startswith(mount.path):
                return real(path, *args, **kwargs)
            if threading.current_thread() is caller:
                mount.held.append(str(path))
            else:
                release.wait(timeout=30)
            raise TimeoutError(110, "the dead mount never answered", str(path))

        return call

    resolve = os.path.realpath
    monkeypatch.setattr(boundedpath, "_stuck", {})
    monkeypatch.setattr(boundedpath, "RESOLVE_SECONDS", 0.3)
    monkeypatch.setattr(boundedpath, "FILES_SECONDS", 0.3, raising=False)
    monkeypatch.setattr(os.path, "realpath", blocking(resolve))
    monkeypatch.setattr(os, "stat", blocking(os.stat))
    monkeypatch.setattr(os, "lstat", blocking(os.lstat, follows=False))
    monkeypatch.setattr(os, "open", blocking(os.open))
    yield mount
    release.set()


@pytest.fixture
def built() -> Iterator[list]:
    """The controllers a window test built, each stopped when the test ends."""
    controllers: list = []
    yield controllers
    for controller in controllers:
        controller.stop()


# The holder ordinary window tests mean by "a server is answering" when it is
# not our child: the project's own login service, which ADR-0003 calls `running
# (managed)`. Without it every such holder is a stranger, which ADR-0004 calls
# `port blocked` (LWSM-1011). Tests about another holder patch these themselves.
@pytest.fixture
def holders_are_the_projects_own_service(monkeypatch) -> None:
    from lwsm import controller

    monkeypatch.setattr(controller, "looks_like", lambda pid, project: True)
    monkeypatch.setattr(controller, "unit_for_pid", lambda pid: "project-own.service")
    monkeypatch.setattr(controller, "unit_belongs_to", lambda unit, project: True)
    # The holders' PIDs are made up; the process with that number here is not asked.
    monkeypatch.setattr(controller, "is_user_manager", lambda pid: False)
