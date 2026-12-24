"""`placement.py` — the arithmetic and the KWin call, with no window at all.

The module imports no Qt, so every test here runs without a display, a
`QApplication` or an event loop. That is the point of the split: what
ADR-0007 calls a security boundary is decided by `clamp_to_screens` and
`kwin_script`, and a boundary is worth testing on its own.

Whether the WINDOW ends up where it was asked to go is a different question and
is `test_mainwindow.py`'s — ADR-0007 requires that one to be behavioural, and
nothing here observes a window.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import stat
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from lwsm import placement
from lwsm.placement import (
    DBUS_TIMEOUT_S,
    Rect,
    centre_in,
    clamp_to_screens,
    drop_pending_scripts,
    kwin_on_bus,
    kwin_script,
    on_wayland,
    pair_or_none,
    place_window,
    placement_available,
    position_is_readable,
    run_kwin_script,
)

WAYLAND = {"XDG_SESSION_TYPE": "wayland"}
X11 = {"XDG_SESSION_TYPE": "x11"}
# A two-monitor desk, the right-hand screen offset by the left one's width.
LEFT = Rect(0, 0, 1920, 1080)
RIGHT = Rect(1920, 0, 1920, 1080)


def have_dbus_send(_name: str) -> str | None:
    return "/usr/bin/dbus-send"


def no_dbus_send(_name: str) -> str | None:
    return None


# What `dbus-send` writes to STDERR, and exits 1 with, when nothing owns the
# destination — measured 2026-08-25 against an absent service.
SERVICE_UNKNOWN = (
    b"Error org.freedesktop.DBus.Error.ServiceUnknown: The name is not activatable\n"
)


class FakeRun:
    """Stands in for `subprocess.run`, recording the argument vectors.

    Returns a real `CompletedProcess`, because `run_kwin_script` reads the exit
    status off it (LWSM-1170). A fake still returning `None` would make that
    read raise rather than quietly pass — which is the intent: a seam that has
    stopped modelling the status must not look like a success.
    """

    def __init__(self, fail: Exception | None = None, rc_on: int | None = None) -> None:
        self.calls: list[list[str]] = []
        self.kwargs: list[dict[str, object]] = []
        self.scripts: list[str] = []
        self._fail = fail
        self._rc_on = rc_on

    def __call__(
        self, argv: list[str], **kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        self.calls.append(list(argv))
        self.kwargs.append(dict(kwargs))
        # Read the script back at the call that names it, as KWin is told of it.
        for arg in argv:
            if arg.startswith("string:") and arg.endswith(".js"):
                self.scripts.append(Path(arg[len("string:") :]).read_text())
        if self._fail is not None:
            raise self._fail
        failed = self._rc_on == len(self.calls) - 1
        return subprocess.CompletedProcess(
            argv, 1 if failed else 0, b"", SERVICE_UNKNOWN if failed else b""
        )


@pytest.fixture
def short_keep(monkeypatch: pytest.MonkeyPatch) -> None:
    """The real cleanup timer, without the real wait."""
    monkeypatch.setattr(placement, "KWIN_SCRIPT_KEEP_S", 0.05)


def wait_until_empty(directory: Path) -> None:
    """Wait for the cleanup timer to have deleted every script file."""
    deadline = time.monotonic() + 5
    while list(directory.iterdir()):
        assert time.monotonic() < deadline, "the script file was never deleted"
        time.sleep(0.01)


def verbs(run: FakeRun) -> list[str]:
    return [argv[5].rsplit(".", 1)[-1] for argv in run.calls]


# --- The arithmetic -------------------------------------------------------


def test_a_rectangle_already_on_a_screen_is_returned_unchanged() -> None:
    """The common case: nothing was unplugged, so nothing moves."""
    target = Rect(100, 200, 800, 600)

    assert clamp_to_screens(target, [LEFT, RIGHT]) == target


def test_a_window_remembered_on_an_unplugged_monitor_comes_back_onto_a_screen() -> None:
    """ADR-0007's reason for clamping at all: restored off-screen, the window
    cannot be reached to be fixed."""
    # `y` chosen to fit as it stands, so this test is about the axis that
    # moves. The other axis has its own case below.
    orphan = Rect(3000, 200, 800, 600)

    landed = clamp_to_screens(orphan, [LEFT])

    assert landed.overlap(LEFT) == landed.width * landed.height
    # Pushed left until it fits, not centred — it keeps as much of the
    # remembered position as the screen allows, and the size is untouched.
    assert landed == Rect(LEFT.width - 800, 200, 800, 600)


def test_a_window_hanging_off_the_bottom_is_lifted_until_it_fits() -> None:
    """The vertical half, which is what a shorter screen produces rather than
    an unplugged one — and the case that caught this file's own first draft."""
    low = Rect(0, 900, 800, 600)

    assert clamp_to_screens(low, [LEFT]) == Rect(0, LEFT.height - 600, 800, 600)


def test_a_window_larger_than_the_screen_is_shrunk_to_it() -> None:
    """The other half of ADR-0007's validation: a size from a bigger display."""
    huge = Rect(0, 0, 4000, 3000)

    assert clamp_to_screens(huge, [LEFT]) == Rect(0, 0, 1920, 1080)


def test_a_window_straddling_two_screens_stays_on_the_one_it_is_mostly_on() -> None:
    """Chosen by overlap area, so a window nudged across the seam does not jump
    to the other monitor."""
    mostly_right = Rect(1800, 100, 800, 600)

    landed = clamp_to_screens(mostly_right, [LEFT, RIGHT])

    assert landed.overlap(RIGHT) > landed.overlap(LEFT)
    assert landed.x >= RIGHT.x


def test_clamping_against_no_screens_changes_nothing() -> None:
    """The headless case. Refusing to place a window because Qt reported no
    screens is a worse answer than trying."""
    target = Rect(10, 20, 30, 40)

    assert clamp_to_screens(target, []) == target


def test_centring_puts_the_window_in_the_middle_of_the_usable_area() -> None:
    """`area` is `availableGeometry`, so the result respects panels."""
    area = Rect(0, 40, 1920, 1040)

    centred = centre_in(area, 800, 600)

    assert centred.x + centred.width // 2 == area.x + area.width // 2
    assert centred.y + centred.height // 2 == area.y + area.height // 2


