"""LWSM-1012 — driving a project whose server is a systemd user unit.

ADR-0003's amendment gives service-managed projects their own column: start,
stop and restart go to `systemctl --user`, never to a spawned launcher. These
tests are the contract for that column.

The reporting machine is what the fixtures are drawn from: two servers started
at logon, `ants-stats.service` on 4321 and an escaped `app-…@autostart.service`
on 8765, neither of which the app started and both of which it must manage.
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import psutil
import pytest

from core_translator import core_translated
from lwsm import service
from lwsm.configfile import ConfigFileError, ConfigFileNotDurable
from lwsm.message import shown
from lwsm.service import (
    UNIT_VERB_TIMEOUT_SECONDS,
    VERBS,
    Holder,
    describe_holder,
    drive_unit,
    is_user_manager,
    unit_argv,
    unit_belongs_to,
    unit_for_pid,
    unit_is_missing,
    unit_state,
)

# Taken at import, before `conftest.reloads` replaces the module attribute for
# every test, so the real reload can still be tested against a fake runner.
REAL_RELOAD = service.reload_user_manager
REAL_SEEN = service.drop_in_seen

# Verbatim from `/proc/<pid>/cgroup` on the reporting machine, escaped name and
# all, except the uid: only OUR user manager's units are ours to drive
# (review-code 2026-10-08 L05-L1), so the fixture is in the running user's.
# Transcribed rather than composed: the escaping is the part that breaks.
UID = os.getuid()
ESCAPED = (
    f"0::/user.slice/user-{UID}.slice/user@{UID}.service/app.slice/"
    "app-ai\\x2dprompts\\x2dtray@autostart.service\n"
)
PLAIN = (
    f"0::/user.slice/user-{UID}.slice/user@{UID}.service/app.slice/ants-stats.service\n"
)


# --- reading a unit off a process ---------------------------------------------


def test_a_logon_started_server_is_named_by_its_cgroup() -> None:
    """The registry cannot answer this and the kernel can.

    `ProjectRecord.unit` is None for every project on the reporting machine, so
    an adoption built on a registry lookup would have adopted nothing.
    """
    assert unit_for_pid(1290, read_cgroup=lambda pid: PLAIN) == "ants-stats.service"


def test_the_escaped_form_is_returned_because_systemctl_takes_no_other() -> None:
    """`systemctl` accepts only the escaped name, so unescaping here would
    produce a string that names the right unit and drives nothing."""
    unit = unit_for_pid(1844, read_cgroup=lambda pid: ESCAPED)
    assert unit == "app-ai\\x2dprompts\\x2dtray@autostart.service"


def test_the_session_manager_is_never_returned_as_a_unit() -> None:
    """Stopping `user@1000.service` logs the user out.

    A process directly under the session manager names no server, so this is
    refused at the read rather than left for a caller to notice.
    """
    raw = "0::/user.slice/user-1000.slice/user@1000.service\n"
    assert unit_for_pid(1, read_cgroup=lambda pid: raw) is None


def test_another_users_service_is_not_ours_to_drive() -> None:
    """review-code 2026-10-08 L05-L1. `/proc/<pid>/cgroup` is readable by
    everyone, and the pattern matched any uid's user manager, so a port held
    by another user's `foo.service` named `foo.service` -- and `systemctl
    --user` then drove OUR `foo.service`, a different unit.

    Dies on matching `user@<any uid>`.
    """
    other = UID + 1
    raw = (
        f"0::/user.slice/user-{other}.slice/user@{other}.service/app.slice/"
        "foo.service\n"
    )
    assert unit_for_pid(77, read_cgroup=lambda pid: raw) is None


def test_a_scope_is_not_a_service() -> None:
    """A process started from a shell lands in a `.scope`, which has no stop
    verb worth offering — it is not a unit anyone configured."""
    raw = "0::/user.slice/user-1000.slice/user@1000.service/app.slice/session-2.scope\n"
    assert unit_for_pid(9, read_cgroup=lambda pid: raw) is None


@pytest.mark.parametrize(
    ("below", "unit"),
    [
        ("app.slice/web.service/payload", "web.service"),
        ("app.slice/web.service/system.slice/nginx.service", "web.service"),
        ("app.slice/box.scope/system.slice/nginx.service", None),
    ],
    ids=["a cgroup of the unit's own", "a unit inside a container", "in a scope"],
)
def test_a_server_below_its_unit_s_own_cgroup_is_the_unit_s(below, unit) -> None:
    """With `Delegate=`, or for a container, the unit's processes run in cgroups
    below its own. `runs_in_unit` said yes to those and this named no unit, so
    a healthy service read `port blocked`. A container's own systemd has units
    too, which ours cannot drive.

    Dies on reading only the last name, and on taking the deepest service."""
    raw = f"0::/user.slice/user-{UID}.slice/user@{UID}.service/{below}\n"
    assert unit_for_pid(9, read_cgroup=lambda pid: raw) == unit
    ours = service.runs_in_unit(9, "web.service", read_cgroup=lambda pid: raw)
    assert ours is (unit is not None)


def test_a_process_that_has_already_exited_answers_none_rather_than_raising() -> None:
    """The socket read and this call are separate moments."""

    def gone(pid: int) -> str:
        raise FileNotFoundError(f"/proc/{pid}/cgroup")

    assert unit_for_pid(4242, read_cgroup=gone) is None


# --- the argv, which is where the security rules live -------------------------


def test_the_unit_name_is_separated_from_the_options() -> None:
    """ADR-0003's `--`. Built here rather than at each call site so a caller
    cannot ship one without it."""
    assert unit_argv("stop", "ants-stats.service") == [
        "systemctl",
        "--user",
        "stop",
        "--",
        "ants-stats.service",
    ]


@pytest.mark.parametrize("verb", ["disable", "mask", "kill", "daemon-reload", ""])
def test_only_the_three_verbs_can_be_driven(verb: str) -> None:
    """`disable` is the one that matters: the whole request was to manage these
    servers WITHOUT losing their start at logon, and a module that cannot
    express the verb cannot regress that in a later edit."""
    assert verb not in VERBS
    with pytest.raises(ValueError):
        unit_argv(verb, "ants-stats.service")


@pytest.mark.parametrize(
    "unit",
    [
        "--host=evil.service",
        "-M container.service",
        "user@1000.service",
        "init.scope",
        "not a unit name",
        "",
    ],
)
def test_a_name_that_redirects_or_destroys_is_refused(unit: str) -> None:
    """`--host=` and `-M` redirect which manager is driven; the session units
    end the login session. None can reach an argv."""
    with pytest.raises(ValueError):
        unit_argv("stop", unit)


# --- driving one verb ---------------------------------------------------------


class FakeRun:
    """Records the argv it was handed and returns a chosen result."""

    def __init__(self, returncode: int = 0, stderr: str = "", stdout: str = "") -> None:
        self.returncode = returncode
        self.stdout = stdout
        self.stderr = stderr
        self.argv: list[str] | None = None
        self.calls: list[list[str]] = []
        self.timeout: float | None = None

    def __call__(self, argv, **kwargs):
        self.argv = argv
        self.calls.append(argv)
        self.timeout = kwargs.get("timeout")
        return subprocess.CompletedProcess(
            argv, self.returncode, self.stdout, self.stderr
        )


def test_a_stop_drives_systemctl_and_never_a_signal() -> None:
    """ADR-0003 forbids signalling a bare PID; naming the unit is what makes it
    unnecessary, since systemd resolves the name in the caller's own session."""
    run = FakeRun()
    outcome = drive_unit("stop", "ants-stats.service", run=run)

    assert outcome.ok
    assert run.calls[0] == ["systemctl", "--user", "stop", "--", "ants-stats.service"]
    assert run.timeout == UNIT_VERB_TIMEOUT_SECONDS


def test_a_refused_verb_reports_and_does_not_run_anything() -> None:
    """The guard fires before the runner, so a rejected name cannot reach a
    subprocess at all."""
    run = FakeRun()
    outcome = drive_unit("disable", "ants-stats.service", run=run)

    assert not outcome.ok
    assert run.argv is None


def test_systemd_s_own_message_is_reported_and_bounded() -> None:
    """Foreign text reaching a widget is what `MAX_REASON_CHARS` is for, and the
    bound is applied here so no caller can forget it."""
    from lwsm.configfile import MAX_REASON_CHARS

    run = FakeRun(returncode=1, stderr="Failed to stop: " + "x" * 500)
    outcome = drive_unit("stop", "ants-stats.service", run=run)

    assert not outcome.ok
    assert "Failed to stop" in outcome.reason
    assert len(outcome.reason) <= MAX_REASON_CHARS


def test_only_systemd_s_own_non_zero_answer_is_a_rejection() -> None:
    """L05-M3: a rejection means no start is in progress, so the caller may
    remove the drop-in. A timeout is no answer at all: systemd may still be
    starting the unit."""

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, UNIT_VERB_TIMEOUT_SECONDS)

    refused = drive_unit("start", "a.service", run=FakeRun(returncode=1))
    timed_out = drive_unit("start", "a.service", run=slow)
    worked = drive_unit("start", "a.service", run=FakeRun())

    assert (refused.ok, refused.rejected) == (False, True)
    assert (timed_out.ok, timed_out.rejected) == (False, False)
    # The field's own contract (LWSM-1528): the runner gave up waiting.
    assert timed_out.timed_out is True
    assert refused.timed_out is False
    assert worked.rejected is False


def test_a_failure_with_no_message_still_says_something() -> None:
    """An empty reason renders as a dialog explaining nothing."""
    outcome = drive_unit("stop", "ants-stats.service", run=FakeRun(returncode=1))

    assert not outcome.ok
    assert outcome.reason


def test_a_missing_systemctl_is_reported_rather_than_raised() -> None:
    """The caller is a button. PySide6 swallows an exception raised inside a
    slot, so raising here would lose the message entirely (`CLAUDE.md`)."""

    def absent(argv, **kwargs):
        raise FileNotFoundError("systemctl")

    outcome = drive_unit("stop", "ants-stats.service", run=absent)

    assert not outcome.ok
    assert "not installed" in outcome.reason


def test_a_stop_that_outlasts_the_budget_is_reported_not_retried() -> None:
    """Re-issuing a stop already in progress achieves nothing."""

    def slow(argv, **kwargs):
        raise subprocess.TimeoutExpired(argv, UNIT_VERB_TIMEOUT_SECONDS)

    outcome = drive_unit("stop", "ants-stats.service", run=slow)

    assert not outcome.ok
    assert "did not finish" in outcome.reason


# --- the disclosure ADR-0004 requires -----------------------------------------


class FakeProcess:
    """A `psutil.Process`-shaped holder, with per-field refusals."""

    def __init__(self, *, deny: frozenset[str] = frozenset()) -> None:
        self._deny = deny

    def _check(self, name: str) -> None:
        if name in self._deny:
            raise PermissionError(name)

    def exe(self) -> str:
        self._check("exe")
        return "/usr/bin/node24"

    def uids(self):
        self._check("uids")
        return type("Uids", (), {"real": 1000})()

    def cmdline(self) -> list[str]:
        self._check("cmdline")
        return ["/usr/bin/node", "serve.mjs"]

    def create_time(self) -> float:
        self._check("create_time")
        return 1788718035.0


def test_the_disclosure_carries_the_four_fields_the_adr_names() -> None:
    """ADR-0004: "the holder's executable path, uid, cmdline and start time,
    shown before anything opens"."""
    holder = describe_holder(1290, process=FakeProcess(), read_cgroup=lambda pid: PLAIN)

    assert holder.exe == "/usr/bin/node24"
    assert holder.uid == 1000
    assert holder.cmdline == "/usr/bin/node serve.mjs"
    assert holder.started == 1788718035.0
    assert holder.unit == "ants-stats.service"


def test_one_refused_field_does_not_cost_the_whole_disclosure() -> None:
    """A holder owned by another user answers some questions and refuses others.
    Losing every field to one `AccessDenied` would leave the dialog emptier than
    the facts warrant, which is the opposite of disclosure."""
    holder = describe_holder(
        1290,
        process=FakeProcess(deny=frozenset({"exe", "cmdline"})),
        read_cgroup=lambda pid: PLAIN,
    )

    assert holder.exe is None
    assert holder.cmdline == ""
    assert holder.uid == 1000
    assert holder.unit == "ants-stats.service"


def test_a_holder_with_no_unit_has_none() -> None:
    """Which is what sends the caller down the signalling path instead."""
    holder = describe_holder(7, process=FakeProcess(), read_cgroup=lambda pid: "0::/\n")

    assert holder.unit is None


def test_a_holder_is_still_returned_when_the_process_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """`describe_holder` answers a `Holder` or nothing useful — never an
    exception — because its caller is deciding what to show in a dialog."""

    def gone(pid: int) -> None:
        raise psutil.NoSuchProcess(pid)

    monkeypatch.setattr(psutil, "Process", gone)

    holder = describe_holder(99, read_cgroup=lambda pid: PLAIN)

    assert holder == Holder(pid=99, unit="ants-stats.service")


def test_a_system_service_is_never_named_as_a_user_unit() -> None:
    """review-code 2026-10-01 L3-L5: a holder under `/system.slice/` named
    `foo.service`, which was then driven with `--user` — harmless unless a user
    unit of the same name exists, when a different unit is stopped. Only a
    unit under a user manager (`user@<uid>.service/`) is ours to drive."""
    raw = "0::/system.slice/nginx.service\n"
    assert unit_for_pid(5, read_cgroup=lambda pid: raw) is None


def test_systemctl_stderr_that_is_not_utf8_is_a_reason_not_an_exception() -> None:
    """L3-L4: `text=True` decodes strictly, and a `UnicodeDecodeError` is a
    `ValueError` — against "Never raises to the caller"."""

    def run(argv, **kwargs):
        return subprocess.run(["sh", "-c", "printf 'bad \\377' >&2; exit 1"], **kwargs)

    outcome = drive_unit("stop", "ants-stats.service", run=run)

    assert not outcome.ok
    assert outcome.reason.startswith("bad")


# --- reading a unit's state (L6-M3) -------------------------------------------


@pytest.mark.parametrize(
    ("active", "job", "state"),
    [
        ("failed", "", "failed"),
        ("inactive", "", "inactive"),
        ("inactive", "43110", "activating"),
        ("active", "43110", "active"),
    ],
)
def test_a_unit_whose_start_is_still_queued_has_not_ended(active, job, state) -> None:
    """LWSM-1672. A start queued behind a slow dependency reads `inactive` (seen with
    systemd 262, 2026-12-23), so the row said that its service did not stay up."""
    run = FakeRun(stdout=f"ActiveState={active}\nJob={job}\n")

    assert unit_state("ants-stats.service", run=run) == state
    assert run.argv == [
        "systemctl",
        "--user",
        "show",
        "--property=ActiveState,Job",
        "--",
        "ants-stats.service",
    ]


def test_an_unreadable_state_is_none_never_a_guess() -> None:
    def absent(argv, **kwargs):
        raise FileNotFoundError("systemctl")

    assert unit_state("ants-stats.service", run=absent) is None
    assert unit_state("ants-stats.service", run=FakeRun(stdout="")) is None


def test_the_session_manager_is_never_queried() -> None:
    run = FakeRun(stdout="active")
    assert unit_state("user@1000.service", run=run) is None
    assert run.argv is None


# --------------------------------------------------------------------------
# LWSM-1028 — the drop-in
# --------------------------------------------------------------------------


def test_the_drop_in_lives_under_the_user_unit_dir(tmp_path, monkeypatch) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    assert service.drop_in_path("a.service") == (
        tmp_path / "systemd" / "user" / "a.service.d" / "50-lwsm-port.conf"
    )


def test_a_hostile_unit_name_gets_no_drop_in() -> None:
    with pytest.raises(ValueError):
        service.drop_in_path("-M.service")
    with pytest.raises(ValueError):
        service.drop_in_path("user@1000.service")
    assert not service.set_drop_in("../x.service", 4321).ok


def test_the_drop_in_carries_port_and_managed_and_no_port_when_unknown() -> None:
    assert service.drop_in_text(4321) == (
        "[Service]\nEnvironment=PORT=4321\nEnvironment=LWSM_MANAGED=1\n"
    )
    assert service.drop_in_text(None) == "[Service]\nEnvironment=LWSM_MANAGED=1\n"


# --------------------------------------------------------------------------
# LWSM-1619 — the Open link file, named in the drop-in
# --------------------------------------------------------------------------

LINK = Path("/run/user/1000/lwsm/open/0123/url")


def test_the_drop_in_names_the_open_link_file_when_given_one() -> None:
    """A unit started through systemd reads its environment from the drop-in,
    never from this app, so the link file a launcher start names in the
    child's environment is named here instead."""
    assert service.drop_in_text(4321, LINK) == (
        "[Service]\nEnvironment=PORT=4321\nEnvironment=LWSM_MANAGED=1\n"
        'Environment="LWSM_OPEN_URL_FILE=/run/user/1000/lwsm/open/0123/url"\n'
    )
    # No file (`openlink.prepare` gave None): no line, as a launcher
    # start then sets no variable.
    assert "LWSM_OPEN_URL_FILE" not in service.drop_in_text(4321, None)


def test_the_variable_is_the_one_openlink_names() -> None:
    """`service.py` takes no Qt, so it holds its own copy of the name."""
    from lwsm import openlink

    assert service.OPEN_URL_VARIABLE == openlink.VARIABLE


def test_a_hostile_link_path_is_quoted_for_systemd() -> None:
    """`XDG_RUNTIME_DIR` is the one part of the path this app does not
    choose. systemd.syntax(7): inside double quotes a backslash and a double
    quote are escaped; systemd.exec(5): `%` starts a specifier, so it is
    doubled. `systemd-analyze verify` accepted this line, and refused an
    unescaped `%z` and a stray `\\q` (measured 2026-12-05)."""
    hostile = Path('/run/a b/"q"/50%/back\\slash/it\'s/url')

    line = service.drop_in_text(None, hostile).splitlines()[-1]

    assert line == (
        'Environment="LWSM_OPEN_URL_FILE=/run/a b/\\"q\\"/50%%/back\\\\slash/it\'s/url"'
    )


@pytest.mark.parametrize(
    "bad",
    [
        "/run/a\nExecStartPre=/bin/x/url",
        "/run/a\r/url",
        "/run/\x7f/url",
        "/run/\udcff/url",
        "/run/a\u2028/url",
    ],
)
def test_a_link_path_systemd_cannot_read_back_gets_no_line(bad) -> None:
    """A newline would start a directive of its own; systemd rejects any other
    non-printable character, and a unit file is UTF-8. The start goes on
    without the variable, as with no runtime directory."""
    text = service.drop_in_text(4321, Path(bad))

    assert text == "[Service]\nEnvironment=PORT=4321\nEnvironment=LWSM_MANAGED=1\n"


def test_setting_the_drop_in_writes_the_link_line(reloads) -> None:
    assert service.set_drop_in("a.service", 4321, open_url_file=LINK).ok

    written = service.drop_in_path("a.service").read_text(encoding="utf-8")
    assert written == service.drop_in_text(4321, LINK)


def test_every_set_reloads_even_with_the_same_bytes(reloads) -> None:
    """review-code 2026-10-08 L05-M1. Unchanged bytes used to skip the reload,
    assuming systemd had loaded them. It had not, where the first Start's
    reload failed: the next Start found the bytes in place, skipped the
    reload, and the unit started without its drop-in, on its own port --
    ADR-0002's silent no-op. So every set reloads; a Start is rare and a
    reload is cheap next to starting a server on the wrong port.

    Until 2026-10-08 this test asserted the skip.
    """
    first = service.set_drop_in("a.service", 4321)
    second = service.set_drop_in("a.service", 4321)
    third = service.set_drop_in("a.service", 5000)

    assert first.ok and second.ok and third.ok
    assert reloads == ["daemon-reload", "daemon-reload", "daemon-reload"]
    assert "PORT=5000" in service.drop_in_path("a.service").read_text(encoding="utf-8")


def test_clearing_removes_only_our_file_and_reloads(reloads) -> None:
    service.set_drop_in("a.service", 4321)
    theirs = service.drop_in_path("a.service").parent / "10-theirs.conf"
    theirs.write_text("[Service]\n", encoding="utf-8")
    reloads.clear()

    assert service.clear_drop_in("a.service").ok
    assert not service.drop_in_path("a.service").exists()
    assert theirs.exists()
    assert reloads == ["daemon-reload"]


def test_a_drop_in_left_by_a_crash_is_swept_at_startup(reloads) -> None:
    """LWSM-1593 (review row 06.1). Only a verb's own outcome removed the
    drop-in, so a crash, or a quit with a verb in flight, between
    `set_drop_in` and `clear_drop_in` left `PORT` and `LWSM_MANAGED=1` in
    the user's systemd config for every later logon start. The sweep removes
    our file under every unit, leaves the rest, and reloads once."""
    service.set_drop_in("a.service", 4321)
    service.set_drop_in("b.service", 5000)
    theirs = service.drop_in_path("a.service").parent / "10-theirs.conf"
    theirs.write_text("[Service]\n", encoding="utf-8")
    planted = service.user_unit_dir() / "c.service.d"
    planted.mkdir()
    (planted / service.DROP_IN_NAME).symlink_to(theirs)
    reloads.clear()

    assert service.sweep_drop_ins() == ["a.service", "b.service"]

    assert not service.drop_in_path("a.service").exists()
    assert not service.drop_in_path("b.service").exists()
    assert theirs.exists()
    assert (planted / service.DROP_IN_NAME).is_symlink(), "a link is not ours"
    assert reloads == ["daemon-reload"]


def test_no_home_directory_is_an_outcome_not_a_raise(reloads, monkeypatch) -> None:
    """LWSM-1607 (review row 06.4). `UnitOutcome` callers rely on "never
    raises", and with no XDG_CONFIG_HOME, no HOME and no passwd entry
    `Path.home()` raises RuntimeError out of `drop_in_path`."""
    monkeypatch.delenv("XDG_CONFIG_HOME", raising=False)

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory.")

    monkeypatch.setattr(service.Path, "home", staticmethod(no_home))

    assert not service.set_drop_in("a.service", 4321).ok
    assert not service.clear_drop_in("a.service").ok


def test_a_sweep_with_nothing_to_remove_does_not_reload(reloads) -> None:
    assert service.sweep_drop_ins() == []
    assert reloads == []


def test_a_drop_in_systemd_does_not_read_stops_the_start(reloads, monkeypatch) -> None:
    """review-code 2026-10-08 L05-L3. The folder comes from THIS app's
    `XDG_CONFIG_HOME`, and systemd reads its user manager's. Set only in a
    shell profile, the two differ: the drop-in lands where systemd never
    looks, every step reports success, and the unit starts on its own port.
    So after the reload systemd is asked which drop-ins it read.

    Dies on not asking.
    """
    monkeypatch.setattr(service, "drop_in_seen", lambda unit, path: False)

    outcome = service.set_drop_in("a.service", 4321)

    assert not outcome.ok
    assert "XDG_CONFIG_HOME" in outcome.reason


@pytest.mark.parametrize("failure", ["reload failed", "not read"])
def test_a_set_that_fails_after_writing_leaves_no_drop_in(
    reloads, monkeypatch, failure
) -> None:
    """LWSM-1449. The file was written, then the reload failed or systemd did
    not read it, so no verb runs. Left in place, the unit's next logon start
    would read this app's `PORT` and `LWSM_MANAGED` -- ADR-0003 removes the
    file whenever nothing is starting to read it.

    Dies on returning either failure without unlinking."""
    if failure == "reload failed":
        monkeypatch.setattr(
            service,
            "reload_user_manager",
            lambda **_: service.UnitOutcome(
                ok=False, verb="daemon-reload", unit="", reason="bus gone"
            ),
        )
    else:
        monkeypatch.setattr(service, "drop_in_seen", lambda unit, path: False)

    outcome = service.set_drop_in("a.service", 4321)

    assert not outcome.ok
    assert not service.drop_in_path("a.service").exists()


def test_a_drop_in_written_but_not_durable_still_starts(
    reloads, monkeypatch, caplog
) -> None:
    """LWSM-1415. The file is in place, so refusing the start would be untrue;
    only its surviving a crash is in doubt, which goes to the log."""
    real = service.write_atomically

    def not_durable(path, data, **kwargs):
        real(path, data, **kwargs)
        raise ConfigFileNotDurable(f"{path}: written, but not made durable")

    monkeypatch.setattr(service, "write_atomically", not_durable)

    with caplog.at_level("WARNING"):
        outcome = service.set_drop_in("a.service", 4321)

    assert outcome.ok, outcome.reason
    assert reloads == ["daemon-reload"], "systemd still has to read it"
    assert "not made durable" in caplog.text


def test_a_drop_in_that_could_not_be_written_stops_the_start(
    reloads, monkeypatch
) -> None:
    """The refusal LWSM-1415 keeps: a file that is not there."""

    def refused(path, data, **kwargs):
        raise ConfigFileError(f"{path}: could not be written")

    monkeypatch.setattr(service, "write_atomically", refused)

    outcome = service.set_drop_in("a.service", 4321)

    assert not outcome.ok
    assert "could not be written" in outcome.reason
    assert reloads == []


def test_drop_in_seen_reads_systemds_own_list() -> None:
    """Through a fake runner only, like the reload."""
    path = Path("/home/u/.config/systemd/user/a.service.d/50-lwsm-port.conf")
    listed = f"/etc/systemd/user/a.service.d/10.conf {path}\n"

    assert REAL_SEEN("a.service", path, run=FakeRun(stdout=listed)) is True
    assert REAL_SEEN("a.service", path, run=FakeRun(stdout="\n")) is False
    assert REAL_SEEN("a.service", path, run=FakeRun(returncode=1)) is None


def test_drop_in_seen_reads_a_path_systemd_quoted() -> None:
    """LWSM-1429. systemd shell-quotes a listed path that needs it, and an
    autostart unit's name holds `\\x2d` for each hyphen. `listed` is the real
    output for such a unit, so a plain split never matched the file systemd
    had read, and Start and Restart were refused.

    Dies on matching the raw text.
    """
    path = Path(
        r"/home/u/.config/systemd/user/app-a\x2db@autostart.service.d/50-lwsm-port.conf"
    )
    listed = (
        r'"/home/u/.config/systemd/user/app-a\\x2db@autostart.service.d'
        r'/50-lwsm-port.conf"' + "\n"
    )
    assert REAL_SEEN("a.service", path, run=FakeRun(stdout=listed)) is True

    other = Path(
        r"/home/u/.config/systemd/user/app-a\x2dc@autostart.service.d/50-lwsm-port.conf"
    )
    assert REAL_SEEN("a.service", other, run=FakeRun(stdout=listed)) is False


def test_drop_in_seen_keeps_a_quoted_space_in_one_path() -> None:
    """LWSM-1429: a space is the other thing quoting protects. The form is
    systemd's quoting rule applied by hand; no unit here was seen printing it.
    """
    path = Path("/home/u v/.config/systemd/user/a.service.d/50-lwsm-port.conf")
    listed = f'/etc/systemd/user/a.service.d/10.conf "{path}"\n'

    assert REAL_SEEN("a.service", path, run=FakeRun(stdout=listed)) is True


def test_drop_in_seen_matches_another_spelling_of_the_same_file(tmp_path) -> None:
    """LWSM-1461. systemd builds its paths from its own `XDG_CONFIG_HOME`,
    which may reach the same folder as this app's through a symlink or a
    `..`. The file is the same, so the start must not be refused. A file of
    the same name in another folder is still not seen.

    Dies on comparing the spellings alone.
    """
    real = tmp_path / "real" / "systemd" / "user" / "a.service.d"
    real.mkdir(parents=True)
    (real / "50-lwsm-port.conf").write_text("")
    (tmp_path / "link").symlink_to(tmp_path / "real")
    ours = tmp_path / "link" / "systemd" / "user" / "a.service.d" / "50-lwsm-port.conf"
    dotted = tmp_path / "real" / "systemd" / ".." / "systemd" / "user"
    dotted = dotted / "a.service.d" / "50-lwsm-port.conf"
    elsewhere = tmp_path / "other" / "a.service.d"
    elsewhere.mkdir(parents=True)
    (elsewhere / "50-lwsm-port.conf").write_text("")

    for listed in (real / "50-lwsm-port.conf", dotted):
        run = FakeRun(stdout=f"{listed}\n")
        assert REAL_SEEN("a.service", ours, run=run) is True, listed
    run = FakeRun(stdout=f"{elsewhere / '50-lwsm-port.conf'}\n")
    assert REAL_SEEN("a.service", ours, run=run) is False


def test_drop_in_seen_treats_unbalanced_quoting_as_no_answer() -> None:
    """LWSM-1429. An answer that cannot be read proves nothing, so it must not
    become the definite "not read" that refuses a start, or an exception out
    of the worker.

    Dies on letting `shlex`'s ValueError out, or on answering False.
    """
    path = Path("/home/u/.config/systemd/user/a.service.d/50-lwsm-port.conf")

    assert REAL_SEEN("a.service", path, run=FakeRun(stdout=f'"{path}\n')) is None


def test_clearing_with_nothing_to_remove_does_not_reload(reloads) -> None:
    assert service.clear_drop_in("a.service").ok
    assert reloads == []


def test_reload_reports_rather_than_raises() -> None:
    """Through a fake runner only: this one must never reach real systemd."""
    real = REAL_RELOAD

    def absent(*args, **kwargs):
        raise FileNotFoundError("systemctl")

    assert real(run=FakeRun(returncode=0)).ok
    failed = real(run=FakeRun(returncode=1))
    assert not failed.ok and failed.reason
    assert real(run=absent).reason == "systemctl is not installed"


# --- does an adopted unit belong to the row? (review-code 2026-10-01 L3-M4) ---

# The shapes measured on the reporting machine, 2026-10-02: an XDG-autostart
# unit's file is generated under /run/user, never inside a project.
GENERATED = "/run/user/1000/systemd/generator.late/app-x@autostart.service"


def _exec_start(argv: str) -> str:
    path = argv.split()[0]
    return f"{{ path={path} ; argv[]={argv} ; ignore_errors=no ; pid=0 }}"


def _reader(props: dict[str, str]):
    def read(unit: str, names: object, timeout: float) -> dict[str, str]:
        return props

    return read


def test_a_unit_whose_command_runs_a_file_in_the_project_belongs(tmp_path) -> None:
    """The ants-stats-tray shape: working directory is home, and only the
    command line names the project."""
    (tmp_path / "tray").mkdir()
    (tmp_path / "tray" / "stats.py").write_text("", encoding="utf-8")
    props = {
        "FragmentPath": GENERATED,
        "WorkingDirectory": "!/home/ants",
        "ExecStart": _exec_start(f"/usr/bin/python3 {tmp_path}/tray/stats.py"),
    }
    assert unit_belongs_to("a.service", tmp_path, properties=_reader(props))


def test_a_unit_whose_folder_is_the_project_belongs(tmp_path) -> None:
    """The ai-prompts-tray shape: `!`-prefixed working directory."""
    props = {
        "FragmentPath": GENERATED,
        "WorkingDirectory": f"!{tmp_path}",
        "ExecStart": _exec_start("/usr/bin/python3 tray.py"),
    }
    assert unit_belongs_to("a.service", tmp_path, properties=_reader(props))


def test_an_ide_holding_a_terminal_server_does_not_belong(
    tmp_path, monkeypatch
) -> None:
    """The finding's case. Our own cwd is inside the project, so a relative
    token resolved against it would bind the IDE — the reason only absolute
    paths can anchor."""
    monkeypatch.chdir(tmp_path)
    props = {
        "FragmentPath": GENERATED,
        "WorkingDirectory": "!/home/ants",
        "ExecStart": _exec_start("/usr/bin/ide --open serve.mjs"),
    }
    assert unit_belongs_to("ide.service", tmp_path, properties=_reader(props)) is False


def test_an_editor_opening_the_project_folder_does_not_belong(tmp_path) -> None:
    """Only a file the unit runs anchors it. An autostarted editor handed the
    project's directory names a path inside it without being its server."""
    props = {
        "FragmentPath": GENERATED,
        "WorkingDirectory": "!/home/ants",
        "ExecStart": _exec_start(f"/usr/bin/kate {tmp_path}"),
    }
    assert unit_belongs_to("kate.service", tmp_path, properties=_reader(props)) is False


def test_a_sibling_sharing_the_project_s_name_prefix_does_not_belong(
    tmp_path,
) -> None:
    project = tmp_path / "site"
    sibling = tmp_path / "site-old"
    project.mkdir()
    sibling.mkdir()
    props = {
        "FragmentPath": GENERATED,
        "WorkingDirectory": f"!{sibling}",
        "ExecStart": _exec_start(f"/usr/bin/node {sibling}/serve.mjs"),
    }
    assert unit_belongs_to("b.service", project, properties=_reader(props)) is False


def test_a_command_path_behind_a_locked_folder_is_no_evidence(tmp_path) -> None:
    """review-code 2026-10-08 L05-M2. `Path.is_file()` re-raises `EACCES` on
    Python 3.13 (`docs/claude/traps.md`, the pathlib trap), and this function
    runs inside the poll's classification, where an escaping exception is
    swallowed and the tick's statuses are lost — every second, since nothing
    is cached on an exception. A file we cannot see proves nothing, so the
    token anchors nothing.

    Dies on removing the guard around `is_file()`.
    """
    locked = tmp_path / "locked"
    locked.mkdir()
    props = {
        "FragmentPath": GENERATED,
        "WorkingDirectory": "!/home/ants",
        "ExecStart": _exec_start(f"/usr/bin/python3 {locked}/serve.py"),
    }
    locked.chmod(0)
    try:
        if os.access(locked, os.X_OK):
            pytest.skip("running with privileges that ignore the mode bits")
        assert (
            unit_belongs_to("a.service", tmp_path, properties=_reader(props)) is False
        )
    finally:
        locked.chmod(0o700)


def test_an_unreadable_unit_answers_none_rather_than_a_verdict(tmp_path) -> None:
    def broken(unit: str, names: object, timeout: float) -> dict[str, str]:
        raise OSError("systemctl failed")

    assert unit_belongs_to("a.service", tmp_path, properties=broken) is None


@pytest.mark.parametrize(
    ("state", "missing"), [("not-found", True), ("loaded", False), ("", False)]
)
def test_only_systemd_s_own_answer_makes_a_unit_missing(state, missing) -> None:
    props = {"LoadState": state}
    assert unit_is_missing("a.service", properties=_reader(props)) is missing


def test_a_unit_nobody_could_ask_about_is_not_missing() -> None:
    def broken(unit: str, names: object, timeout: float) -> dict[str, str]:
        raise OSError("systemctl failed")

    assert unit_is_missing("a.service", properties=broken) is False


def _timeout(argv, **kwargs):
    raise subprocess.TimeoutExpired(argv, UNIT_VERB_TIMEOUT_SECONDS)


def test_a_timed_out_reload_is_worded_for_a_person() -> None:
    """LWSM-1528. The reason reaches the user through `set_drop_in`; Python's
    own "Command [...] timed out after 15.0 seconds" is not a sentence for
    them. `drive_unit` words its timeout the same way.

    Dies on `str(exc)`."""
    outcome = REAL_RELOAD(run=_timeout)

    assert not outcome.ok and outcome.timed_out
    assert "did not finish" in outcome.reason
    assert "Command" not in outcome.reason
    assert not REAL_RELOAD(run=FakeRun(returncode=1)).timed_out


def _reload_script(monkeypatch, *answers: bool) -> list[str]:
    """Replace the reload with one that answers `answers` in turn: True is ok,
    False is a timeout."""
    calls: list[str] = []
    queue = list(answers)

    def reload(**_kwargs: object) -> service.UnitOutcome:
        calls.append("daemon-reload")
        ok = queue.pop(0)
        return service.UnitOutcome(
            ok=ok, verb="daemon-reload", unit="", reason="", timed_out=not ok
        )

    monkeypatch.setattr(service, "reload_user_manager", reload)
    monkeypatch.setattr(service, "drop_in_seen", lambda unit, path: True)
    return calls


def test_a_timed_out_reload_after_a_set_reloads_once_more_without_the_file(
    monkeypatch,
) -> None:
    """LWSM-1528. A reload that timed out may still have loaded the drop-in, so
    discarding the file alone leaves a stale `PORT` loaded for a manual start.
    The file is gone first, so the second reload loads its absence.

    Dies on not retrying, and on retrying before the discard."""
    seen_at_retry: list[bool] = []
    calls = _reload_script(monkeypatch, False, True)
    path = service.drop_in_path("a.service")
    inner = service.reload_user_manager

    def reload(**kwargs):
        seen_at_retry.append(path.exists())
        return inner(**kwargs)

    monkeypatch.setattr(service, "reload_user_manager", reload)

    outcome = service.set_drop_in("a.service", 4321)

    assert not outcome.ok and outcome.timed_out
    assert calls == ["daemon-reload", "daemon-reload"]
    assert seen_at_retry == [True, False]
    assert not path.exists()


def test_a_plain_reload_failure_is_not_retried(monkeypatch) -> None:
    """Only a timeout leaves the answer open; systemd's own "no" does not."""
    calls = _reload_script(monkeypatch, True)
    monkeypatch.setattr(
        service,
        "reload_user_manager",
        lambda **_: (
            calls.append("daemon-reload")
            or service.UnitOutcome(ok=False, verb="daemon-reload", unit="")
        ),
    )

    assert not service.set_drop_in("a.service", 4321).ok
    assert calls == ["daemon-reload"]


def test_a_timed_out_reload_after_a_clear_is_tried_once_more(monkeypatch) -> None:
    """LWSM-1528, the mirror case: the file is removed, the reload times out,
    and systemd may still hold the old drop-in loaded.

    Dies on returning the first timeout without a second reload."""
    calls = _reload_script(monkeypatch, True)
    service.set_drop_in("a.service", 4321)
    calls.clear()
    calls = _reload_script(monkeypatch, False, True)

    outcome = service.clear_drop_in("a.service")

    assert outcome.ok
    assert calls == ["daemon-reload", "daemon-reload"]


@pytest.mark.parametrize(
    ("answers", "logged"),
    [((True,), False), ((False, True), False), ((False, False), True)],
    ids=["read", "read the second time", "never read"],
)
@pytest.mark.parametrize("route", ["sweep", "set"])
def test_drop_ins_systemd_may_still_hold_are_in_the_app_log(
    monkeypatch, caplog, route: str, answers: tuple[bool, ...], logged: bool
) -> None:
    """LWSM-1640 (review 06.7): the second reload's answer was not looked at."""
    calls = _reload_script(monkeypatch, True)
    service.set_drop_in("a.service", 4321)
    calls = _reload_script(monkeypatch, *answers)
    if route == "sweep":
        assert service.sweep_drop_ins() == ["a.service"]
    else:
        service.set_drop_in("a.service", 4321)

    assert len(calls) == len(answers)
    told = [
        line
        for line in caplog.messages
        if "drop-ins just removed" in line or "port setting just removed" in line
    ]
    assert bool(told) is logged


def test_a_refused_field_is_blank_but_a_bug_is_not_hidden() -> None:
    """LWSM-1528. `describe_holder` blanks what the process refuses to say; a
    `TypeError` from reading it is a defect, not a blank field.

    Dies on `except Exception`."""
    import psutil

    class Refuses:
        def exe(self):
            raise psutil.AccessDenied(1)

        def uids(self):
            raise TypeError("a bug")

    with pytest.raises(TypeError):
        describe_holder(1, process=Refuses(), read_cgroup=lambda pid: "")

    class Silent:
        def __getattr__(self, name):
            def refuse():
                raise psutil.AccessDenied(1)

            return refuse

    holder = describe_holder(1, process=Silent(), read_cgroup=lambda pid: "")
    assert (holder.exe, holder.uid, holder.cmdline) == (None, None, "")


def test_systemd_s_message_loses_control_and_bidi_characters() -> None:
    """Foreign text reaching a widget: a carriage return, ESC and a right-to-left
    override become U+FFFD, as `configfile.display_text` does everywhere else.

    Dies on stripping only newlines.
    """
    run = FakeRun(returncode=1, stderr="Failed\r\x1b[31m‮evil next\n")
    outcome = drive_unit("stop", "ants-stats.service", run=run)

    assert not outcome.ok
    for bad in ("\r", "\x1b", "‮", " ", "\n"):
        assert bad not in outcome.reason
    assert outcome.reason.startswith("Failed")


# --- LWSM-1638: dead mounts, and paths holding a space -----------------------


@pytest.mark.parametrize("dead", ["project", "working folder"])
def test_a_dead_mount_does_not_hold_the_belonging_question(
    dead_mount, tmp_path, dead: str
) -> None:
    """The poll asks this for each holder in a unit, and one that never answered
    stopped every row updating. No answer is None, which nothing acts on."""
    folder = Path(dead_mount.path) / "site"
    project, working = (folder, tmp_path) if dead == "project" else (tmp_path, folder)
    props = {
        "FragmentPath": "/run/user/1/x.service",
        "WorkingDirectory": f"!{working}",
        "ExecStart": _exec_start("/usr/bin/python3 tray.py"),
    }

    belongs = unit_belongs_to("a.service", project, properties=_reader(props))

    assert dead_mount.held == [], "the poll's thread asked the dead mount"
    assert belongs is None


@pytest.mark.parametrize(
    ("command", "belongs"),
    [
        ("/usr/bin/python3 {project}/tray.py --quiet", True),
        ("/usr/bin/python3 -u {project}/my app/tray icon.py", True),
        ("/usr/bin/python3 {elsewhere}/tray.py", True),
        ("/usr/bin/ide {project}", False),
        ("/usr/bin/ide {project}/my app --new-window", False),
        ("/usr/bin/python3 {project} old/tray.py", False),
        ("/usr/bin/python3 /srv{project}/tray.py", False),
    ],
)
def test_a_command_naming_a_path_with_a_space_anchors_the_unit(
    tmp_path, command: str, belongs: bool
) -> None:
    """ADR-0003's third anchor. systemctl joins the arguments with spaces and
    quotes nothing, so such a path arrived in pieces and Stop refused the
    project's own server. The command may name the project's folder where it
    really is, not through the link the user added."""
    real, project = tmp_path / "really here", tmp_path / "my site"
    real.mkdir()
    project.symlink_to(real)
    for file in (
        project / "tray.py",
        project / "my app" / "tray icon.py",
        tmp_path / "my site old" / "tray.py",
    ):
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("", encoding="utf-8")
    props = {
        "FragmentPath": "/run/user/1/x.service",
        "WorkingDirectory": "!/",
        "ExecStart": _exec_start(command.format(project=project, elsewhere=real)),
    }

    assert unit_belongs_to("a.service", project, properties=_reader(props)) is belongs


@pytest.mark.parametrize(
    ("cgroup", "manager"),
    [
        ("0::/user.slice/user-{uid}.slice/user@{uid}.service/init.scope\n", True),
        (
            "0::/user.slice/user-{uid}.slice/user@{uid}.service/app.slice/a.service\n",
            False,
        ),
        ("0::/user.slice/user-9{uid}.slice/user@9{uid}.service/init.scope\n", False),
        ("0::/init.scope\n", False),
        ("", False),
    ],
    ids=["ours", "a service", "another user's", "the system's", "nothing"],
)
def test_the_user_s_service_manager_is_known_by_its_cgroup(cgroup, manager) -> None:
    """It holds the port of a service that its `.socket` unit starts."""
    raw = cgroup.replace("{uid}", str(os.getuid()))
    assert is_user_manager(4242, read_cgroup=lambda pid: raw) is manager


def test_a_process_that_has_gone_is_not_the_service_manager() -> None:
    def gone(pid: int) -> str:
        raise FileNotFoundError(pid)

    assert not is_user_manager(4242, read_cgroup=gone)


@pytest.mark.parametrize(
    ("cgroup", "inside"),
    [
        ("/user@{uid}.service/app.slice/a.service", True),
        ("/user@{uid}.service/app.slice/a.service/container", True),
        ("/user@{uid}.service/app.slice/ba.service", False),
        ("/user@9{uid}.service/app.slice/a.service", False),
        ("/system.slice/a.service", False),
        ("", False),
    ],
)
def test_a_unit_s_processes_are_known_below_its_own_cgroup_too(cgroup, inside) -> None:
    """A container's server runs in a cgroup of its own, below its unit's."""
    raw = "0::" + cgroup.replace("{uid}", str(os.getuid())) + "\n"
    ours = service.runs_in_unit(4242, "a.service", read_cgroup=lambda pid: raw)
    assert ours is inside


def test_a_stop_names_the_socket_units_that_start_the_service_again() -> None:
    """Seen with systemd 262 (2026-12-22): `stop` ends the service with exit 0,
    its `.socket` unit listens on, and the next connection starts it again."""
    said = {
        "stop": "",
        "a.service": "a.socket idle.socket a.timer\n",
        "a.socket": "ActiveState=active\nJob=\n",
        "idle.socket": "ActiveState=inactive\nJob=\n",
    }

    def run(argv, **_kwargs):
        asked = argv[-1] if argv[2] == "show" else argv[2]
        return subprocess.CompletedProcess(argv, 0, said[asked], "")

    assert drive_unit("stop", "a.service", run=run).listening == ("a.socket",)


def test_a_stop_that_worked_stays_one_where_its_sockets_cannot_be_read() -> None:
    def run(argv, **_kwargs):
        if argv[2] != "stop":
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(argv, 0, "", "")

    outcome = drive_unit("stop", "a.service", run=run)
    assert outcome.ok and outcome.listening == ()


def _absent(argv, **kwargs):
    raise FileNotFoundError("systemctl")


@pytest.mark.gui
@pytest.mark.parametrize(
    ("outcome", "said"),
    [
        (
            lambda: drive_unit("stop", "a.service", run=_absent),
            "systemctl is not installed",
        ),
        (
            lambda: drive_unit("stop", "a.service", run=_timeout),
            f"systemctl stop did not finish within {UNIT_VERB_TIMEOUT_SECONDS:.0f} "
            "seconds",
        ),
        (
            lambda: drive_unit("stop", "a.service", run=FakeRun(returncode=1)),
            "systemctl stop failed",
        ),
        (
            lambda: drive_unit("stop", "-M.service", run=FakeRun()),
            "refusing to drive '-M.service': not a drivable unit name",
        ),
        (
            lambda: service.set_drop_in("-M.service", 4321),
            "refusing '-M.service': not a drivable unit name",
        ),
        (
            lambda: service.clear_drop_in("-M.service"),
            "refusing '-M.service': not a drivable unit name",
        ),
    ],
)
def test_a_failed_verb_is_told_in_the_users_language(qapp, outcome, said) -> None:
    """LWSM-1478. The last three pass through a `ValueError`."""
    reason = outcome().reason

    assert reason == said
    with core_translated():
        assert shown(reason) == f"<{said}>"


@pytest.mark.gui
def test_systemds_own_words_are_not_translated(qapp) -> None:
    reason = drive_unit("stop", "a.service", run=FakeRun(1, stderr="No.")).reason
    with core_translated():
        assert shown(reason) == "No."


@pytest.mark.gui
def test_a_drop_in_that_did_not_work_is_told_in_the_users_language(
    qapp, reloads, monkeypatch
) -> None:
    """LWSM-1478."""
    monkeypatch.setattr(service, "drop_in_seen", lambda unit, path: False)
    folder = service.drop_in_path("a.service").parent
    unread = service.set_drop_in("a.service", 4321).reason
    service.drop_in_path("a.service").mkdir(parents=True)
    kept = service.clear_drop_in("a.service").reason

    assert unread == (
        f"systemd did not read the port setting written to {folder}; "
        "XDG_CONFIG_HOME may differ between this app and your user's service manager"
    )
    assert kept == "could not remove 50-lwsm-port.conf (Is a directory)"
    with core_translated():
        assert shown(unread) == f"<{unread}>"
        assert shown(kept) == f"<{kept}>"
