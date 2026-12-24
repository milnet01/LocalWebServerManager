"""LWSM-1187 — which browsers the desktop offers, and launching one.

`browsers.py` is core (`coding-overrides.md § O1`), so every rule here is exercised
with no display and no `qtbot`.
"""

from __future__ import annotations

import logging
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from core_translator import core_translated
from lwsm import browsers
from lwsm.browsers import Browser, BrowserError
from lwsm.configfile import MAX_DISPLAY_NAME_CHARS, MAX_FILE_BYTES
from lwsm.message import shown, why

FIREFOX = """\
[Desktop Entry]
Type=Application
Name=Firefox
Exec=/usr/bin/firefox %u
MimeType=text/html;x-scheme-handler/http;x-scheme-handler/https;
"""


@pytest.fixture(autouse=True)
def _fake_programs_exist(monkeypatch: pytest.MonkeyPatch) -> None:
    """Entries here name made-up programs (`/mine`, `/usr/bin/testbrowser`).

    Since LWSM-1533 an entry whose `Exec` program is not on the machine is not
    offered, so a program that is not on disk counts as installed unless it is
    under `/nonexistent/`. A path that does exist is judged by the real
    `shutil.which`, which is what the `TryExec` tests need.
    """
    real_which = shutil.which

    def which(name: str, *args: object, **kwargs: object) -> str | None:
        if name.startswith("/nonexistent/"):
            return None
        if os.path.exists(name):
            return real_which(name, *args, **kwargs)  # type: ignore[arg-type]
        return name

    monkeypatch.setattr(shutil, "which", which)


def write(directory: Path, name: str, text: str) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / name
    path.write_text(text)
    return path


def entry(**overrides: str) -> str:
    """A minimal valid browser entry with named lines replaced or added."""
    fields = {
        "Type": "Application",
        "Name": "Test Browser",
        "Exec": "/usr/bin/testbrowser %u",
        "MimeType": "x-scheme-handler/http;",
    }
    fields.update(overrides)
    body = "\n".join(f"{key}={value}" for key, value in fields.items())
    return f"[Desktop Entry]\n{body}\n"


# --------------------------------------------------------------------------
# parse_exec — the spec's quoting rules, without a shell
# --------------------------------------------------------------------------


def test_parse_exec_splits_on_unquoted_whitespace() -> None:
    assert browsers.parse_exec("/usr/bin/firefox  --new-tab %u") == (
        "/usr/bin/firefox",
        "--new-tab",
        "%u",
    )


def test_parse_exec_keeps_a_quoted_path_whole() -> None:
    """A space in a program path must not become two arguments.

    This is the rule that makes parsing worth doing at all rather than
    `str.split`, and the one a naive split gets wrong.
    """
    assert browsers.parse_exec('"/opt/My Browser/run" %u') == (
        "/opt/My Browser/run",
        "%u",
    )


def test_parse_exec_honours_a_backslash_escape_inside_quotes() -> None:
    assert browsers.parse_exec('"a\\"b" %u') == ('a"b', "%u")


def test_parse_exec_of_an_empty_value_is_empty() -> None:
    assert browsers.parse_exec("   ") == ()


# --------------------------------------------------------------------------
# expand — field codes
# --------------------------------------------------------------------------


@pytest.mark.parametrize("code", ["%u", "%U", "%f", "%F"])
def test_expand_substitutes_the_url_for_each_url_code(code: str) -> None:
    assert browsers.expand(("/bin/b", code), "http://localhost:3000/") == (
        "/bin/b",
        "http://localhost:3000/",
    )


@pytest.mark.parametrize("code", ["%d", "%D", "%n", "%N", "%v", "%m", "%i", "%c", "%k"])
def test_expand_drops_a_code_it_carries_no_value_for(code: str) -> None:
    """Dropped, never passed through.

    `%i` is the sharp one: it expands to *two* arguments or to none, so leaving
    it in place hands the browser a literal `%i` to open.
    """
    assert browsers.expand(("/bin/b", code, "%u"), "http://x/") == (
        "/bin/b",
        "http://x/",
    )


def test_expand_appends_the_url_when_the_entry_declares_no_code() -> None:
    assert browsers.expand(("/bin/b", "--new-tab"), "http://x/") == (
        "/bin/b",
        "--new-tab",
        "http://x/",
    )


def test_expand_leaves_flatpaks_file_forwarding_markers_alone() -> None:
    """A real entry shape, taken from this machine's installed Brave (2026-08-24).

    `@@u` and `@@` are not Desktop Entry field codes — they are Flatpak's own
    file-forwarding markers, and `flatpak run --file-forwarding` consumes them
    itself, treating what sits between them as URIs (`man flatpak-run`,
    verified rather than assumed). So passing them through with the URL between
    them is correct, and stripping or substituting them would break every
    Flatpak browser.

    No fixture author would have invented this; it came from running the real
    matcher over the real 381-entry population, which is the only thing that
    answers "what else did this match?".
    """
    argv = (
        "/usr/bin/flatpak",
        "run",
        "--command=brave",
        "--file-forwarding",
        "com.brave.Browser",
        "@@u",
        "%U",
        "@@",
    )
    assert browsers.expand(argv, "http://localhost:3000/") == (
        "/usr/bin/flatpak",
        "run",
        "--command=brave",
        "--file-forwarding",
        "com.brave.Browser",
        "@@u",
        "http://localhost:3000/",
        "@@",
    )


def test_expand_unescapes_a_literal_percent() -> None:
    assert browsers.expand(("/bin/b", "100%%", "%u"), "http://x/") == (
        "/bin/b",
        "100%",
        "http://x/",
    )


def test_expand_substitutes_a_url_code_inside_a_longer_argument() -> None:
    """The spec forbids `%U` and `%F` inside an argument, not `%u` or `%f`.

    So `--url=%u` is a legal entry, and matching whole tokens only handed the
    browser a literal `--url=%u` and then a second, bare URL (review-code
    2026-10-08 L08-L4).
    """
    assert browsers.expand(("/bin/b", "--url=%u"), "http://x/") == (
        "/bin/b",
        "--url=http://x/",
    )


def test_expand_strips_a_dropped_code_inside_a_longer_argument() -> None:
    """Expanded to nothing in place, as GLib's launcher does, never left literal."""
    assert browsers.expand(("/bin/b", "--icon=%i", "%u"), "http://x/") == (
        "/bin/b",
        "--icon=",
        "http://x/",
    )


