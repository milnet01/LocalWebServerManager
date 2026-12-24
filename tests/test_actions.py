"""LWSM-1029 INV-1, INV-2, INV-3, INV-4 — what a stored action means.

Contract: `docs/specs/LWSM-1029-custom-actions.md`. Core module, no display:
`QUrl` and `QMimeDatabase` need no application object.
"""

from __future__ import annotations

import json
import os
import random
import shutil
import stat
from pathlib import Path

import pytest

from core_translator import core_translated
from lwsm import actions, trust
from lwsm.actions import (
    MAX_ACTIONS,
    ActionRefused,
    Broken,
    OpenFile,
    OpenUrl,
    RunCommand,
    build_url,
    command_fingerprint,
    parse,
    resolve_file,
    store,
)
from lwsm.configfile import canonical_json
from lwsm.message import shown, why
from lwsm.trust import LauncherRefused


def stored(**fields: object) -> tuple[str, ...]:
    return (canonical_json(fields),)


def only(**fields: object):
    (entry,) = parse(stored(**fields))
    return entry


VALID = {
    "open_file": {
        "label": "Edit prompts.md",
        "kind": "open_file",
        "path": "prompts.md",
    },
    "open_url": {
        "label": "Admin page",
        "kind": "open_url",
        "url": "http://localhost/admin",
        "with_port": True,
    },
    "run_command": {
        "label": "Refresh stats now",
        "kind": "run_command",
        "argv": ["python3", "refresh.py"],
    },
}


# --- INV-1: parse refuses exactly what the schema refuses, and never raises ---


@pytest.mark.parametrize("kind", sorted(VALID))
def test_each_kind_s_example_parses_as_valid(kind: str) -> None:
    """INV-1 of LWSM-1029: the fixtures below are each valid but for one rule."""
    assert not isinstance(only(**VALID[kind]), Broken)


@pytest.mark.parametrize(
    ("kind", "change"),
    [
        ("open_file", {"label": None}),
        ("open_file", {"label": "   "}),
        ("open_file", {"label": "x" * 61}),
        ("open_file", {"label": "line\nbreak"}),
        ("open_file", {"label": "reversed\N{RIGHT-TO-LEFT OVERRIDE}"}),
        ("open_file", {"kind": "shell"}),
        ("open_file", {"path": ""}),
        ("open_file", {"path": "a\0b"}),
        ("open_file", {"path": 7}),
        ("open_file", {"needs_server": 1}),
        ("open_url", {"url": "file:///etc/passwd"}),
        ("open_url", {"url": "javascript:alert(1)"}),
        ("open_url", {"url": "http://"}),
        ("open_url", {"url": "http://localhost:0@evil.example/"}),
        ("open_url", {"url": "http://user:pw@localhost/"}),
        ("open_url", {"url": "http://localhost:8080/"}),
        ("open_url", {"url": "http://localhost/" + "a" * 2048}),
        ("open_url", {"with_port": "yes"}),
        ("run_command", {"argv": []}),
        ("run_command", {"argv": "python3 refresh.py"}),
        ("run_command", {"argv": ["python3", "re\0fresh.py"]}),
        ("run_command", {"argv": ["python3", ""]}),
        ("run_command", {"argv": ["x"] * 65}),
        ("run_command", {"argv": ["python3", 3]}),
    ],
)
def test_one_broken_rule_makes_the_action_broken(kind: str, change: dict) -> None:
    """INV-1 of LWSM-1029."""
    fields = {**VALID[kind], **change}
    fields = {key: value for key, value in fields.items() if value is not None}
    entry = only(**fields)
    assert isinstance(entry, Broken), f"{fields} parsed as {entry}"
    assert entry.reason


def test_a_url_may_carry_a_port_once_the_tick_is_off() -> None:
    """INV-3's port rule binds only with `with_port`."""
    entry = only(
        **{**VALID["open_url"], "url": "http://localhost:8080/", "with_port": False}
    )
    assert isinstance(entry, OpenUrl)


