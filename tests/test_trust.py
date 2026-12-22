"""LWSM-1023 — which argv shapes the trust gate can check, and LWSM-1629 — which
of them take their port as an argument.

Contracts: `docs/specs/LWSM-1023-more-server-kinds.md` § 4.6 and ADR-0002's
amendment. The rest of the gate is tested through the supervisor, in
`tests/test_supervisor.py`.
"""

from __future__ import annotations

from collections.abc import Collection, Iterator
from pathlib import Path

import pytest

from lwsm.ports import PortSnapshot
from lwsm.supervisor import Supervisor
from lwsm.trust import (
    LauncherRefused,
    LauncherUntrusted,
    hugo_config,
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