def test_expand_reads_an_escaped_percent_before_a_code_letter() -> None:
    """`%%u` is a literal `%u`, so it is not a URL code and the URL is appended.

    Left to right, one pair at a time: a replace-then-substitute order turns
    `%%u` into `%u` and then into the URL.
    """
    assert browsers.expand(("/bin/b", "--x=%%u"), "http://x/") == (
        "/bin/b",
        "--x=%u",
        "http://x/",
    )


# --------------------------------------------------------------------------
# installed — which entries count as a browser
# --------------------------------------------------------------------------


def test_an_http_handler_is_offered(tmp_path: Path) -> None:
    write(tmp_path, "firefox.desktop", FIREFOX)
    found = browsers.installed((tmp_path,)).browsers
    assert [b.entry_id for b in found] == ["firefox.desktop"]
    assert found[0].name == "Firefox"
    assert found[0].argv == ("/usr/bin/firefox", "%u")


def test_an_entry_that_handles_no_http_scheme_is_not_a_browser(tmp_path: Path) -> None:
    write(tmp_path, "editor.desktop", entry(MimeType="text/plain;"))
    assert browsers.installed((tmp_path,)).browsers == ()


@pytest.mark.parametrize("key", ["NoDisplay", "Hidden"])
def test_an_entry_the_desktop_hides_is_not_offered(tmp_path: Path, key: str) -> None:
    write(tmp_path, "b.desktop", entry(**{key: "true"}))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_a_non_application_entry_is_not_offered(tmp_path: Path) -> None:
    write(tmp_path, "b.desktop", entry(Type="Link"))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_an_entry_with_no_exec_is_not_offered(tmp_path: Path) -> None:
    write(tmp_path, "b.desktop", entry(Exec=""))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_a_desktop_action_group_cannot_supply_the_exec(tmp_path: Path) -> None:
    """The Exec must come from `[Desktop Entry]`, never from an action group.

    A real browser entry carries actions like "New Private Window", each with
    its own `Exec=`. Reading past the group header would launch the action
    instead of the browser — and it would look almost right, which is what
    makes it worth a test.
    """
    write(
        tmp_path,
        "b.desktop",
        entry()
        + "\n[Desktop Action new-private-window]\nExec=/usr/bin/wrong --private\n",
    )
    (found,) = browsers.installed((tmp_path,)).browsers
    assert found.argv == ("/usr/bin/testbrowser", "%u")


def test_an_action_groups_mimetype_cannot_make_an_entry_a_browser(
    tmp_path: Path,
) -> None:
    """The group header is what stops the scan, and `setdefault` is not enough.

    The Exec test above cannot see this, and neither could a first draft of this
    one: first-key-wins protects any key `[Desktop Entry]` DECLARES, so both
    stayed green under the mutation. What has no backstop is a key the entry
    group omits entirely -- here an application that is not a browser at all,
    beside an action group that names the http handler. A scan that does not
    stop at the header adopts it and offers a text editor as a browser.
    """
    write(
        tmp_path,
        "editor.desktop",
        "[Desktop Entry]\n"
        "Type=Application\n"
        "Name=Editor\n"
        "Exec=/usr/bin/editor %f\n"
        "\n"
        "[Desktop Action open-link]\n"
        "MimeType=x-scheme-handler/http;\n",
    )
    assert browsers.installed((tmp_path,)).browsers == ()


def test_an_entry_whose_tryexec_binary_is_gone_is_not_offered(tmp_path: Path) -> None:
    """A stale entry for an uninstalled browser must not reach the dropdown.

    Offering it means the user picks a browser that then fails at the click,
    which reads as the app being broken rather than the entry being stale.
    """
    write(tmp_path, "b.desktop", entry(TryExec="/nonexistent/definitely-not-here"))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_an_entry_with_no_tryexec_whose_exec_program_is_gone_is_not_offered(
    tmp_path: Path,
) -> None:
    """LWSM-1533: `TryExec` is optional, and an entry without it for an
    uninstalled browser stayed in the list, so the window's "not installed"
    message was never reached."""
    write(tmp_path, "b.desktop", entry(Exec="/nonexistent/uninstalled-browser %u"))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_an_entry_with_no_tryexec_whose_exec_program_can_be_run_is_offered(
    tmp_path: Path,
) -> None:
    """The other half, with a real executable and the real `shutil.which`."""
    target = tmp_path / "bin" / "browser"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\n")
    target.chmod(0o755)
    write(tmp_path / "apps", "b.desktop", entry(Exec=f"{target} %u"))
    assert [b.entry_id for b in browsers.installed((tmp_path / "apps",)).browsers] == [
        "b.desktop"
    ]


def test_an_exec_program_that_cannot_be_run_is_not_offered(tmp_path: Path) -> None:
    """Present is not installed: a non-executable file is no program."""
    target = tmp_path / "bin" / "browser"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\n")
    target.chmod(0o644)
    write(tmp_path / "apps", "b.desktop", entry(Exec=f"{target} %u"))
    assert browsers.installed((tmp_path / "apps",)).browsers == ()


def test_an_entry_whose_tryexec_file_cannot_be_run_is_not_offered(
    tmp_path: Path,
) -> None:
    """Present is not installed: the spec ignores a TryExec that is not executable.

    An `exists()` fallback accepted it, which is the offered-then-fails-at-the-
    click case TryExec is there to prevent (review-code 2026-10-08 L08-L5).
    """
    target = tmp_path / "bin" / "browser"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\n")
    target.chmod(0o644)
    write(tmp_path / "apps", "b.desktop", entry(TryExec=str(target)))
    assert browsers.installed((tmp_path / "apps",)).browsers == ()


def test_an_entry_whose_tryexec_file_can_be_run_is_offered(tmp_path: Path) -> None:
    """The other half: an absolute, executable TryExec still passes."""
    target = tmp_path / "bin" / "browser"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\n")
    target.chmod(0o755)
    write(tmp_path / "apps", "b.desktop", entry(TryExec=str(target)))
    assert [b.entry_id for b in browsers.installed((tmp_path / "apps",)).browsers] == [
        "b.desktop"
    ]