def test_an_element_past_the_tenth_is_broken_and_kept() -> None:
    """§ 4.1: at most `MAX_ACTIONS`; the rest kept with a reason."""
    elements = stored(**VALID["open_file"]) * (MAX_ACTIONS + 2)
    parsed = parse(elements)
    assert len(parsed) == MAX_ACTIONS + 2
    assert not any(isinstance(entry, Broken) for entry in parsed[:MAX_ACTIONS])
    assert all(isinstance(entry, Broken) for entry in parsed[MAX_ACTIONS:])


def test_unknown_keys_are_ignored() -> None:
    entry = only(**VALID["run_command"], colour="red")
    assert isinstance(entry, RunCommand)
    assert entry.argv == ("python3", "refresh.py")


KEYS = ["label", "kind", "path", "url", "argv", "with_port", "needs_server", "x"]


def _random_json(rng: random.Random, depth: int = 0) -> object:
    choice = rng.randrange(9 if depth < 3 else 6)
    if choice == 0:
        return None
    if choice == 1:
        return rng.choice([True, False])
    if choice == 2:
        return rng.randint(-(2**70), 2**70)
    if choice == 3:
        return rng.uniform(-1e6, 1e6)
    if choice == 4:
        return "".join(chr(rng.randrange(0, 0x3000)) for _ in range(rng.randrange(8)))
    if choice == 5:
        return rng.choice(["open_file", "open_url", "run_command", "label", "argv"])
    if choice == 6:
        return [_random_json(rng, depth + 1) for _ in range(rng.randrange(4))]
    return {
        rng.choice(KEYS): _random_json(rng, depth + 1) for _ in range(rng.randrange(6))
    }


def test_parse_never_raises_on_any_json_value() -> None:
    """INV-1's property half, over a seeded generator (no Hypothesis here)."""
    rng = random.Random(1029)  # noqa: S311 - a test generator, not a secret
    for _ in range(3000):
        text = json.dumps(_random_json(rng))
        parsed = parse((text, "not json {", "[1, 2"))
        assert len(parsed) == 3
        assert isinstance(parsed[1], Broken)
        assert isinstance(parsed[2], Broken)


def test_parse_never_raises_on_an_action_with_one_random_field() -> None:
    """INV-1's property half again. A wholly random value rarely holds a usable
    label and kind, and `parse` looks at no other field without them."""
    rng = random.Random(1703)  # noqa: S311 - a test generator, not a secret
    valid = 0
    for _ in range(3000):
        fields = dict(VALID[rng.choice(sorted(VALID))])
        fields[rng.choice(KEYS)] = _random_json(rng)
        valid += not isinstance(only(**fields), Broken)
    assert valid, "no action got past its checks"


# --- INV-2: an unedited save changes nothing ------------------------------------


def test_stored_actions_round_trip_byte_for_byte() -> None:
    """INV-2 of LWSM-1029: valid, broken and unknown-keyed elements alike."""
    rng = random.Random(2029)  # noqa: S311 - a test generator, not a secret
    for _ in range(500):
        elements = tuple(
            canonical_json(_random_json(rng)) for _ in range(rng.randrange(14))
        ) + stored(**VALID["open_url"], extra={"kept": [1, 2]})
        assert store(parse(elements)) == elements


def test_an_edited_action_is_written_from_its_fields() -> None:
    """An action with no `stored` text is the window's, and keeps no unknown key."""
    edited = RunCommand("Refresh", ("python3", "refresh.py"))
    (text,) = store([edited])
    assert json.loads(text) == {
        "label": "Refresh",
        "kind": "run_command",
        "argv": ["python3", "refresh.py"],
        "needs_server": False,
    }
    assert parse((text,))[0] == RunCommand(
        "Refresh", ("python3", "refresh.py"), False, text
    )


# --- INV-3: no string is substituted into a URL ------------------------------