@pytest.mark.parametrize("values", [(None, 0), (0, None), (None, None)], ids=str)
def test_half_a_pair_is_not_a_pair(values: tuple[int | None, int | None]) -> None:
    """`settings.load` refuses each field on its own, so a hand-edited file can
    arrive with an `x` and no `y`. Inventing the other restores a position the
    window was never at; falling back to the default is not a guess."""
    assert pair_or_none(*values) is None


def test_both_values_make_a_pair() -> None:
    """`0` is deliberately in the fixture above and here: it is a real
    coordinate, and a check written as `if not first` would refuse it."""
    assert pair_or_none(0, 0) == (0, 0)
    assert pair_or_none(3, 4) == (3, 4)


def test_a_position_can_be_set_under_wayland_but_never_read() -> None:
    """The asymmetry the whole item turns on, and the reason position and size
    are separate pairs rather than one rectangle.

    Wayland gives a client no global coordinates, so Qt answers 0,0 forever —
    a plausible position rather than an error, which would be written to
    `settings.json` as though it were true. Measured 2026-08-21: KWin reported
    this app's window at 640,480 while Qt reported 0,0. Setting a position
    still works there, through KWin, which is why `placement_available` says
    yes to the same session this says no to.
    """
    assert placement_available(WAYLAND, have_dbus_send, has_kwin=lambda: True)
    assert not position_is_readable(WAYLAND)
    assert position_is_readable(X11)
    assert position_is_readable({})


# --- Which platform, and whether we can ask -------------------------------


def test_the_session_type_names_wayland_case_insensitively() -> None:
    """ADR-0007's original test, matched case-insensitively.

    Renamed at LWSM-1239. It read `..._is_the_only_platform_test` and asserted
    exactly that, which stopped being true when `WAYLAND_DISPLAY` joined it —
    a test can encode a limit that has since stopped being one, and editing it
    silently to go green is the failure `CLAUDE.md` records both ways round.
    Its three assertions are unchanged and all still hold: an explicit
    `x11` is still not Wayland, and an empty environment still is not.
    """
    assert on_wayland({"XDG_SESSION_TYPE": "Wayland"})
    assert not on_wayland(X11)
    assert not on_wayland({})


def test_wayland_display_alone_is_enough_to_name_a_wayland_session() -> None:
    """`XDG_SESSION_TYPE` is routinely absent, and absent must not read as X11.

    This project's own `conftest.py` pins the variable *because* the CI runner
    has it unset, which is the measurement: a process can be on Wayland with
    nothing in `XDG_SESSION_TYPE` at all — a `systemd --user` unit, a shell
    that scrubbed its environment, `XDG_SESSION_TYPE=tty` under a session
    manager. Taking the X11 branch there produces ADR-0007's *worst possible
    failure shape*: Wayland discards the move and `place_window` returns the
    rectangle it asked for, reporting a placement that never happened.

    The two signals are OR-ed rather than ranked, and the asymmetry is the
    reason. A wrong False is that silent success. A wrong True asks KWin,
    which either works — KWin scripts run on KDE X11 too — or fails and
    degrades honestly through the path the ADR already specifies. Same
    argument `appearance.py` makes for answering False on every failure,
    pointed the other way because the costs here point the other way.
    """
    assert on_wayland({"WAYLAND_DISPLAY": "wayland-0"})
    assert on_wayland({"XDG_SESSION_TYPE": "tty", "WAYLAND_DISPLAY": "wayland-0"})
    # Empty is not set: an exported-but-blank variable names no display.
    assert not on_wayland({"WAYLAND_DISPLAY": ""})


def test_placement_is_unavailable_on_wayland_without_dbus_send() -> None:
    """The one case that disables the Centre action: the compositor owns
    placement and there is no way to ask it."""
    assert not placement_available(WAYLAND, no_dbus_send)


def test_placement_is_available_on_wayland_with_dbus_send_and_always_on_x11() -> None:
    """Optimistic off Wayland on purpose — nothing inside the process tells an
    X11 session from a non-KWin Wayland one, and disabling the action on every
    X11 desktop to be honest about GNOME is the worse trade."""
    assert placement_available(WAYLAND, have_dbus_send, has_kwin=lambda: True)
    assert placement_available(X11, no_dbus_send)


def test_placement_is_unavailable_on_a_wayland_session_without_kwin() -> None:
    """GNOME or wlroots with `dbus-send` installed: the action could only
    fail, and ADR-0007 has it disabled there (2026-10-01 review, L2-L2).

    Dies on not asking whether KWin owns its bus name.
    """
    assert not placement_available(WAYLAND, have_dbus_send, has_kwin=lambda: False)


def test_kwin_on_bus_reads_the_bus_answer() -> None:
    def answer(reply: bytes, code: int = 0):
        return lambda argv, **kw: subprocess.CompletedProcess(argv, code, reply, b"")

    assert kwin_on_bus(answer(b"   boolean true\n"))
    assert not kwin_on_bus(answer(b"   boolean false\n"))
    assert not kwin_on_bus(answer(b"", code=1))

    def no_bus(argv, **kw):
        raise FileNotFoundError("dbus-send")

    assert not kwin_on_bus(no_bus)


def test_a_refused_question_about_kwin_is_in_the_log(caplog) -> None:
    """LWSM-1672 (18.4). Centre on screen is then off for the session."""

    def refuse(argv, **kw):
        return subprocess.CompletedProcess(argv, 1, b"", b"Failed to open connection\n")

    assert kwin_on_bus(refuse) is False
    assert "Failed to open connection" in caplog.text


def test_kwin_on_bus_timing_out_is_not_asked_rather_than_no() -> None:
    """LWSM-1532. The contrast read answers a timeout as None, \"not answered\",
    and `kwin_on_bus` answered the same event False: a bus that did not reply
    in time turned placement off for the session, where an unanswered portal
    is asked again. Both now say None, and the window asks once more.
    """

    def slow(argv, **kw):
        raise subprocess.TimeoutExpired(cmd="dbus-send", timeout=1.0)

    assert kwin_on_bus(slow) is None

    def broken(argv, **kw):
        raise FileNotFoundError("dbus-send")

    assert kwin_on_bus(broken) is False


def test_kwin_on_bus_waits_only_as_long_as_it_is_given() -> None:
    """LWSM-1484: the startup D-Bus waits share one budget, so this call is
    handed what the earlier ones left. Spent already means not asked at all —
    a fresh three seconds is the stacking the budget exists to stop."""
    given: list[object] = []

    def bus(argv, **kw):
        given.append(kw.get("timeout"))
        return subprocess.CompletedProcess(argv, 0, b"   boolean true\n", b"")

    assert kwin_on_bus(bus, timeout=1.25)
    assert given == [1.25]

    # Not asked is not "no KWin" (LWSM-1520): a no disables Centre and the
    # restore for the session, and the budget runs out at login, when the
    # portal is starting on a desktop where KWin is very much there.
    assert kwin_on_bus(bus, timeout=0.0) is None
    assert given == [1.25], "an exhausted budget still asked the bus"


