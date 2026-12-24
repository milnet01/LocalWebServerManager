"""LWSM-1023 — which argv shapes the trust gate can check, and LWSM-1629 — which
of them take their port as an argument. LWSM-1628 adds the plain PHP server.

Contracts: `docs/specs/LWSM-1023-more-server-kinds.md` § 4.6,
`docs/specs/LWSM-1628-compose-and-plain-php.md` § 4.1 and ADR-0002's amendment.
The rest of the gate is tested through the supervisor, in
`tests/test_supervisor.py`.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import subprocess
from collections.abc import Collection, Iterator
from pathlib import Path

import pytest

from core_translator import core_translated
from lwsm import trust
from lwsm.message import shown, why
from lwsm.ports import PortSnapshot
from lwsm.supervisor import Supervisor
from lwsm.trust import (
    MAX_SETTINGS_LINES,
    LauncherRefused,
    LauncherUntrusted,
    command_on_port,
    hugo_config,
    launcher_confirmation,
    launcher_fingerprint,
    launcher_path,
    port_arguments,
)


class NoPorts:
    """A probe that finds nothing listening."""

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        return PortSnapshot(frozenset(), {})


@pytest.fixture
def project(tmp_path: Path) -> Path:
    directory = tmp_path / "proj"
    directory.mkdir()
    return directory


@pytest.fixture
def supervisor(tmp_path: Path) -> Iterator[Supervisor]:
    built = Supervisor(probe=NoPorts(), log_dir=tmp_path / "logs")
    yield built
    built.close()


@pytest.mark.parametrize(
    ("argv", "filename", "content", "digest"),
    [
        (
            ("./start.sh",),
            "start.sh",
            "#!/bin/sh\nexec true\n",
            "11e0ffd94b0d8e3a52631781c4c30019219744c739488d2b31766e32d270d02f",
        ),
        (
            ("python3", "serve.py"),
            "serve.py",
            "PORT = 8000\n",
            "084c86d987c72b5965ad4510fd06919cf4f23d6d1a8415238d79dfd67274f985",
        ),
        (
            ("node", "serve.mjs"),
            "serve.mjs",
            "const PORT = 8000\n",
            "e5e04361cf7277c66d7c1a107824d6548c14f1f19bd41187cbcba6429e953186",
        ),
        (
            ("npm", "run", "dev"),
            "package.json",
            '{"scripts": {"dev": "vite"}}\n',
            "4e9924f2305d8ad39215945e5b138ad354bd0492a20f02a86db5c43b576a7f41",
        ),
        (
            ("dotnet", "out/App.dll"),
            "out/App.dll",
            "MZ\n",
            "64e6dc55c133570597da4f800a8ad362546cff18b8726adb2a9f4089a1faff61",
        ),
    ],
    ids=["path", "python", "node", "npm", "dotnet-app"],
)
def test_existing_shapes_keep_their_fingerprints(
    project: Path, argv: tuple[str, ...], filename: str, content: str, digest: str
) -> None:
    """INV-3 of LWSM-1023: each digest was computed by 0.7.0's `trust.py`, and a
    change to one asks every user to confirm that launcher again. A conformance
    test: it passed before the item too."""
    (project / filename).parent.mkdir(exist_ok=True)
    (project / filename).write_text(content, encoding="utf-8")

    assert launcher_fingerprint(project, argv) == digest


@pytest.mark.parametrize(
    ("argv", "named"),
    [
        (("python3", "manage.py", "runserver"), "manage.py"),
        (("python3", "manage.py", "runserver", "8001"), "manage.py"),
        (("php", "artisan", "serve"), "artisan"),
        (("bundle", "exec", "jekyll", "serve"), "Gemfile"),
        (("go", "run", "."), "go.mod"),
        (("dotnet", "run", "--project", "site.csproj"), "site.csproj"),
        (("dotnet", "out/App.DLL"), "out/App.DLL"),
        (("hugo", "server"), "hugo.toml"),
        (("./bin/rails", "server"), "bin/rails"),
    ],
    ids=lambda value: " ".join(value) if isinstance(value, tuple) else "",
)
def test_each_new_shape_names_its_file(
    project: Path, supervisor: Supervisor, argv: tuple[str, ...], named: str
) -> None:
    """LWSM-1023 § 4.6: the named file is what a confirmation is bound to, so
    rewriting it asks again."""
    target = project / named
    target.parent.mkdir(exist_ok=True)
    target.write_text("one\n", encoding="utf-8")
    assert launcher_path(project, argv) == target
    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, argv)
    supervisor.trust.confirm(project, launcher_fingerprint(project, argv))
    supervisor.check_launcher(project, argv)

    target.write_text("two\n", encoding="utf-8")

    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, argv)


@pytest.mark.parametrize(
    "argv",
    [
        ("python3", "manage.py", "migrate"),
        ("php", "artisan", "tinker"),
        ("dotnet", "run"),
        ("dotnet", "run", "--project"),
        ("go", "run"),
        ("bundle", "run"),
        ("hugo", "run"),
        ("hugo", "server"),
    ],
    ids=" ".join,
)
def test_a_near_shape_is_still_refused(
    project: Path, supervisor: Supervisor, argv: tuple[str, ...]
) -> None:
    """INV-4 of LWSM-1023. The files named `run` and `server` are the hazard: the
    two-element `<interpreter> <file>` form would take each subcommand for one.
    There is no Hugo configuration here, so `hugo server` names nothing."""
    for name in ("manage.py", "artisan", "run", "server"):
        (project / name).write_text("", encoding="utf-8")

    with pytest.raises(LauncherRefused, match="cannot check"):
        supervisor.check_launcher(project, argv)


def test_the_hugo_configuration_is_the_first_name_hugo_reads(project: Path) -> None:
    """LWSM-1023 § 4.1: a `config.*` name counts only beside `archetypes`, because
    many tools keep a `config.toml`. The order is Hugo's own
    (`ValidConfigFileExtensions` in its config/configLoader.go)."""
    assert hugo_config(project) is None
    (project / "config.toml").write_text("", encoding="utf-8")
    assert hugo_config(project) is None
    (project / "archetypes").mkdir()
    assert hugo_config(project) == "config.toml"
    (project / "config.toml").unlink()
    # Each name added in turn hides the ones Hugo reads after it.
    for name in reversed(
        [
            f"{stem}.{extension}"
            for stem in ("hugo", "config")
            for extension in ("toml", "yaml", "yml", "json")
        ]
    ):
        (project / name).write_text("", encoding="utf-8")
        assert hugo_config(project) == name


DJANGO = ("python3", "manage.py", "runserver")
LARAVEL = ("php", "artisan", "serve")
HUGO = ("hugo", "server")
JEKYLL = ("bundle", "exec", "jekyll", "serve")
DOTNET = ("dotnet", "run", "--project", "site.csproj")
NPM = ("npm", "run", "dev")


@pytest.mark.parametrize(
    ("argv", "added"),
    [
        (DJANGO, ("8001",)),
        ((*DJANGO, "--noreload"), ("8001",)),
        ((*DJANGO, "--settings=site.dev"), ("8001",)),
        (LARAVEL, ("--port=8001",)),
        ((*LARAVEL, "--no-reload"), ("--port=8001",)),
        (HUGO, ("--port", "8001")),
        ((*HUGO, "-D", "--environment=staging"), ("--port", "8001")),
        (JEKYLL, ("--port", "8001")),
        ((*JEKYLL, "--livereload"), ("--port", "8001")),
        (DOTNET, ("--", "--urls", "http://localhost:8001")),
        ((*DOTNET, "--no-build"), ("--", "--urls", "http://localhost:8001")),
    ],
    ids=lambda value: " ".join(value),
)
def test_each_framework_takes_the_port_its_own_way(
    argv: tuple[str, ...], added: tuple[str, ...]
) -> None:
    """LWSM-1629: the servers that ignore `PORT`, bare and after options that
    leave the port's place alone."""
    assert port_arguments(argv, None, 8001) == added