def test_the_user_directory_shadows_a_system_entry_of_the_same_id(
    tmp_path: Path,
) -> None:
    """XDG precedence: the first directory to define an id wins."""
    user, system = tmp_path / "user", tmp_path / "system"
    write(user, "firefox.desktop", entry(Name="Mine", Exec="/mine %u"))
    write(system, "firefox.desktop", entry(Name="Packaged", Exec="/packaged %u"))
    (found,) = browsers.installed((user, system)).browsers
    assert found.name == "Mine"
    assert found.argv == ("/mine", "%u")


def test_a_hidden_user_entry_hides_the_system_entry_of_the_same_id(
    tmp_path: Path,
) -> None:
    """`Hidden=true` is the Desktop Entry spec's "deleted" marker.

    The shadowing above held only when the user's entry was itself a browser,
    so a user who deleted a browser this way still had the packaged copy
    offered — LWSM-1248's failure by the standard route (2026-10-01 review,
    L6-M2).

    Dies on skipping on the found set rather than on every id seen.
    """
    user, system = tmp_path / "user", tmp_path / "system"
    write(user, "firefox.desktop", entry(Hidden="true"))
    write(system, "firefox.desktop", entry(Name="Packaged", Exec="/packaged %u"))
    assert browsers.installed((user, system)).browsers == ()


def test_the_list_is_sorted_by_name(tmp_path: Path) -> None:
    """Stable order, so the dropdown does not reshuffle between runs.

    Directory iteration order is not guaranteed, and a control whose entries
    move is one a user cannot build muscle memory for.
    """
    write(tmp_path, "z.desktop", entry(Name="Alpha"))
    write(tmp_path, "a.desktop", entry(Name="Zulu"))
    found = browsers.installed((tmp_path,)).browsers
    assert [b.name for b in found] == ["Alpha", "Zulu"]


def test_entry_dirs_puts_the_user_directory_first(monkeypatch) -> None:
    monkeypatch.setenv("XDG_DATA_HOME", "/home/x/.local/share")
    monkeypatch.setenv("XDG_DATA_DIRS", "/usr/local/share:/usr/share")
    assert browsers.entry_dirs() == (
        Path("/home/x/.local/share/applications"),
        Path("/usr/local/share/applications"),
        Path("/usr/share/applications"),
    )


# --------------------------------------------------------------------------
# Containment — one hostile entry costs its own row and nothing else
# --------------------------------------------------------------------------


def test_a_hostile_entry_costs_only_its_own_row(tmp_path: Path) -> None:
    """Every refusal shape in one fixture, beside a good entry that survives.

    This is the class `scanner.py` met four times — a non-`OSError` escaping a
    per-item loop and taking the whole batch with it. Asserted as a class here
    rather than one guard at a time, because that is what the four earlier
    fixes each failed to do.
    """
    write(tmp_path, "good.desktop", entry(Name="Good"))
    (tmp_path / "bad-utf8.desktop").write_bytes(b"[Desktop Entry]\nName=\xff\xfe\n")
    (tmp_path / "huge.desktop").write_bytes(b"#" * (MAX_FILE_BYTES + 1))
    (tmp_path / "a-directory.desktop").mkdir()

    assert [b.name for b in browsers.installed((tmp_path,)).browsers] == ["Good"]


def test_an_unreadable_directory_costs_only_that_directory(tmp_path: Path) -> None:
    """`Path.glob` raises `EACCES` on a directory you cannot enter (3.13).

    The same `pathlib` behaviour that returned 0 of 20 projects from the
    scanner. One bad directory must cost its own browsers, not the list.
    """
    good, blocked = tmp_path / "good", tmp_path / "blocked"
    write(good, "b.desktop", entry(Name="Good"))
    blocked.mkdir()
    blocked.chmod(0o000)
    try:
        if os.access(blocked, os.R_OK):  # pragma: no cover - running as root
            pytest.skip("cannot make a directory unreadable as this user")
        found = browsers.installed((blocked, good)).browsers
        assert [b.name for b in found] == ["Good"]
    finally:
        blocked.chmod(0o700)


def test_a_missing_directory_is_not_an_error(tmp_path: Path) -> None:
    result = browsers.installed((tmp_path / "nope",))
    assert result.browsers == ()
    assert result.reasons == ()


# --------------------------------------------------------------------------
# Sub-folders — the desktop-file id carries the path (LWSM-1339)
# --------------------------------------------------------------------------


def test_an_entry_in_a_subfolder_is_offered_under_its_prefixed_id(
    tmp_path: Path,
) -> None:
    """The Desktop Entry spec: `vendor/web.desktop` has the id `vendor-web.desktop`.

    A non-recursive glob never saw it, so a browser a package installs into a
    sub-folder of `applications/` was never offered.
    """
    write(tmp_path / "vendor", "web.desktop", entry(Name="Vendor Web"))
    (found,) = browsers.installed((tmp_path,)).browsers
    assert found.entry_id == "vendor-web.desktop"
    assert found.name == "Vendor Web"


def test_a_user_entry_shadows_a_system_subfolder_entry_with_the_same_id(
    tmp_path: Path,
) -> None:
    """Shadowing is by id, and the id is the prefixed one, not the base name."""
    user, system = tmp_path / "user", tmp_path / "system"
    write(user, "vendor-web.desktop", entry(Name="Mine", Exec="/mine %u"))
    write(system / "vendor", "web.desktop", entry(Name="Packaged"))
    (found,) = browsers.installed((user, system)).browsers
    assert found.name == "Mine"


def test_a_removed_association_applies_to_a_subfolder_entry(tmp_path: Path) -> None:
    """`mimeapps.list` names the prefixed id, so the lookup must use it too."""
    apps = tmp_path / "applications"
    write(apps / "vendor", "web.desktop", entry())
    lists = mimeapps(tmp_path / "config", removed="vendor-web.desktop;")
    assert browsers.installed((apps,), mimeapps=(lists,)).browsers == ()


def test_a_symlink_loop_inside_applications_yields_each_entry_once(
    tmp_path: Path,
) -> None:
    """A linked folder is not followed, so a loop cannot repeat or hang the scan."""
    write(tmp_path / "vendor", "web.desktop", entry(Name="Vendor Web"))
    (tmp_path / "vendor" / "loop").symlink_to(tmp_path, target_is_directory=True)
    found = browsers.installed((tmp_path,)).browsers
    assert [b.entry_id for b in found] == ["vendor-web.desktop"]


