"""LWSM-1548 — the self-update's core: no Qt, no network, a throwaway key.

INV-1, INV-2, INV-3, INV-4, INV-5, INV-7, INV-8 and INV-9 of
`docs/specs/LWSM-1548-appimage-self-update.md`.
"""

from __future__ import annotations

import ast
import base64
import logging
import os
import select
import signal
import stat
import subprocess
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.serialization import Encoding, PublicFormat

from lwsm import service, supervisor, update, update_key
from lwsm.update import (
    Release,
    UpdateInstallError,
    UpdateVerificationError,
    changelog,
    install,
    install_kind,
    offer,
    parse_version,
    releases_from_json,
    verify,
)


def _b64(key: Ed25519PrivateKey) -> str:
    raw = key.public_key().public_bytes(Encoding.Raw, PublicFormat.Raw)
    return base64.b64encode(raw).decode()


@pytest.fixture
def signing_key(monkeypatch) -> Ed25519PrivateKey:
    """A throwaway pair, its public half patched in as the committed key."""
    key = Ed25519PrivateKey.generate()
    monkeypatch.setattr(update_key, "RELEASE_PUBLIC_KEY_B64", _b64(key))
    return key


def _release(version: str, *, signed: bool = True, body: str = "") -> Release:
    v = parse_version(version)
    assert v is not None
    base = f"https://example.invalid/LocalWebServerManager-{version}-x86_64.AppImage"
    return Release(v, body, base, base + ".sig" if signed else None, 1)


# INV-1


def test_a_temporary_file_a_killed_install_left_is_swept(tmp_path: Path) -> None:
    """LWSM-1615 (review row 09.3). A kill or power cut mid-write skips
    install's cleanup and leaves a hidden `.lwsm-update-*` of up to 256 MiB
    beside the AppImage. The sweep removes an old one; a young one may be
    another copy's write in progress, and a link or a non-matching name is
    not ours.

    Dies on not sweeping."""
    appimage = tmp_path / "LocalWebServerManager.AppImage"
    appimage.write_bytes(b"app")
    old = tmp_path / ".lwsm-update-abc123"
    old.write_bytes(b"x" * 1000)
    hour_ago = time.time() - 3600
    os.utime(old, (hour_ago, hour_ago))
    young = tmp_path / ".lwsm-update-def456"
    young.write_bytes(b"x")
    other = tmp_path / ".lwsm-other"
    other.write_bytes(b"x")
    os.utime(other, (hour_ago, hour_ago))
    link = tmp_path / ".lwsm-update-link"
    link.symlink_to(other)
    os.utime(link, (hour_ago, hour_ago), follow_symlinks=False)

    assert update.sweep_leftovers(str(appimage)) == [old]

    assert not old.exists()
    assert young.exists() and other.exists() and link.is_symlink()
    assert appimage.read_bytes() == b"app"


def test_install_kind_is_appimage_only_for_a_frozen_real_file(tmp_path: Path) -> None:
    real = tmp_path / "app.AppImage"
    real.write_bytes(b"x")
    inside = (str(tmp_path / "mount"), str(tmp_path / "mount/usr/lib/lwsm/lwsm"))
    assert install_kind(True, str(real), *inside) == "appimage"
    assert install_kind(False, str(real), *inside) == "checkout"
    assert install_kind(True, None, *inside) == "checkout"
    assert install_kind(True, str(tmp_path / "missing"), *inside) == "checkout"
    assert install_kind(True, str(tmp_path), *inside) == "checkout"


@pytest.mark.parametrize("appdir", [None, "", "other", "mount/usr/lib/lwsm/lw"])
def test_another_applications_appimage_is_not_this_one(
    tmp_path: Path, appdir: str | None
) -> None:
    """LWSM-1670: an unpacked copy started from a terminal that is itself an
    AppImage inherits that one's variables, and an update overwrote its file."""
    theirs = tmp_path / "Terminal.AppImage"
    theirs.write_bytes(b"x")
    where = str(tmp_path / appdir) if appdir else appdir
    ours = str(tmp_path / "mount/usr/lib/lwsm/lwsm")

    assert install_kind(True, str(theirs), where, ours) == "checkout"