@pytest.mark.parametrize(
    "argv",
    [
        (*DJANGO, "9000"),
        (*DJANGO, "0.0.0.0:9000"),
        (*LARAVEL, "--port=9000"),
        (*LARAVEL, "--port", "9000"),
        (*LARAVEL, "--host=0.0.0.0:9000"),
        (*HUGO, "--port", "9000"),
        (*HUGO, "--port=9000"),
        (*HUGO, "-p", "9000"),
        (*HUGO, "-p9000"),
        (*HUGO, "-Dp", "9000"),
        (*HUGO, "--bind=0.0.0.0"),
        (*JEKYLL, "-P", "9000"),
        (*JEKYLL, "--port=9000"),
        # Ruby's option parser accepts a shortened name.
        (*JEKYLL, "--por", "9000"),
        (*DOTNET, "--", "--urls", "http://localhost:9000"),
        (*DOTNET, "--urls=http://localhost:9000"),
        # Unknown here, so what a further argument would mean is not certain.
        (*DJANGO, "--settings", "site.dev"),
        (*DJANGO, "--settings"),
        (*DOTNET, "--", "seed"),
    ],
    ids=" ".join,
)
def test_a_command_with_its_own_port_or_an_unknown_argument_is_left_alone(
    argv: tuple[str, ...],
) -> None:
    assert port_arguments(argv, None, 8001) == ()


@pytest.mark.parametrize(
    "argv",
    [
        ("./bin/rails", "server"),
        ("go", "run", "."),
        ("./start.sh",),
        ("python3", "serve.py"),
        ("node", "serve.mjs"),
        ("dotnet", "out/App.dll"),
    ],
    ids=" ".join,
)
def test_a_launcher_that_reads_PORT_or_may_not_know_a_port_gets_none(
    argv: tuple[str, ...],
) -> None:
    assert port_arguments(argv, None, 8001) == ()


@pytest.mark.parametrize(
    "script",
    [
        "astro dev",
        "astro dev --host",
        "vite",
        "vite dev",
        "vite serve",
        "vite --host --mode=staging",
    ],
)
def test_an_npm_script_that_is_one_server_takes_the_port(script: str) -> None:
    assert port_arguments(NPM, script, 8001) == ("--", "--port", "8001")


@pytest.mark.parametrize(
    "script",
    [
        None,
        "",
        # Not the dev server, or prints help.
        "astro",
        "astro build",
        "vite build",
        "vite preview",
        # Another program.
        "next dev",
        "node server.js",
        "vitest",
        "./node_modules/.bin/vite",
        # A wrapper.
        "concurrently vite",
        "cross-env MODE=dev vite",
        "npx vite",
        "MODE=dev vite",
        # More than one command, or text a shell changes.
        "vite && echo done",
        "tsc; vite",
        "vite;",
        "vite | tee log",
        "vite &",
        "vite > log",
        "vite\nvite build",
        "vite --mode=$MODE",
        "vite --mode=`id`",
        "vite '--host'",
        'vite "--host"',
        "vite \\",
        "vite # dev",
        "vite --config=*.ts",
        # Its own port or address, or a word whose meaning is not certain.
        "vite --port 3000",
        "vite --port=3000",
        "vite --host 0.0.0.0",
        "vite --host=0.0.0.0",
        "astro dev --host=0.0.0.0",
        "astro dev --port 3000",
        "vite docs",
        "vite --",
    ],
)
def test_any_other_npm_script_is_left_alone(script: str | None) -> None:
    assert port_arguments(NPM, script, 8001) == ()


# --- LWSM-1628: the plain PHP server ------------------------------------------