def test_a_dot_file_entry_is_skipped_as_the_glob_skipped_it(tmp_path: Path) -> None:
    """The old `glob("*.desktop")` never matched a dot-file; the walk keeps that."""
    write(tmp_path, ".hidden.desktop", entry(Name="Dot"))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_an_unreadable_subfolder_costs_only_itself_and_is_reported(
    tmp_path: Path,
) -> None:
    """The walk's own errors are not swallowed; a missing root still is."""
    write(tmp_path, "good.desktop", entry(Name="Good"))
    blocked = tmp_path / "blocked"
    write(blocked, "web.desktop", entry(Name="Hidden Away"))
    blocked.chmod(0o000)
    try:
        if os.access(blocked, os.R_OK):  # pragma: no cover - running as root
            pytest.skip("cannot make a directory unreadable as this user")
        result = browsers.installed((tmp_path,))
        assert [b.name for b in result.browsers] == ["Good"]
        assert any("blocked" in reason for reason in result.reasons)
    finally:
        blocked.chmod(0o700)


# --------------------------------------------------------------------------
# Bounds — a slow or huge applications tree cannot hold the window (LWSM-1340)
# --------------------------------------------------------------------------


def stopped_clock() -> object:
    """A clock that reads 0 once (the deadline is set from it) and 100 after."""
    readings = iter([0.0])
    return lambda: next(readings, 100.0)


def test_a_complete_scan_says_so(tmp_path: Path) -> None:
    write(tmp_path, "good.desktop", entry(Name="Good"))
    assert browsers.installed((tmp_path,)).complete is True


def test_a_scan_out_of_time_stops_and_says_the_list_is_partial(
    tmp_path: Path,
) -> None:
    write(tmp_path, "a.desktop", entry(Name="A"))
    write(tmp_path, "b.desktop", entry(Name="B"))

    result = browsers.installed((tmp_path,), now=stopped_clock(), budget_seconds=1.0)

    assert result.browsers == ()
    assert result.complete is False
    assert any("1 s" in reason for reason in result.reasons), result.reasons


def test_an_expired_budget_stops_the_walk_itself(tmp_path: Path, monkeypatch) -> None:
    """The listing is the slow part on a network mount, not only the reads."""
    write(tmp_path / "x" / "y" / "z", "web.desktop", entry())
    real_walk, visited = browsers.os.walk, []

    def counting_walk(*args, **kwargs):
        for step in real_walk(*args, **kwargs):
            visited.append(step[0])
            yield step

    monkeypatch.setattr(browsers.os, "walk", counting_walk)
    browsers.installed((tmp_path,), now=stopped_clock(), budget_seconds=1.0)

    assert len(visited) <= 1, visited


def test_the_entry_cap_stops_the_scan_and_says_the_list_is_partial(
    tmp_path: Path,
) -> None:
    for name in ("a", "b", "c"):
        write(tmp_path, f"{name}.desktop", entry(Name=name.upper()))

    result = browsers.installed((tmp_path,), max_entries=2)

    assert [b.name for b in result.browsers] == ["A", "B"]
    assert result.complete is False
    assert any("2 desktop entries" in reason for reason in result.reasons)


def test_the_entry_cap_counts_across_directories(tmp_path: Path) -> None:
    """A later directory, even a missing one, cannot undo the cut."""
    one, two = tmp_path / "one", tmp_path / "two"
    write(one, "a.desktop", entry(Name="A"))
    write(two, "b.desktop", entry(Name="B"))
    result = browsers.installed((one, two, tmp_path / "missing"), max_entries=1)
    assert [b.name for b in result.browsers] == ["A"]
    assert result.complete is False


def test_the_budget_is_checked_between_entry_reads(tmp_path: Path, monkeypatch) -> None:
    """Reading the entries is the other slow part, after the listing."""
    write(tmp_path, "a.desktop", entry(Name="A"))
    write(tmp_path, "b.desktop", entry(Name="B"))
    clock = [0.0]
    real = browsers._browser_from

    def slow_read(*args, **kwargs):
        clock[0] = 100.0
        return real(*args, **kwargs)

    monkeypatch.setattr(browsers, "_browser_from", slow_read)
    result = browsers.installed((tmp_path,), now=lambda: clock[0], budget_seconds=1.0)

    assert [b.name for b in result.browsers] == ["A"]
    assert result.complete is False


def test_exactly_the_cap_is_still_a_complete_scan(tmp_path: Path) -> None:
    write(tmp_path, "a.desktop", entry(Name="A"))
    write(tmp_path, "b.desktop", entry(Name="B"))
    result = browsers.installed((tmp_path,), max_entries=2)
    assert len(result.browsers) == 2
    assert result.complete is True
    assert result.reasons == ()


# --------------------------------------------------------------------------
# by_id
# --------------------------------------------------------------------------


def test_by_id_finds_the_chosen_browser(tmp_path: Path) -> None:
    found = (Browser("firefox.desktop", "Firefox", ("/bin/ff", "%u")),)
    assert browsers.by_id(found, "firefox.desktop") is found[0]


@pytest.mark.parametrize("entry_id", [None, "uninstalled.desktop"])
def test_by_id_is_none_for_no_choice_and_for_a_stale_one(entry_id: str | None) -> None:
    """A stale id reads as "no choice", never as an error.

    The browser may simply be uninstalled today. Falling back to the desktop
    default keeps Open working, and the stored id stays in the file so
    reinstalling the browser restores the choice.
    """
    found = (Browser("firefox.desktop", "Firefox", ("/bin/ff", "%u")),)
    assert browsers.by_id(found, entry_id) is None


# --------------------------------------------------------------------------
# open_url
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    "url", ["file:///etc/passwd", "--version", "javascript:alert(1)", "ftp://x/"]
)
def test_open_url_refuses_anything_that_is_not_an_http_url(
    url: str, monkeypatch
) -> None:
    """The URL becomes `argv`, so it must not be able to read as an option.

    A refusal rather than an escape: `mainwindow.project_url` builds the only
    URL that reaches here, and there is no legitimate caller with a third
    scheme.
    """
    spawned: list = []
    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kw: spawned.append(argv))
    browser = Browser("b.desktop", "B", ("/bin/b", "%u"))

    with pytest.raises(BrowserError, match="refusing to open"):
        browsers.open_url(browser, url)

    # The assertion that matters. `pytest.raises(BrowserError)` alone passed
    # against a build with NO scheme check at all: the spawn of a nonexistent
    # binary fails and raises the same type, so the test was green for a reason
    # unrelated to the rule. The rule is that a bad URL never reaches a process.
    assert spawned == []