def test_a_mount_reached_through_a_link_is_still_this_appimage(tmp_path: Path) -> None:
    """`TMPDIR` can be a link, and either path can have it followed."""
    real = tmp_path / "lwsm.AppImage"
    real.write_bytes(b"x")
    (tmp_path / "mount").mkdir()
    (tmp_path / "link").symlink_to("mount")

    for mount, runs_from in (("link", "mount"), ("mount", "link")):
        where = (str(tmp_path / mount), str(tmp_path / runs_from / "lwsm"))
        assert install_kind(True, str(real), *where) == "appimage"


# INV-2


@pytest.mark.parametrize(
    ("tag", "expected"),
    [
        ("0.6.0", (0, 6, 0)),
        ("v0.6.0", (0, 6, 0)),
        ("V10.0.12", (10, 0, 12)),
        ("0.6.0-rc.1", None),
        ("0.6", None),
        ("0.6.0.1", None),
        ("latest", None),
        ("0.¹.0", None),
        ("", None),
        ("vv0.6.0", None),
        ("0. 6.0", None),
        ("0.6." + "9" * 5000, None),
        ("0.6." + "9" * 10, None),
    ],
)
def test_parse_version_accepts_three_ascii_numbers_only(tag, expected) -> None:
    assert parse_version(tag) == expected


# INV-3


def test_parse_version_never_raises_on_a_huge_number() -> None:
    # int() refuses 4301+ digits with ValueError; the function promises None.
    assert parse_version("1." + "1" * 4301 + ".0") is None


def _entry(tag: str, **overrides) -> dict:
    version = tag.lstrip("v")
    name = f"LocalWebServerManager-{version}-x86_64.AppImage"
    entry = {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "body": f"notes {version}",
        "assets": [
            {
                "name": name,
                "browser_download_url": f"https://github.invalid/{name}",
                "size": 1234,
            },
            {
                "name": name + ".sig",
                "browser_download_url": f"https://github.invalid/{name}.sig",
                "size": 64,
            },
        ],
    }
    entry.update(overrides)
    return entry


def test_releases_from_json_refuses_a_non_list() -> None:
    assert releases_from_json({"message": "API rate limit exceeded"}) is None
    assert releases_from_json("[]") is None
    assert releases_from_json(None) is None
    assert releases_from_json([]) == []


def test_releases_from_json_drops_every_bad_kind() -> None:
    older = _entry("v0.5.1")
    # An older version's file attached to a newer tag: matched by suffix alone
    # it would count, which is the trap the exact name closes.
    misnamed = _entry("v0.9.0")
    misnamed["assets"] = older["assets"]
    insecure = _entry("v0.8.0")
    for asset in insecure["assets"]:
        asset["browser_download_url"] = asset["browser_download_url"].replace(
            "https://", "http://"
        )
    data = [
        _entry("v0.6.0"),
        _entry("v0.7.0", draft=True),
        _entry("v0.7.1", prerelease=True),
        "not a dict",
        _entry("v1.0.0-rc.1"),
        _entry("v0.6.5", tag_name=7),
        _entry("v0.6.6", assets="nope"),
        _entry("v0.6.7", body=None),
        misnamed,
        insecure,
    ]
    found = {update.format_version(r.version): r for r in releases_from_json(data)}
    assert list(found) == ["0.9.0", "0.8.0", "0.6.7", "0.6.6", "0.6.0"]
    assert found["0.6.0"].appimage_url and found["0.6.0"].signature_url
    assert found["0.6.0"].appimage_size == 1234
    assert found["0.6.0"].body == "notes 0.6.0"
    assert found["0.9.0"].appimage_url is None
    assert found["0.9.0"].signature_url is None
    assert found["0.8.0"].appimage_url is None
    assert found["0.8.0"].signature_url is None
    assert found["0.6.6"].appimage_url is None
    assert found["0.6.7"].body == ""


def test_changelog_is_installed_exclusive_to_offered_inclusive() -> None:
    releases = [_release(v) for v in ("0.5.1", "0.8.0", "0.4.0", "0.6.0", "0.7.0")]
    got = changelog(releases, (0, 5, 1), (0, 7, 0))
    assert [r.version for r in got] == [(0, 7, 0), (0, 6, 0)]


