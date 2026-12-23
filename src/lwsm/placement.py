"""Putting the window where the user left it, and back in the middle on ask.

Core, and — unlike every other core module — it imports no Qt at all, not even
`QtCore`. That is not tidiness: the arithmetic below is the security boundary
ADR-0007 describes, and a boundary worth testing is worth testing without a
display, a `QApplication` or an event loop.

**Under Wayland an application may not place its own window.** The compositor
owns placement, so `QWidget.move()` is accepted and then silently ignored —
the worst failure shape there is, because the code looks right and a test
asserting "we called `move()`" passes while the window does not move. KDE
exposes a scripting interface over D-Bus, and a script running *inside* KWin
**is** the compositor, so it may place windows. The app asks; KWin acts.

ADR-0007's observation is the one worth keeping: restoring to remembered
coordinates and centring are **the same operation with different targets**, so
there is one code path here and one set of failure modes. `place_window` is
that path.

The technique is transcribed from `OneUp/oneup/gui/placement.py` on this
machine — the working solution the ADR points at, which has since moved out of
the `updater.py` lines the ADR cites. Two things are deliberately not copied:
that app writes its script into the shared temp directory, and it looks for
`workspace.windowList()` alone, which is Plasma 6's spelling.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from lwsm import applog

log = applog.get_logger(__name__)


# The budget for asking KWin — for the WHOLE exchange, not for each call in it.
# KWin is normally instant, but this runs on the GUI thread during startup, and
# a compositor that has wedged must not take the window with it: the app opening
# in the wrong place beats the app not opening.
#
# Per call it was three seconds each across three calls, so the sentence above
# bought nine (LWSM-1240). That is not the rare case it reads as — an absent
# service is the FAST one, answering `ServiceUnknown` immediately, so the slow
# path is precisely the wedged compositor the deadline exists for.
DBUS_TIMEOUT_S = 3.0

# How long a script stays loaded, and its file on disk, after it is started.
# `Scripting.start` only queues it and KWin reads the file later, so cleaning up
# at once can beat the read and lose the placement (LWSM-1483, LWSM-1654).
KWIN_SCRIPT_KEEP_S = 3.0

# How long a quit may wait for the calls that unload what is still loaded. They
# ask for no reply, so KWin being slow does not use it up.
QUIT_TIMEOUT_S = 0.5

# A script file this old was left by a copy of the app that was killed. Far past
# `KWIN_SCRIPT_KEEP_S`, so a file another running copy still needs is not it.
STALE_SCRIPT_S = 60.0


@dataclass(frozen=True)
class Rect:
    """A window rectangle in screen coordinates, as plain integers.

    Plain integers, not a `QRect`, for the same reason `settings.json` stores
    them rather than a `saveGeometry()` blob (ADR-0007): they are the values
    that go on disk, they are hand-editable there, and every one of them is
    interpolated into a script that runs inside the compositor.

    **The annotations are documentation, not a guard.** A frozen dataclass
    validates nothing, and `Rect("0); evil(); //", 0, 1, 1)` constructs
    (verified). What holds the guarantee is `settings._bounded_int_or_reason`
    on the way in and the `int()` calls in `kwin_script`'s template on the way
    out. Neither is redundant — this said the type could only hold integers,
    which reads as licence to delete the second.
    """

    x: int
    y: int
    width: int
    height: int

    @property
    def right(self) -> int:
        return self.x + self.width

    @property
    def bottom(self) -> int:
        return self.y + self.height

    def overlap(self, other: Rect) -> int:
        """Area shared with `other`. Zero when they do not touch."""
        wide = min(self.right, other.right) - max(self.x, other.x)
        tall = min(self.bottom, other.bottom) - max(self.y, other.y)
        return wide * tall if wide > 0 and tall > 0 else 0


def pair_or_none(first: int | None, second: int | None) -> tuple[int, int] | None:
    """Both, or nothing — half a position is not a position.

    `settings.load` reads each field on its own and refuses each on its own, so
    a hand-edited file can arrive with an `x` and no `y`. There is no safe way
    to invent the other: defaulting a coordinate to 0 puts the window in the
    corner, and substituting the current width restores a size the window was
    never at. Falling back to the default is the one answer that is not a
    guess.

    **Position and size are separate pairs and not one rectangle**, because
    they are separately knowable. Under Wayland a client is never told where
    it is — measured 2026-08-21, KWin reported this app's window at 640,480
    while Qt reported 0,0 — so a session there can record a size and cannot
    record a position. Joined into one rectangle, the missing half would take
    the size down with it and the window would forget a size it knew.
    """
    if first is None or second is None:
        return None
    return (first, second)


def position_is_readable(environ: dict[str, str] | None = None) -> bool:
    """Whether this session can tell us where our own window is.

    The mirror of `placement_available`, and the asymmetry is the point:
    **setting** a position under Wayland works, through KWin, and **reading**
    one is not possible at all. Wayland gives a client no global coordinates,
    so Qt answers 0,0 forever — which is a plausible position, not an error,
    and would be saved as though it were true.

    So a Wayland session remembers size and maximised state and leaves the
    stored position alone. That is what KDE's own applications do, and it is
    why `saveGeometry()`/`restoreGeometry()` loses position there. A position
    that IS in the file — recorded under X11, or typed in by hand — is still
    restored on Wayland, because placement and reading are different problems.

    An explicit `XDG_SESSION_TYPE=x11` decides it, whatever `WAYLAND_DISPLAY`
    says: `on_wayland` lets a stray one win because a wrong Wayland answer
    PLACES honestly, but here it cost an X11 session every position it would
    have recorded (review-code 2026-10-08 L05-L4).
    """
    env = os.environ if environ is None else environ
    if env.get("XDG_SESSION_TYPE", "").lower() == "x11":
        return True
    return not on_wayland(environ)


def centre_in(area: Rect, width: int, height: int) -> Rect:
    """A `width` x `height` rectangle in the middle of `area`.

    Not clamped here — `clamp_to_screens` is what does that, and doing it twice
    would mean two answers to the same question.
    """
    return Rect(
        x=area.x + (area.width - width) // 2,
        y=area.y + (area.height - height) // 2,
        width=width,
        height=height,
    )


def clamp_to_screens(target: Rect, screens: Sequence[Rect]) -> Rect:
    """`target` moved and shrunk until it lies inside one of `screens`.

    ADR-0007 requires this for correctness — a window remembered on a monitor
    that is no longer attached must not be restored off-screen, where the user
    cannot reach it to fix it. It also bounds what a hand-edited
    `settings.json` can ask for: what reaches the KWin script is a rectangle
    that fits a real screen.

    **That bound is on the CLIENT rectangle, not on the frame.** The script
    adds the decoration margins after this runs, and bounds the frame itself.
    The injection half of the boundary is a separate guarantee and is untouched by
    that — see `Rect` for where it actually lives.

    The screen chosen is the one the remembered rectangle **overlaps most**,
    which keeps a window that straddles two monitors on the one it was mostly
    on. Overlapping none at all — the unplugged-monitor case — falls back to
    the first screen, since there is no better claim to make and any attached
    screen beats none.

    With no screens at all there is nothing to clamp against, so the target is
    returned unchanged. That is the headless case, and refusing to place a
    window because Qt reported no screens would be a worse answer than trying.
    """
    if not screens:
        return target
    home = max(screens, key=target.overlap)
    if target.overlap(home) == 0:
        home = screens[0]

    width = min(target.width, home.width)
    height = min(target.height, home.height)
    # `max` after `min`, so a window as wide as the screen lands at the screen's
    # own left edge rather than at a negative coordinate.
    x = max(home.x, min(target.x, home.right - width))
    y = max(home.y, min(target.y, home.bottom - height))
    return Rect(x=x, y=y, width=width, height=height)


def on_wayland(environ: dict[str, str] | None = None) -> bool:
    """Two platform signals, OR-ed: `XDG_SESSION_TYPE`, or a `WAYLAND_DISPLAY`.

    ADR-0007 specified `XDG_SESSION_TYPE` alone. That variable is routinely
    absent — this project's own `conftest.py` pins it *because* the CI runner
    has it unset — and absent then read as X11 (LWSM-1239). A `systemd --user`
    unit, a shell that scrubbed its environment, or an `XDG_SESSION_TYPE=tty`
    under a session manager therefore took the X11 branch on a real Wayland
    session, where the compositor discards the move and `place_window` still
    returns the rectangle it asked for: ADR-0007's own "worst possible failure
    shape", a placement reported as done that never happened.

    **OR-ed rather than ranked, because the two errors do not cost the same.**
    A wrong False is that silent success. A wrong True asks KWin, which either
    works — KWin scripts run on KDE X11 too — or fails and degrades honestly
    down the path this ADR already specifies. So the permissive combination is
    the safe one here, which is the same reasoning `appearance.py` uses to
    answer False on every failure, pointed the other way because its costs
    point the other way.

    `environ` is injected so a test can drive both session types without
    mutating the process it runs in — which is what ADR-0007 asks the
    verification to do.
    """
    env = os.environ if environ is None else environ
    if env.get("XDG_SESSION_TYPE", "").lower() == "wayland":
        return True
    # Truthiness, not membership: an exported-but-blank variable names no
    # display, and reading it as one would put every scrubbed environment on
    # the Wayland branch rather than only the Wayland ones.
    return bool(env.get("WAYLAND_DISPLAY", ""))


def kwin_on_bus(
    run: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    *,
    timeout: float = DBUS_TIMEOUT_S,
) -> bool | None:
    """Whether anything owns `org.kde.KWin` on the session bus.

    The only placement this module can ask for under Wayland is a KWin script,
    so on GNOME or a wlroots compositor the Centre action could only fail.
    ADR-0007 has it disabled there (L2-L2). Unreadable is False: if the bus
    cannot be asked, neither can KWin. A timeout is None, not False: the bus
    may only be slow.

    `timeout` is what is left of the window's startup budget (LWSM-1484), so
    none left is not asked at all. That answers None, "not asked", rather than
    False: the budget runs out at login while the portal starts, on a desktop
    whose KWin is there, and a no would turn placement off for the session
    (LWSM-1520). The caller asks again.
    """
    if timeout <= 0:
        log.info("no startup time left to ask the session bus whether KWin runs")
        return None
    runner = subprocess.run if run is None else run
    try:
        result = runner(
            [
                "dbus-send",
                "--session",
                "--print-reply",
                "--dest=org.freedesktop.DBus",
                "/org/freedesktop/DBus",
                "org.freedesktop.DBus.NameHasOwner",
                "string:org.kde.KWin",
            ],
            capture_output=True,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired:
        # Not answered, like the contrast read's timeout: a no here would turn
        # placement off for the session (LWSM-1532). The caller asks again.
        log.warning("the session bus did not say in time whether KWin runs")
        return None
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("could not ask the session bus whether KWin runs: %s", exc)
        return False
    if result.returncode != 0:
        log.warning(
            "the session bus would not say whether KWin runs: %s",
            result.stderr.decode("utf-8", "replace").strip()
            or f"exit status {result.returncode}",
        )
        return False
    return b"boolean true" in (result.stdout or b"")


def placement_available(
    environ: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    has_kwin: Callable[[], bool | None] | None = None,
) -> bool | None:
    """Whether asking for a position can do anything at all.

    `which=None` rather than `which=shutil.which`, and the difference is not
    cosmetic: a default argument is bound when the function is DEFINED, so a
    `monkeypatch.setattr(shutil, "which", ...)` never reaches one and the test
    silently measures the developer's own machine. Resolving it in the body is
    what makes the real environment patchable — which a test of the
    disabled-action branch has no other way to reach, since that branch
    depends on a tool being absent. Cost one cycle on 2026-08-21.

    False only where the session is Wayland and there is no KWin to ask —
    `dbus-send` is missing, or nothing owns `org.kde.KWin` (L2-L2). There the
    compositor owns placement and we have no way to ask it, so the Centre
    action is disabled and says why rather than being offered and doing
    nothing (ADR-0007). None is `kwin_on_bus`'s "not asked", passed through.

    Off Wayland this is optimistic on purpose. `move()` works under X11, and
    under a Wayland compositor that is not KWin it does not — but nothing
    distinguishes those two from inside the process, and refusing to try would
    disable the action on every X11 session to be honest about GNOME.
    """
    if not on_wayland(environ):
        return True
    if not (shutil.which if which is None else which)("dbus-send"):
        return False
    return (kwin_on_bus if has_kwin is None else has_kwin)()


def kwin_script(target: Rect, pid: int, centre: bool = False) -> str:
    """The one-shot script KWin runs, with `target` interpolated as numbers.

    **Every value reaching this template is an `int` before it arrives**, which
    is what `Rect` and `clamp_to_screens` are for. `loadScript` takes a path,
    so the app writes JavaScript for KWin to execute; string-formatted, an `x`
    of ``0); <arbitrary JS> //`` would run **inside KWin's scripting engine**,
    which can move and close every window on the desktop, read window titles,
    and reach `callDBus`. `settings.json` is deliberately hand-editable, so
    that string is a plausible thing to find in it.

    **`target.width` and `target.height` are a CLIENT size; the decoration is
    added inside the script.** Three measurements got to that, all against
    real KWin on this machine's Plasma 6 Wayland session on 2026-08-21, and
    each refuted the reasoning before it.

    First this preserved the window's current size by reading
    `c.frameGeometry.width` back, on the reasoning that ADR-0007 hands the
    size to `resize()` on every platform and only placement is refused. A
    window whose remembered size was 700x500 came back at 239x216 — its
    undecorated minimum — with the position exact: **KWin's geometry write is
    authoritative**, so once this script says the window is 239x216 the
    client's own later `resize` is configured straight back to it. Swapping
    the order does not help; it is not a race.

    Then the caller converted, adding the decoration it measured off its own
    window. At the moment placement runs the window is not decorated yet, so
    that margin is zero and the frame came back 700x500 — leaving a 472-pixel
    client area, which `closeEvent` would then store and shrink again by 28
    pixels on every launch.

    So the conversion happens **here**, where the decoration is known:
    `c.clientGeometry` is the client area and `c.frameGeometry` the frame, and
    KWin has both correct at the moment the script runs (measured: frame
    700x500, client 700x472). A KWin too old to expose `clientGeometry` falls
    back to sending the size unconverted, which is what an undecorated window
    wants anyway.

    Windows are matched by our own PID, and transients are skipped so a dialog
    that happens to come first is never placed instead of the main window.
    `clientList` is Plasma 5's spelling and `windowList` Plasma 6's; OneUp
    claims both and calls only the second.

    **`centre=True` lets KWin choose the spot, and only KWin can.** Under
    Wayland Qt reports no work area at all — measured 2026-09-06 on Plasma 6,
    `availableGeometry()` equalled `geometry()` at 3840x2160, while the same
    screen under xcb reported 3840x2114, the 46 px this desktop's panel
    reserves. So `_screens()` being panel-aware buys nothing there and a
    centred window sits low by half the panel (LWSM-1241). Inside the script
    `workspace.clientArea` returned 3840x2114, matching X11 exactly.

    **The enum is on the `KWin` global, not on `workspace`.** ADR-0007
    specifies `workspace.PlacementArea` verbatim; that is `undefined` in
    Plasma 6 (measured), and the call works only because `undefined` coerces
    to 0 and `PlacementArea` is 0. Read from `KWin` with a fallback to the
    literal, so a KWin without the global still gets the right area rather
    than an accident.

    Restoring a remembered position never takes this branch: that is an
    absolute coordinate the user chose, and re-centring it would discard it.

    **Either way the frame is kept inside the usable area**, shrunk and moved no
    more than that takes. The caller cannot: it knows neither the decoration nor
    the panels, so a size as big as the screen put the title bar or the bottom
    of the window out of reach (LWSM-1669).
    """
    if centre:
        # `Math.round`, so an odd leftover pixel goes the same way every time
        # rather than depending on the engine's truncation.
        find_area = "    area = workspace.clientArea(pa, c);"
        spot = """\
    var x = area.x + Math.round((area.width - (fw)) / 2);
    var y = area.y + Math.round((area.height - (fh)) / 2);"""
    else:
        # The screen the spot lies on, which need not be the one KWin opened the
        # window on. A KWin that lists no screens leaves the target as it is.
        find_area = f"""\
    var x = {int(target.x)};
    var y = {int(target.y)};
    var screens = workspace.screens || [];
    for (var s = 0; s < screens.length; s++) {{
        var g = screens[s].geometry;
        if (x >= g.x && x < g.x + g.width && y >= g.y && y < g.y + g.height)
            area = workspace.clientArea(pa, screens[s], workspace.currentDesktop);
    }}"""
        spot = ""

    return f"""\