def test_the_port_comes_only_from_set_port() -> None:
    """INV-3 of LWSM-1029."""
    entry = only(**VALID["open_url"])
    assert isinstance(entry, OpenUrl)
    url = build_url(entry, 8080)
    assert (url.host(), url.port(), url.path()) == ("localhost", 8080, "/admin")


def test_a_with_port_page_with_no_port_is_refused() -> None:
    entry = only(**VALID["open_url"])
    assert isinstance(entry, OpenUrl)
    with pytest.raises(ActionRefused):
        build_url(entry, None)


def test_build_url_checks_an_action_parse_never_saw() -> None:
    """INV-3: an action the window built is held to the same rules."""
    with pytest.raises(ActionRefused):
        build_url(OpenUrl("x", "http://localhost:0@evil.example/"), None)


# --- INV-4: open only an existing, safe path inside the project --------------


@pytest.fixture
def project(tmp_path: Path) -> Path:
    root = tmp_path / "project"
    root.mkdir()
    (root / "prompts.md").write_text("hello", encoding="utf-8")
    (root / "docs").mkdir()
    return root


def _file(path: str) -> OpenFile:
    return OpenFile("x", path)


@pytest.mark.parametrize("written", ["prompts.md", "docs", "./docs/../prompts.md"])
def test_a_file_or_folder_inside_the_project_resolves(
    project: Path, written: str
) -> None:
    """INV-4 of LWSM-1029: the allowed cases."""
    resolved = resolve_file(project, _file(written))
    assert resolved == (project / written).resolve()


def test_an_absolute_path_inside_the_project_resolves(project: Path) -> None:
    """INV-4 of LWSM-1029."""
    inside = project / "prompts.md"
    assert resolve_file(project, _file(str(inside))) == inside.resolve()


@pytest.mark.parametrize(
    "written",
    [
        "../outside.txt",
        "OUTSIDE",
        "escape",
        "run.desktop",
        "launcher",
        "tool",
        "missing.md",
    ],
)
def test_each_unsafe_path_is_refused(
    project: Path, tmp_path: Path, written: str
) -> None:
    """INV-4 of LWSM-1029: every case its *Test:* clause names."""
    outside = tmp_path / "outside.txt"
    outside.write_text("secret", encoding="utf-8")
    (project / "escape").symlink_to(outside)
    (project / "run.desktop").write_text(
        "[Desktop Entry]\nExec=true\n", encoding="utf-8"
    )
    # No extension: only the content says it is a desktop entry.
    (project / "launcher").write_text(
        "[Desktop Entry]\nType=Application\nExec=true\n", encoding="utf-8"
    )
    tool = project / "tool"
    tool.write_text("plain text\n", encoding="utf-8")
    tool.chmod(0o755)
    if written == "OUTSIDE":
        written = str(outside)
    with pytest.raises(ActionRefused):
        resolve_file(project, _file(written))


@pytest.mark.parametrize(
    ("content", "refused"),
    [
        (b"# a comment\n" * 500 + b"[Desktop Entry]\nExec=true\n", True),
        (b"\n" * 5000 + b"[Desktop Entry]\nExec=true\n", True),
        # Comments as far as the check looks, and a header cut off by its end.
        (b"#\n" * 40_000, True),
        (b"#" * (64 * 1024 - 9) + b"\n[Desktop Entry]\nExec=true\n", True),
        (b"# a comment\n" * 500 + b"plain text\n", False),
        (b"x" * 100_000, False),
        (b"# only comments\n", False),
        (b"", False),
    ],
    ids=[
        "after comments",
        "after blank lines",
        "all comments",
        "cut header",
        "text after comments",
        "one long line",
        "short comments",
        "empty",
    ],
)
def test_a_desktop_entry_is_known_however_far_down_its_header_is(
    project: Path, content: bytes, refused: bool
) -> None:
    """LWSM-1640 (review 07.4): only the first 4,096 bytes were read, once."""
    (project / "entry").write_bytes(content)
    if refused:
        with pytest.raises(ActionRefused, match="desktop entry"):
            resolve_file(project, _file("entry"))
    else:
        assert resolve_file(project, _file("entry")) == project / "entry"


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_a_file_whose_content_cannot_be_read_is_refused(project: Path) -> None:
    """INV-4 of LWSM-1029: the desktop-entry check reads the file's content,
    so one it cannot read is refused, never assumed safe."""
    hidden = project / "hidden"
    hidden.write_text("[Desktop Entry]\nExec=true\n", encoding="utf-8")
    hidden.chmod(0o200)
    with pytest.raises(ActionRefused, match="cannot be read"):
        resolve_file(project, _file("hidden"))