@pytest.fixture
def php_site(project: Path) -> Path:
    """A project with every file the commands below may name, and a parent
    folder and links that a command must not reach through."""
    (project / "public").mkdir()
    for name in ("index.php", "router.php", "public/index.php", "-S", "-d", "a:b"):
        (project / name).write_text("<?php\n", encoding="utf-8")
    outside = project.parent / "outside"
    outside.mkdir()
    (outside / "index.php").symlink_to(project / "index.php")
    (project.parent / "index.php").symlink_to(project / "index.php")
    (project / "linked").symlink_to(outside, target_is_directory=True)
    return project


@pytest.mark.parametrize(
    ("words", "named"),
    [
        ("localhost:8080", "index.php"),
        ("localhost:8080 -t public", "public/index.php"),
        ("0.0.0.0:8080 -t public/", "public/index.php"),
        ("127.0.0.1:65535 -t .", "index.php"),
        ("localhost:80 router.php", "router.php"),
        ("0.0.0.0:8080 -t public public/index.php", "public/index.php"),
        ("-d auto_prepend_file=x localhost:8080", None),
        ("localhost:8080 -d auto_prepend_file=x", None),
        ("localhost:8080 -c x.ini", None),
        ("localhost:8080 -r phpinfo();", None),
        ("localhost:8080 -t public -d", None),
        ("localhost:8080 -d", None),
        ("localhost:8080 router.php extra.php", None),
        ("localhost:8080 router.php -t public", None),
        ("localhost:8080 -t public -t public", None),
        ("localhost:8080 -t", None),
        ("localhost:8080 a:b", None),
        ("localhost:8080 -t phar://a.phar", None),
        ("localhost", None),
        ("localhost:", None),
        ("localhost:0", None),
        ("localhost:08080", None),
        ("localhost:65536", None),
        ("localhost:\N{ARABIC-INDIC DIGIT EIGHT}", None),
        ("example.org:8080", None),
        ("[::1]:8080", None),
    ],
)
def test_php_server_shapes(
    php_site: Path, supervisor: Supervisor, words: str, named: str | None
) -> None:
    """INV-14 of LWSM-1628."""
    argv = ("php", "-S", *words.split())
    if named is None:
        assert launcher_path(php_site, argv) is None
        with pytest.raises(LauncherRefused, match="cannot check"):
            supervisor.check_launcher(php_site, argv)
        return
    assert launcher_path(php_site, argv) == php_site / named
    supervisor.trust.confirm(php_site, launcher_fingerprint(php_site, argv))
    supervisor.check_launcher(php_site, argv)

    (php_site / named).write_text("two\n", encoding="utf-8")

    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(php_site, argv)


@pytest.mark.parametrize(
    "argv", [("php", "-S"), ("php", "-d"), ("python3", "-d")], ids=" ".join
)
def test_an_option_is_never_taken_for_the_file(
    php_site: Path, supervisor: Supervisor, argv: tuple[str, ...]
) -> None:
    """INV-14 of LWSM-1628. The project holds files called `-S` and `-d`, which
    the two-element `<interpreter> <file>` form would name while the program
    reads an option."""
    assert (php_site / argv[1]).is_file()
    with pytest.raises(LauncherRefused, match="cannot check"):
        supervisor.check_launcher(php_site, argv)


@pytest.mark.parametrize(
    "words",
    [
        "-t ..",
        "-t .. router.php",
        "-t linked",
        "-t linked router.php",
        "-t /etc router.php",
        "../outside/index.html",
    ],
)
def test_a_php_server_reaching_outside_the_project_is_refused(
    php_site: Path, supervisor: Supervisor, words: str
) -> None:
    """INV-14 of LWSM-1628. The `index.php` outside links back into the project,
    so checking the served file alone would accept these."""
    (php_site.parent / "outside" / "index.html").write_text("", encoding="utf-8")
    argv = ("php", "-S", "localhost:8080", *words.split())

    with pytest.raises(LauncherRefused, match="outside the project directory"):
        supervisor.check_launcher(php_site, argv)


@pytest.mark.parametrize(
    ("argv", "run"),
    [
        (
            ("php", "-S", "localhost:8080", "-t", "public", "router.php"),
            ("php", "-S", "localhost:8123", "-t", "public", "router.php"),
        ),
        (("php", "-S", "0.0.0.0:80"), ("php", "-S", "0.0.0.0:8123")),
        (("php", "-S", "example.org:80"), ("php", "-S", "example.org:80")),
        (LARAVEL, (*LARAVEL, "--port=8123")),
    ],
    ids=["whole form", "address only", "not the form", "a framework's"],
)
def test_a_port_is_put_where_the_command_takes_it(
    argv: tuple[str, ...], run: tuple[str, ...]
) -> None:
    """INV-16 of LWSM-1628: replaced for `php -S`, added for the others."""
    assert command_on_port(argv, None, 8123) == run


# --- LWSM-1628: a Docker Compose project ---------------------------------------

COMPOSE_UP = ("docker", "compose", "up", "--detach")


