"""LWSM-1209 — the desktop entry the installer actually writes.

`scripts/install-desktop-entry.sh` rewrites `Exec=` and `TryExec=` with the
resolved path to the executable. Both keys are built from a path the user
chose, so both are attacker-adjacent in the ordinary sense: nobody is attacking
anybody, but a directory name is not a shell-safe token and a checkout under
`~/My Projects` is completely normal.

Driven by RUNNING the script, never by reading it. The failure being pinned is
what lands in the file, and `desktop-file-validate` passes the broken form —
so a test that asserted the script's text would have agreed with the defect.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

# The installer refreshes KDE's menu with `kbuildsycoca6`; a stand-in answers.
pytestmark = pytest.mark.usefixtures("scratch_machine")

REPO = Path(__file__).resolve().parents[1]
SCRIPT = REPO / "scripts" / "install-desktop-entry.sh"
APP_ID = "io.github.milnet01.LocalWebServerManager"


def install(tmp_path: Path, exec_name: str) -> str:
    """Run the installer for an executable at `exec_name`, return the entry."""
    target = tmp_path / exec_name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)

    data_home = tmp_path / "data"
    subprocess.run(
        [str(SCRIPT), str(target)],
        cwd=REPO,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": str(data_home),
        },
        check=True,
        capture_output=True,
    )
    entry = data_home / "applications" / f"{APP_ID}.desktop"
    return entry.read_text(encoding="utf-8")


def unescape_exec(value: str) -> str:
    """Decode a quoted Exec argument back to the path it names.

    The spec applies two layers and so does this, in reverse: the string-value
    rule first (`\\\\` is one backslash), then the quoting rule (a backslash
    escapes the next reserved character). A literal backslash is therefore
    FOUR in the file, which is what the spec says and what
    `desktop-file-validate` enforces.

    Written out rather than approximated by stripping backslashes: that
    shortcut cannot tell a path containing a backslash from one that does not,
    which is exactly the case it would be asked about. A reserved character with
    no backslash before it fails here: the launcher may read it as syntax.
    """
    if value.startswith('"') and value.endswith('"'):
        value = value[1:-1]
    out: list[str] = []
    index = 0
    for layer in ("string value", "quoting"):
        out, index = [], 0
        while index < len(value):
            char = value[index]
            if char == "\\" and index + 1 < len(value):
                out.append(value[index + 1])
                index += 2
            else:
                assert layer == "string value" or char not in '"`$', (
                    f"an unescaped {char} in Exec: {value!r}"
                )
                out.append(char)
                index += 1
        value = "".join(out)
    # Then the field-code rule: `%%` is one literal percent sign, and a lone
    # `%` is a field code the launcher would substitute — so it fails here.
    assert "%" not in value.replace("%%", ""), f"an undoubled % in Exec: {value!r}"
    return value.replace("%%", "%")


def unescape_string(value: str) -> str:
    """Decode a string-type value as the launcher reads it.

    The spec's string type has its own escapes — `\\s`, `\\n`, `\\t`, `\\r`
    and `\\\\` — so `back\\slash` is read as `back lash`. Measured 2026-10-12:
    GLib's KeyFile and `kreadconfig6` both decode it that way (L10-L1).
    """
    escapes = {"s": " ", "n": "\n", "t": "\t", "r": "\r", "\\": "\\"}
    out: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\" and index + 1 < len(value) and value[index + 1] in escapes:
            out.append(escapes[value[index + 1]])
            index += 2
        else:
            out.append(char)
            index += 1
    return "".join(out)


def field(entry: str, key: str) -> str:
    for line in entry.splitlines():
        if line.startswith(f"{key}="):
            return line[len(key) + 1 :]
    raise AssertionError(f"no {key}= line in the entry")


@pytest.mark.integration
@pytest.mark.parametrize(
    "exec_name",
    [
        "plain/lwsm",
        "My Projects/lwsm",
        "a&b/lwsm",
        "pipe|x/lwsm",
        'quote"d/lwsm',
        "back\\slash/lwsm",
        "dollar$x/lwsm",
        "back`tick/lwsm",
        # The spec reserves `%` for field codes; undoubled, `%u` here is
        # replaced by a URL at launch (2026-10-01 review, L7-L5).
        "50%u/lwsm",
    ],
)
def test_the_entry_names_the_executable_that_was_installed(
    tmp_path: Path, exec_name: str
) -> None:
    """Whatever the directory is called, both keys must name the real file.

    Two separate defects produced the same symptom — an entry that appears in
    the launcher and will not start, which is the exact failure the script's
    own header says it prevents (LWSM-1209).

    `Exec=` went in unquoted, so `~/My Projects/...` became two argv words. And
    the path was interpolated into a sed REPLACEMENT, where `&` expands to the
    whole match and `|` closes the s-command: measured, `a&b` produced
    `Exec=/tmp/.../aExec=lwsmb/lwsm` and `pipe|x` made sed exit non-zero.
    """
    entry = install(tmp_path, exec_name)
    expected = str(tmp_path / exec_name)

    # TryExec is a PATH, not a command line, so it is unquoted. It is still a
    # string value, so the launcher decodes the string escapes before it looks
    # the path up (L10-L1).
    assert unescape_string(field(entry, "TryExec")) == expected

    assert unescape_exec(field(entry, "Exec")) == expected, (
        f"Exec decodes to something other than the installed path: "
        f"{field(entry, 'Exec')!r}"
    )


@pytest.mark.integration
def test_a_path_with_a_space_is_one_argument_to_the_launcher(tmp_path: Path) -> None:
    """The Desktop Entry Spec's quoting rule, and the reason it exists.

    An unquoted `Exec` is split on whitespace, so a checkout under
    `~/My Projects` yields a launcher that tries to run `/home/u/My` with
    `Projects/...` as its argument. `desktop-file-validate` PASSES that file,
    which is why this asserts the quoting rather than trusting the validator.
    """
    entry = install(tmp_path, "My Projects/lwsm")

    exec_field = field(entry, "Exec")
    assert exec_field.startswith('"') and exec_field.endswith('"'), (
        f"Exec is not quoted, so the launcher splits it: {exec_field!r}"
    )


@pytest.mark.integration
@pytest.mark.skipif(
    shutil.which("desktop-file-validate") is None,
    reason="desktop-file-validate is not installed",
)
def test_the_written_entry_still_validates(tmp_path: Path) -> None:
    """The quoting must not buy correctness at the cost of a valid file."""
    install(tmp_path, "My Projects/lwsm")


# --- LWSM-1267: validate before publishing, not after -------------------------


def run_installer(
    tmp_path: Path,
    *,
    validator: str,
    target: Path | None = None,
    shims_extra: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run the installer with a `desktop-file-validate` that answers as told.

    A stub, because the escaping LWSM-1209 fixed is what makes a genuinely
    invalid entry hard to produce — and the property under test is the ORDER of
    write, validate and publish, not what the validator thinks.

    `target` overrides the executable the installer is pointed at; the caller
    creates it, whatever kind of file it is. `shims_extra` adds further
    commands to PATH, name to shell body, and may replace the validator.
    """
    if target is None:
        target = tmp_path / "lwsm"
        target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        target.chmod(0o755)

    shims = tmp_path / "bin"
    shims.mkdir()
    stub = shims / "desktop-file-validate"
    stub.write_text(f"#!/bin/sh\nexit {0 if validator == 'passes' else 1}\n")
    stub.chmod(0o755)
    for name, body in (shims_extra or {}).items():
        shim = shims / name
        shim.write_text(f"#!/bin/sh\n{body}\n")
        shim.chmod(0o755)

    return subprocess.run(
        [str(SCRIPT), str(target)],
        cwd=REPO,
        env={
            "PATH": f"{shims}:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": str(tmp_path / "data"),
        },
        check=False,
        capture_output=True,
        text=True,
    )