def test_placement_unasked_is_its_own_answer() -> None:
    """LWSM-1520: `placement_available` passes "not asked" through rather than
    folding it into False, so the window can ask again."""
    assert placement_available(WAYLAND, have_dbus_send, has_kwin=lambda: None) is None
    assert placement_available(X11, have_dbus_send, has_kwin=lambda: None) is True


# --- The script, which runs inside the compositor -------------------------


def test_the_script_carries_the_target_position_and_our_own_pid() -> None:
    script = kwin_script(Rect(300, 400, 800, 600), pid=4242)

    assert "var x = 300;" in script
    assert "var y = 400;" in script
    assert "c.pid !== 4242" in script
    # Transients skipped, so a dialog that happens to come first is never
    # placed instead of the main window.
    assert "c.transientFor" in script
    # Both spellings: `clientList` is Plasma 5's and `windowList` Plasma 6's.
    assert "workspace.windowList" in script
    assert "workspace.clientList" in script


def test_the_script_sends_the_size_and_lets_kwin_add_the_decoration() -> None:
    """KWin's geometry write is authoritative, so a size it is not given is a
    size the window does not keep — and the size it is given is a CLIENT size.

    Both halves were written the other way round first and both were refuted
    by measurement rather than by review (2026-08-21, real KWin, Plasma 6
    Wayland). Sending no size at all left a 700x500 window at its undecorated
    minimum of 239x216. Converting in the caller sent a 28-pixel decoration as
    0, because the window is not decorated yet when placement runs, and each
    launch then lost a title bar's height. `c.clientGeometry` is where the
    answer actually is.
    """
    script = kwin_script(Rect(0, 0, 800, 600), pid=1)

    assert "var fw = 800 + dw" in script
    assert "fh = 600 + dh" in script
    # The fallback matters: a KWin with no `clientGeometry` must still place
    # the window, with the size unconverted rather than with a crash.
    assert "if (c.clientGeometry)" in script
    assert "var dw = 0, dh = 0;" in script


def test_a_coordinate_that_is_not_a_number_cannot_reach_the_compositor() -> None:
    """The security boundary ADR-0007 names. `settings.json` is hand-editable
    by design, `loadScript` runs what we write **inside KWin's scripting
    engine**, and that engine can move and close every window on the desktop,
    read window titles and reach `callDBus`.

    A `Rect` is not validated on construction — it is a plain dataclass — so
    this drives the refusal that actually stands between the file and the
    compositor: every value is put through `int()` on the way into the
    template, and `int()` refuses rather than interpolating.
    """
    attack = Rect(x="0); workspace.slotWindowClose(); //", y=0, width=1, height=1)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="invalid literal"):
        kwin_script(attack, pid=1)


def test_a_float_coordinate_is_truncated_rather_than_interpolated() -> None:
    """JSON has one number type, so a hand-edited `1.5` is plausible. It must
    reach the script as a number, never as the text `1.5` inside a rectangle
    literal that KWin would then have to parse."""
    script = kwin_script(Rect(x=1.9, y=-2.9, width=1, height=1), pid=1)  # type: ignore[arg-type]

    assert "var x = 1;" in script
    assert "var y = -2;" in script


# --- The D-Bus call -------------------------------------------------------


def test_the_script_is_written_privately_and_then_deleted(
    tmp_path: Path, short_keep: None
) -> None:
    """`mkstemp` in the app's own state directory, at 0600. A predictable path
    is a symlink-replacement target in the window between writing the file and
    KWin reading it — and what would be swapped in is a file the compositor
    executes."""
    seen: list[tuple[Path, int]] = []

    def inspect(
        argv: list[str], **_kwargs: object
    ) -> subprocess.CompletedProcess[bytes]:
        for arg in argv:
            if arg.startswith("string:") and arg.endswith(".js"):
                path = Path(arg[len("string:") :])
                seen.append((path, stat.S_IMODE(path.stat().st_mode)))
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    assert run_kwin_script("// script", tmp_path / "state", inspect)

    assert len(seen) == 1
    path, mode = seen[0]
    assert path.parent == tmp_path / "state"
    assert mode == 0o600
    # Deleted once KWin has had time to run it, so scripts do not pile up in the
    # state directory.
    wait_until_empty(tmp_path / "state")


@pytest.fixture
def loose_umask() -> Iterator[None]:
    """A umask that would leave a created directory group- and world-readable.

    Pinned, because the mode a bare `mkdir` produces is the developer's own
    umask and the assertions below are about what happens when it is loose.
    """
    previous = os.umask(0o022)
    try:
        yield
    finally:
        os.umask(previous)


def test_every_component_of_the_state_directory_is_created_owner_only(
    tmp_path: Path, loose_umask: None
) -> None:
    """`mkdir(parents=True, mode=0o700)` applies the mode to the LEAF only and
    leaves every parent it created at the umask default — measured 0o755 by
    `applog.prepare_state_dir`, and again here on 2026-08-25. The file this
    directory holds is one the compositor executes, so a parent another local
    account can traverse and unlink from is the whole exposure."""
    state_dir = tmp_path / "state" / "lwsm" / "place"

    assert run_kwin_script("// script", state_dir, FakeRun())

    for created in (state_dir.parent.parent, state_dir.parent, state_dir):
        assert stat.S_IMODE(created.stat().st_mode) == 0o700, created


def test_a_state_directory_left_loose_by_something_else_is_tightened(
    tmp_path: Path, loose_umask: None
) -> None:
    """`exist_ok=True` accepts whatever mode is already there. The state tree is
    `applog`'s, which re-chmods the directory it is handed for exactly this
    reason, and a second weaker copy of the job is what `coding.md § 1.3`
    forbids — so this path goes through that function rather than around it."""
    state_dir = tmp_path / "state"
    state_dir.mkdir(mode=0o755)

    assert run_kwin_script("// script", state_dir, FakeRun())

    assert stat.S_IMODE(state_dir.stat().st_mode) == 0o700