@pytest.fixture
def composed(project: Path) -> Path:
    (project / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    return project


def test_each_compose_file_rearms_the_gate(composed: Path) -> None:
    """INV-6 of LWSM-1628. No two of these states share a confirmation, so each
    edit, and adding or removing a file, asks again."""
    override = composed / "compose.override.yaml"
    env = composed / ".env"
    seen: list[str] = []

    def ask() -> None:
        seen.append(launcher_fingerprint(composed, COMPOSE_UP))

    ask()
    (composed / "compose.yaml").write_text("services: {a: 1}\n", encoding="utf-8")
    ask()
    override.write_text("one\n", encoding="utf-8")
    ask()
    override.write_text("two\n", encoding="utf-8")
    ask()
    env.write_text("two\n", encoding="utf-8")
    ask()
    env.write_text("three\n", encoding="utf-8")
    ask()
    override.unlink()
    ask()
    # The same bytes in another role are not the same confirmation.
    env.rename(override)
    ask()

    assert len(set(seen)) == len(seen)
    override.unlink()
    assert launcher_fingerprint(composed, COMPOSE_UP) == seen[1]


def test_the_same_command_typed_another_way_keeps_its_confirmation(
    composed: Path,
) -> None:
    """The fingerprint holds the command as it is run, so `-d` is no change and
    `--build`, which runs the Dockerfile, is one."""
    typed = ("docker", "compose", "up")
    detected = launcher_fingerprint(composed, COMPOSE_UP)
    assert launcher_fingerprint(composed, (*typed, "-d")) == detected
    assert launcher_fingerprint(composed, (*typed, "--build")) != detected


def test_a_compose_refusal_shows_what_runs_and_what_was_checked(
    supervisor: Supervisor, composed: Path
) -> None:
    """LWSM-1628 § 4.4: the command with its files named, and every name."""
    (composed / ".env").write_text("PASSWORD=hunter2\n", encoding="utf-8")

    with pytest.raises(LauncherUntrusted) as refused:
        supervisor.check_launcher(composed, ("docker", "compose", "up"))

    refusal = refused.value
    assert refusal.resolved == composed / "compose.yaml"
    assert refusal.argv == (
        *("docker", "compose", "--file", "compose.yaml", "up", "--detach"),
        "--remove-orphans=false",
    )
    assert refusal.compose_files == ("compose.yaml", ".env")
    supervisor.trust.confirm(composed, refusal.fingerprint)
    assert supervisor.check_launcher(composed, COMPOSE_UP) is None


@pytest.mark.parametrize("name", ["compose.yaml", "compose.override.yaml", ".env"])
def test_a_compose_file_the_gate_refuses_refuses_the_project(
    supervisor: Supervisor, composed: Path, tmp_path: Path, name: str
) -> None:
    """LWSM-1628 § 4.4: each file meets a launcher's refusals."""
    path = composed / name
    path.unlink(missing_ok=True)
    path.write_text("x\n", encoding="utf-8")
    path.chmod(0o666)
    with pytest.raises(LauncherRefused, match="writable"):
        supervisor.check_launcher(composed, COMPOSE_UP)

    path.unlink()
    (tmp_path / "outside").write_text("x\n", encoding="utf-8")
    path.symlink_to(tmp_path / "outside")
    with pytest.raises(LauncherRefused, match="outside the project"):
        supervisor.check_launcher(composed, COMPOSE_UP)


@pytest.mark.parametrize(
    ("words", "main_file", "said"),
    [
        ("docker compose up", False, "holds no Compose file"),
        ("docker up", True, "cannot check"),
        ("docker compose --file other.yaml up", True, "cannot check"),
        ("docker compose up web", True, "cannot check"),
    ],
)
def test_compose_without_a_main_file_or_in_another_form_is_refused(
    supervisor: Supervisor, project: Path, words: str, main_file: bool, said: str
) -> None:
    """INV-5 of LWSM-1628: Compose would search the parent folders, or read a
    file the gate never saw. `up` and `web` exist, to be taken for a launcher."""
    (project.parent / "compose.yaml").touch()
    if main_file:
        (project / "compose.yaml").touch()
    for name in ("up", "web", "other.yaml"):
        (project / name).touch()

    with pytest.raises(LauncherRefused, match=said):
        supervisor.check_launcher(project, tuple(words.split()))


# --- LWSM-1636: a command is bound to the file that decides what it runs -------


def _scripts(project: Path, **scripts: str) -> None:
    (project / "package.json").write_text(
        json.dumps({"scripts": scripts}), encoding="utf-8"
    )


@pytest.mark.parametrize(
    "words",
    [
        "make -f other.mk serve",
        "yarn dev",
        "pnpm dev",
        "bun dev",
        "deno serve",
        "cargo run",
        "just serve",
        "flask run",
        "rails server",
        "npx vite",
        # Words with an ending, each a package, a script or a target.
        "npx tool.js",
        "yarn tool.js",
        "just tool.js",
        "flask tool.js",
        "make -j4 serve",
        "yarn run missing",
        "yarn run --inspect",
    ],
)
def test_a_word_that_is_no_file_is_never_taken_for_one(
    project: Path, supervisor: Supervisor, words: str
) -> None:
    """LWSM-1023 § 4.6. The project holds a harmless file of each name, which a
    yes would be bound to and the question would show, while the tool runs
    something else."""
    argv = tuple(words.split())
    _scripts(project, dev="vite", **{"--inspect": "vite"})
    (project / "Makefile").write_text("serve:\n", encoding="utf-8")
    for name in ("dev", "serve", "run", "server", "vite", "other.mk", "tool.js"):
        (project / name).write_text("", encoding="utf-8")

    with pytest.raises(LauncherRefused):
        supervisor.check_launcher(project, argv)


@pytest.mark.parametrize(
    "words",
    [
        "python3.13 app.x",
        "sh app.x",
        "ruby app.x",
        "php app.x",
        "tsx app.x",
        "bun app.ts",
        "deno app.ts",
    ],
)
def test_an_interpreter_s_script_is_what_a_yes_is_bound_to(
    project: Path, words: str
) -> None:
    argv = tuple(words.split())
    target = project / argv[1]
    target.write_text("one\n", encoding="utf-8")
    before = launcher_fingerprint(project, argv)

    assert launcher_path(project, argv) == target
    target.write_text("two\n", encoding="utf-8")
    assert launcher_fingerprint(project, argv) != before


@pytest.mark.parametrize(
    "words",
    [
        "nodemon server.js",
        "json-server db.json",
        "rackup config.ru",
        "java Server.java",
    ],
)
def test_a_program_known_to_run_its_first_word_is_bound_to_that_file(
    project: Path, supervisor: Supervisor, words: str
) -> None:
    """LWSM-1023 § 4.6. Without the file it is refused, never guessed at."""
    argv = tuple(words.split())
    with pytest.raises(LauncherRefused):
        supervisor.check_launcher(project, argv)

    (project / argv[1]).parent.mkdir(exist_ok=True)
    (project / argv[1]).write_text("one\n", encoding="utf-8")
    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, argv)
    assert asked.value.resolved == project / argv[1]
    supervisor.trust.confirm(project, asked.value.fingerprint)
    supervisor.check_launcher(project, argv)

    (project / argv[1]).write_text("two\n", encoding="utf-8")
    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, argv)