var wins = (workspace.windowList ? workspace.windowList()
                                 : workspace.clientList());
for (var i = 0; i < wins.length; i++) {{
    var c = wins[i];
    if (c.pid !== {int(pid)} || c.transientFor) continue;
    var dw = 0, dh = 0;
    if (c.clientGeometry) {{
        dw = c.frameGeometry.width - c.clientGeometry.width;
        dh = c.frameGeometry.height - c.clientGeometry.height;
    }}
    var fw = {int(target.width)} + dw, fh = {int(target.height)} + dh;
    var pa = (typeof KWin !== "undefined") ? KWin.PlacementArea : 0;
    var area = null;
{find_area}
    if (area) {{
        fw = Math.min(fw, area.width);
        fh = Math.min(fh, area.height);
    }}
{spot}
    if (area) {{
        x = Math.max(area.x, Math.min(x, area.x + area.width - fw));
        y = Math.max(area.y, Math.min(y, area.y + area.height - fh));
    }}
    c.frameGeometry = {{ x: x, y: y, width: fw, height: fh }};
    break;
}}
"""


@dataclass(frozen=True)
class _StartedScript:
    """A script KWin was given, waiting to be unloaded and its file deleted."""

    runner: Callable[..., subprocess.CompletedProcess[bytes]]
    timer: threading.Timer


# By file. Each entry leaves once: `dict.pop` decides between the timer's thread
# and a quit.
_started: dict[Path, _StartedScript] = {}


def _script_name(path: Path) -> str:
    """The name KWin knows the script in `path` by.

    Taken from the file's own random name, so no two placements share one: KWin
    refuses a load under a name still loaded. It also lets a leftover file say
    which script to unload.
    """
    return f"lwsm_{path.stem}"


def _call_kwin(
    runner: Callable[..., subprocess.CompletedProcess[bytes]],
    timeout: float,
    method: str,
    *arguments: str,
    reply: bool = True,
) -> bytes | None:
    """One call to KWin's scripting service: its reply, or None. Never raises.

    A timeout or an OS error is the call not landing, the same as a nonzero
    status. With `reply=False` the message is sent and KWin is not waited for.
    """
    argv = [
        "dbus-send",
        "--session",
        "--dest=org.kde.KWin",
        "--print-reply" if reply else "--type=method_call",
        "/Scripting",
        f"org.kde.kwin.Scripting.{method}",
        *(f"string:{argument}" for argument in arguments),
    ]
    try:
        # An argument vector, never a shell string (`coding-overrides.md § O4`).
        result = runner(argv, capture_output=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.warning("KWin did not answer %s: %s", method, exc)
        return None
    if result.returncode != 0:
        # `dbus-send` puts the reason on stderr, which is why the calls capture
        # output they otherwise never read.
        log.warning(
            "KWin would not accept %s: %s",
            method,
            result.stderr.decode("utf-8", "replace").strip()
            or f"exit status {result.returncode}",
        )
        return None
    return result.stdout or b""


def _delete_script_file(path: Path) -> None:
    """Delete `path`, logging a failure: these are files the compositor
    executes, so one left behind is worth a line (LWSM-1277)."""
    try:
        path.unlink(missing_ok=True)
    except OSError as exc:
        log.warning("could not delete the KWin script %s: %s", path, exc)


def _drop_later(
    path: Path, runner: Callable[..., subprocess.CompletedProcess[bytes]]
) -> None:
    """Unload the script in `path` and delete it once KWin has had time to run it.

    On a thread, because the caller is the GUI thread. A daemon one, so a quit
    does not wait for it: `drop_pending_scripts` does its work then.
    """
    timer = threading.Timer(KWIN_SCRIPT_KEEP_S, _drop_script, args=(path,))
    timer.daemon = True
    _started[path] = _StartedScript(runner, timer)
    try:
        timer.start()
    except RuntimeError as exc:
        # No thread to be had. The placement stands, and the quit cleans up.
        log.warning("could not schedule the KWin script's cleanup: %s", exc)


def _drop_script(path: Path) -> None:
    """The timer's half: unload and delete one script, then clear leftovers."""
    script = _started.pop(path, None)
    if script is None:
        return
    _call_kwin(script.runner, DBUS_TIMEOUT_S, "unloadScript", _script_name(path))
    _delete_script_file(path)
    _clear_stale_scripts(path.parent, script.runner)