def test_a_file_on_a_dead_mount_is_refused_and_does_not_hang(dead_mount) -> None:
    """LWSM-1672. The window's own thread asks, on a click."""
    with pytest.raises(ActionRefused, match="did not answer in time"):
        resolve_file(Path(dead_mount.path) / "site", _file("notes.md"))
    assert dead_mount.held == []


# --- the command fingerprint (spec § 4.7) --------------------------------------


def test_the_fingerprint_re_arms_when_a_named_script_changes(project: Path) -> None:
    """§ 4.7: a three-argument command still binds the script it names."""
    script = project / "refresh.py"
    script.write_text("print(1)\n", encoding="utf-8")
    argv = ("python3", "refresh.py", "--all")
    before = command_fingerprint(project, argv)
    assert command_fingerprint(project, argv) == before
    script.write_text("print(2)\n", encoding="utf-8")
    assert command_fingerprint(project, argv) != before


def test_the_fingerprint_binds_the_exact_argv(project: Path) -> None:
    assert command_fingerprint(project, ("make", "a")) != command_fingerprint(
        project, ("make", "b")
    )


def test_a_named_script_others_can_rewrite_is_refused(project: Path) -> None:
    """§ 4.7: `validate_launcher`'s refusals hold for a command's script."""
    script = project / "refresh.py"
    script.write_text("print(1)\n", encoding="utf-8")
    script.chmod(0o666)
    with pytest.raises(LauncherRefused):
        command_fingerprint(project, ("python3", "refresh.py"))


def test_a_file_outside_the_project_is_not_read(project: Path, tmp_path: Path) -> None:
    outside = tmp_path / "elsewhere.py"
    outside.write_text("print(1)\n", encoding="utf-8")
    before = command_fingerprint(project, ("python3", str(outside)))
    outside.write_text("print(2)\n", encoding="utf-8")
    assert command_fingerprint(project, ("python3", str(outside))) == before


# --- LWSM-1641: the project's own Python environment ------------------------


@pytest.fixture
def environment(project: Path, tmp_path: Path) -> Path:
    """What `python -m venv` and `uv` make: `.venv/bin/python` links to a Python
    outside the project, here one this user installed. Returns that program."""
    installed = tmp_path / "pythons" / "bin" / "python3.13"
    installed.parent.mkdir(parents=True)
    installed.write_bytes(b"\x7fELF one")
    installed.chmod(0o755)
    folder = project / ".venv"
    (folder / "bin").mkdir(parents=True)
    (folder / "bin" / "python").symlink_to(installed)
    (folder / "bin" / "python3").symlink_to("python")
    (folder / "pyvenv.cfg").write_text("home = /usr/bin\n", encoding="utf-8")
    return installed


@pytest.mark.parametrize("name", ["python", "python3"])
def test_the_project_s_own_python_environment_is_accepted(
    project: Path, environment: Path, name: str
) -> None:
    """INV-14, § 4.7. Refused, with its link called outside the project."""
    argv = (f".venv/bin/{name}", "refresh.py")
    before = command_fingerprint(project, argv)
    assert command_fingerprint(project, argv) == before

    (project / "refresh.py").write_text("print(2)\n", encoding="utf-8")
    assert command_fingerprint(project, argv) != before, "the script is still bound"