def test_open_url_spawns_the_expanded_argv_detached_and_never_a_shell(
    monkeypatch,
) -> None:
    seen: dict[str, object] = {}

    def fake_popen(argv, **kwargs):
        seen["argv"] = argv
        seen["kwargs"] = kwargs
        return type("Proc", (), {"pid": 1, "wait": lambda self, timeout=None: 0})()

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    browsers.open_url(
        Browser("b.desktop", "B", ("/bin/b", "--new-tab", "%u")),
        "http://localhost:3000/",
    )

    assert seen["argv"] == ("/bin/b", "--new-tab", "http://localhost:3000/")
    kwargs = seen["kwargs"]
    assert kwargs["start_new_session"] is True, (
        "a browser sharing our process group is a candidate for a signal "
        "supervisor.stop() aims at a server"
    )
    assert "shell" not in kwargs


@pytest.mark.parametrize(
    ("argv", "expected"),
    [
        (("/usr/bin/brave", "%U"), "/usr/bin/brave %s"),
        (("/bin/b", "--url=%u", "%i"), "/bin/b --url=%s"),
        # No URL code: `webbrowser` would drop the URL, so `%s` is appended.
        (("/bin/b",), "/bin/b %s"),
        (("/opt/my browser/b", "%u"), "'/opt/my browser/b' %s"),
        # `webbrowser` splits on os.pathsep, so this would arrive in pieces.
        (("/bin/b", "--profile=a:b", "%u"), None),
    ],
)
def test_browser_variable(argv, expected) -> None:
    """LWSM-1586: the desktop entry's command as a `BROWSER` value."""
    assert browsers.browser_variable(Browser("b.desktop", "B", argv)) == expected


@pytest.mark.integration
def test_pythons_webbrowser_opens_the_url_through_browser_variable(
    tmp_path: Path,
) -> None:
    """LWSM-1586's consumer: a sibling's `webbrowser.open` honours the value.

    The URL carries a space and a query, as a one-use link might, and must
    arrive as one argument after the entry's own option.
    """
    record = tmp_path / "seen"
    fake = tmp_path / "bin dir" / "fake-browser"
    fake.parent.mkdir()
    fake.write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > "{record}"\n', encoding="utf-8")
    fake.chmod(0o700)
    value = browsers.browser_variable(
        Browser("f.desktop", "F", (str(fake), "--new-tab", "%U"))
    )
    assert value is not None
    env = {"PATH": os.defpath, "BROWSER": value}

    subprocess.run(
        [
            sys.executable,
            "-I",
            "-c",
            "import webbrowser, sys; "
            "sys.exit(0 if webbrowser.open('http://127.0.0.1:1/?t=a b') else 1)",
        ],
        env=env,
        check=True,
        timeout=30,
    )

    assert record.read_text(encoding="utf-8").splitlines() == [
        "--new-tab",
        "http://127.0.0.1:1/?t=a b",
    ]


def test_open_url_reports_a_launch_failure_rather_than_raising_oserror(
    monkeypatch,
) -> None:
    def fake_popen(argv, **kwargs):
        raise FileNotFoundError(2, "No such file or directory")

    monkeypatch.setattr(subprocess, "Popen", fake_popen)
    with pytest.raises(BrowserError, match="could not launch"):
        browsers.open_url(Browser("b.desktop", "B", ("/gone", "%u")), "http://x/")


# --- LWSM-1249: a .desktop Name is untrusted and reaches the UI --------------


def test_a_browser_name_is_clipped_to_the_display_limit(tmp_path: Path) -> None:
    """`Name` is attacker-supplied and lands in a `horizontalAdvance()` call.

    The bullet's stated consequence — a column wider than the screen — does
    NOT occur: `_apply_text_metrics` takes `min(widest, cap)` and caps the
    browser column at `BROWSER_COLUMN_CHARS`. The real cost is what computing
    the width of that string takes. Measured 2026-09-06: a 1 MiB name costs
    **106 ms** in `horizontalAdvance`, on the GUI thread, per row, re-run on
    every font change — so a text-size change on a list of projects freezes
    for a multiple of that. At the display limit it is 0.5 ms.
    """
    write(tmp_path, "b.desktop", entry(Name="W" * 20_000))

    found = browsers.installed((tmp_path,)).browsers

    assert len(found) == 1
    assert len(found[0].name) <= MAX_DISPLAY_NAME_CHARS


def test_control_characters_in_a_browser_name_are_replaced(tmp_path: Path) -> None:
    """Same sanitiser as a project name, for the same measured reason.

    A `.desktop` file is not owned by this app, and the name reaches a combo
    item, a tooltip and an accessible name. A newline ends the `Name=` line,
    so the characters offered are ones that stay inside it.
    """
    write(
        tmp_path, "b.desktop", entry(Name="Evil\x07Browser\N{RIGHT-TO-LEFT OVERRIDE}")
    )

    found = browsers.installed((tmp_path,)).browsers

    assert len(found) == 1
    assert found[0].name == (
        "Evil\N{REPLACEMENT CHARACTER}Browser\N{REPLACEMENT CHARACTER}"
    )


def test_a_name_falling_back_to_the_file_stem_is_sanitised_too(
    tmp_path: Path,
) -> None:
    """The fallback is a FILENAME, which on Linux may itself hold a newline.

    Sanitising only the `Name=` value would leave the one branch that reads
    from the filesystem unguarded — and that is the branch whose input the
    author of the entry does not even have to write a valid key to reach.
    """
    write(tmp_path, "ev\nil.desktop", entry(Name=""))

    found = browsers.installed((tmp_path,)).browsers

    assert len(found) == 1
    assert "\n" not in found[0].name


# --- LWSM-1250: a refused entry is reported, not swallowed -------------------