def test_the_dbus_calls_are_argument_vectors_with_a_deadline(
    tmp_path: Path, short_keep: None
) -> None:
    """`coding-overrides.md § O4` — an argument vector, never a shell string. The
    timeout is what stops a wedged compositor taking the window with it. HOW
    MUCH each is given is `test_the_kwin_calls_share_one_deadline`'s.
    """
    run = FakeRun()

    assert run_kwin_script("// script", tmp_path, run)
    (script,) = tmp_path.iterdir()
    wait_until_empty(tmp_path)

    assert verbs(run) == ["loadScript", "start", "unloadScript"]
    for argv, kwargs in zip(run.calls, run.kwargs, strict=True):
        assert argv[0] == "dbus-send"
        assert 0 < float(kwargs["timeout"]) <= DBUS_TIMEOUT_S  # type: ignore[arg-type]
    assert run.calls[0][6] == f"string:{script}"
    # Unloaded under the name it was loaded under.
    assert run.calls[0][7] == run.calls[2][6]


def test_a_failed_dbus_call_is_a_false_and_still_cleans_up(
    tmp_path: Path, short_keep: None
) -> None:
    """A window in the wrong place is a nuisance; a traceback out of a startup
    path is not a window."""
    run = FakeRun(fail=subprocess.SubprocessError("no session bus"))

    assert not run_kwin_script("// script", tmp_path, run)
    wait_until_empty(tmp_path)


# 0 and 1 are `loadScript` and `start`.
@pytest.mark.parametrize("failing_call", [0, 1])
def test_a_dbus_call_that_reports_an_error_is_a_false(
    tmp_path: Path,
    failing_call: int,
    caplog: pytest.LogCaptureFixture,
    short_keep: None,
) -> None:
    """LWSM-1170. `dbus-send` exits 1 and prints `ServiceUnknown` when nothing
    owns `org.kde.KWin` — a GNOME or wlroots session with `dbus-send` installed,
    where `placement_available` says yes and the compositor is not KWin.
    Discarding that status leaves the Centre action offered and doing nothing,
    which ADR-0007 forbids in as many words.

    **Every call is checked, not only `loadScript`.** Measured against real KWin
    on 2026-08-25: a nonzero status is the only failure `dbus-send` reports at
    all — a `loadScript` naming a file that does not exist still exits 0, and so
    does an `unloadScript` for a name never registered. So the status says the
    CALL did not land and nothing else, and checking the first alone would leave
    the other exactly as silent as it was.

    The unload is checked too and is not fatal:
    `test_a_failed_unload_still_reports_the_placement`.
    """
    run = FakeRun(rc_on=failing_call)

    with caplog.at_level(logging.WARNING, logger="lwsm.placement"):
        assert not run_kwin_script("// script", tmp_path, run)

    # The reason reaches the log, not only the return value — `dbus-send` puts
    # it on stderr, which `capture_output` is already collecting.
    assert "ServiceUnknown" in caplog.text
    wait_until_empty(tmp_path)


def test_a_failed_unlink_reaches_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, monkeypatch, short_keep: None
) -> None:
    """A leaked script file said nothing at all (LWSM-1277).

    A swallowed `OSError` let a `place-*.js` accumulate in the state directory
    on each launch with no line anywhere explaining it. These are files the
    compositor executes, so the directory filling up is worth saying out loud
    even though each is 0600 in a 0700 tree. Not raised: the placement is still
    reported as asked.
    """
    real_unlink = os.unlink

    def refuse(path, *args, **kwargs):
        if str(path).endswith(".js"):
            raise OSError(13, "Permission denied")
        return real_unlink(path, *args, **kwargs)

    monkeypatch.setattr(os, "unlink", refuse)
    run = FakeRun()

    with caplog.at_level(logging.WARNING, logger="lwsm.placement"):
        assert run_kwin_script("// script", tmp_path, run)
        deadline = time.monotonic() + 5
        while "could not delete" not in caplog.text and time.monotonic() < deadline:
            time.sleep(0.01)

    assert "could not delete" in caplog.text, (
        "a leaked KWin script must reach the log; silence is what left the "
        "state directory filling up with no explanation"
    )