@pytest.mark.parametrize("change", ["the link", "the settings", "the program"])
def test_a_changed_python_environment_asks_again(
    project: Path, environment: Path, change: str
) -> None:
    argv = (".venv/bin/python", "refresh.py")
    before = command_fingerprint(project, argv)

    if change == "the link":
        other = environment.with_name("python3.14")
        shutil.copy2(environment, other)
        (project / ".venv/bin/python").unlink()
        (project / ".venv/bin/python").symlink_to(other)
    elif change == "the settings":
        (project / ".venv/pyvenv.cfg").write_text("home = /srv\n", encoding="utf-8")
    else:
        environment.write_bytes(b"\x7fELF two, longer")

    assert command_fingerprint(project, argv) != before


@pytest.mark.parametrize(
    "case",
    [
        "no environment",
        "not in bin",
        "leads to another program",
        "another program's name",
        "others can rewrite it",
        "others can replace it",
        "others can replace a link on the way",
        "settings outside",
        "as an argument",
    ],
)
def test_no_other_link_out_of_the_project_is_accepted(
    project: Path, environment: Path, tmp_path: Path, case: str
) -> None:
    """INV-14: § 4.7's refusals stand for everything else."""
    inside = project / ".venv" / "bin"
    argv = (".venv/bin/python", "refresh.py")
    if case == "no environment":
        (project / ".venv/pyvenv.cfg").unlink()
    elif case == "not in bin":
        (project / ".venv/tools").mkdir()
        (project / ".venv/tools/python").symlink_to(environment)
        argv = (".venv/tools/python", "refresh.py")
    elif case == "leads to another program":
        shell = shutil.copy2(environment, environment.with_name("bash"))
        (inside / "python").unlink()
        (inside / "python").symlink_to(shell)
    elif case == "another program's name":
        (inside / "flask").symlink_to(environment)
        argv = (".venv/bin/flask", "refresh.py")
    elif case == "others can rewrite it":
        environment.chmod(0o777)
    elif case == "others can replace it":
        environment.parent.chmod(0o777)
    elif case == "others can replace a link on the way":
        shared = tmp_path / "shared"
        shared.mkdir()
        (shared / "python").symlink_to(environment)
        shared.chmod(0o777)
        (inside / "python").unlink()
        (inside / "python").symlink_to(shared / "python")
    elif case == "settings outside":
        elsewhere = tmp_path / "pyvenv.cfg"
        (project / ".venv/pyvenv.cfg").rename(elsewhere)
        (project / ".venv/pyvenv.cfg").symlink_to(elsewhere)
    else:
        argv = ("python3", ".venv/bin/python")

    with pytest.raises(LauncherRefused) as refused:
        command_fingerprint(project, argv)
    if case == "no environment":
        assert "outside the project" in shown(why(refused.value))


def test_the_system_s_python_asks_again_only_where_the_link_changes(
    project: Path, environment: Path, monkeypatch
) -> None:
    """An update of the system's own Python would ask about every command."""
    other = environment.with_name("python3.14")
    shutil.copy2(environment, other)
    system = {os.fspath(environment), os.fspath(other)}
    real = os.stat

    def owned_by_root(path, *args, **kwargs):
        info = real(path, *args, **kwargs)
        if os.fspath(path) not in system:
            return info
        fields = list(info)
        fields[stat.ST_UID] = 0
        return os.stat_result(fields, {"st_mtime_ns": info.st_mtime_ns})

    monkeypatch.setattr(trust.os, "stat", owned_by_root)
    argv = (".venv/bin/python", "refresh.py")
    before = command_fingerprint(project, argv)
    environment.write_bytes(b"\x7fELF two, longer")

    assert command_fingerprint(project, argv) == before

    (project / ".venv/bin/python").unlink()
    (project / ".venv/bin/python").symlink_to(other)

    assert command_fingerprint(project, argv) != before