def test_an_unreadable_entry_is_reported_and_named(tmp_path: Path) -> None:
    """`design.md`: "Every failure has a visible home... Nothing is swallowed".

    The per-entry containment was already right — one hostile file costs its
    own entry and nothing else — but no reason was collected and this module
    imported no logger. So a browser that IS installed and whose entry cannot
    be parsed became indistinguishable from one that is absent, and the window
    then told the user to reinstall something already present.

    The id is carried as well as the reason, because only the id lets a caller
    tell "refused" from "never there".
    """
    write(tmp_path, "good.desktop", entry(Name="Good"))
    (tmp_path / "broken.desktop").write_bytes(b"[Desktop Entry]\nName=\xff\xfe\n")

    result = browsers.installed((tmp_path,))

    assert [b.name for b in result.browsers] == ["Good"], "the readable one was lost"
    assert "broken.desktop" in result.refused
    assert any("broken.desktop" in reason for reason in result.reasons)


def test_a_clean_scan_reports_no_reasons(tmp_path: Path) -> None:
    """The quiet path stays quiet — a reason for every entry is noise."""
    write(tmp_path, "good.desktop", entry(Name="Good"))

    result = browsers.installed((tmp_path,))

    assert result.reasons == ()
    assert result.refused == frozenset()


def test_a_refusal_reaches_the_log(tmp_path: Path, caplog) -> None:
    """Logged, because the reasons alone reach only a caller that asks."""
    (tmp_path / "broken.desktop").write_bytes(b"[Desktop Entry]\nName=\xff\xfe\n")

    with caplog.at_level(logging.INFO, logger="lwsm.browsers"):
        browsers.installed((tmp_path,))

    assert "broken.desktop" in caplog.text


HOSTILE_FILE_NAME = "evil\nforged\u2028line\u202e"


def _assert_log_is_one_line_per_record(caplog) -> None:
    records = [r for r in caplog.records if r.name == "lwsm.browsers"]
    assert records, "nothing was logged"
    for record in records:
        text = record.getMessage()
        for bad in ("\n", "\u2028", "\u202e"):
            assert bad not in text, repr(text)


def test_a_refused_entry_with_a_hostile_name_logs_one_line(
    tmp_path: Path, caplog
) -> None:
    """A file name can carry a newline, which would forge a second record in
    `app.log` (LWSM-1078's shape)."""
    (tmp_path / f"{HOSTILE_FILE_NAME}.desktop").write_bytes(
        b"[Desktop Entry]\nName=\xff\xfe\n"
    )

    with caplog.at_level(logging.INFO, logger="lwsm.browsers"):
        browsers.installed((tmp_path,))

    _assert_log_is_one_line_per_record(caplog)


def test_an_unreadable_list_with_a_hostile_name_logs_one_line(
    tmp_path: Path, caplog
) -> None:
    lists = tmp_path / HOSTILE_FILE_NAME
    lists.mkdir()  # a directory where a file is expected

    with caplog.at_level(logging.INFO, logger="lwsm.browsers"):
        browsers.installed((tmp_path / "none",), mimeapps=(lists,))

    _assert_log_is_one_line_per_record(caplog)


def test_an_unreadable_folder_with_a_hostile_name_logs_one_line(
    tmp_path: Path, caplog
) -> None:
    blocked = tmp_path / HOSTILE_FILE_NAME
    write(blocked, "web.desktop", entry(Name="Hidden Away"))
    blocked.chmod(0o000)
    try:
        if os.access(blocked, os.R_OK):  # pragma: no cover - running as root
            pytest.skip("cannot make a directory unreadable as this user")
        with caplog.at_level(logging.INFO, logger="lwsm.browsers"):
            browsers.installed((tmp_path,))
    finally:
        blocked.chmod(0o700)

    _assert_log_is_one_line_per_record(caplog)


# --------------------------------------------------------------------------
# mimeapps.list — the associations the desktop actually resolves (LWSM-1248)
# --------------------------------------------------------------------------


def mimeapps(directory: Path, name: str = "mimeapps.list", **groups: str) -> Path:
    """A mimeapps.list with the named groups, e.g. removed="firefox.desktop;"."""
    titles = {
        "added": "Added Associations",
        "removed": "Removed Associations",
        "default": "Default Applications",
    }
    body = "\n\n".join(
        f"[{titles[key]}]\n"
        f"x-scheme-handler/http={value}\n"
        f"x-scheme-handler/https={value}"
        for key, value in groups.items()
    )
    return write(directory, name, body + "\n")


def test_a_removed_association_is_not_offered(tmp_path: Path) -> None:
    """The defect: a browser the user told the desktop not to use for links.

    `firefox.desktop` declares the handler itself, so the MimeType test alone
    offers it. The spec resolves it away, and that refusal is the whole item.
    """
    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)
    lists = mimeapps(tmp_path / "config", removed="firefox.desktop;")

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert [b.entry_id for b in result.browsers] == []


def test_an_added_association_is_offered_without_its_own_mimetype(
    tmp_path: Path,
) -> None:
    """The other half: an entry the desktop was told to use, that never says so.

    Declaring no `MimeType` is exactly why the MimeType test cannot see it.
    """
    apps = tmp_path / "applications"
    write(apps, "kiosk.desktop", entry(Name="Kiosk", MimeType=""))
    lists = mimeapps(tmp_path / "config", added="kiosk.desktop;")

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert [b.entry_id for b in result.browsers] == ["kiosk.desktop"]


def test_a_nodisplay_entry_the_desktop_adds_is_offered(tmp_path: Path) -> None:
    """`NoDisplay` means "not in the menus", and the spec's own example is a
    handler kept out of the menus. "Open with a custom command" writes exactly
    that, and adds it in `mimeapps.list` (review-code 2026-10-08 L08-M1).

    Only when ADDED. Google Chrome's package ships a second, `NoDisplay` copy
    of its entry that declares the handler itself (measured on this machine,
    2026-10-12), and offering every such entry listed Chrome twice.
    """
    apps = tmp_path / "applications"
    write(apps, "userapp-web.desktop", entry(Name="Custom", NoDisplay="true"))
    lists = mimeapps(tmp_path / "config", added="userapp-web.desktop;")

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert [b.entry_id for b in result.browsers] == ["userapp-web.desktop"]


def test_a_hidden_entry_the_desktop_adds_is_still_not_offered(tmp_path: Path) -> None:
    """`Hidden` means deleted, which no association brings back."""
    apps = tmp_path / "applications"
    write(apps, "gone.desktop", entry(Hidden="true"))
    lists = mimeapps(tmp_path / "config", added="gone.desktop;")

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert result.browsers == ()