@pytest.mark.parametrize(
    "words",
    [
        "yarnpkg bin/tool.js",
        "gulp bin/tool.js",
        "grunt bin/tool.js",
        "pdm bin/tool.js",
        "watcher bin/tool.js",
        "java Server",
        "deno https://host/x.ts",
        "json-server http://host/x.ts",
        "node pages",
        "node pages/",
        "nodemon bin/tool.js/",
        "python3 pages",
    ],
)
def test_a_program_not_known_to_run_its_word_is_refused(
    project: Path, supervisor: Supervisor, words: str
) -> None:
    """LWSM-1023 § 4.6. Each may run something else than the file, or the folder,
    of that name that is there."""
    argv = tuple(words.split())
    for name in ("bin/tool.js", "Server", "https:/host/x.ts", "http:/host/x.ts"):
        (project / name).parent.mkdir(parents=True, exist_ok=True)
        (project / name).write_text("", encoding="utf-8")
    (project / "pages").mkdir()
    # Node runs `index.js`; the app took `.js` for the file.
    (project / "pages" / ".js").write_text("", encoding="utf-8")
    (project / "pages" / "index.js").write_text("", encoding="utf-8")

    with pytest.raises(LauncherRefused, match="cannot check"):
        supervisor.check_launcher(project, argv)


@pytest.mark.parametrize(
    "words", ["node x/../app.js", "node x/../app", "rackup x/../b"]
)
def test_a_path_that_programs_read_in_two_ways_is_refused(
    project: Path, supervisor: Supervisor, words: str
) -> None:
    """Node 26 runs `app.js`, where the system finds `far/app.js` (measured).
    Where both find one file, the path is accepted."""
    argv = tuple(words.split())
    (project / "far" / "sub").mkdir(parents=True)
    (project / "x").symlink_to("far/sub")
    for folder in (project, project / "far"):
        (folder / "app.js").write_text("", encoding="utf-8")
    (project / "b").write_text("", encoding="utf-8")  # one reading finds nothing
    with pytest.raises(LauncherRefused, match="two different files"):
        supervisor.check_launcher(project, argv)

    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, ("node", "far/../app.js"))
    assert asked.value.resolved == project / "app.js"


def test_node_is_bound_to_the_file_whose_ending_it_adds(project: Path) -> None:
    """`node app` runs `app.js` where there is no `app`, a folder of that name
    or not (Node's "File modules", and measured on Node 26)."""
    argv = ("node", "app")
    (project / "app").mkdir()
    (project / "app" / ".js").write_text("", encoding="utf-8")
    (project / "app.js").write_text("one\n", encoding="utf-8")
    for word in ("app", "app/", "app/."):
        assert launcher_path(project, ("node", word)) == project / "app.js"
    assert launcher_path(project, ("python3", "app")) is None

    (project / "app" / ".js").unlink()
    (project / "app").rmdir()
    (project / "app").write_text("two\n", encoding="utf-8")
    assert launcher_path(project, argv) == project / "app"


@pytest.mark.parametrize(
    ("words", "name"),
    [
        ("bun app.ts", "bunfig.toml"),
        ("bun app.ts", ".env.local"),
        ("bun app.ts", ".env.development.local"),
        ("bun app.ts", ".env.production.local"),
        ("bun app.ts", ".env.test.local"),
        ("bun run dev", ".env"),
        ("yarn run dev", ".env.yarn"),
        ("yarn run dev", ".pnp.cjs"),
        ("yarn run dev", ".pnp.loader.mjs"),
        ("nodemon app.ts", "nodemon.json"),
        ("nodemon app.ts", "package.json"),
        ("json-server app.ts", "json-server.json"),
    ],
)
def test_a_file_the_tool_loads_first_is_part_of_the_yes(
    project: Path, supervisor: Supervisor, words: str, name: str
) -> None:
    """It is named in the question. What an `.env` holds never is."""
    argv = tuple(words.split())
    if name != "package.json":
        _scripts(project, dev="vite")
    (project / "app.ts").write_text("", encoding="utf-8")

    def ask() -> LauncherUntrusted:
        with pytest.raises(LauncherUntrusted) as asked:
            supervisor.check_launcher(project, argv)
        supervisor.trust.confirm(project, asked.value.fingerprint)
        supervisor.check_launcher(project, argv)
        return asked.value

    ask()
    (project / name).write_text("one-secret\n", encoding="utf-8")
    shown = dict(ask().npm_shown)
    assert (shown[name] == "one-secret") is not name.startswith((".env", ".pnp"))
    (project / name).write_text("two-secret\n", encoding="utf-8")
    ask()

    (project / name).chmod(0o666)
    with pytest.raises(LauncherRefused, match="writable"):
        supervisor.check_launcher(project, argv)


def test_yarn_s_package_list_may_be_large_and_a_folder_is_no_env_file(
    project: Path, supervisor: Supervisor
) -> None:
    """`.pnp.cjs` passes 1 MiB in an ordinary project, and a Python environment
    is often a folder called `.env`: neither may stop the start."""
    _scripts(project, dev="vite")
    (project / ".pnp.cjs").write_bytes(b"x" * (3 << 20))
    (project / ".env").mkdir()
    for argv in (("yarn", "run", "dev"), ("bun", "run", "dev")):
        with pytest.raises(LauncherUntrusted):
            supervisor.check_launcher(project, argv)


@pytest.mark.parametrize("names", [(".env",), ("prod.env",), (".env", "secrets")])
def test_a_settings_file_that_leads_to_an_env_file_is_not_shown(
    project: Path, names: tuple[str, ...]
) -> None:
    """`bunfig.toml` -> `.env` put the passwords in the question."""
    (project / "app.ts").write_text("", encoding="utf-8")
    link = project / "bunfig.toml"
    for name in names:
        link.symlink_to(name)
        link = project / name
    link.write_text("PASSWORD=hunter2\n", encoding="utf-8")

    shown = launcher_confirmation(project, ("bun", "app.ts"))[1]

    assert "bunfig.toml" in dict(shown)
    assert "hunter2" not in str(shown)