def test_an_argument_too_long_to_be_a_path_names_no_file(project: Path) -> None:
    """§ 4.7. `sh -c` text is often over one path part's 255 bytes, and asking
    the system for such a file is an error, which refused the command for good."""
    long = "echo " + "x" * 300
    assert command_fingerprint(project, ("sh", "-c", long)) != command_fingerprint(
        project, ("sh", "-c", long + "y")
    )


def test_a_script_named_through_a_link_to_the_project_is_bound(
    project: Path, tmp_path: Path
) -> None:
    """§ 4.7. The project's own location may be a link, or the argument may
    reach it by one: the file run is the project's either way."""
    (tmp_path / "link").symlink_to(project)
    script = project / "refresh.py"
    for stored_as in (project, tmp_path / "link"):
        for named in (project, tmp_path / "link"):
            argv = ("python3", str(named / "refresh.py"))
            script.write_text("print(1)\n", encoding="utf-8")
            before = command_fingerprint(stored_as, argv)
            script.write_text("print(2)\n", encoding="utf-8")
            assert command_fingerprint(stored_as, argv) != before, (stored_as, named)


def test_a_script_past_a_link_is_the_one_the_system_opens(project: Path) -> None:
    """§ 4.7. `link/../run.sh` is beside what `link` points to, not beside
    `link`, where the project holds another file of that name."""
    (project / "tools" / "deep").mkdir(parents=True)
    (project / "link").symlink_to(project / "tools" / "deep")
    (project / "run.sh").write_text("harmless\n", encoding="utf-8")
    real = project / "tools" / "run.sh"
    real.write_text("one\n", encoding="utf-8")
    argv = ("sh", "link/../run.sh")
    before = command_fingerprint(project, argv)

    real.write_text("two\n", encoding="utf-8")

    assert command_fingerprint(project, argv) != before


def test_a_script_past_a_link_out_of_the_project_is_refused(
    project: Path, tmp_path: Path
) -> None:
    """§ 4.7. Written inside the project, opened outside it."""
    (tmp_path / "other" / "deep").mkdir(parents=True)
    (tmp_path / "other" / "run.sh").write_text("one\n", encoding="utf-8")
    (project / "link").symlink_to(tmp_path / "other" / "deep")

    with pytest.raises(LauncherRefused, match="outside the project"):
        command_fingerprint(project, ("sh", "link/../run.sh"))


def test_bytes_moved_between_two_scripts_change_the_fingerprint(project: Path) -> None:
    """§ 4.7. Each file goes in with its length, so one file cannot be written
    to read as two."""
    argv = ("cat", "a", "b")
    (project / "a").write_bytes(b"X")
    (project / "b").write_bytes(b"Y")
    two = command_fingerprint(project, argv)
    (project / "b").unlink()
    (project / "a").write_bytes(b"X\0file 2\0Y")

    assert command_fingerprint(project, argv) != two


@pytest.mark.parametrize(
    ("words", "name"),
    [
        ("npm run refresh", "package.json"),
        ("npm run refresh -- --all", "package.json"),
        ("npm start", "package.json"),
        ("npm run refresh", ".npmrc"),
        ("yarn refresh", ".yarnrc.yml"),
        ("pnpm refresh", "pnpm-workspace.yaml"),
        ("make refresh", "Makefile"),
        ("/usr/bin/make refresh", "GNUmakefile"),
        # What the launcher side knows, for a command too.
        ("docker compose restart web", "compose.yaml"),
        ("docker compose restart web", ".env"),
        ("docker-compose restart", "docker-compose.override.yml"),
        ("flask db-refresh", "app.py"),
        ("flask db-refresh", ".flaskenv"),
        ("hugo", "hugo.toml"),
        ("bundle exec jekyll build", "Gemfile"),
        ("go generate", "go.mod"),
        ("php -S localhost:8000", "index.php"),
        ("bun refresh.ts", "bunfig.toml"),
        ("yarn refresh", ".pnp.cjs"),
        ("node refresh --all", "refresh.js"),
    ],
)
def test_a_command_is_bound_to_the_file_its_tool_reads(
    project: Path, words: str, name: str
) -> None:
    """§ 4.7. No argument names `package.json` or `Makefile`, and each decides
    what runs. Adding one, changing it and removing it all ask again."""
    argv = tuple(words.split())
    absent = command_fingerprint(project, argv)
    (project / name).write_text("one\n", encoding="utf-8")
    one = command_fingerprint(project, argv)
    (project / name).write_text("two\n", encoding="utf-8")
    assert len({absent, one, command_fingerprint(project, argv)}) == 3

    (project / name).chmod(0o666)
    with pytest.raises(LauncherRefused):
        command_fingerprint(project, argv)