def test_an_entry_that_fails_validation_never_reaches_the_launcher(
    tmp_path: Path,
) -> None:
    """The rewrite is the step that can produce an invalid file (LWSM-1267).

    Validating it in place means a malformed entry has already appeared in the
    launcher, and `set -e` then exits leaving it there for the user to find.
    Write to a temporary file beside the target, validate that, and only then
    rename — the discipline `configfile.write_atomically` holds in Python.
    """
    done = run_installer(tmp_path, validator="fails")

    assert done.returncode != 0, "a failed validation was not reported at all"
    apps = tmp_path / "data" / "applications"
    assert not (apps / f"{APP_ID}.desktop").exists(), (
        "a malformed entry was left where the launcher reads it"
    )
    assert list(apps.glob("*")) == [], (
        f"the installer left files behind: {[p.name for p in apps.glob('*')]}"
    )
    # Where it writes the entry before publishing it, beside `applications/`.
    assert list(apps.parent.glob(".lwsm-install.*")) == [], "the staging folder stayed"


def test_an_entry_that_validates_is_published(tmp_path: Path) -> None:
    """The other half: an installer that never publishes would pass the above."""
    done = run_installer(tmp_path, validator="passes")

    assert done.returncode == 0, done.stderr
    entry = tmp_path / "data" / "applications" / f"{APP_ID}.desktop"
    assert entry.exists(), done.stderr
    assert entry.stat().st_mode & 0o777 == 0o644, oct(entry.stat().st_mode)