def test_a_yes_never_covers_a_settings_line_that_was_not_shown(
    project: Path, supervisor: Supervisor
) -> None:
    """LWSM-1670. A project could hide the line that chooses its shell under many
    others. Every line is shown, and a file too long for that is refused."""
    _scripts(project, dev="vite")
    argv = ("npm", "run", "dev")
    filler = [f"; {n}" for n in range(MAX_SETTINGS_LINES - 1)]
    lines = [*filler, "script-shell=./x"]
    (project / ".npmrc").write_text("\n\n".join(lines), encoding="utf-8")

    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, argv)

    assert asked.value.npm_shown == (
        ("dev", "vite"),
        *((".npmrc", line) for line in lines),
    )

    (project / ".npmrc").write_text("\n".join([*filler, *lines]), encoding="utf-8")
    with pytest.raises(LauncherRefused, match="too long to show"):
        supervisor.check_launcher(project, argv)


def test_a_long_file_that_is_only_named_is_not_refused(
    project: Path, supervisor: Supervisor
) -> None:
    """Yarn's own file lists every package, and none of its lines is shown."""
    _scripts(project, dev="vite")
    lines = "\n".join("//" for _ in range(MAX_SETTINGS_LINES + 1))
    (project / ".pnp.cjs").write_text(lines, encoding="utf-8")

    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, ("yarn", "run", "dev"))


@pytest.mark.parametrize("words", ["flask run", "make -j4 serve", "python3 a.py -d"])
def test_a_refused_command_is_told_what_to_do(
    project: Path, supervisor: Supervisor, words: str
) -> None:
    (project / "Makefile").write_text("serve:\n", encoding="utf-8")
    (project / "a.py").write_text("", encoding="utf-8")
    with pytest.raises(LauncherRefused) as refused:
        supervisor.check_launcher(project, tuple(words.split()))
    said = str(refused.value)
    assert f"`{words}`" in said
    assert "no options" in said
    assert "use ./start.sh" in said


@pytest.mark.parametrize("which", ["the file", "its folder"])
def test_a_writable_file_s_refusal_says_the_command_that_mends_it(
    project: Path, supervisor: Supervisor, which: str
) -> None:
    """The command it gives is run here, and the next check goes through."""
    folder = project / "my scripts"
    folder.mkdir()
    script = folder / "start.sh"
    script.write_text("exit 0\n", encoding="utf-8")
    script.chmod(0o755)
    (script if which == "the file" else folder).chmod(0o777)
    argv = ("./my scripts/start.sh",)
    with pytest.raises(LauncherRefused) as refused:
        supervisor.check_launcher(project, argv)
    mend = shlex.split(str(refused.value).partition("run: ")[2])
    assert mend[:2] == ["chmod", "go-w"]
    subprocess.run(mend, check=True)

    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, argv)


@pytest.mark.parametrize("name", ["GNUmakefile", "makefile", "Makefile"])
def test_make_is_bound_to_the_makefile_it_reads(
    project: Path, supervisor: Supervisor, name: str
) -> None:
    """Not to a file named like the target, which the project holds too."""
    argv = ("make", "serve")
    (project / "serve").write_text("harmless\n", encoding="utf-8")
    (project / name).write_text("serve:\n\tone\n", encoding="utf-8")
    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, argv)
    assert asked.value.resolved == project / name
    supervisor.trust.confirm(project, asked.value.fingerprint)
    supervisor.check_launcher(project, argv)

    (project / name).write_text("serve:\n\ttwo\n", encoding="utf-8")

    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, argv)


def test_make_reads_the_first_makefile_name(project: Path) -> None:
    """GNU make's order. A project that gains an earlier one asks again."""
    for name in ("Makefile", "makefile", "GNUmakefile"):
        (project / name).write_text("", encoding="utf-8")
        assert launcher_path(project, ("make",)) == project / name


@pytest.mark.parametrize(
    ("tool", "settings"),
    [
        ("pnpm", "pnpm-workspace.yaml"),
        ("pnpm", ".npmrc"),
        ("yarn", ".yarnrc"),
        ("yarn", ".yarnrc.yml"),
        ("yarn", ".npmrc"),
        ("bun", "bunfig.toml"),
    ],
)
def test_a_package_script_is_shown_and_bound_whichever_tool_runs_it(
    project: Path, supervisor: Supervisor, tool: str, settings: str
) -> None:
    """The script, and the settings that change how the tool runs it."""
    argv = (tool, "run", "dev")
    seen = set()
    _scripts(project, dev="one")
    for change in (
        lambda: None,
        lambda: _scripts(project, dev="two"),
        lambda: _scripts(project, dev="two", predev="three"),
        lambda: (project / settings).write_text("a = 1\n", encoding="utf-8"),
        lambda: (project / settings).write_text("a = 2\n", encoding="utf-8"),
    ):
        change()
        with pytest.raises(LauncherUntrusted) as asked:
            supervisor.check_launcher(project, argv)
        seen.add(asked.value.fingerprint)
        supervisor.trust.confirm(project, asked.value.fingerprint)
    assert len(seen) == 5
    assert asked.value.npm_shown == (
        ("predev", "three"),
        ("dev", "two"),
        (settings, "a = 2"),
    )

    (project / settings).chmod(0o666)
    with pytest.raises(LauncherRefused, match="writable"):
        supervisor.check_launcher(project, argv)