def _clear_stale_scripts(
    state_dir: Path, runner: Callable[..., subprocess.CompletedProcess[bytes]]
) -> None:
    """Unload and delete the scripts a killed copy of the app left behind.

    By age, so another running copy's script is left alone (`STALE_SCRIPT_S`).
    """
    oldest_kept = time.time() - STALE_SCRIPT_S
    for path in state_dir.glob("place-*.js"):
        try:
            stale = path not in _started and path.lstat().st_mtime < oldest_kept
        except OSError:  # deleted since the listing
            continue
        if stale:
            _call_kwin(runner, DBUS_TIMEOUT_S, "unloadScript", _script_name(path))
            _delete_script_file(path)


def drop_pending_scripts() -> None:
    """Unload and delete every script still waiting, now. For a quit.

    A script that has not run yet is lost, which costs nothing: the window it
    would move is gone. KWin is not waited for, and the calls share
    `QUIT_TIMEOUT_S`, so a wedged desktop does not hold the quit up.
    """
    deadline = time.monotonic() + QUIT_TIMEOUT_S
    for path in list(_started):
        script = _started.pop(path, None)
        if script is None:  # its timer got there first
            continue
        script.timer.cancel()
        remaining = deadline - time.monotonic()
        if remaining > 0:
            _call_kwin(
                script.runner,
                remaining,
                "unloadScript",
                _script_name(path),
                reply=False,
            )
        _delete_script_file(path)