def test_the_first_file_to_mention_an_id_wins(tmp_path: Path) -> None:
    """Precedence is per entry id, not per file (the MIME apps spec's rule).

    A user config that adds an entry must beat a system list that removes it,
    and the loser must not be re-applied afterwards.
    """
    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)
    high = mimeapps(tmp_path / "high", added="firefox.desktop;")
    low = mimeapps(tmp_path / "low", removed="firefox.desktop;")

    result = browsers.installed((apps,), mimeapps=(high, low))

    assert [b.entry_id for b in result.browsers] == ["firefox.desktop"]


def test_a_removal_applies_only_to_the_type_it_names(tmp_path: Path) -> None:
    """A removal for an unrelated type must not reach the browser list."""
    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)
    lists = write(
        tmp_path / "config",
        "mimeapps.list",
        "[Removed Associations]\nimage/png=firefox.desktop;\n",
    )

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert [b.entry_id for b in result.browsers] == ["firefox.desktop"]


def test_removing_one_scheme_keeps_a_browser_that_handles_the_other(
    tmp_path: Path,
) -> None:
    """A removal is per type, and the two link schemes are two types.

    Firefox taken off `https` alone still handles `http`, which is the only
    scheme `open_url` is ever given. Merging the two types under one verdict
    per entry dropped it from the list (review-code 2026-11-04 L11-L2).
    """
    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)
    lists = write(
        tmp_path / "config",
        "mimeapps.list",
        "[Removed Associations]\nx-scheme-handler/https=firefox.desktop;\n",
    )

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert [b.entry_id for b in result.browsers] == ["firefox.desktop"]


def test_a_browser_removed_from_every_scheme_it_declares_is_not_offered(
    tmp_path: Path,
) -> None:
    """The other side of the per-type verdict: an entry that declares only
    `https`, removed from `https`, handles no link scheme left."""
    apps = tmp_path / "applications"
    write(apps, "secure.desktop", entry(MimeType="x-scheme-handler/https;"))
    lists = write(
        tmp_path / "config",
        "mimeapps.list",
        "[Removed Associations]\nx-scheme-handler/https=secure.desktop;\n",
    )

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert result.browsers == ()


def test_an_unreadable_mimeapps_list_costs_only_itself(tmp_path: Path) -> None:
    """Somebody else's file, so the containment rule is the module's own.

    A list that cannot be read must not take the browser list with it, and it
    must still be reported rather than swallowed.
    """
    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)
    lists = tmp_path / "config" / "mimeapps.list"
    lists.parent.mkdir(parents=True)
    lists.mkdir()  # a directory where a file is expected

    result = browsers.installed((apps,), mimeapps=(lists,))

    assert [b.entry_id for b in result.browsers] == ["firefox.desktop"]
    assert any("mimeapps.list" in reason for reason in result.reasons)


def test_a_missing_mimeapps_list_is_not_an_error(tmp_path: Path) -> None:
    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)

    result = browsers.installed((apps,), mimeapps=(tmp_path / "nope.list",))

    assert [b.entry_id for b in result.browsers] == ["firefox.desktop"]
    assert result.reasons == ()


def test_mimeapps_paths_puts_the_user_config_first(monkeypatch) -> None:
    """Config dirs before data dirs, and a desktop-specific file before the plain
    one, per the MIME apps spec's search order."""
    monkeypatch.setenv("XDG_CONFIG_HOME", "/cfg")
    monkeypatch.setenv("XDG_CONFIG_DIRS", "/etc/xdg")
    monkeypatch.setenv("XDG_DATA_HOME", "/data")
    monkeypatch.setenv("XDG_DATA_DIRS", "/usr/share")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")

    paths = [str(p) for p in browsers.mimeapps_paths()]

    assert paths.index("/cfg/kde-mimeapps.list") < paths.index("/cfg/mimeapps.list")
    assert paths.index("/cfg/mimeapps.list") < paths.index("/etc/xdg/mimeapps.list")
    assert paths.index("/etc/xdg/mimeapps.list") < paths.index(
        "/data/applications/mimeapps.list"
    )


def test_mimeapps_paths_handles_a_multi_name_desktop(monkeypatch) -> None:
    """`XDG_CURRENT_DESKTOP` is a colon-separated list, most specific first."""
    monkeypatch.setenv("XDG_CONFIG_HOME", "/cfg")
    monkeypatch.setenv("XDG_CONFIG_DIRS", "/etc/xdg")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE:X-Generic")

    paths = [str(p) for p in browsers.mimeapps_paths()]

    assert paths.index("/cfg/kde-mimeapps.list") < paths.index(
        "/cfg/x-generic-mimeapps.list"
    )