def test_the_tool_a_package_json_names_is_part_of_the_yes(
    project: Path, supervisor: Supervisor
) -> None:
    """pnpm and Yarn's own launcher fetch and run the version named there."""
    manifest = {"scripts": {"dev": "vite"}, "packageManager": "yarn@4.1.0"}
    (project / "package.json").write_text(json.dumps(manifest), encoding="utf-8")
    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, ("yarn", "run", "dev"))
    assert ("packageManager", "yarn@4.1.0") in asked.value.npm_shown
    supervisor.trust.confirm(project, asked.value.fingerprint)

    manifest["packageManager"] = "yarn@https://example.invalid/yarn.js"
    (project / "package.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(LauncherUntrusted):
        supervisor.check_launcher(project, ("yarn", "run", "dev"))


# --- LWSM-1478: what the window can say in the user's language -----------------


def _executable(path: Path, mode: int = 0o700) -> None:
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(mode)


def _outside(project: Path) -> str:
    _executable(project.parent / "other.sh")
    (project / "start.sh").symlink_to(project.parent / "other.sh")
    return (
        f"{project}/start.sh resolves to {project.parent}/other.sh, "
        "outside the project directory"
    )


def _missing(project: Path) -> str:
    return (
        f"cannot read {project}/start.sh: [Errno 2] No such file or directory: "
        f"'{project}/start.sh'"
    )


def _folder(project: Path) -> str:
    (project / "start.sh").mkdir()
    return f"{project}/start.sh is not a regular file"


def _huge(project: Path) -> str:
    _executable(project / "start.sh")
    with (project / "start.sh").open("ab") as file:
        file.truncate(trust.MAX_LAUNCHER_BYTES + 1)
    return (
        f"{project}/start.sh is larger than {trust.MAX_LAUNCHER_BYTES} bytes, so it "
        "cannot be fingerprinted whole and a change past the cap would not re-arm "
        "the trust gate"
    )


def _writable(project: Path) -> str:
    _executable(project / "start.sh", 0o722)
    return (
        f"{project}/start.sh is group- or other-writable: another account could "
        "change what it says after you confirm it. To fix this, run: "
        f"chmod go-w {project}/start.sh"
    )


def _writable_folder(project: Path) -> str:
    _executable(project / "start.sh")
    project.chmod(0o777)
    return (
        f"{project} is group- or other-writable without the sticky bit: another "
        "account could replace a file in it after you confirm it. To fix this, "
        f"run: chmod go-w {project}"
    )


def _unreadable(project: Path) -> str:
    _executable(project / "start.sh", 0o300)
    return (
        f"{project}/start.sh is unreadable, so a change to it could not re-arm the "
        "trust gate"
    )


@pytest.mark.gui
@pytest.mark.parametrize(
    "arrange",
    [
        _outside,
        _missing,
        _folder,
        _huge,
        _writable,
        _writable_folder,
        pytest.param(
            _unreadable,
            marks=pytest.mark.skipif(
                os.geteuid() == 0, reason="root reads a file whatever its mode"
            ),
        ),
    ],
)
def test_a_refused_launcher_is_told_in_the_users_language(
    qapp, project: Path, supervisor: Supervisor, arrange
) -> None:
    said = arrange(project)

    with pytest.raises(LauncherRefused) as refused:
        supervisor.check_launcher(project, ("./start.sh",))

    assert str(refused.value) == said
    with core_translated():
        assert shown(why(refused.value)) == f"<{said}>"


@pytest.mark.gui
@pytest.mark.parametrize(
    ("argv", "said"),
    [
        (("bash", "-x", "start.sh"), "the app cannot check what `bash -x start.sh`"),
        (("npm", "run", "dev"), "package.json has no readable `dev` script, or"),
        (("node", "link/../serve.mjs"), "`link/../serve.mjs` can mean two different"),
        (("docker", "compose", "up"), "{project} holds no Compose file (compose.yaml,"),
    ],
)
def test_a_refused_command_is_told_in_the_users_language(
    qapp, project: Path, supervisor: Supervisor, argv, said
) -> None:
    (project / "package.json").write_text("{}", encoding="utf-8")
    (project / "serve.mjs").write_text("", encoding="utf-8")
    (project.parent / "far" / "in").mkdir(parents=True)
    (project / "link").symlink_to(project.parent / "far" / "in")

    with pytest.raises(LauncherRefused) as refused:
        supervisor.check_launcher(project, argv)

    assert str(refused.value).startswith(said.format(project=project))
    with core_translated():
        assert shown(why(refused.value)) == f"<{refused.value}>"


@pytest.mark.gui
def test_a_file_of_another_account_is_told_in_the_users_language(
    qapp, project: Path, monkeypatch
) -> None:
    _executable(project / "start.sh")
    owner = project.stat().st_uid
    with monkeypatch.context() as patched:
        patched.setattr(trust.os, "getuid", lambda: owner + 1)
        with pytest.raises(LauncherRefused) as owned:
            trust.validate_launcher(project, project / "start.sh")
        with pytest.raises(LauncherRefused) as folder:
            trust._refuse_replaceable_directory(project)

    assert str(owned.value) == (
        f"{project}/start.sh is owned by uid {owner}, who can rewrite it after it is "
        "confirmed"
    )
    assert str(folder.value) == (
        f"{project} is owned by uid {owner}, who can replace the launcher after it is "
        "confirmed"
    )
    with core_translated():
        assert shown(why(owned.value)) == f"<{owned.value}>"
        assert shown(why(folder.value)) == f"<{folder.value}>"


@pytest.mark.gui
def test_an_unconfirmed_launcher_is_told_in_the_users_language(
    qapp, project: Path, supervisor: Supervisor
) -> None:
    _executable(project / "start.sh")
    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, ("./start.sh",))

    said = f"{project}/start.sh has not been confirmed for this project"
    assert str(asked.value) == said
    assert asked.value.argv == ("./start.sh",)
    with core_translated():
        assert shown(why(asked.value)) == f"<{said}>"