def test_release_notes_are_cleaned_and_keep_their_lines() -> None:
    """LWSM-1553: notes are outside text, so the display cleaner runs on them,
    but a line break and a tab are their Markdown, not a forged line."""
    body = "# Fixed\r\n\r\n- one\r- two\n\tcode\x1b[31m red\u202e evil\u2028x\x85y"
    (release,) = releases_from_json([_entry("v0.6.0", body=body)])
    assert release.body == (
        "# Fixed\n\n- one\n- two\n\tcode\ufffd[31m red\ufffd evil\ufffdx\ufffdy"
    )


def test_lists_back_to_says_whether_every_newer_release_is_listed() -> None:
    """LWSM-1553: GitHub sends the newest releases only, so a list with nothing
    at or below the installed version may be missing some between."""
    releases = [_release(v) for v in ("0.7.0", "0.6.0", "0.5.1")]
    assert update.lists_back_to(releases, (0, 5, 1))
    assert update.lists_back_to(releases, (0, 5, 2))
    assert not update.lists_back_to(releases, (0, 5, 0))
    assert not update.lists_back_to([], (0, 5, 0))


# INV-4


def test_offer_takes_the_highest_signed_release(signing_key) -> None:
    installed = (0, 5, 1)
    unsigned_then_signed = [_release("0.7.0", signed=False), _release("0.6.0")]
    assert offer(unsigned_then_signed, installed, None).version == (0, 6, 0)
    assert offer(unsigned_then_signed, installed, (0, 6, 0)) is None
    newer = [_release("0.8.0"), _release("0.6.0")]
    assert offer(newer, installed, (0, 6, 0)).version == (0, 8, 0)
    both_signed = [_release("0.7.0"), _release("0.6.0")]
    assert offer(both_signed, installed, (0, 7, 0)) is None
    # A skip of a version no longer listed silences nothing older either.
    assert offer([_release("0.6.0")], installed, (0, 7, 0)).version == (0, 6, 0)
    assert offer([_release("0.5.1"), _release("0.4.0")], installed, None) is None


def test_offer_is_none_without_a_public_key(monkeypatch) -> None:
    monkeypatch.setattr(update_key, "RELEASE_PUBLIC_KEY_B64", "")
    assert offer([_release("0.9.0")], (0, 5, 1), None) is None
    monkeypatch.setattr(update_key, "RELEASE_PUBLIC_KEY_B64", "not base64!")
    assert offer([_release("0.9.0")], (0, 5, 1), None) is None


# INV-5


def _sign(key: Ed25519PrivateKey, data: bytes, version: str) -> bytes:
    return key.sign(update.signed_message(data, version))


def test_verify_accepts_only_the_exact_signed_bytes(signing_key) -> None:
    data = b"\x7fELF an AppImage"
    good = _sign(signing_key, data, "0.6.0")
    verify(data, good, "0.6.0")

    flipped_data = bytes([data[0] ^ 1]) + data[1:]
    flipped_sig = bytes([good[0] ^ 1]) + good[1:]
    cases = [
        (flipped_data, good, "0.6.0"),
        (data, flipped_sig, "0.6.0"),
        (data, good[:63], "0.6.0"),
        (data, good, "0.7.0"),
        (data, _sign(signing_key, data, "0.5.1"), "0.6.0"),
        (data, _sign(Ed25519PrivateKey.generate(), data, "0.6.0"), "0.6.0"),
    ]
    for args in cases:
        with pytest.raises(UpdateVerificationError):
            verify(*args)


def test_verify_refuses_everything_without_a_key(monkeypatch) -> None:
    monkeypatch.setattr(update_key, "RELEASE_PUBLIC_KEY_B64", "")
    with pytest.raises(UpdateVerificationError):
        verify(b"x", bytes(64), "0.6.0")


# INV-7