def run_kwin_script(
    js: str,
    state_dir: Path,
    run: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
) -> bool:
    """Load and start a one-shot KWin script. True if it was asked.

    True means the load and the start were made and accepted, **never
    that the window moved** — KWin reports nothing back about what the script
    did, and this module has no way to observe the result. The caller reads the
    window's own geometry if it wants to know, which is what ADR-0007's
    behavioural verification does.

    **Started with `Scripting.start`, never by the id `loadScript` answers.**
    KWin can give a new script the id of one still loaded, when scripts unload
    out of order, and every app on the desktop shares those ids. A `run` on
    `/Scripting/Script<id>` then reaches the older script and ours never runs
    (LWSM-1654). `start` runs every loaded script that has not run yet, and
    only queues it, so the script outlives this call: `_drop_later` unloads it.

    A nonzero exit status is the only failure `dbus-send` reports, and it means
    the CALL did not land: off KWin the session bus answers `ServiceUnknown`,
    and discarding that left the Centre action offered and doing nothing, which
    ADR-0007 forbids in as many words (LWSM-1170). Measured against real KWin on
    2026-08-25, the status says nothing about the script itself — a `loadScript`
    naming a file that does not exist still exits 0, as does an `unloadScript`
    for a name never registered. A refused load says so only in its reply.

    The script goes to a private temporary file in an owner-only state
    directory at 0600 (`tempfile`'s mode), not to a predictable path: between
    writing it and KWin reading it, a predictable path is a symlink-replacement
    target, and what would be swapped in is a file the compositor executes.

    `run` is injected so a test can drive the Wayland branch without a
    compositor. Failure is a warning and a `False`, never an exception: a
    window in the wrong place is a nuisance, and a traceback out of a startup
    path is not.
    """
    # Resolved here, not in the signature, for `placement_available`'s reason:
    # a default argument is bound at definition time and no monkeypatch of the
    # module reaches it.
    runner = subprocess.run if run is None else run
    path: Path | None = None
    # One deadline for both calls: this is the GUI thread.
    deadline = time.monotonic() + DBUS_TIMEOUT_S

    def ask(method: str, *arguments: str) -> bytes | None:
        """One call inside the shared budget: its reply, or None."""
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            # Refused rather than given a fresh budget: restarting the clock per
            # call is what the shared deadline exists to stop.
            log.warning(
                "KWin did not answer within %.1fs; gave up before %s",
                DBUS_TIMEOUT_S,
                method,
            )
            return None
        return _call_kwin(runner, remaining, method, *arguments)

    try:
        # `applog`'s, not a third copy: `mkdir(parents=True, mode=0o700)` sets
        # the mode on the leaf alone and leaves every parent it created at the
        # umask default (measured 0o755 again on 2026-08-25), and `exist_ok`
        # accepts a directory already left loose. That function creates each
        # component explicitly and re-chmods the leaf. `supervisor.py` reaches
        # for the same private name for the same tree.
        applog.prepare_state_dir(state_dir)
        with tempfile.NamedTemporaryFile(
            "w",
            encoding="utf-8",
            suffix=".js",
            prefix="place-",
            dir=state_dir,
            delete=False,
        ) as script:
            # Before the write, so a write that fails still cleans up.
            path = Path(script.name)
            script.write(js)

        loaded = ask("loadScript", str(path), _script_name(path))
        if loaded is None:
            return False
        if b"int32 -1" in loaded:
            log.warning("KWin refused to load the placement script")
            return False
        return ask("start") is not None
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        log.warning("could not ask KWin to place the window: %s", exc)
        return False
    finally:
        # After a failure too: a load that timed out may still land in KWin, and
        # the unload is sent after it with a budget of its own.
        if path is not None:
            _drop_later(path, runner)