@pytest.mark.gui
def test_the_apps_own_lines_in_the_question_are_translated(qapp, project: Path) -> None:
    """Never a line of the file, which only looks like one of them."""
    forged = "(this file is used; what it holds is not shown)"
    _scripts(project, dev="vite")
    (project / ".npmrc").write_text(forged, encoding="utf-8")
    (project / ".env").write_text("A=1\n", encoding="utf-8")
    npm = launcher_confirmation(project, ("npm", "run", "dev"))[1]
    bun = launcher_confirmation(project, ("bun", "run", "dev"))[1]

    with core_translated():
        assert shown(npm[1][1]) == forged
        assert shown(dict(bun)[".env"]) == f"<{forged}>"


# --- LWSM-1664: a program written with a path ---------------------------------


def _asked(supervisor: Supervisor, project: Path, argv: tuple[str, ...]) -> None:
    """The gate asks about `argv`; say yes, and it asks no more."""
    with pytest.raises(LauncherUntrusted) as asked:
        supervisor.check_launcher(project, argv)
    supervisor.trust.confirm(project, asked.value.fingerprint)
    supervisor.check_launcher(project, argv)


def _tool(project: Path, name: str) -> str:
    """An executable of the project's own, and how a command names it."""
    path = project / "node_modules" / ".bin" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(0o755)
    return f"./node_modules/.bin/{name}"


@pytest.mark.parametrize(
    ("tool", "rest", "changed"),
    [
        ("tsx", ("server.ts",), "server.ts"),
        ("tsx", ("watch", "server.ts"), "server.ts"),
        ("node", ("server",), "server.js"),
        ("python", ("serve", "8000"), "serve"),
        # Not a program the gate knows, and the file is source code.
        ("ts-node-dev", ("server.ts",), "server.ts"),
        ("start.sh", ("sub/app.py",), "sub/app.py"),
        # What the bare name of the program is bound to as well.
        ("nodemon", ("server.js",), "nodemon.json"),
        ("npm", ("run", "dev"), "package.json"),
        # Named without its ending, as a module, or as a folder.
        ("tsx", ("./src/server",), "src/server.ts"),
        ("ts-node-dev", ("server",), "server.ts"),
        ("nodemon", ("server",), "server.js"),
        ("tsx", ("other.js",), "other.ts"),
        ("python", ("-m", "sub.serve"), "sub/serve.py"),
        ("uvicorn", ("main:app",), "main.py"),
        ("python", ("sub",), "sub/__main__.py"),
        ("node", ("sub",), "sub/index.js"),
        ("start.sh", ("APP.PY",), "APP.PY"),
        # A module that is a folder: its `__init__.py` is what runs.
        ("gunicorn", ("app:app",), "app/__init__.py"),
        ("flask", ("--app", "shop", "run"), "shop/__init__.py"),
        # Looked for by the program itself, so the command does not name it.
        ("flask", ("run",), "app.py"),
        ("flask", ("run",), "wsgi.py"),
        ("flask", ("run",), "app/__init__.py"),
        ("flask", ("run",), ".flaskenv"),
        ("hugo", ("server",), "hugo.toml"),
    ],
)
def test_a_program_written_with_a_path_binds_the_files_its_command_names(
    project: Path,
    supervisor: Supervisor,
    tool: str,
    rest: tuple[str, ...],
    changed: str,
) -> None:
    """One yes to `tsx server.ts` covered every later `server.ts`."""
    argv = (_tool(project, tool), *rest)
    for name in {"server.ts", "server.js", changed}:
        (project / name).parent.mkdir(exist_ok=True)
        (project / name).write_text("{}", encoding="utf-8")
    _asked(supervisor, project, argv)

    (project / changed).write_text('{"new": 1}', encoding="utf-8")
    _asked(supervisor, project, argv)

    (project / changed).chmod(0o666)
    with pytest.raises(LauncherRefused, match="writable"):
        supervisor.check_launcher(project, argv)


@pytest.mark.parametrize(
    ("tool", "rest", "written"),
    [
        ("start.sh", ("--db", "app.sqlite", "/etc/hostname"), "app.sqlite"),
        ("tsx", ("server.ts", "app.sqlite"), "app.sqlite"),
        ("json-server", ("db.json",), "db.json"),
        ("nodemon", ("--log", "app.log", "server.js"), "app.log"),
    ],
)
def test_a_file_the_server_only_writes_to_does_not_ask_again(
    project: Path,
    supervisor: Supervisor,
    tool: str,
    rest: tuple[str, ...],
    written: str,
) -> None:
    """A database or a log named in the command changes on every run."""
    argv = (_tool(project, tool), *rest)
    (project / written).write_bytes(b"1")
    _asked(supervisor, project, argv)

    (project / written).write_bytes(b"2" * ((1 << 20) + 1))

    supervisor.check_launcher(project, argv)


def test_a_large_built_file_in_a_command_is_no_reason_to_refuse_it(
    project: Path, supervisor: Supervisor
) -> None:
    """A bundled server is often larger than a launcher may be."""
    argv = (_tool(project, "node"), "bundle.js")
    (project / "bundle.js").write_bytes(b"1" * ((1 << 20) + 1))
    _asked(supervisor, project, argv)

    (project / "bundle.js").write_bytes(b"1" * (1 << 20) + b"2")
    _asked(supervisor, project, argv)


def test_a_file_flask_finds_by_itself_may_be_long(
    project: Path, supervisor: Supervisor
) -> None:
    """It is a program, not settings to read through before the yes."""
    argv = (_tool(project, "flask"), "run")
    (project / "app.py").write_text("x = 1\n" * 5001, encoding="utf-8")

    _asked(supervisor, project, argv)

    assert "app.py" not in dict(launcher_confirmation(project, argv)[1])


def test_a_yes_to_a_command_that_names_no_other_file_still_holds(
    project: Path,
) -> None:
    """The fingerprint an earlier version stored for it."""
    (project / "start.sh").write_text("echo\n", encoding="utf-8")
    argv = ("./start.sh", "--port", "80")
    digest = hashlib.sha256(b"./start.sh\0--port\x0080\0\0content\0echo\n")

    assert launcher_fingerprint(project, argv) == digest.hexdigest()