@pytest.mark.integration
def test_a_relative_path_is_written_as_the_absolute_path_it_named(
    tmp_path: Path,
) -> None:
    """A relative argument was checked and written AFTER the script's `cd` to
    the repository root, so it named the wrong file and went into `Exec=` as a
    relative path no launcher can run (2026-10-01 review, L7-L4).

    Dies on resolving the argument after the `cd`.
    """
    target = tmp_path / "bin" / "lwsm"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)
    data_home = tmp_path / "data"
    subprocess.run(
        [str(SCRIPT), "bin/lwsm"],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": str(data_home),
        },
        check=True,
        capture_output=True,
    )
    entry = (data_home / "applications" / f"{APP_ID}.desktop").read_text()
    assert field(entry, "TryExec") == str(target)
    assert unescape_exec(field(entry, "Exec")) == str(target)


# --- 2026-10-08 review, lane 10 ------------------------------------------------


def test_a_directory_is_not_accepted_as_the_executable(tmp_path: Path) -> None:
    """`[ -x ]` is true of a searchable directory, so a directory passed the
    check and was published as a launcher entry that cannot start (L10-L2).

    The validator is stubbed to pass, so only the installer's own check can
    refuse it.
    """
    target = tmp_path / "lwsm"
    target.mkdir()

    done = run_installer(tmp_path, validator="passes", target=target)

    assert done.returncode != 0, "a directory was accepted as the executable"
    entry = tmp_path / "data" / "applications" / f"{APP_ID}.desktop"
    assert not entry.exists(), "a dead launcher entry was published"


@pytest.mark.parametrize("control", ["\n", "\t", "\r", "\x1b"])
def test_a_path_holding_a_control_character_is_refused(
    tmp_path: Path, control: str
) -> None:
    """A newline in the path ends the Exec and TryExec lines early, and the
    rest of the path lands in the entry as a line of its own (L10-L1). The
    Desktop Entry spec allows no other control character either, and only
    desktop-file-validate would have caught one (LWSM-1614).

    No escape keeps such a path whole through the Exec quoting, so it is
    refused before anything is written. The validator is stubbed to pass, so
    only the installer's own check can refuse it.
    """
    target = tmp_path / f"new{control}line" / "lwsm"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)

    done = run_installer(tmp_path, validator="passes", target=target)

    assert done.returncode != 0, "a path holding a control character was accepted"
    assert "control character" in done.stderr, done.stderr
    entry = tmp_path / "data" / "applications" / f"{APP_ID}.desktop"
    assert not entry.exists(), "an entry split across lines was published"


# --- review-code 2026-11-04, lane 12: what the installer leaves for others ----


def test_the_unvalidated_entry_is_never_in_the_launcher_s_folder(
    tmp_path: Path,
) -> None:
    """LWSM-1488: the temporary entry was written and validated INSIDE
    `applications/`, under a `.desktop` name, so a launcher rescan during
    validation could list it and a killed run left it there for good.

    The validator records what that folder holds at the moment it runs.
    Dies on moving the temporary file back into `applications/`.
    """
    seen = tmp_path / "seen"
    apps = tmp_path / "data" / "applications"
    done = run_installer(
        tmp_path,
        validator="passes",
        shims_extra={"desktop-file-validate": f'ls -A "{apps}" > "{seen}"; exit 0'},
    )

    assert done.returncode == 0, done.stderr
    assert seen.exists(), "the validator never ran"
    assert seen.read_text() == "", (
        f"the launcher's folder held {seen.read_text()!r} during validation"
    )
    assert (apps / f"{APP_ID}.desktop").exists(), done.stderr
    data = tmp_path / "data"
    leftovers = [p.name for p in data.iterdir() if p.name.startswith(".")]
    assert leftovers == [], f"the installer left {leftovers} behind"