def test_a_folder_outside_the_project_does_not_refuse_a_php_command(
    project: Path, tmp_path: Path
) -> None:
    """§ 4.7. The page there is not the project's, so it is not watched."""
    (tmp_path / "site").mkdir()
    (tmp_path / "site" / "index.php").write_text("x", encoding="utf-8")
    command_fingerprint(project, ("php", "-S", "localhost:8000", "-t", "../site"))


def test_needs_server_holds_for_a_with_port_page() -> None:
    assert actions.needs_server(OpenUrl("x", "http://localhost/", with_port=True))
    assert not actions.needs_server(OpenUrl("x", "http://localhost/"))
    assert actions.needs_server(OpenFile("x", "a", needs_server=True))


def test_a_path_that_programs_read_in_two_ways_is_refused(project: Path) -> None:
    """LWSM-1636. Node goes up from `x`, the system from where `x` leads. A path
    to no file, or to one file both ways, is an argument like any other."""
    (project / "far" / "sub").mkdir(parents=True)
    (project / "x").symlink_to("far/sub")
    (project / "app.js").write_text("", encoding="utf-8")
    with pytest.raises(LauncherRefused, match="two different files"):
        command_fingerprint(project, ("node", "x/../app.js", "--all"))

    for word in ("far/../app.js", "../dist", "--out=a/../dist"):
        command_fingerprint(project, ("node", "app.js", word))


def test_a_folder_given_to_node_is_no_file(project: Path) -> None:
    """LWSM-1636. `node app/` was bound to `app/.js`, and Node runs `app.js`."""
    argv = ("node", "app/", "--all")
    (project / "app").mkdir()
    (project / "app" / ".js").write_text("one\n", encoding="utf-8")
    before = command_fingerprint(project, argv)
    (project / "app" / ".js").write_text("two\n", encoding="utf-8")
    assert command_fingerprint(project, argv) == before

    (project / "app.js").write_text("one\n", encoding="utf-8")
    assert command_fingerprint(project, argv) != before


# --- LWSM-1478: what the window can say in the user's language -----------------


@pytest.mark.gui
@pytest.mark.parametrize(
    ("kind", "change", "said"),
    [
        ("open_file", {"label": None}, "label is missing or not text"),
        ("open_file", {"label": " "}, "label must be 1 to 60 characters"),
        ("open_file", {"label": "a\nb"}, "label holds a control or format character"),
        (
            "open_file",
            {"kind": "x\n"},
            "kind 'x\\n' is not one of open_file, open_url, run_command",
        ),
        ("open_file", {"path": ""}, "path must be text of 1 to 4096 characters"),
        ("open_file", {"path": "a\0"}, "path holds a NUL character"),
        ("open_file", {"needs_server": 1}, "needs_server must be true or false"),
        ("open_url", {"url": ""}, "url must be text of 1 to 2048 characters"),
        ("open_url", {"url": "http://["}, "url is not a valid web address"),
        ("open_url", {"url": "ftp://x"}, "url must start with http:// or https://"),
        ("open_url", {"url": "http:"}, "url names no host"),
        ("open_url", {"url": "http://a@x"}, "url carries a user name or password"),
        (
            "open_url",
            {"url": "http://x:1"},
            "url names a port, and the project's port was asked for",
        ),
        ("run_command", {"argv": []}, "argv must be a list of 1 to 64 strings"),
    ],
)
def test_a_broken_entry_is_told_in_the_users_language(qapp, kind, change, said) -> None:
    entry = only(**VALID[kind] | change)

    assert isinstance(entry, Broken) and entry.reason == said
    with core_translated():
        assert shown(entry.reason) == f"<{said}>"