def test_install_replaces_the_real_file_behind_a_symlink(
    tmp_path: Path, monkeypatch
) -> None:
    real = tmp_path / "apps" / "LocalWebServerManager-0.5.1-x86_64.AppImage"
    real.parent.mkdir()
    real.write_bytes(b"old")
    real.chmod(0o755)
    link = tmp_path / "lwsm"
    link.symlink_to(real)

    made_in: list[object] = []
    real_mkstemp = update.tempfile.mkstemp

    def mkstemp(**kwargs):
        made_in.append(kwargs.get("dir"))
        return real_mkstemp(**kwargs)

    monkeypatch.setattr(update.tempfile, "mkstemp", mkstemp)
    assert install(b"new bytes", str(link)) == real
    # Beside the real file: a temp in /tmp makes `os.replace` raise EXDEV
    # wherever /tmp is another filesystem, which a test in /tmp cannot see.
    assert made_in == [real.parent]
    assert link.is_symlink()
    assert real.read_bytes() == b"new bytes"
    assert stat.S_IMODE(real.stat().st_mode) == 0o755
    assert sorted(p.name for p in real.parent.iterdir()) == [real.name]


def test_a_failed_replace_leaves_the_original_and_no_temp(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    before = sorted(p.name for p in tmp_path.iterdir())

    def refuse(*_args) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr(update.os, "replace", refuse)
    with pytest.raises(OSError):
        install(b"new", str(target))
    assert target.read_bytes() == b"old"
    assert sorted(p.name for p in tmp_path.iterdir()) == before


def test_a_failed_folder_sync_after_the_replace_is_not_a_failed_install(
    tmp_path: Path, monkeypatch
) -> None:
    target = tmp_path / "app.AppImage"
    target.write_bytes(b"old")
    real_fsync = os.fsync
    calls: list[int] = []

    def fsync(fd: int) -> None:
        calls.append(fd)
        if len(calls) == 2:  # the folder's, after the file's
            raise OSError(5, "Input/output error")
        real_fsync(fd)

    monkeypatch.setattr(update.os, "fsync", fsync)
    assert install(b"new", str(target)) == target
    assert target.read_bytes() == b"new"


def test_a_huge_asset_size_is_read_as_unknown() -> None:
    entry = _entry("v0.6.0")
    entry["assets"][0]["size"] = 2**31
    (release,) = releases_from_json([entry])
    assert release.appimage_url is not None
    assert release.appimage_size == 0


# INV-8


@pytest.mark.skipif(os.geteuid() == 0, reason="root can write a 0555 folder")
def test_an_unwritable_folder_is_refused_before_writing(tmp_path: Path) -> None:
    folder = tmp_path / "ro"
    folder.mkdir()
    target = folder / "app.AppImage"
    target.write_bytes(b"old")
    folder.chmod(0o555)
    try:
        with pytest.raises(UpdateInstallError) as raised:
            install(b"new", str(target))
        assert raised.value.folder == folder
        assert target.read_bytes() == b"old"
        assert [p.name for p in folder.iterdir()] == ["app.AppImage"]
    finally:
        folder.chmod(0o755)


def test_the_update_never_names_a_privilege_tool() -> None:
    source = Path(update.__file__).read_text(encoding="utf-8")
    strings = [
        node.value
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert not [s for s in strings if "sudo" in s or "pkexec" in s]


# INV-9


def test_relaunch_starts_the_waiter_in_its_own_scope(monkeypatch, caplog) -> None:
    caplog.set_level(logging.INFO, logger="lwsm")
    prefix = ("/usr/bin/systemd-run", "--user", "--scope", "--")
    monkeypatch.setattr(supervisor, "scope_prefix", lambda env: prefix)
    seen: list[tuple[list[str], dict]] = []

    class Recorder:
        def __init__(self, argv, **kwargs) -> None:
            seen.append((argv, kwargs))

    monkeypatch.setattr(update.subprocess, "Popen", Recorder)
    calls: list[str] = []
    for name in ("execv", "execve", "execl", "execvp"):
        monkeypatch.setattr(update.os, name, lambda *a, n=name: calls.append(n))

    update.relaunch(Path("/home/u/app.AppImage")).close()

    [(argv, kwargs)] = seen
    assert argv == [
        *prefix,
        "/bin/sh",
        "-c",
        update.WAITER,
        "sh",
        str(os.getpid()),
        "/home/u/app.AppImage",
    ]
    # LWSM-1640 (review 12.4).
    assert "/home/u/app.AppImage will start once this copy has ended, in a " in (
        caplog.text
    )
    assert kwargs["start_new_session"] is True
    assert kwargs["env"] == dict(os.environ)
    for stream in ("stdin", "stderr"):
        assert kwargs[stream] == subprocess.DEVNULL
    assert calls == []


_APP_SLICE = f"0::/user.slice/user@{os.getuid()}.service/app.slice/"


@pytest.mark.parametrize(
    ("prefix", "cgroup", "outlives"),
    [
        ((), _APP_SLICE + "app-lwsm@1.service\n", False),
        (("systemd-run",), _APP_SLICE + "app-lwsm@1.service\n", True),
        ((), _APP_SLICE + "app-konsole-1.scope\n", True),
        ((), "0::/\n", True),
    ],
    ids=["no scope in a service", "a scope", "from a terminal", "no systemd"],
)
def test_a_relaunch_knows_whether_it_outlives_the_app(
    monkeypatch, prefix, cgroup, outlives
) -> None:
    """LWSM-1699. A systemd too slow to answer gives no scope either, and then
    the waiter ends with the desktop's service: the app closed and did not
    reopen, without a word."""
    monkeypatch.setattr(supervisor, "scope_prefix", lambda _env: prefix)
    monkeypatch.setattr(service, "_read_cgroup", lambda _pid: cgroup)
    monkeypatch.setattr(update.subprocess, "Popen", lambda *_args, **_kwargs: None)

    relaunch = update.relaunch(Path("/apps/x.AppImage"))
    relaunch.close()

    assert relaunch.outlives_app is outlives


@pytest.fixture
def started(monkeypatch) -> Iterator[list[subprocess.Popen]]:
    """What `relaunch` starts, for a process already gone, so its waiter runs the
    target at once. Each is waited for at the end."""
    children: list[subprocess.Popen] = []
    real = subprocess.Popen

    def popen(*args, **kwargs):
        children.append(real(*args, **kwargs))
        return children[-1]

    gone = real(["true"])
    gone.wait()
    monkeypatch.setattr(update.subprocess, "Popen", popen)
    monkeypatch.setattr(update.os, "getpid", lambda: gone.pid)
    yield children
    for child in children:
        child.wait(timeout=10)


@pytest.fixture
def listening() -> Iterator[Callable[[update.Relaunch], update.Relaunch]]:
    """Closes each relaunch it is given, at the end."""
    held: list[update.Relaunch] = []

    def listen(relaunch: update.Relaunch) -> update.Relaunch:
        held.append(relaunch)
        return relaunch

    yield listen
    for relaunch in held:
        relaunch.close()


@pytest.mark.integration
def test_a_relaunch_says_when_the_waiter_runs(
    monkeypatch, tmp_path: Path, started, listening
) -> None:
    """LWSM-1638. Until `systemd-run` has moved into its scope it is in the app's
    own unit, so an app that quit first ended it and never reopened. The prefix
    here is one that takes its time and says when it is done. Starting it holds
    nobody: the window listens."""
    moved, ran = tmp_path / "moved", tmp_path / "ran"
    slow = ("/bin/sh", "-c", f"sleep 0.5; : > '{moved}'; exec \"$@\"", "sh")
    monkeypatch.setattr(supervisor, "scope_prefix", lambda _env: slow)
    target = tmp_path / "target.sh"
    target.write_text(f"#!/bin/sh\nexec 3>&1\nreadlink /proc/$$/fd/3 > '{ran}'\n")
    target.chmod(0o755)

    relaunch = listening(update.relaunch(target))

    assert not moved.exists(), "the window's thread waited"
    assert select.select([relaunch], [], [], 0) == ([], [], [])
    assert relaunch.runs()
    assert moved.exists(), "the app would quit with the relaunch still in its unit"
    assert started[0].wait(timeout=10) == 0
    assert ran.exists(), "the target did not run"
    assert ran.read_text().strip() == "/dev/null", "the app writes to a dead pipe"


@pytest.mark.integration
@pytest.mark.usefixtures("started")
def test_a_relaunch_that_ends_at_once_does_not_run(monkeypatch, listening) -> None:
    """The window then tells the user to open the app again by hand."""
    monkeypatch.setattr(supervisor, "scope_prefix", lambda _env: ("/bin/false",))

    assert not listening(update.relaunch(Path("/nowhere"))).runs()


@pytest.mark.integration
def test_a_waiter_that_is_ended_opens_nothing(
    monkeypatch, tmp_path: Path, started, listening
) -> None:
    """LWSM-1672. The app stays open where the user keeps editing, and a quit
    within the minute then opened it again."""
    monkeypatch.setattr(supervisor, "scope_prefix", lambda _env: ())
    monkeypatch.setattr(update.os, "getpid", lambda: os.getppid())  # one that lives
    ran = tmp_path / "ran"
    target = tmp_path / "target.sh"
    target.write_text(f"#!/bin/sh\n: > '{ran}'\n")
    target.chmod(0o755)
    relaunch = listening(update.relaunch(target))
    assert relaunch.runs()

    relaunch.end()

    assert started[0].wait(timeout=10) == -signal.SIGTERM
    assert not ran.exists()


@pytest.mark.integration
def test_a_relaunch_no_longer_waits_once_it_starts_the_target(
    monkeypatch, tmp_path: Path, started, listening
) -> None:
    """LWSM-1699. The target here still runs when it is asked, as a new copy does
    that has not yet found the old one: that the waiter's process lives is not
    enough."""
    app = subprocess.Popen(["cat"], stdin=subprocess.PIPE)
    ran, finish = tmp_path / "ran", tmp_path / "finish"
    target = tmp_path / "target.sh"
    target.write_text(
        f"#!/bin/sh\n: > '{ran}'\nwhile [ ! -e '{finish}' ]; do sleep 0.05; done\n"
    )
    target.chmod(0o755)
    monkeypatch.setattr(update.os, "getpid", lambda: app.pid)
    try:
        relaunch = listening(update.relaunch(target))
        assert relaunch.runs()
        assert relaunch.waits()

        app.communicate()
        deadline = time.monotonic() + 60
        while not ran.exists():
            assert time.monotonic() < deadline, "the target never ran"
            time.sleep(0.05)

        assert started[-1].poll() is None, "precondition: the target still runs"
        assert not relaunch.waits()
    finally:
        finish.touch()
        app.communicate()


@pytest.mark.integration
def test_the_waiter_runs_on_when_nobody_listens(
    monkeypatch, tmp_path: Path, started
) -> None:
    """The window quits when it has heard nothing for too long, or is closed. Its
    word then goes to a closed pipe, which must not end it."""
    ran = tmp_path / "ran"
    slow = ("/bin/sh", "-c", 'sleep 0.5; exec "$@"', "sh")
    monkeypatch.setattr(supervisor, "scope_prefix", lambda _env: slow)
    target = tmp_path / "target.sh"
    target.write_text(f"#!/bin/sh\n: > '{ran}'\n")
    target.chmod(0o755)

    update.relaunch(target).close()

    assert started[0].wait(timeout=10) == 0
    assert ran.exists()


@pytest.mark.integration
def test_the_waiter_runs_the_target_only_after_the_pid_has_gone(
    tmp_path: Path,
) -> None:
    """Run for real against a child `sleep 0.5`. The child is not reaped while
    the waiter runs, so it is a zombie once it exits: that must count as gone.
    """
    marker = tmp_path / "ran"
    target = tmp_path / "target.sh"
    target.write_text(f"#!/bin/sh\necho done > '{marker}'\n")
    target.chmod(0o755)
    child = subprocess.Popen(["sleep", "0.5"])
    started = time.monotonic()
    try:
        subprocess.run(
            ["/bin/sh", "-c", update.WAITER, "sh", str(child.pid), str(target)],
            check=True,
            timeout=10,
        )
        elapsed = time.monotonic() - started
    finally:
        child.wait()
    assert elapsed >= 0.45
    assert marker.read_text() == "done\n"