def test_the_installer_rebuilds_no_shared_mime_cache(tmp_path: Path) -> None:
    """LWSM-1487: `update-desktop-database` only rebuilds `mimeinfo.cache` in
    the folder every per-user app shares, and this entry declares no
    `MimeType=`, so it gained this app nothing and could create a cache that
    then governs every other app's entries.

    Dies on running it again.
    """
    called = tmp_path / "called"
    done = run_installer(
        tmp_path,
        validator="passes",
        shims_extra={"update-desktop-database": f'touch "{called}"'},
    )

    assert done.returncode == 0, done.stderr
    assert not called.exists(), "the installer rebuilt the shared MIME cache"


@pytest.mark.parametrize("cache_present", [True, False])
def test_an_existing_icon_cache_is_named_as_a_reason_the_icon_may_not_show(
    tmp_path: Path, cache_present: bool
) -> None:
    """LWSM-1489: the installer never builds `icon-theme.cache`, but another
    app may have, and a cache that does not list this icon hides it. Said
    aloud rather than reported as a plain success; never regenerated.

    The absent case is the control: the note must not fire on every install.
    """
    hicolor = tmp_path / "data" / "icons" / "hicolor"
    hicolor.mkdir(parents=True)
    cache = hicolor / "icon-theme.cache"
    if cache_present:
        cache.write_bytes(b"cache")

    done = run_installer(tmp_path, validator="passes")

    assert done.returncode == 0, done.stderr
    assert ("icon-theme.cache" in done.stderr) is cache_present, done.stderr
    if cache_present:
        assert cache.read_bytes() == b"cache", "the shared icon cache was rewritten"


# --- LWSM-1535: three faults in where the installer reads and writes ----------


def _checkout_copy(tmp_path: Path) -> Path:
    """A checkout holding only the installer and the packaged files.

    The installer prefers `<checkout>/.venv/bin/lwsm` and writes relative to
    `$PWD` after its `cd`, so a fault in either needs a checkout with no venv
    that these tests may dirty, never the real one.
    """
    checkout = tmp_path / "checkout"
    (checkout / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, checkout / "scripts" / SCRIPT.name)
    shutil.copytree(REPO / "packaging", checkout / "packaging")
    return checkout


def test_an_lwsm_found_through_a_relative_path_entry_is_written_absolute(
    tmp_path: Path,
) -> None:
    """`command -v lwsm` answers `rel/lwsm` for a relative PATH entry, and the
    script ran it after its `cd`, so it either named the wrong directory or
    wrote a relative `Exec=` no launcher can run (LWSM-1535).

    Dies on looking up `lwsm` after the `cd`, or on writing what was found
    as it stands.
    """
    checkout = _checkout_copy(tmp_path)
    target = tmp_path / "rel" / "lwsm"
    target.parent.mkdir()
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)
    subprocess.run(
        [str(checkout / "scripts" / SCRIPT.name)],
        cwd=tmp_path,
        env={
            "PATH": f"rel:{os.environ['PATH']}",
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": str(tmp_path / "data"),
        },
        check=True,
        capture_output=True,
    )
    entry = (tmp_path / "data/applications" / f"{APP_ID}.desktop").read_text()
    assert unescape_exec(field(entry, "Exec")) == str(target)
    assert field(entry, "TryExec") == str(target)


def test_a_relative_xdg_data_home_is_ignored_as_the_spec_says(
    tmp_path: Path,
) -> None:
    """The variable was read after the `cd`, so `XDG_DATA_HOME=data` installed
    into the checkout. The spec says a relative value is invalid and to be
    ignored (LWSM-1535).

    Dies on using it.
    """
    checkout = _checkout_copy(tmp_path)
    target = tmp_path / "lwsm"
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)
    subprocess.run(
        [str(checkout / "scripts" / SCRIPT.name), str(target)],
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": "reldata",
        },
        check=True,
        capture_output=True,
    )
    assert (tmp_path / ".local/share/applications" / f"{APP_ID}.desktop").is_file()
    assert not (checkout / "reldata").exists(), "installed into the checkout"
    assert not (tmp_path / "reldata").exists()