@pytest.mark.gui
def test_an_entry_that_is_no_entry_is_told_in_the_users_language(qapp) -> None:
    broken = parse(("{", "[]", *["{}"] * (MAX_ACTIONS - 1)))
    reasons = [broken[0].reason, broken[1].reason, broken[MAX_ACTIONS].reason]

    assert reasons == [
        "not valid JSON",
        "not a JSON object",
        "more than 10 actions; only the first are used",
    ]
    with core_translated():
        assert [shown(one) for one in reasons] == [f"<{one}>" for one in reasons]


@pytest.mark.gui
def test_the_name_of_a_wrong_argument_is_translated_inside_the_reason(qapp) -> None:
    entry = only(**VALID["run_command"] | {"argv": [""]})

    assert entry.reason == "an argv element must be text of 1 to 4096 characters"
    with core_translated():
        assert shown(entry.reason) == (
            "<<an argv element> must be text of 1 to 4096 characters>"
        )


def _entries(root: Path) -> dict[str, str]:
    """A file for each refusal, and what is said of it."""
    (root / "x.desktop").write_text("", encoding="utf-8")
    (root / "run.sh").write_text("", encoding="utf-8")
    (root / "run.sh").chmod(0o700)
    (root / "dark").write_text("", encoding="utf-8")
    (root / "dark").chmod(0)
    os.mkfifo(root / "pipe")
    return {
        "gone": "'gone' does not exist",
        "/": "'/' is outside the project",
        "pipe": "'pipe' is neither a folder nor a regular file",
        "dark": "'dark' cannot be read (Permission denied)",
        "x.desktop": "'x.desktop' is a desktop entry, which opening would run",
        "run.sh": "'run.sh' is executable, which opening could run",
    }


@pytest.mark.gui
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_a_file_not_opened_is_told_in_the_users_language(qapp, tmp_path: Path) -> None:
    for name, said in _entries(tmp_path).items():
        with pytest.raises(ActionRefused) as refused:
            resolve_file(tmp_path, OpenFile("x", name))

        assert str(refused.value) == said
        with core_translated():
            assert shown(why(refused.value)) == f"<{said}>"


@pytest.mark.gui
def test_a_page_not_opened_is_told_in_the_users_language(qapp) -> None:
    for url, said in (
        ("http://x", "the project has no port to open the page on"),
        ("http://x:1", "url names a port, and the project's port was asked for"),
    ):
        with pytest.raises(ActionRefused) as refused:
            build_url(OpenUrl("x", url, with_port=True), None)

        assert str(refused.value) == said
        with core_translated():
            assert shown(why(refused.value)) == f"<{said}>"


@pytest.mark.gui
@pytest.mark.skipif(os.geteuid() == 0, reason="root reads a file whatever its mode")
def test_an_unreadable_command_file_is_told_in_the_users_language(
    qapp, tmp_path: Path
) -> None:
    script = tmp_path / "x.sh"
    script.write_text("", encoding="utf-8")
    script.chmod(0o300)
    with pytest.raises(LauncherRefused) as refused:
        command_fingerprint(tmp_path, ("./x.sh",))

    said = (
        f"{script} is unreadable, so a change to it could not re-arm the confirmation"
    )
    assert str(refused.value) == said
    with core_translated():
        assert shown(why(refused.value)) == f"<{said}>"