def test_a_process_with_no_home_directory_still_lists_browsers(
    tmp_path: Path, monkeypatch
) -> None:
    """An unresolvable home must drop one search root, never raise.

    `Path.home()` RAISES rather than returning something falsy, and both
    lookups run inside `MainWindow.__init__` — so the raise aborted
    construction and left a window whose every later event failed on an
    attribute that was never assigned, surfacing as a Qt `changeEvent`
    traceback naming neither the home directory nor this module.

    Patched rather than driven by unsetting `HOME`, which is not enough:
    `expanduser` falls back to the passwd entry, so the guard survived a
    mutation probe against a test that only deleted the variable. This is
    `test_applog.py`'s and `test_registry.py`'s pattern for the same reason.

    The paths are asserted WHOLE, not merely non-empty: a guard that answered
    some placeholder instead of dropping the root would also survive.
    """

    def no_home() -> Path:
        raise RuntimeError("Could not determine home directory")

    monkeypatch.setattr(Path, "home", staticmethod(no_home))
    for name in ("HOME", "XDG_CONFIG_HOME", "XDG_DATA_HOME"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("XDG_CONFIG_DIRS", "/etc/xdg")
    monkeypatch.setenv("XDG_DATA_DIRS", "/usr/share")
    monkeypatch.setenv("XDG_CURRENT_DESKTOP", "KDE")

    apps = tmp_path / "applications"
    write(apps, "firefox.desktop", FIREFOX)

    assert browsers.entry_dirs() == (Path("/usr/share/applications"),)
    assert browsers.mimeapps_paths() == (
        Path("/etc/xdg/kde-mimeapps.list"),
        Path("/etc/xdg/mimeapps.list"),
        Path("/usr/share/applications/kde-mimeapps.list"),
        Path("/usr/share/applications/mimeapps.list"),
    )
    assert [b.entry_id for b in browsers.installed((apps,)).browsers] == [
        "firefox.desktop"
    ]


# --------------------------------------------------------------------------
# LWSM-1279 — the review-code 2026-09-01 lane 9 batch
# --------------------------------------------------------------------------


def test_a_scheme_that_merely_starts_with_http_is_not_a_browser(
    tmp_path: Path,
) -> None:
    """`MimeType` is a list of exact types; a substring test offered
    `x-scheme-handler/httprelay` as a browser."""
    write(tmp_path, "relay.desktop", entry(MimeType="x-scheme-handler/httprelay;"))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_a_terminal_entry_is_not_offered(tmp_path: Path) -> None:
    """A console browser launched with every stream on DEVNULL runs nowhere
    visible while `open_url` reports success."""
    write(tmp_path, "lynx.desktop", entry(Terminal="true"))
    assert browsers.installed((tmp_path,)).browsers == ()


def test_relative_xdg_directories_are_ignored(monkeypatch) -> None:
    """The base-directory spec: every path in these variables must be absolute,
    and a relative one is invalid and ignored. Used verbatim, it resolved
    against whatever directory the app was started from."""
    monkeypatch.setenv("HOME", "/home/x")
    monkeypatch.setenv("XDG_DATA_HOME", "relative/share")
    monkeypatch.setenv("XDG_DATA_DIRS", "rel/share:/usr/share")
    assert browsers.entry_dirs() == (
        Path("/home/x/.local/share/applications"),
        Path("/usr/share/applications"),
    )
    monkeypatch.setenv("XDG_CONFIG_HOME", "cfg")
    monkeypatch.setenv("XDG_CONFIG_DIRS", "etc/xdg:/etc/xdg")
    paths = [str(p) for p in browsers.mimeapps_paths()]
    assert all(p.startswith("/") for p in paths), paths
    assert "/home/x/.config/mimeapps.list" in paths


def test_exec_string_escapes_are_undone_before_quoting(tmp_path: Path) -> None:
    """`Exec` is a string-type value, so the general escapes (`\\\\` among them)
    apply first and the Exec quoting rules second. A literal backslash inside a
    quoted argument is therefore written as four in the file."""
    write(tmp_path, "b.desktop", entry(Exec='"/opt/a\\\\\\\\b" %u'))
    [browser] = browsers.installed((tmp_path,)).browsers
    assert browser.argv[0] == "/opt/a\\b"


def test_open_url_reaps_the_browser_it_started(monkeypatch) -> None:
    """The handle was discarded, leaving a zombie until some later `Popen` ran
    `subprocess._cleanup`."""
    import threading

    waited = threading.Event()

    class Proc:
        pid = 4711

        def wait(self, timeout=None):
            waited.set()
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: Proc())
    browsers.open_url(Browser("b.desktop", "B", ("/bin/b", "%u")), "http://x/")

    assert waited.wait(timeout=5), "nothing ever waited on the browser process"


def test_a_browser_opened_is_in_the_app_log_without_its_address(
    monkeypatch, caplog
) -> None:
    """LWSM-1640 (review 07.5). The address can hold a one-use link."""
    caplog.set_level(logging.INFO, logger="lwsm")

    class Proc:
        pid = 4711

        def wait(self, timeout=None):
            return 0

    monkeypatch.setattr(subprocess, "Popen", lambda argv, **kwargs: Proc())
    browsers.open_url(
        Browser("b.desktop", "B", ("/bin/b", "%u")), "http://localhost:1/?token=hunter2"
    )

    assert "opened b.desktop as pid 4711" in caplog.text
    assert "hunter2" not in caplog.text


def test_an_entry_saved_with_a_byte_order_mark_is_still_read(tmp_path: Path) -> None:
    """An editor-added BOM is invisible in that editor and turned the first
    group header into `\\ufeff[Desktop Entry]`, so the entry silently vanished
    (2026-10-01 review, L6-L4; LWSM-1182's rule for user-edited files).

    Dies on decoding desktop entries as plain `utf-8`.
    """
    write(tmp_path, "b.desktop", "﻿" + entry(Name="Marked"))
    (found,) = browsers.installed((tmp_path,), mimeapps=()).browsers
    assert found.name == "Marked"


def test_a_removal_in_a_mimeapps_list_with_a_bom_still_applies(tmp_path: Path) -> None:
    """The same BOM in `mimeapps.list` discarded a leading
    `[Removed Associations]`, offering the browser the user had removed.

    Dies on decoding `mimeapps.list` as plain `utf-8`.
    """
    apps = tmp_path / "apps"
    write(apps, "b.desktop", entry())
    mimeapps = write(
        tmp_path,
        "mimeapps.list",
        "﻿[Removed Associations]\nx-scheme-handler/http=b.desktop;\n",
    )
    assert browsers.installed((apps,), mimeapps=(mimeapps,)).browsers == ()


def test_open_url_reports_a_nul_in_the_arguments_rather_than_raising_valueerror() -> (
    None
):
    """LWSM-1602. `Popen` raises `ValueError`, not `OSError`, for an argument
    holding a NUL, and the scan lets one through from a `.desktop` `Exec`. It
    escaped `open_url` and the Open handler, which catches `BrowserError`
    alone, so Open failed with no message. Real `Popen`: it refuses before
    spawning anything.
    """
    with pytest.raises(BrowserError, match="could not launch"):
        browsers.open_url(
            Browser("b.desktop", "B", ("/bin/true", "a\x00b", "%u")), "http://x/"
        )


@pytest.mark.gui
@pytest.mark.parametrize(
    ("argv", "url", "said"),
    [
        (
            ("/nonexistent/b",),
            "http://x/",
            "could not launch B: [Errno 2] No such file or directory: '/nonexistent/b'",
        ),
        (("/bin/b",), "ftp://x/", "refusing to open 'ftp://x/': not an http(s) URL"),
    ],
)
def test_a_refused_open_is_told_in_the_users_language(qapp, argv, url, said) -> None:
    """LWSM-1478."""
    with pytest.raises(BrowserError) as refused:
        browsers.open_url(Browser("b.desktop", "B", argv), url)

    assert str(refused.value) == said
    with core_translated():
        assert shown(why(refused.value)) == f"<{said}>"