def test_a_hand_edited_entry_is_kept_aside_and_the_user_told(
    tmp_path: Path,
) -> None:
    """KDE's Menu Editor saves a user's edits into this very file, and `mv`
    replaced it with no trace (LWSM-1535). A differing entry is copied to
    `.desktop.bak` and named on stderr; an identical one, as on a plain
    re-install, is not.

    Dies on dropping the copy or the note, and on noting every install.
    """
    apps = tmp_path / "data" / "applications"
    apps.mkdir(parents=True)
    entry = apps / f"{APP_ID}.desktop"
    entry.write_text("[Desktop Entry]\nName=My own name\n", encoding="utf-8")

    done = run_installer(tmp_path, validator="passes")

    assert done.returncode == 0, done.stderr
    backup = apps / f"{APP_ID}.desktop.bak"
    assert backup.read_text(encoding="utf-8") == "[Desktop Entry]\nName=My own name\n"
    assert str(backup) in done.stderr
    assert "My own name" not in entry.read_text(encoding="utf-8")

    backup.unlink()
    (tmp_path / "bin" / "desktop-file-validate").unlink()
    (tmp_path / "bin").rmdir()
    again = run_installer(tmp_path, validator="passes")
    assert again.returncode == 0, again.stderr
    assert not backup.exists(), "an identical entry was backed up"
    assert ".bak" not in again.stderr


def test_a_second_differing_install_keeps_the_first_backup(tmp_path: Path) -> None:
    """15.6: `cp` over `.desktop.bak` lost the first Menu Editor edit when a
    second differing entry was replaced. Both copies are kept now."""
    apps = tmp_path / "data" / "applications"
    apps.mkdir(parents=True)
    entry = apps / f"{APP_ID}.desktop"
    entry.write_text("[Desktop Entry]\nName=First edit\n", encoding="utf-8")
    first = run_installer(tmp_path, validator="passes")
    assert first.returncode == 0, first.stderr

    entry.write_text("[Desktop Entry]\nName=Second edit\n", encoding="utf-8")
    (tmp_path / "bin" / "desktop-file-validate").unlink()
    (tmp_path / "bin").rmdir()
    second = run_installer(tmp_path, validator="passes")

    assert second.returncode == 0, second.stderr
    kept = sorted(p.read_text(encoding="utf-8") for p in apps.glob("*.desktop.bak*"))
    assert kept == [
        "[Desktop Entry]\nName=First edit\n",
        "[Desktop Entry]\nName=Second edit\n",
    ], kept


def test_only_the_main_group_gets_the_installed_exec(tmp_path: Path) -> None:
    """15.7: the rewrite matched `Exec=` in any group, so a later
    `[Desktop Action]` would have been given the main launcher. Run on a copy
    of the script beside a template that has such a group."""
    root = tmp_path / "tree"
    (root / "scripts").mkdir(parents=True)
    shutil.copy(SCRIPT, root / "scripts" / SCRIPT.name)
    shutil.copytree(REPO / "packaging", root / "packaging")
    template = root / "packaging" / f"{APP_ID}.desktop"
    template.write_text(
        template.read_text(encoding="utf-8").replace(
            "[Desktop Entry]\n", "[Desktop Entry]\nActions=other;\n", 1
        )
        + "\n[Desktop Action other]\nName=Other\nExec=other-command\n",
        encoding="utf-8",
    )
    target = tmp_path / "lwsm"
    target.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
    target.chmod(0o755)

    done = subprocess.run(
        [str(root / "scripts" / SCRIPT.name), str(target)],
        cwd=root,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "XDG_DATA_HOME": str(tmp_path / "data"),
        },
        check=False,
        capture_output=True,
        text=True,
    )

    assert done.returncode == 0, done.stderr
    live = (tmp_path / "data" / "applications" / f"{APP_ID}.desktop").read_text(
        encoding="utf-8"
    )
    assert "Exec=other-command" in live, live
    assert str(target) in live.split("[Desktop Action other]")[0], live