def test_a_rect_that_is_not_integers_is_refused(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """`place_window` is a startup path, so it reports rather than raising.

    `Rect`'s own docstring says "the annotations are documentation, not a
    guard", and `clamp_to_screens`, `kwin_script` and `move` all sat outside any
    handler — so a Rect carrying a non-integer raised straight out of a startup
    path, against `run_kwin_script`'s standard that "a window in the wrong place
    is a nuisance, and a traceback out of a startup path is not" (LWSM-1277).

    Defensive rather than reachable today: `settings` coerces stored coordinates
    through `_bounded_int_or_reason`, so the remembered path cannot deliver one.
    Asserted anyway because it is one caller away, and a third caller would have
    nothing warning it.

    Driven on the X11 branch, where `move` is a seam and no compositor is
    needed; the failure is in the arithmetic above the branch, which both share.
    """
    with caplog.at_level(logging.WARNING, logger="lwsm.placement"):
        asked = place_window(
            Rect(None, 0, 800, 600),  # type: ignore[arg-type]
            screens=[LEFT],
            pid=1,
            move=lambda x, y: None,
            state_dir=tmp_path,
            environ=X11,
            which=lambda _name: "/usr/bin/dbus-send",
        )

    assert asked is None, "a Rect that cannot be clamped must not report success"
    assert "could not compute a placement" in caplog.text


def test_a_failed_unload_still_reports_the_placement(
    tmp_path: Path, caplog: pytest.LogCaptureFixture, short_keep: None
) -> None:
    """The last call is cleanup, so its failure is logged and not fatal
    (LWSM-1277), and it does not keep the file.

    Reaching the unload means `loadScript` and `start` were both accepted, so
    the placement was asked for.
    """
    run = FakeRun(rc_on=2)

    with caplog.at_level(logging.WARNING, logger="lwsm.placement"):
        assert run_kwin_script("// script", tmp_path, run)
        wait_until_empty(tmp_path)

    assert "unloadScript" in caplog.text, (
        "a failed unload must still reach the log — it leaves a registration "
        "behind, and silence is what LWSM-1170 was filed about"
    )


def test_an_unwritable_state_directory_is_a_false_not_a_crash(tmp_path: Path) -> None:
    """The same answer for the filesystem half. `applog` already refuses
    several hostile states, and none of them may cost the user a window."""
    blocked = tmp_path / "wall"
    blocked.write_text("not a directory")

    assert not run_kwin_script("// script", blocked / "state", FakeRun())


# --- One path, two targets ------------------------------------------------


def test_on_x11_the_move_is_asked_for_at_the_clamped_position() -> None:
    """The clamp happens inside `place_window` rather than in either caller, so
    neither can forget it — including the Centre action, which computes its own
    target."""
    moved: list[tuple[int, int]] = []

    asked = place_window(
        Rect(5000, 0, 800, 600),
        screens=[LEFT],
        pid=1,
        move=lambda x, y: moved.append((x, y)),
        state_dir=Path("/nonexistent"),
        environ=X11,
        which=no_dbus_send,
    )

    assert asked == Rect(LEFT.width - 800, 0, 800, 600)
    assert moved == [(asked.x, asked.y)]


def test_on_wayland_the_compositor_is_asked_and_move_is_never_called(
    tmp_path: Path,
) -> None:
    """`move()` is accepted and silently ignored there, which is the failure
    ADR-0007 exists to avoid. Asserted as "never called" because a `move()` left
    in the Wayland path looks exactly like working code."""
    run = FakeRun()
    moved: list[tuple[int, int]] = []

    asked = place_window(
        Rect(300, 400, 800, 600),
        screens=[LEFT],
        pid=99,
        move=lambda x, y: moved.append((x, y)),
        state_dir=tmp_path,
        environ=WAYLAND,
        which=have_dbus_send,
        run=run,
    )

    assert asked == Rect(300, 400, 800, 600)
    assert moved == []
    assert "var x = 300;" in run.scripts[0]
    assert "c.pid !== 99" in run.scripts[0]


def test_an_infinite_target_with_no_screens_returns_none(tmp_path: Path) -> None:
    """review-code 2026-10-08 L05-L5. With no screens the target passes the
    clamp unchanged, and `int(inf)` in the script raises `OverflowError`,
    which the guard's `(TypeError, ValueError)` did not name -- a traceback
    out of a startup path, which `run_kwin_script` says must not happen.

    Dies on the guard without `OverflowError`.
    """
    asked = place_window(
        Rect(float("inf"), 0, 800, 600),  # type: ignore[arg-type]
        screens=[],
        pid=1,
        move=lambda x, y: None,
        state_dir=tmp_path,
        environ=WAYLAND,
        which=have_dbus_send,
        run=FakeRun(),
    )

    assert asked is None


def test_an_explicit_x11_session_reads_its_position(tmp_path: Path) -> None:
    """review-code 2026-10-08 L05-L4. A stray `WAYLAND_DISPLAY` outranked an
    explicit `XDG_SESSION_TYPE=x11` -- deliberate for PLACING, where a wrong
    Wayland answer degrades honestly -- and `position_is_readable` inherited
    it, so that X11 session never recorded where its window was. An explicit
    x11 can read its own position.

    Dies on `position_is_readable` answering from `on_wayland` alone.
    """
    assert position_is_readable(
        {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": "wayland-0"}
    )
    assert not position_is_readable({"WAYLAND_DISPLAY": "wayland-0"})


def test_placement_that_cannot_be_asked_for_returns_none(tmp_path: Path) -> None:
    """What the Centre action reports to the user rather than appearing to
    work. Both routes to it: the session cannot honour placement at all, and
    the ask itself failed."""
    moved: list[tuple[int, int]] = []
    args = {
        "screens": [LEFT],
        "pid": 1,
        "move": lambda x, y: moved.append((x, y)),
        "state_dir": tmp_path,
        "environ": WAYLAND,
    }

    assert place_window(Rect(0, 0, 800, 600), which=no_dbus_send, **args) is None
    assert (
        place_window(
            Rect(0, 0, 800, 600),
            which=have_dbus_send,
            run=FakeRun(fail=OSError("dbus-send is not executable")),
            **args,
        )
        is None
    )
    assert moved == []


def test_the_real_environment_is_read_when_none_is_injected(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`environ=None` is the production path, and every other test here injects
    one — so without this the default argument is never exercised and a
    `place_window` that ignored the real session would pass the file."""
    # Both signals are cleared first, because since LWSM-1239 `on_wayland`
    # reads two. Leaving the second to the ambient environment is what makes a
    # test pass on the runner and fail on a developer's Wayland desktop.
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    assert on_wayland()
    monkeypatch.setenv("XDG_SESSION_TYPE", "x11")
    assert not on_wayland()
    monkeypatch.delenv("XDG_SESSION_TYPE", raising=False)
    assert not on_wayland()
    assert os.environ.get("XDG_SESSION_TYPE") is None

    # And the second signal reaches the default argument too, or the fallback
    # branch is the one line of this function no test exercises in production
    # shape.
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-0")
    assert on_wayland()


# --- LWSM-1240: the deadline bounds the whole exchange, not each call --------


def test_the_kwin_calls_share_one_deadline(tmp_path: Path) -> None:
    """`DBUS_TIMEOUT_S` is a budget for asking KWin, not a budget per call.

    Its comment justifies itself by the wedged compositor — "must not take the
    window with it" — and that is precisely the case where every call is slow,
    so a full timeout for each blocks the GUI thread for several of them. An
    ABSENT service is the fast case: the bus answers `ServiceUnknown`
    immediately.

    Asserted as a strictly shrinking budget rather than by waiting. Each call is
    handed what remains, so the second can never be granted as much as the
    first — which a per-call timeout cannot produce, since it hands every call
    the identical constant.
    """
    run = FakeRun()

    assert run_kwin_script("// js", tmp_path, run=run)

    budgets = [float(kw["timeout"]) for kw in run.kwargs]  # type: ignore[arg-type]
    assert len(budgets) == 2, "precondition: load and start, on the GUI thread"
    assert DBUS_TIMEOUT_S >= budgets[0] > budgets[1], (
        f"each call was handed its own full budget, not the remainder: {budgets}"
    )


def test_a_call_is_refused_once_the_deadline_has_passed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, caplog
) -> None:
    """A budget already spent must refuse the next call, not restart it.

    The constant is lowered rather than waiting it out, and the first call is
    made to overrun it — so the second is reached with nothing left. Without
    the deadline this returns True having made both calls; with it, the
    exchange stops and says so.
    """
    monkeypatch.setattr(placement, "DBUS_TIMEOUT_S", 0.05)

    class SlowFirst(FakeRun):
        def __call__(self, argv, **kwargs):
            if not self.calls:
                time.sleep(0.1)
            return super().__call__(argv, **kwargs)

    run = SlowFirst()
    with caplog.at_level(logging.WARNING):
        asked = run_kwin_script("// js", tmp_path, run=run)

    assert asked is False
    assert len(run.calls) == 1, (
        f"the deadline was spent and a further call was made anyway: {len(run.calls)}"
    )
    assert "KWin" in caplog.text


# --- LWSM-1241: centring asks KWin for the usable area -----------------------


def test_centring_lets_kwin_compute_the_spot_from_the_usable_area() -> None:
    """Only KWin knows the work area on Wayland, so only KWin can centre there.

    Measured on this machine's Plasma 6 Wayland session, 2026-09-06: Qt's
    `availableGeometry()` equals `geometry()` under the wayland platform
    (3840x2160 both), while the same screen under xcb reports 3840x2114 — the
    46 px the panel reserves. So `_screens()` being panel-aware, which it is,
    buys nothing on Wayland, and a window centred from it sits low by half the
    panel and can land under it.

    `workspace.clientArea` returned 3840x2114 to a probe script, matching X11
    exactly, so the work area IS reachable from inside the script.

    The enum is read off the `KWin` global, NOT off `workspace`. ADR-0007
    specifies `workspace.PlacementArea` verbatim and that is `undefined` in
    Plasma 6 — measured — which coerces to 0 and works only because
    `PlacementArea` happens to BE 0. `KWin.PlacementArea` is the real one.
    """
    js = kwin_script(Rect(300, 400, 800, 600), pid=99, centre=True)

    assert "clientArea" in js, "centring did not ask KWin for the usable area"
    assert "KWin.PlacementArea" in js, (
        "the enum was read off `workspace`, where it is undefined"
    )
    # The interpolated x/y must not decide the spot on this path.
    assert "var x = 300;" not in js


def test_restoring_a_remembered_position_still_sends_it_verbatim() -> None:
    """The other job is unchanged, and must stay so.

    A remembered position is an absolute coordinate the user put the window
    at; centring it into the work area instead would silently discard it.
    """
    js = kwin_script(Rect(300, 400, 800, 600), pid=99)

    assert "var x = 300;" in js
    assert "Math.round" not in js, "the spot was computed, not sent"


def test_the_centred_script_still_interpolates_only_integers() -> None:
    """The injection guard covers the new branch too.

    `kwin_script`'s whole docstring is about a string reaching KWin's scripting
    engine. A second template is a second place for that to stop being true,
    which is why this asserts against the centring branch by name.
    """
    js = kwin_script(Rect(1, 2, 3, 4), pid=99, centre=True)

    assert "0); " not in js
    for fragment in ("99", "3", "4"):
        assert fragment in js
    # The centring script sends the size alone, so both are offered hostile text.
    for field in ("width", "height"):
        hostile = dataclasses.replace(
            Rect(1, 2, 3, 4), **{field: "0); workspace.slotWindowClose(); ("}
        )
        with pytest.raises(ValueError):
            kwin_script(hostile, pid=99, centre=True)


def test_place_window_carries_the_centre_flag_into_the_script(tmp_path: Path) -> None:
    """The WIRING, not the template — they fail separately.

    Added because a mutant dropping `centre=centre` from `place_window`'s call
    survived the whole file: every other test here builds the script itself, so
    the one line joining the caller's flag to it was measured by nothing. That
    is `CLAUDE.md`'s LWSM-1136 shape — a mechanism whose value is being CALLED,
    asserted only by calling it directly.
    """
    run = FakeRun()

    asked = place_window(
        Rect(300, 400, 800, 600),
        screens=[LEFT],
        pid=99,
        move=lambda x, y: None,
        state_dir=tmp_path,
        environ=WAYLAND,
        which=lambda _name: "/usr/bin/dbus-send",
        run=run,
        centre=True,
    )

    assert asked is not None
    # Both scripts ask for a screen's area; only the centring one computes a spot.
    assert "Math.round" in run.scripts[0], (
        "the flag did not reach the script KWin was handed"
    )
    assert "var x = 300;" not in run.scripts[0]


# --- LWSM-1243: the registration is cleaned up even when the ask fails -------


@pytest.mark.parametrize("failing_call", [0, 1], ids=["load", "start"])
def test_a_failed_call_still_unloads_the_script(
    tmp_path: Path, failing_call: int, short_keep: None
) -> None:
    """A half-finished exchange must not leave a registration behind.

    After a failed LOAD too: a nonzero status or a timeout says the CALL did not
    land and says nothing about what KWin registered, so "it failed, therefore
    nothing is registered" is not a conclusion available here. The unload is
    nearly free: for a name that was never registered it exits 0, measured
    against real KWin on 2026-09-06.
    """
    run = FakeRun(rc_on=failing_call)

    assert run_kwin_script("// js", tmp_path, run=run) is False
    wait_until_empty(tmp_path)

    assert verbs(run) == ["loadScript", "start"][: failing_call + 1] + ["unloadScript"]


def test_a_load_that_times_out_still_unloads(tmp_path: Path, short_keep: None) -> None:
    """The load may still land once KWin wakes, so the unload is sent after it
    with a budget of its own, whatever the load used up (L2-M2)."""

    class SlowLoad(FakeRun):
        def __call__(self, argv, **kwargs):
            super().__call__(argv, **kwargs)
            if argv[5].endswith("loadScript"):
                raise subprocess.TimeoutExpired("dbus-send", 1.0)
            return subprocess.CompletedProcess(argv, 0, b"", b"")

    run = SlowLoad()

    assert run_kwin_script("// js", tmp_path, run=run) is False
    wait_until_empty(tmp_path)

    assert verbs(run) == ["loadScript", "unloadScript"]


def test_a_load_kwin_refuses_is_a_false(tmp_path: Path) -> None:
    """Measured on KWin 2026-10-01: a refused `loadScript` replies `int32 -1`
    and `dbus-send` exits 0. Reading only the status made that placement a
    silent no-op reported as asked (L2-M2).

    Dies on not reading the load's reply.
    """
    calls: list[str] = []

    def refuse(argv, **kwargs):
        calls.append(argv[5].rsplit(".", 1)[-1])
        return subprocess.CompletedProcess(argv, 0, b"   int32 -1\n", b"")

    assert run_kwin_script("// js", tmp_path, run=refuse) is False
    assert calls == ["loadScript"]


# --- LWSM-1654: KWin's shared ids, and a script that runs later --------------


class KWin:
    """KWin's scripting service as measured on 6.8.4 (LWSM-1654).

    A load takes the number of scripts loaded as its id, so an id is given out
    twice when scripts unload out of order. `run` on an id reaches the OLDER
    script holding it. `start` queues every script that has not run, and the
    file is read later, by `turn`.
    """

    def __init__(self) -> None:
        self.loaded: list[dict] = []
        self.ran: list[str] = []

    def load(self, name: str, path: Path | None = None) -> int:
        if any(script["name"] == name for script in self.loaded):
            return -1
        number = len(self.loaded)
        self.loaded.append(
            {"name": name, "path": path, "id": number, "state": "loaded"}
        )
        return number

    def unload(self, name: str) -> None:
        self.loaded = [s for s in self.loaded if s["name"] != name]

    def __call__(self, argv, **kwargs) -> subprocess.CompletedProcess[bytes]:
        method = argv[5].rsplit(".", 1)[-1]
        values = [arg.removeprefix("string:") for arg in argv[6:]]
        reply = b""
        if method == "loadScript":
            reply = f"   int32 {self.load(values[1], Path(values[0]))}\n".encode()
        elif method == "unloadScript":
            self.unload(values[0])
        elif method == "start":
            for script in self.loaded:
                if script["state"] == "loaded":
                    script["state"] = "queued"
        elif method == "run":
            number = int(argv[4].removeprefix("/Scripting/Script"))
            self.execute(next(s for s in self.loaded if s["id"] == number))
        return subprocess.CompletedProcess(argv, 0, reply, b"")

    def execute(self, script: dict) -> None:
        if script["state"] == "ran":
            return
        script["state"] = "ran"
        if script["path"] is None:
            self.ran.append(script["name"])
        elif script["path"].exists():
            self.ran.append(script["path"].read_text())

    def turn(self) -> None:
        """KWin gets to the scripts `start` queued."""
        for script in self.loaded:
            if script["state"] == "queued":
                self.execute(script)


def test_a_reused_script_id_does_not_lose_the_placement(tmp_path: Path) -> None:
    """Another app loads two scripts and unloads the first, so our load is
    answered with the id its second still holds. Running by id then reaches
    that one and ours never runs, with nothing reporting an error.

    Dies on running the script by the id `loadScript` answers.
    """
    kwin = KWin()
    kwin.load("other-a")
    kwin.load("other-b")
    kwin.unload("other-a")
    kwin.loaded[0]["state"] = "ran"

    assert run_kwin_script("// ours", tmp_path, run=kwin)
    kwin.turn()

    assert kwin.ran == ["// ours"]
    assert [s["id"] for s in kwin.loaded] == [1, 1], "precondition: the ids clash"


def test_two_placements_in_a_row_both_run(tmp_path: Path, short_keep: None) -> None:
    """Centre pressed twice, before KWin has got to the first: the second is not
    refused, does not unload the first, and neither runs twice."""
    kwin = KWin()

    assert run_kwin_script("// first", tmp_path, run=kwin)
    assert run_kwin_script("// second", tmp_path, run=kwin)
    kwin.turn()
    kwin.turn()

    assert kwin.ran == ["// first", "// second"]
    wait_until_empty(tmp_path)
    assert kwin.loaded == []


def test_a_quit_clears_the_waiting_scripts_at_once(tmp_path: Path) -> None:
    """The cleanup timer is still seconds away when the app quits, and KWin is
    not waited for: no reply is asked, and the budget is a small one."""
    run = FakeRun()
    assert run_kwin_script("// one", tmp_path, run=run)
    assert run_kwin_script("// two", tmp_path, run=run)
    assert len(list(tmp_path.iterdir())) == 2, "the files went before KWin read them"
    timers = [t for t in threading.enumerate() if isinstance(t, threading.Timer)]
    assert len(timers) == 2
    # One caught mid-cleanup by the quit must not hold the process open.
    assert all(timer.daemon for timer in timers)

    drop_pending_scripts()

    assert list(tmp_path.iterdir()) == []
    unloads = run.calls[4:]
    assert [argv[5].rsplit(".", 1)[-1] for argv in unloads] == ["unloadScript"] * 2
    assert {argv[6] for argv in unloads} == {run.calls[0][7], run.calls[2][7]}
    for argv, kwargs in zip(unloads, run.kwargs[4:], strict=True):
        assert "--print-reply" not in argv
        assert "--type=method_call" in argv
        assert float(kwargs["timeout"]) <= placement.QUIT_TIMEOUT_S  # type: ignore[arg-type]


def test_a_quit_on_a_wedged_bus_still_deletes_every_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The calls share one budget; the files go whether or not it is spent."""
    monkeypatch.setattr(placement, "QUIT_TIMEOUT_S", 0.05)
    unloads: list[str] = []

    def wedged(argv, **kwargs):
        if argv[5].endswith("unloadScript"):
            unloads.append(argv[6])
            time.sleep(0.06)
            raise subprocess.TimeoutExpired("dbus-send", 0.05)
        return subprocess.CompletedProcess(argv, 0, b"", b"")

    for _ in range(3):
        assert run_kwin_script("// js", tmp_path, run=wedged)

    drop_pending_scripts()

    assert len(unloads) == 1, "each call was given a budget of its own"
    assert list(tmp_path.iterdir()) == []


def test_scripts_left_by_a_killed_copy_are_cleared(
    tmp_path: Path, short_keep: None
) -> None:
    """The next placement's cleanup unloads and deletes them. A recent file may
    be another running copy's, still to be read, so it stays; so does anything
    in the state directory that is not a script."""
    old = time.time() - placement.STALE_SCRIPT_S - 5
    left, recent, other = (
        tmp_path / name for name in ("place-left.js", "place-recent.js", "app.log")
    )
    for file in (left, recent, other):
        file.write_text("x")
    for file in (left, other):
        os.utime(file, (old, old))
    run = FakeRun()

    assert run_kwin_script("// js", tmp_path, run=run)
    deadline = time.monotonic() + 5
    while left.exists() and time.monotonic() < deadline:
        time.sleep(0.01)

    assert sorted(tmp_path.iterdir()) == sorted([recent, other])
    assert verbs(run) == ["loadScript", "start", "unloadScript", "unloadScript"]
    assert run.calls[-1][6] == "string:lwsm_place-left"


def test_no_thread_for_the_cleanup_is_not_a_crash(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The placement stands, and the quit does the cleanup."""

    def refuse(self) -> None:
        raise RuntimeError("can't start new thread")

    monkeypatch.setattr(placement.threading.Timer, "start", refuse)

    assert run_kwin_script("// js", tmp_path, run=FakeRun())
    drop_pending_scripts()

    assert list(tmp_path.iterdir()) == []


# --- LWSM-1242: who applies the size, and on which platform ------------------


def test_on_x11_the_clamped_size_comes_back_for_the_caller_to_apply(
    tmp_path: Path,
) -> None:
    """The X11 branch positions and does not resize — by design, pinned here.

    The two branches are genuinely asymmetric: Wayland sends width and height
    into the KWin script because KWin's geometry write is authoritative, while
    X11 only moves. Nothing said so, which is the real half of LWSM-1242.

    It is not a lost clamp. `_restore_size_and_state` applies
    `_bounded_to_screen`, to the whole available area, BEFORE calling
    placement and on every platform — so ADR-0007's "sized larger than the
    current display" case is already closed, and no less tightly than
    `clamp_to_screens` would close it. Adding a resize here would duplicate
    that and need a seam the module deliberately does not have.

    What this locks is the contract that makes the above safe: the returned
    rectangle carries the CLAMPED size, so a caller that has not already
    bounded its own has been told what to apply. Dies on returning `target`
    rather than `asked`.
    """
    moved: list[tuple[int, int]] = []
    oversized = Rect(50, 60, LEFT.width * 3, LEFT.height * 3)

    asked = place_window(
        oversized,
        screens=[LEFT],
        pid=1,
        move=lambda x, y: moved.append((x, y)),
        state_dir=tmp_path,
        environ=X11,
        which=lambda _name: "/usr/bin/dbus-send",
    )

    assert asked is not None
    assert moved == [(asked.x, asked.y)], "the position applied was not the clamped one"
    assert (asked.width, asked.height) == (LEFT.width, LEFT.height), (
        "the caller was handed back the unclamped size it asked for"
    )


# --- LWSM-1354: on X11 the FRAME is what has to fit -------------------------


def test_on_x11_the_frame_not_the_client_is_kept_on_screen() -> None:
    """ADR-0007: the X11 branch moves "after clamping the frame geometry".

    `move()` positions the frame corner, so a window whose client fits at the
    bottom edge still hangs off by its title bar. Measured 2026-10-02 under
    Openbox on Xvfb: margins 2 x 27, and a client clamped to the bottom left
    the frame 27 pixels below the work area.
    """
    moved: list[tuple[int, int]] = []

    asked = place_window(
        Rect(0, LEFT.height - 600, 800, 600),
        screens=[LEFT],
        pid=1,
        move=lambda x, y: moved.append((x, y)),
        state_dir=Path("/nonexistent"),
        environ=X11,
        which=no_dbus_send,
        frame_margins=(2, 27),
    )

    assert moved == [(0, LEFT.height - 600 - 27)]
    assert asked == Rect(0, LEFT.height - 600 - 27, 800, 600)


def test_on_x11_an_oversized_window_hands_back_a_client_size_that_fits_framed() -> None:
    """The size handed back is the CLIENT size, so the caller's resize plus the
    decoration lands exactly on the screen rather than past it."""
    asked = place_window(
        Rect(50, 60, LEFT.width * 3, LEFT.height * 3),
        screens=[LEFT],
        pid=1,
        move=lambda x, y: None,
        state_dir=Path("/nonexistent"),
        environ=X11,
        which=no_dbus_send,
        frame_margins=(2, 27),
    )

    assert asked == Rect(0, 0, LEFT.width - 2, LEFT.height - 27)


def test_on_wayland_the_frame_margins_change_nothing(tmp_path: Path) -> None:
    """The KWin script adds the decoration itself (`kwin_script`), so the
    client rectangle it is handed must not be shrunk a second time."""
    run = FakeRun()

    asked = place_window(
        Rect(300, 400, 800, 600),
        screens=[LEFT],
        pid=99,
        move=lambda x, y: None,
        state_dir=tmp_path,
        environ=WAYLAND,
        which=have_dbus_send,
        run=run,
        frame_margins=(2, 27),
    )

    assert asked == Rect(300, 400, 800, 600)


# --- LWSM-1669: the frame stays inside the usable area ------------------------


def placed_by_kwin(js: str, areas: list[Rect], *, on: int = 0) -> Rect:
    """The frame `js` gives our window when a stand-in for KWin runs it.

    The window is on screen `on`, with 4 x 28 of decoration. Each screen has a
    panel 30 high above its usable area and one 40 high below it.
    """
    from PySide6.QtQml import QJSEngine

    engine = QJSEngine()
    shapes = [dataclasses.asdict(area) for area in areas]
    result = engine.evaluate(
        f"""
        var areas = {json.dumps(shapes)};
        var ours = {{ pid: 99, transientFor: null,
                      frameGeometry: {{ x: 0, y: 0, width: 304, height: 228 }},
                      clientGeometry: {{ x: 2, y: 26, width: 300, height: 200 }} }};
        var KWin = {{ PlacementArea: 0 }};
        var workspace = {{
            currentDesktop: "one",
            screens: areas.map(function (area, i) {{
                return {{ index: i, geometry: {{ x: area.x, y: area.y - 30,
                          width: area.width, height: area.height + 70 }} }};
            }}),
            windowList: function () {{ return [ours]; }},
            clientArea: function (option, what, desktop) {{
                return areas[what === ours ? {on} : what.index];
            }}
        }};
        {js}
        JSON.stringify(ours.frameGeometry)
        """
    )
    assert not result.isError(), result.toString()
    return Rect(**json.loads(result.toString()))


@pytest.mark.gui
@pytest.mark.parametrize("centre", [False, True])
def test_a_window_as_big_as_the_screen_is_framed_inside_the_usable_area(
    qapp, centre: bool
) -> None:
    """Qt tells a Wayland client of no panel, so the size sent is the screen's;
    the title bar came on top of that."""
    area = Rect(0, 30, 1280, 730)

    frame = placed_by_kwin(
        kwin_script(Rect(0, 0, 1280, 800), pid=99, centre=centre), [area]
    )

    assert frame == area


@pytest.mark.gui
def test_a_remembered_position_is_kept_on_its_own_screen(qapp) -> None:
    """Bounded by the screen it lies on, not by the one KWin opened it on."""
    areas = [Rect(0, 0, 1280, 760), Rect(1280, 0, 1920, 1040)]

    inside = placed_by_kwin(kwin_script(Rect(1500, 100, 800, 600), pid=99), areas)
    low = placed_by_kwin(kwin_script(Rect(1500, 480, 800, 600), pid=99), areas)

    assert inside == Rect(1500, 100, 804, 628)
    assert low == Rect(1500, 412, 804, 628)