def place_window(
    target: Rect,
    *,
    screens: Sequence[Rect],
    pid: int,
    move: Callable[[int, int], None],
    state_dir: Path,
    environ: dict[str, str] | None = None,
    which: Callable[[str], str | None] | None = None,
    run: Callable[..., subprocess.CompletedProcess[bytes]] | None = None,
    centre: bool = False,
    frame_margins: tuple[int, int] = (0, 0),
) -> Rect | None:
    """Ask for `target`, and return the rectangle actually asked for.

    One path for both jobs ADR-0007 names — restoring a remembered position and
    centring — because they differ only in how the target was computed. The
    clamp happens here rather than in either caller, so neither can forget it.

    `None` means placement was not attempted: either the session cannot honour
    it (`placement_available`), or the ask itself failed. The caller reports
    that rather than leaving the user with an action that appears to work.

    `move` is the X11 half, injected because performing it needs `QtWidgets`
    and this module may not import it (`coding-overrides.md § O1`). It is a seam in the
    testing sense too — `place_window` is then drivable with no window at all.

    **The caller applies the SIZE, on every platform; this applies only the
    position.** The Wayland branch does send width and height into the KWin
    script, because KWin's geometry write is authoritative and a script that
    did not carry the size would have KWin impose its own — but that is how
    the position gets applied there, not a second job. The X11 branch moves
    and nothing else, and there is deliberately no `resize` seam beside
    `move` (LWSM-1242).

    **On X11 the FRAME is what is clamped** (ADR-0007, LWSM-1354). `move()`
    positions the frame corner, so `frame_margins` — the decoration's width
    and height, frame minus client — is added before the clamp and taken off
    the size handed back, which stays a CLIENT size. Measured under Openbox
    on Xvfb, 2026-10-02: margins 2 x 27, and a client-only clamp left the
    frame 27 pixels below the work area. Wayland ignores it: the KWin script
    adds the decoration itself.

    That is not a lost clamp. `MainWindow._restore_size_and_state` applies
    `_bounded_to_screen` — to the screen's whole available area — before
    calling here and on every platform, so ADR-0007's "sized larger than the
    current display" case is already closed, and no less tightly than
    `clamp_to_screens` would close it. What makes that safe is the return
    value: the rectangle handed back carries the CLAMPED size, so a caller
    that has not bounded its own has been told what to apply.

    `centre=True` changes the WAYLAND branch only, and the asymmetry is the
    measurement rather than an oversight: X11 gives Qt a panel-aware
    `availableGeometry`, so the caller's own centre is already right there,
    while Wayland gives it the whole screen and only KWin knows the work area
    (LWSM-1241). On that one path the returned rectangle's x and y are what
    was COMPUTED rather than where the window lands — KWin decides that from
    the work area, and this module cannot read a position back under Wayland
    anyway. The size and the not-`None` are what the caller uses.
    """
    # KWin's presence is not re-asked here: the script's own calls answer
    # `ServiceUnknown` without it, and fail honestly (LWSM-1170). The window
    # keeps its build-time answer and does not call this on a no (LWSM-1484).
    if not placement_available(environ, which, has_kwin=lambda: True):
        return None
    # Guarded (LWSM-1277). `clamp_to_screens` and `kwin_script` do arithmetic
    # and formatting on `target`'s fields, and `move` is a Qt call — none of
    # which was inside a handler, so a `Rect` whose fields are not integers
    # raised straight out of a startup path. `run_kwin_script`'s own docstring
    # sets the standard this broke: "a window in the wrong place is a nuisance,
    # and a traceback out of a startup path is not."
    #
    # Reachable only one caller away rather than today: `settings` coerces
    # stored coordinates through `_bounded_int_or_reason`, so the remembered
    # path cannot deliver a bad Rect. A centre target is computed here from
    # screen geometry, and a future third caller has nothing warning it.
    #
    # Narrow on purpose — `TypeError` and `ValueError` are what a non-integer
    # field raises. A wider catch here would hide a real bug in the arithmetic,
    # which is ADR-0007's security boundary.
    try:
        asked = clamp_to_screens(target, screens)
        if on_wayland(environ):
            runner = subprocess.run if run is None else run
            script = kwin_script(asked, pid, centre=centre)
            if not run_kwin_script(script, state_dir, runner):
                return None
        else:
            dw, dh = frame_margins
            framed = clamp_to_screens(
                Rect(target.x, target.y, target.width + dw, target.height + dh),
                screens,
            )
            move(framed.x, framed.y)
            asked = Rect(framed.x, framed.y, framed.width - dw, framed.height - dh)
    except (TypeError, ValueError, OverflowError) as exc:
        # `OverflowError` is `int()` of an infinite coordinate, which reaches
        # the script unclamped when there are no screens (L05-L5).
        log.warning("could not compute a placement for %r: %s", target, exc)
        return None
    return asked
