"""The trust gate: which launchers run, and what a confirmation binds to.

Core module — of Qt, only `message.py`'s marker
(`docs/standards/coding-overrides.md § O1`). A discovered launcher is untrusted
until the user confirms it (LWSM-1046, ADR-0003 § Trust). This module decides
whether a launcher is acceptable at all (`validate_launcher`), fingerprints what a
confirmation is bound to (`launcher_fingerprint`, with the `npm run` material), and
holds the refusals
`start()` raises. `stores.TrustStore` keeps the confirmations; `supervisor.py`
spawns. `SupervisorError` is defined here, as the root of the refusals both
modules raise, so this module need not import the one that imports it.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shlex
import stat
from collections.abc import Callable
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import compose
from lwsm.message import Message, counted

# A launcher is somebody else's file, so reading it to fingerprint it is a
# bounded read like every other. Larger than `scanner.py`'s cap because this is
# a whole-file hash rather than a line scan, and a 1 MiB shell script is already
# absurd.
MAX_LAUNCHER_BYTES = 1 << 20
# Yarn writes this one and Node loads it before every script. It lists every
# package, so an ordinary project's passes the cap above.
_PNP_FILE = ".pnp.cjs"
MAX_PNP_BYTES = 16 << 20
# A file a command names is often a whole server built into one.
MAX_NAMED_BYTES = 16 << 20


def _most_bytes(path: Path) -> int:
    return MAX_PNP_BYTES if path.name == _PNP_FILE else MAX_LAUNCHER_BYTES


class SupervisorError(Exception):
    """Anything the trust gate or the supervisor refuses or fails to do."""


class LauncherRefused(SupervisorError):
    """The launcher is one ADR-0003 § Trust refuses outright.

    Distinct from `LauncherUntrusted`: this one cannot be confirmed away. A
    world-writable launcher is not a thing the user can vouch for, because
    whoever else can write it changes what they vouched for afterwards.
    """


class LauncherUntrusted(SupervisorError):
    """The launcher has not been confirmed, or has changed since it was.

    Carries the material the confirmation must show — ADR-0003: "not security
    theatre only if it shows what will actually run: the resolved path and
    argv, never a friendly summary".
    """

    def __init__(
        self,
        resolved: Path | None,
        argv: tuple[str, ...],
        fingerprint: str,
        npm_shown: tuple[tuple[str, str], ...] = (),
        port: int | None = None,
        compose_files: tuple[str, ...] = (),
        *,
        changed: bool = False,
    ):
        super().__init__(
            Message(
                QT_TRANSLATE_NOOP("Core", "%1 has not been confirmed for this project"),
                resolved or argv[0],
            )
        )
        self.resolved = resolved
        self.argv = argv
        self.fingerprint = fingerprint
        # For `npm run`, what `/bin/sh` will run and the `.npmrc` that shapes
        # it, as (label, text) pairs: `npm` itself shows nothing (LWSM-1365).
        self.npm_shown = npm_shown
        # The user's own port, where running on it changes `argv`
        # (`command_on_port`); None where `argv` is run as shown.
        self.port = port
        # For a Compose project, the names of every file checked, the main one
        # first (LWSM-1628 § 4.4); () for any other launcher.
        self.compose_files = compose_files
        # The user has said yes to this project before, and to something else.
        self.changed = changed


# --------------------------------------------------------------------------
# The trust gate (LWSM-1046)
# --------------------------------------------------------------------------


# In the order GNU make looks for them.
MAKEFILES: tuple[str, ...] = ("GNUmakefile", "makefile", "Makefile")

# In the order Hugo looks for them, so the gate names the file it reads.
HUGO_CONFIG_FILES: tuple[str, ...] = (
    "hugo.toml",
    "hugo.yaml",
    "hugo.yml",
    "hugo.json",
    # The names Hugo read before 0.110.
    "config.toml",
    "config.yaml",
    "config.yml",
    "config.json",
)

_COMPOSE = (*compose.COMPOSE_FILES, *compose.OVERRIDE_FILES, compose.ENV_FILE)

# The files each program reads from the project by a fixed name, and which decide
# what it runs. What those files name in turn is not followed. `_SHAPES` takes
# its fixed names from here. For a script runner `package.json` comes first and
# the settings that change how it runs a script come after.
_FIXED_FILES: dict[str, tuple[str, ...]] = {
    "npm": ("package.json", ".npmrc"),
    "pnpm": ("package.json", ".npmrc", "pnpm-workspace.yaml"),
    # `.env.yarn` is put in the environment of what Yarn starts, and Node loads
    # the two `.pnp` files first: https://yarnpkg.com/configuration/yarnrc
    "yarn": (
        "package.json",
        ".npmrc",
        ".yarnrc",
        ".yarnrc.yml",
        ".env.yarn",
        ".pnp.cjs",
        ".pnp.loader.mjs",
    ),
    # https://bun.sh/docs/runtime/environment-variables
    "bun": (
        "package.json",
        "bunfig.toml",
        ".env",
        ".env.production",
        ".env.development",
        ".env.test",
        ".env.local",
        ".env.production.local",
        ".env.development.local",
        ".env.test.local",
    ),
    "make": MAKEFILES,
    "bundle": ("Gemfile",),
    "go": ("go.mod",),
    "hugo": HUGO_CONFIG_FILES,
    # https://flask.palletsprojects.com/en/stable/cli/
    "flask": ("app.py", "wsgi.py", "app/__init__.py", ".env", ".flaskenv"),
    # An `exec` in either file chooses the program that is run:
    # https://github.com/remy/nodemon#config-files
    "nodemon": ("nodemon.json", "package.json"),
    # Its `middlewares` are run, up to version 0.17:
    # https://github.com/typicode/json-server/tree/v0.17.4#cli-usage
    "json-server": ("json-server.json",),
    "docker compose": _COMPOSE,
    "docker-compose": _COMPOSE,
}
_SCRIPT_RUNNERS = frozenset({"npm", "pnpm", "yarn", "bun"})


def is_script_run(argv: tuple[str, ...]) -> bool:
    """`npm run <script>`, or the same of another tool in `_SCRIPT_RUNNERS`:
    the one supported shape that names no file.

    Stated once because two callers need it and they must agree: `_npm_parts`
    reads the manifest string this shape executes, and `start()` refuses any
    other shape that names no launcher (LWSM-1228). A second copy that drifted
    would either hash nothing or refuse a launcher that works.

    The short `yarn dev` is not one: it runs a command of the tool's own where
    there is one of that name, and the script only where there is none.
    """
    return (
        len(argv) == 3
        and argv[0] in _SCRIPT_RUNNERS
        and argv[1] == "run"
        and not argv[2].startswith("-")
    )


def no_script_reason(argv: tuple[str, ...]) -> str:
    """Why a script run is refused whose `launcher_confirmation` shows nothing."""
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "package.json has no readable `%1` script, or "
            "a script or a settings file around it could not be read",
        ),
        argv[2],
    )


def unreadable_launcher(path: Path) -> str:
    """Why a file the gate has to fingerprint is refused when it cannot be read."""
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "%1 is unreadable, so a change to it could not re-arm the trust gate",
        ),
        path,
    )


def is_npm_run(argv: tuple[str, ...]) -> bool:
    """`npm run <script>`, the only one whose way of taking a port is known."""
    return is_script_run(argv) and argv[0] == "npm"


def deciding_files(project: Path, argv: tuple[str, ...]) -> tuple[str, ...]:
    """The project's own files that decide what `argv` runs and that it does not
    name: those of a fixed name, and the page a plain PHP server starts at.
    `()` for a program not known to read one."""
    program = Path(argv[0]).name
    fixed = _FIXED_FILES.get(" ".join((program, *argv[1:2]))) or _FIXED_FILES.get(
        program, ()
    )
    page = _php_file(project, (program, *argv[1:]))
    return fixed if page is None else (*fixed, page)


def settings_files(argv: tuple[str, ...]) -> tuple[str, ...]:
    """The files of a fixed name that change how a script runner runs a script or,
    for `bun`, the programs of `_RUNS_BY_ENDING` and any program written with a
    path, a file.

    A script runner written with a path includes `package.json`: `is_script_run`
    does not know that form, so nothing else reads its scripts (LWSM-1664)."""
    program = Path(argv[0]).name
    if program in _SCRIPT_RUNNERS:
        return _FIXED_FILES[program][0 if "/" in argv[0] else 1 :]
    fixed = _FIXED_FILES.get(program, ())
    if "/" in argv[0]:
        # Those that are programs are `named_files`', which shows no lines of them.
        return tuple(name for name in fixed if not name.endswith(_SOURCE_ENDINGS))
    return fixed if program in _RUNS_BY_ENDING else ()


def named_files(project: Path, argv: tuple[str, ...]) -> tuple[str, ...]:
    """The project's own files that a program written with a path is given and may
    run: `./node_modules/.bin/tsx server.ts` runs `server.ts` (LWSM-1664). With them
    the programs it finds by a fixed name: `./venv/bin/flask run` runs `app.py`.

    `()` for a program found on the `PATH`: `launcher_path` names its file and
    refuses the forms it cannot read.
    """
    if "/" not in argv[0]:
        return ()
    root = project.resolve()
    program = Path(argv[0]).name
    found: dict[str, None] = {}
    if program not in _SCRIPT_RUNNERS:
        for name in _FIXED_FILES.get(program, ()):
            if name.endswith(_SOURCE_ENDINGS) and os.path.isfile(root / name):
                found[name] = None
    for position, word in enumerate(argv[1:]):
        if word.startswith("-"):
            continue
        if os.path.isfile(root / word):
            names = [word] if _is_code(project, program, word, position == 0) else []
        else:
            names = _names_without_ending(program, word)
        for name in names:
            path = root / name
            if os.path.isfile(path) and (
                Path(os.path.normpath(path)).is_relative_to(root)
                or path.resolve().is_relative_to(root)
            ):
                found[name] = None
    return tuple(found)


def _is_code(project: Path, program: str, word: str, first: bool) -> bool:
    """Whether the file `word` names counts for `named_files`: source code, or what
    `program` is known to run. Not a database or a log, which changes on every run
    and would ask each time."""
    if word.lower().endswith(_SOURCE_ENDINGS):
        return True
    ending = Path(word).suffix.lower()
    return _runs_its_word(project, program, word) and (
        not ending or (first and ending != ".json")
    )


def _names_without_ending(program: str, word: str) -> list[str]:
    """The files `word` may stand for where it is not one itself: a file without its
    ending, a module (`main:app`, `-m app.main`), a `.js` compiled from another
    language, a package's `__init__.py`, and, for a program known to run files, a
    folder."""
    plain = word.rstrip("/")
    stems = dict.fromkeys(
        (plain, plain.removesuffix(".js"), plain.split(":")[0].replace(".", "/"))
    )
    names = [stem + ending for stem in stems if stem for ending in _SOURCE_ENDINGS]
    names += [f"{stem}/__init__.py" for stem in stems if stem]
    if _INTERPRETER.fullmatch(program) or program in _RUNS_BY_ENDING:
        inside = ("__main__.py", *(f"index{ending}" for ending in _JS_ENDINGS))
        names += [f"{stem}/{name}" for stem in stems if stem for name in inside]
    return names


def check_read_files(project: Path, argv: tuple[str, ...]) -> None:
    """Raise `LauncherRefused` for a file that changes what `argv` runs, beside its
    launcher, and that the gate cannot vouch for. One that is absent is fine."""
    for name in settings_files(argv):
        path = project / name
        if not is_there(path):
            continue
        content = bounded_regular_bytes(validate_launcher(project, path))
        if content is None:
            raise LauncherRefused(unreadable_launcher(path))
        # Never cut short in the question instead: a yes would then cover lines
        # nobody was shown (LWSM-1670).
        if not _is_hidden(path) and len(_shown_lines(content)) > MAX_SETTINGS_LINES:
            raise LauncherRefused(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1 is too long to show you before you say yes. Make it "
                        "shorter, or put the command in a file called start.sh and "
                        "use ./start.sh",
                    ),
                    path,
                )
            )
    for name in named_files(project, argv):
        path = project / name
        target = validate_launcher(project, path, most=MAX_NAMED_BYTES)
        if bounded_regular_bytes(target, most=MAX_NAMED_BYTES) is None:
            raise LauncherRefused(unreadable_launcher(path))


def is_there(path: Path) -> bool:
    """Whether `path` holds something the gate must check. A folder is not: a
    Python environment is often called `.env`, and no tool reads it as a file."""
    return os.path.lexists(path) and not os.path.isdir(path)


def hugo_config(project: Path) -> str | None:
    """The configuration file `hugo server` reads at the project root, if any.

    A `config.*` name counts only beside an `archetypes` directory, because many
    tools keep a `config.toml`. A symlink counts as present: `validate_launcher`
    refuses one that leaves the project, which it could not do for a file never
    named. `scanner` calls this too, so detection and the gate name one file.
    """
    archetypes = project / "archetypes"
    # The link test first: following one can lead to a dead mount.
    old_names = not os.path.islink(archetypes) and os.path.isdir(archetypes)
    for name in HUGO_CONFIG_FILES:
        if name.startswith("config.") and not old_names:
            continue
        if os.path.lexists(project / name):
            return name
    return None


class PhpServer(NamedTuple):
    """What `php -S HOST:PORT [-t DIR] [ROUTER]` serves."""

    host: str
    port: int
    # The folder it serves; `.`, the project's own, when the command has no `-t`.
    directory: str
    # The script run for every request, or None.
    router: str | None


_PHP_ADDRESS = re.compile(r"(localhost|127\.0\.0\.1|0\.0\.0\.0):([1-9][0-9]{0,4})")


def php_server(argv: tuple[str, ...]) -> PhpServer | None:
    """The plain PHP server `argv` starts, or None for any other command
    (LWSM-1628 § 4.1).

    That one form, because PHP's options run code of their own: `-d
    auto_prepend_file=x` does. A `:` in a name is refused because PHP reads
    `phar://x` as a stream, not as the file of that name the gate would check.
    """
    address = _PHP_ADDRESS.fullmatch(argv[2]) if len(argv) > 2 else None
    if argv[:2] != ("php", "-S") or address is None or int(address[2]) > 65535:
        return None
    directory, rest = ".", argv[3:]
    if len(rest) > 1 and rest[0] == "-t":
        directory, rest = rest[1], rest[2:]
    if len(rest) > 1:
        return None
    for name in (directory, *rest):
        if not name or name.startswith("-") or ":" in name:
            return None
    return PhpServer(address[1], int(address[2]), directory, rest[0] if rest else None)


def _php_file(project: Path, argv: tuple[str, ...]) -> str | None:
    """The file a plain PHP server runs: its router, else its folder's `index.php`.

    PHP takes both names from the folder it is started in, the project
    (`do_cli_server` in its `sapi/cli/php_cli_server.c`). A folder outside the
    project is itself what is named, so `validate_launcher` refuses it: an
    `index.php` there may link back inside, and a router says nothing of it.
    """
    server = php_server(argv)
    if server is None:
        return None
    root = project.resolve()
    if not (root / server.directory).resolve().is_relative_to(root):
        return server.directory
    return server.router or f"{server.directory}/index.php"


def _compose_file(project: Path, argv: tuple[str, ...]) -> str | None:
    """The main Compose file, for the one form of `docker compose up` this app
    runs: any other option could name files the gate never read."""
    files = compose.compose_files(project) if compose.is_compose_up(argv) else ()
    return files[0] if files else None


def _makefile(project: Path, argv: tuple[str, ...]) -> str | None:
    """The makefile `make` reads, or None where an option could name another."""
    if any(word.startswith("-") for word in argv):
        return None
    return next((name for name in MAKEFILES if os.path.lexists(project / name)), None)


class _PortArguments(NamedTuple):
    """How a server that ignores `PORT` is told its port (ADR-0002)."""

    # Appended to the command, with `{port}` replaced.
    template: tuple[str, ...]
    # The only arguments of the user's own the template may follow. One ending
    # in `=` stands for that option with any value attached.
    after: frozenset[str]


# A known command prefix, and where its file is: argv[i], a fixed name, or a
# function of the project and the command. Further arguments may follow the
# prefix, except where that function refuses them; they are part of the
# fingerprinted argv like every other argument. `go run .` and
# `bundle exec` build from many files, so each is bound to one fixed name whose
# change can alter what runs. It is not the only one: a `go.work` or a
# `.bundle/config` can redirect them too (LWSM-1023 § 4.1).
#
# Third, how the command takes a port, or None where only `PORT` is passed.
# ADR-0002's amendment names the source for each.
_SHAPES: tuple[
    tuple[
        tuple[str, ...],
        int | str | Callable[[Path, tuple[str, ...]], str | None],
        _PortArguments | None,
    ],
    ...,
] = (
    (
        ("python3", "manage.py", "runserver"),
        1,
        _PortArguments(
            ("{port}",),
            frozenset(
                {
                    "--noreload",
                    "--nothreading",
                    "--insecure",
                    "--ipv6",
                    "-6",
                    "--settings=",
                    "--pythonpath=",
                }
            ),
        ),
    ),
    (
        ("php", "artisan", "serve"),
        1,
        _PortArguments(("--port={port}",), frozenset({"--no-reload", "--tries="})),
    ),
    (
        ("bundle", "exec", "jekyll", "serve"),
        _FIXED_FILES["bundle"][0],
        _PortArguments(
            ("--port", "{port}"),
            frozenset(
                {
                    "--livereload",
                    "-l",
                    "--drafts",
                    "-D",
                    "--future",
                    "--unpublished",
                    "--incremental",
                    "-I",
                    "--force_polling",
                    "--open-url",
                    "-o",
                    "--config=",
                }
            ),
        ),
    ),
    (("go", "run", "."), _FIXED_FILES["go"][0], None),
    (
        ("dotnet", "run", "--project"),
        3,
        # `--urls` is read by the app, not by `dotnet run`, and outranks the
        # address `dotnet run` takes from `launchSettings.json`.
        _PortArguments(
            ("--", "--urls", "http://localhost:{port}"),
            frozenset({"--no-build", "--no-restore"}),
        ),
    ),
    (
        ("hugo", "server"),
        lambda project, _: hugo_config(project),
        _PortArguments(
            ("--port", "{port}"),
            frozenset(
                {
                    "--buildDrafts",
                    "-D",
                    "--buildFuture",
                    "-F",
                    "--buildExpired",
                    "-E",
                    "--disableFastRender",
                    "--navigateToChanged",
                    "-N",
                    "--noHTTPCache",
                    "--openBrowser",
                    "-O",
                    "--environment=",
                }
            ),
        ),
    ),
    # Its port is replaced and not added (`command_on_port`).
    (("php", "-S"), _php_file, None),
    # Takes `PORT`, which its files may use.
    (("docker", "compose", "up"), _compose_file, None),
    (("make",), _makefile, None),
)

# The `package.json` scripts that are one server whose command takes a port:
# the words a script must begin with, and the only options that may follow.
# `astro` alone prints its help, so it needs `dev`.
_VITE_OPTIONS = frozenset(
    {"--host", "--open", "--cors", "--strictPort", "--force", "--mode=", "--config="}
)
_NPM_SCRIPTS: tuple[tuple[tuple[str, ...], frozenset[str]], ...] = (
    (("astro", "dev"), frozenset({"--host", "--open", "--mode=", "--config="})),
    (("vite", "dev"), _VITE_OPTIONS),
    (("vite", "serve"), _VITE_OPTIONS),
    (("vite",), _VITE_OPTIONS),
)
# npm appends what follows `--` to the script's own command line.
_NPM_PORT_TEMPLATE = ("--", "--port", "{port}")

# A script in only these characters is one command to any shell: no operator,
# quote, variable, glob, comment or line break.
_PLAIN_SCRIPT = re.compile(r"[A-Za-z0-9 ./@:=_-]+")


def plain_words(script: str) -> tuple[str, ...] | None:
    """The words of a script that is one plain command, else None."""
    return tuple(script.split()) if _PLAIN_SCRIPT.fullmatch(script) else None


# The programs whose first word is the file they run. A list of these and not of
# the others: a tool left out of a list of the others, `yarn` or `flask` say,
# has the gate vouching for a project file called `dev` or `run` that has
# nothing to do with what executes (LWSM-1636).
_INTERPRETER = re.compile(
    r"(?:python|pypy|node|nodejs|ts-node|tsx|ruby|php|perl|lua|luajit|tclsh"
    r"|Rscript|julia|pwsh|sh|bash|dash|ash|ksh|mksh|zsh|fish)[0-9.]*"
)

# The other programs whose first word is certainly a file, and the endings it must
# have. A list of these and not of the others, for the same reason. `("",)` is any
# name: these take no command of their own.
_JS_ENDINGS = (".js", ".mjs", ".cjs", ".jsx", ".ts", ".mts", ".cts", ".tsx")
# Files that are programs whatever runs them (`named_files`).
_SOURCE_ENDINGS = (*_JS_ENDINGS, ".py", ".rb", ".php", ".pl", ".lua", ".sh", ".bash")
_RUNS_BY_ENDING: dict[str, tuple[str, ...]] = {
    # `dotnet` ignores the case of its ending.
    "dotnet": (".dll",),
    # https://bun.sh/docs/runtime § Resolution order
    "bun": (*_JS_ENDINGS, ".html"),
    "deno": _JS_ENDINGS,
    # Any other word is the name of a class: https://openjdk.org/jeps/330
    "java": (".java",),
    # https://github.com/remy/nodemon#usage
    "nodemon": ("",),
    # https://github.com/typicode/json-server#usage
    "json-server": ("",),
    # https://github.com/rack/rackup, `Rackup::Server`
    "rackup": ("",),
}

_NODE = re.compile(r"node(?:js)?[0-9.]*")
_NODE_ENDINGS = (".js", ".json", ".node")


def _runs_its_word(project: Path, program: str, word: str) -> bool:
    """Whether `<program> <word>` runs the file `word` names. An option is never
    that file, though one may bear its name (LWSM-1628), and neither is a folder,
    in which a program makes a search of its own."""
    if word.startswith("-") or os.path.basename(word) in ("", "."):
        return False
    if os.path.isdir(project / word):
        return False
    if _INTERPRETER.fullmatch(program):
        return True
    # `deno https://host/x.ts` fetches it, whatever a folder `https:` holds.
    if program not in _RUNS_BY_ENDING or ":" in word:
        return False
    name = word.lower() if program == "dotnet" else word
    return name.endswith(_RUNS_BY_ENDING[program])


def as_node_finds(project: Path, program: str, word: str) -> str:
    """`word`, or for `node` the file it loads for it: it drops a last `/`, and
    with no file of that exact name tries three endings. Its search of a folder is
    not followed. https://nodejs.org/api/modules.html, "File modules"."""
    if not _NODE.fullmatch(program):
        return word
    word = os.path.normpath(word)
    if not os.path.isfile(project / word):
        for ending in _NODE_ENDINGS:
            if os.path.isfile(project / (word + ending)):
                return word + ending
    return word


# The programs that remove `x/..` from a path's text, where the system goes up from
# where `x` leads: those of JavaScript, `rackup`, and some builds of `php`.
_GOES_UP_BY_TEXT = re.compile(
    r"(?:node|nodejs|ts-node|tsx|php)[0-9.]*|bun|deno|nodemon|json-server|rackup"
)


def refuse_two_readings(project: Path, argv: tuple[str, ...]) -> None:
    """Raise `LauncherRefused` where an argument with a `..` names one file to
    `argv`'s program and another, or none, to the system: the gate would check the
    one while the other runs (LWSM-1636)."""
    if not _GOES_UP_BY_TEXT.fullmatch(Path(argv[0]).name):
        return
    root = os.path.realpath(project)
    for word in argv[1:]:
        if ".." not in Path(word).parts:
            continue
        followed = os.path.join(root, word)
        as_text = os.path.normpath(followed)
        # With Node's endings for each: a doubt more is only a refusal.
        for ending in ("", *_NODE_ENDINGS):
            one, other = followed + ending, as_text + ending
            is_file = os.path.isfile(one)
            if is_file != os.path.isfile(other) or (
                is_file and not os.path.samefile(one, other)
            ):
                raise LauncherRefused(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core",
                            "`%1` can mean two different files, because this program "
                            "may ignore a link before `..`. Write the path without "
                            "`..`",
                        ),
                        word,
                    )
                )


def _shape_file(project: Path, argv: tuple[str, ...]) -> str | None:
    """The file the `_SHAPES` entry matching `argv` names, as written."""
    for prefix, where, _ in _SHAPES:
        if argv[: len(prefix)] != prefix:
            continue
        if isinstance(where, str):
            return where
        if isinstance(where, int):
            return argv[where] if len(argv) > where else None
        return where(project, argv)
    return None


def command_on_port(
    argv: tuple[str, ...], script: str | None, port: int
) -> tuple[str, ...]:
    """`argv` as run on a port the user chose: `php -S` with its own port
    replaced, any other command with `port_arguments` added.

    A plain PHP server takes its port only from its address, so ADR-0002's rule
    that a command keeps the port it names would leave it no way to be moved
    (LWSM-1628 § 4.1). `port_arguments`' rule holds here too: outside the
    fingerprint, and only the integer is new. The confirmation names that port
    where this changes the command (`LauncherUntrusted.port`).
    """
    server = php_server(argv)
    if server is None:
        return argv + port_arguments(argv, script, port)
    return (*argv[:2], f"{server.host}:{int(port)}", *argv[3:])


def port_arguments(
    argv: tuple[str, ...], script: str | None, port: int
) -> tuple[str, ...]:
    """What to append to `argv` so its server listens on `port`, or `()`.

    For the servers that ignore `PORT` (ADR-0002, LWSM-1629). `script` is the
    text of the script an `npm run` argv names, from the reading the trust gate
    fingerprinted; None for any other argv.

    **The result sits outside the confirmation's fingerprint**, so changing a
    port does not ask again. That is safe only while it is a fixed template
    plus one integer the caller has range-checked: `argv` and `script` decide
    whether a template applies and never reach what is returned. Keep this
    pure, reading no file and no environment.

    `()` wherever it is not certain: a command that already names a port or an
    address is the user's own, and an argument this table does not know may
    change what a further one means.
    """
    template: tuple[str, ...] = ()
    if is_npm_run(argv):
        words = None if script is None else plain_words(script)
        if words is None:
            return ()
        if any(
            words[: len(start)] == start and _all_known(words[len(start) :], options)
            for start, options in _NPM_SCRIPTS
        ):
            template = _NPM_PORT_TEMPLATE
    else:
        for prefix, where, takes in _SHAPES:
            if takes is None or argv[: len(prefix)] != prefix:
                continue
            given = argv[len(prefix) :]
            # The file the shape names may come after the prefix.
            if where == len(prefix):
                given = given[1:]
            if _all_known(given, takes.after):
                template = takes.template
    return tuple(part.format(port=int(port)) for part in template)


def _all_known(given: tuple[str, ...], options: frozenset[str]) -> bool:
    """Whether every argument is one of `options`, as `_PortArguments` reads
    them."""
    return all(
        argument.partition("=")[0] + "=" in options
        if "=" in argument
        else argument in options
        for argument in given
    )


def launcher_path(project: Path, argv: tuple[str, ...]) -> Path | None:
    """The file whose contents `argv` executes, if any — refused by the caller.

    Classification only. Whether that file is *acceptable* — inside the
    project, a regular file, not group-writable — is `validate_launcher`'s,
    and `start()` calls it on whatever this returns.

    Every shape `scanner.py` emits has one, except `npm run`, and `is_script_run`
    is the only shape accepted without one. `["./start.sh"]`
    names it directly. `["python3", "serve.py"]` and `["node", "serve.mjs"]` name
    it as the sole argument to a PATH-resolved interpreter — `execve` runs
    `/usr/bin/python3`, but the untrusted content is the script, and that is
    what a confirmation has to be bound to and what `validate_launcher`'s
    refusals have to cover. A framework's own serve command is listed in
    `_SHAPES` with the file it runs or reads (LWSM-1023).

    `["npm", "run", "dev"]` has none: what it executes is the `scripts.dev`
    *string* inside `package.json`, which is not a file. `launcher_fingerprint`
    covers that case separately.

    **An `argv[0]` containing no `/` is resolved against `PATH` by `execvp` and
    never against the working directory — POSIX decides this, not path
    arithmetic.** Building `<project>/npm` and letting the caller's `os.stat`
    fail on it refused every launcher but `./start.sh` outright, with a
    message blaming the user's project for a supervisor bug (LWSM-1132).
    """
    if not argv:
        return None
    if "/" in argv[0]:
        return _as_written(project, argv[0])
    named = _shape_file(project, argv)
    if named is not None:
        return _as_written(project, named)
    # The interpreter form: one PATH-resolved command, one file it opens.
    # `_npm_material` below is what covers `npm run`'s content.
    if len(argv) == 2:
        word = as_node_finds(project, *argv)
        if _runs_its_word(project, argv[0], word):
            return _as_written(project, word)
    return None


def unknown_shape(argv: tuple[str, ...]) -> str:
    """Why a command that names no file the gate can check is refused, and what
    to do instead."""
    command = " ".join(argv)
    if len(command) > 60:
        command = command[:57] + "..."
    return Message(
        QT_TRANSLATE_NOOP(
            "Core",
            "the app cannot check what `%1` runs. It can check a file of the "
            "project (./serve.sh, with any options), one file with no options after "
            "a program known to run it (python3 app.py), `npm start`, `npm run` and "
            "a script name "
            "(or pnpm, yarn, bun), `make` and a target with no options, and some "
            "frameworks' own commands. For anything else, put the command in a "
            "file called start.sh and use ./start.sh",
        ),
        command,
    )


def _as_written(project: Path, name: str) -> Path | None:
    """`name` joined to the project as written, or `None` when it names nothing
    or resolves to the project root.

    The path is returned UNRESOLVED, because `validate_launcher` has to walk the
    directories `execve` looks each written component up in, and a symlink on
    the way is invisible once resolved (LWSM-1352).

    **Escaping is deliberately NOT filtered here** — that is the whole of
    LWSM-1162. A symlink leaving the project is a launcher to REFUSE, not a
    launcher we do not have, and returning `None` for it made `launcher_path`
    give the same answer it gives `npm run dev`. So `validate_launcher` was
    never reached from `start()`, its "outside the project directory" refusal
    was unreachable, and the fingerprint fell through to the `\0nofile\0`
    marker — hashing argv alone, so rewriting the target could not re-arm the
    gate. Containment is `validate_launcher`'s decision, on the resolved target
    that `execve` will actually run; this function only says which file `argv`
    names.
    """
    try:
        project_resolved = Path(project).resolve()
        written = project_resolved / Path(name)
        resolved = written.resolve()
    except OSError:
        return None
    if resolved == project_resolved:
        return None
    return written


def validate_launcher(
    project: Path, launcher: Path, *, most: int | None = None
) -> Path:
    """Refuse the launchers ADR-0003 § Trust refuses outright; return the target.

    Two refusals, and they are about the resolved *target* because that is what
    `execve` runs: a symlink leaving the project, and a file any other local
    account can rewrite. A symlink that stays inside the project is fine — the
    ordinary `start.sh -> scripts/start.sh` arrangement — since refusing it
    would fire on the legitimate case, and a rule that does that gets disabled.

    A residual race is accepted here, deliberately (LWSM-1320, user decision
    2026-09-28). The launcher's name is resolved three times: the `stat` below,
    the open in `bounded_regular_bytes` that fingerprints it, and the kernel's at
    `Popen`. A file swapped between them is not the one that was checked
    (CWE-367). Closing it means executing the checked descriptor (`fexecve` or
    `/proc/self/fd/N`), which changes `$0` and `__file__` for every launcher
    and breaks `cd "$(dirname "$0")"` and sibling imports — the ordinary shape
    of a launcher. What the checks below leave is narrow: to win the window an
    account must be able to replace the file. They refuse it unless only we or
    root can, on the file and on every directory up to the project root
    (LWSM-1226, LWSM-1333), and either of us already controls the account. A
    swap made outside the window changes the bytes, and the fingerprint
    re-arms the trust gate.
    """
    project_resolved = Path(project).resolve()
    try:
        resolved = Path(launcher).resolve()
    except OSError as exc:
        raise LauncherRefused(
            Message(QT_TRANSLATE_NOOP("Core", "cannot resolve %1: %2"), launcher, exc)
        ) from exc

    if not resolved.is_relative_to(project_resolved):
        raise LauncherRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "%1 resolves to %2, outside the project directory"
                ),
                launcher,
                resolved,
            )
        )
    try:
        info = os.stat(resolved)
    except OSError as exc:
        raise LauncherRefused(_cannot_read(resolved, exc)) from exc

    if not stat.S_ISREG(info.st_mode):
        raise LauncherRefused(
            Message(QT_TRANSLATE_NOOP("Core", "%1 is not a regular file"), resolved)
        )
    # Size, because the fingerprint is a bounded read. Hashing the first
    # `MAX_LAUNCHER_BYTES` of a larger file leaves everything past the cap out
    # of the digest, so a change there never re-arms the gate ADR-0003 re-arms
    # on a content change. Refusing here rather than hashing a prefix is
    # `scanner.py`'s discipline, and `start()` reaches this before it
    # fingerprints anything (LWSM-1227).
    most = _most_bytes(resolved) if most is None else most
    if info.st_size > most:
        raise LauncherRefused(
            Message(
                counted(
                    "Core",
                    "%1 is larger than %2 bytes, so it "
                    "cannot be fingerprinted whole and a change past the cap would "
                    "not re-arm the trust gate",
                    None,
                    most,
                ),
                resolved,
                most,
            )
        )
    _refuse_rewritable(resolved, info)
    # And every DIRECTORY from the launcher's up to the project root, because
    # replacing a file needs write permission on its directory rather than on
    # the file, and replacing a directory needs it on that directory's parent.
    # The refusals above read the launcher's own inode, and unlink-and-create
    # defeats them outright — `0755` on the file is no protection in a
    # directory someone else can write (LWSM-1226), or that someone else owns,
    # whatever its mode says (LWSM-1333).
    #
    # The sticky bit exempts the mode check and it is the common case: `/tmp`
    # is `1777`, and with it set only the owner may unlink. It exempts nothing
    # from the ownership check, since the directory's owner is that owner.
    #
    # The walk stops at the project root. Directories above it are where the
    # user chose to keep the project, and not the project's to vouch for.
    checked: set[Path] = set()
    for directory in (resolved.parent, *resolved.parent.parents):
        _refuse_replaceable_directory(directory)
        checked.add(directory)
        if directory == project_resolved:
            break
    # And every directory resolution looks a WRITTEN component up in. A
    # symlink on the path as argv names it — `./bin/start.sh` with `bin` a
    # link — lives in a directory the walk above never visits, since that walk
    # starts from the resolved target. Swapping the link needs write on the
    # directory holding it, so that directory meets the same refusals
    # (LWSM-1352). Ancestors of the project root are skipped for the reason
    # above. A path written under the project as passed is rebased onto the
    # resolved root, so a symlink in the project's OWN location is not walked.
    written = Path(launcher)
    if written.is_relative_to(project):
        written = project_resolved / written.relative_to(project)
    for directory in _lookup_directories(project_resolved, written):
        if directory in checked:
            continue
        if directory != project_resolved and project_resolved.is_relative_to(directory):
            continue
        _refuse_replaceable_directory(directory)
        checked.add(directory)
    return resolved


def _refuse_rewritable(resolved: Path, info: os.stat_result) -> None:
    """Refuse a file another account can rewrite in place."""
    if info.st_mode & (stat.S_IWGRP | stat.S_IWOTH):
        raise LauncherRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1 is group- or other-writable: another account could "
                    "change what it says after you confirm it. To fix this, run: %2",
                ),
                resolved,
                f"chmod go-w {shlex.quote(str(resolved))}",
            )
        )
    # Ownership, which nothing checked. A file we do not own can be rewritten
    # by whoever does, whatever its mode says. Root is allowed: a root-owned
    # launcher in a directory we control is the ordinary shape of a
    # system-installed one (LWSM-1226).
    if info.st_uid not in (os.getuid(), 0):
        raise LauncherRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1 is owned by uid %2, who can rewrite it after it is confirmed",
                ),
                resolved,
                info.st_uid,
            )
        )


def _cannot_read(path: Path, exc: OSError) -> str:
    return Message(QT_TRANSLATE_NOOP("Core", "cannot read %1: %2"), path, exc)


# Linux's limit on symlinks followed in one resolution (`SYMLOOP_MAX`).
_MAX_SYMLINK_HOPS = 40


def _lookup_directories(project: Path, launcher: Path) -> list[Path]:
    """Every directory in which resolving `launcher` looks a name up.

    Resolved one component at a time, as the kernel does, so a symlink met on
    the way contributes the directories ITS target is looked up in too. A
    relative `launcher` and one under `project` start from `project`; any
    other absolute one from `/`.
    """
    try:
        parts = list(launcher.relative_to(project).parts)
        current = project
    except ValueError:
        parts = list(launcher.parts)
        current = Path("/")
    directories: list[Path] = []
    hops = 0
    while parts:
        part = parts.pop(0)
        if part == "/":
            current = Path("/")
            continue
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent
            continue
        if current not in directories:
            directories.append(current)
        candidate = current / part
        if candidate.is_symlink():
            hops += 1
            if hops > _MAX_SYMLINK_HOPS:
                raise LauncherRefused(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "%1: too many levels of symbolic links"
                        ),
                        launcher,
                    )
                )
            try:
                target = os.readlink(candidate)
            except OSError as exc:
                raise LauncherRefused(_cannot_read(candidate, exc)) from exc
            parts = list(Path(target).parts) + parts
        else:
            current = candidate
    return directories


# The names Python gives its own program: `python`, `python3.13`, `python3.13t`.
_PYTHON = re.compile(r"(?:python|pypy)[0-9.]*t?")


def environment_python(project: Path, written: Path) -> tuple[Path, bytes] | None:
    """For `written`, the `python` of a virtual environment inside the project that
    links to one installed outside it: the environment's settings file, and what
    else a confirmation of the interpreter binds to. None for any other file.

    `validate_launcher` refuses every link out of the project. This one is how
    `python -m venv` and `uv` make an environment, and the program at its end is
    installed like the `python3` on the `PATH` (LWSM-1641). Raises
    `LauncherRefused` where another account could replace that program.

    It binds to where the link leads. A program of the user's own, not the
    system's, binds to its size and time of change as well: a folder beside the
    project can hold one, and nothing else would tell a change to it.
    """
    root = project.resolve()
    target = written.resolve()
    settings = written.parent.parent / "pyvenv.cfg"
    if (
        target.is_relative_to(root)
        or written.parent.name != "bin"
        or not (_PYTHON.fullmatch(written.name) and _PYTHON.fullmatch(target.name))
        or not settings.is_file()
    ):
        return None
    try:
        info = os.stat(target)
    except OSError as exc:
        raise LauncherRefused(_cannot_read(target, exc)) from exc
    _refuse_rewritable(target, info)
    # Every folder a link on the way, or the program itself, is looked up in. The
    # project's own parents are skipped as `validate_launcher` skips them.
    for directory in _lookup_directories(root, written):
        if directory == root or not root.is_relative_to(directory):
            _refuse_replaceable_directory(directory)
    bound = os.fsencode(target)
    if info.st_uid != 0:
        bound += f"\0{info.st_size}\0{info.st_mtime_ns}".encode()
    return settings, bound


def _refuse_replaceable_directory(directory: Path) -> None:
    """Refuse a directory another account can use to replace what is in it."""
    try:
        info = os.stat(directory)
    except OSError as exc:
        raise LauncherRefused(_cannot_read(directory, exc)) from exc
    if info.st_uid not in (os.getuid(), 0):
        raise LauncherRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1 is owned by uid %2, who can replace "
                    "the launcher after it is confirmed",
                ),
                directory,
                info.st_uid,
            )
        )
    writable = info.st_mode & (stat.S_IWGRP | stat.S_IWOTH)
    if writable and not info.st_mode & stat.S_ISVTX:
        raise LauncherRefused(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "%1 is group- or other-writable without the sticky "
                    "bit: another account could replace a file in it after you confirm "
                    "it. To fix this, run: %2",
                ),
                directory,
                f"chmod go-w {shlex.quote(str(directory))}",
            )
        )


def checked_compose_files(project: Path) -> tuple[str, ...]:
    """The files the gate reads for a Compose project, main first, each held to
    `validate_launcher`'s refusals. Raises `LauncherRefused`, also where there is
    no main file: Compose would then search the parent folders."""
    names = compose.compose_files(project)
    if not names:
        raise LauncherRefused(compose.no_compose_file(project))
    if is_there(project / compose.ENV_FILE):
        names += (compose.ENV_FILE,)
    for name in names:
        if bounded_regular_bytes(validate_launcher(project, project / name)) is None:
            raise LauncherRefused(unreadable_launcher(project / name))
    return names


class CheckedLauncher(NamedTuple):
    """A command whose files the gate can vouch for."""

    # Resolved. None for a script run, which is what tells the question that no
    # file was named.
    launcher: Path | None
    # `launcher_confirmation`'s two halves.
    fingerprint: str
    shown: tuple[tuple[str, str], ...]


def checked_launcher(project: Path, argv: tuple[str, ...]) -> CheckedLauncher:
    """Every refusal of a command that no yes can lift, for any but a Compose one
    (`checked_compose_files`). `Supervisor.check_launcher` asks before a start, and
    the *Start command…* window before it accepts a command, so that OK never takes
    what every Start refuses (LWSM-1670). `project` is resolved.
    """
    # What a script runner reads beside the script changes what runs
    # (LWSM-1363), also for `bun app.ts`, whose file is the launcher,
    # and so does a file that a program written with a path is given
    # (LWSM-1664).
    check_read_files(project, argv)
    refuse_two_readings(project, argv)
    launcher = launcher_path(project, argv)
    if launcher is not None:
        launcher = validate_launcher(project, launcher)
        # Unreadable is refused, as for npm below: a file we may run
        # but not read fingerprinted as its argv alone, so one
        # confirmation outlived every later rewrite (LWSM-1509).
        if bounded_regular_bytes(launcher) is None:
            raise LauncherRefused(unreadable_launcher(launcher))
    elif is_script_run(argv):
        # The untrusted content of this shape is `package.json`, so it
        # meets the same refusals a launcher file does: rewritable by
        # another account, owned by one, or outside the project
        # (review-code 2026-10-01).
        validate_launcher(project, project / "package.json")
    else:
        # Neither a file we can check nor the one shape whose content
        # lives in `package.json`. `bash -x start.sh` and
        # `env node serve.mjs` reach `validate_launcher` nowhere, so
        # the containment, ownership and writability refusals never
        # run and the confirmation binds to argv alone — while the
        # script they name is as untrusted as one named directly.
        # Refusing beats guessing which argument is the file: that is
        # path arithmetic, which `launcher_path`'s docstring records
        # costing three launcher kinds once already (LWSM-1228).
        raise LauncherRefused(unknown_shape(argv))
    # One read for both, so what the dialog shows is exactly what the
    # confirmation binds to (LWSM-1604).
    fingerprint, shown = launcher_confirmation(project, argv)
    # Unreadable `npm` material is refused, never offered: as a
    # fingerprint it was a constant, so one confirmation covered
    # whatever the manifest said afterwards (LWSM-1364). Every reading
    # shows at least the named script, so empty means none.
    if launcher is None and not shown:
        raise LauncherRefused(no_script_reason(argv))
    return CheckedLauncher(launcher, fingerprint, shown)


def compose_fingerprint(project: Path, command: tuple[str, ...]) -> str:
    """The fingerprint of a Compose project: `command` as it is run, then the main
    file and the override file it names and `.env`, each marked where it is
    absent, so that adding one asks again (LWSM-1628 § 4.4)."""
    names = [command[at + 1] for at, word in enumerate(command) if word == "--file"]
    digest = hashlib.sha256()
    for argument in command:
        digest.update(argument.encode())
        digest.update(b"\0")
    digest.update(b"\0compose\0")
    for name in (names[0], names[1] if len(names) > 1 else None, compose.ENV_FILE):
        if name is None or not is_there(project / name):
            digest.update(framed(b"absent", b""))
            continue
        content = _resolved_bytes(project / name)
        # `check_launcher` refuses an unreadable one before it is confirmed.
        digest.update(
            framed(b"unreadable", b"") if content is None else framed(b"file", content)
        )
    return digest.hexdigest()


def framed(marker: bytes, content: bytes) -> bytes:
    """`content` under a marker, with its length: it may hold `\0` and a marker's
    text, and without the length one file could be written to read as two."""
    return b"\0" + marker + b"\0" + str(len(content)).encode() + b":" + content


def launcher_fingerprint(project: Path, argv: tuple[str, ...]) -> str:
    """What a confirmation is bound to: `launcher_confirmation`'s fingerprint."""
    return launcher_confirmation(project, argv)[0]


def launcher_confirmation(
    project: Path, argv: tuple[str, ...]
) -> tuple[str, tuple[tuple[str, str], ...]]:
    """The fingerprint a confirmation is bound to, and what its dialog shows.

    The fingerprint is the exact argv, plus the launcher's bytes. What is shown
    is `_npm_shown`'s pairs for `npm run <name>`, empty for any other shape or
    where the `npm` material could not be read. Both come from ONE read of
    `package.json` and `.npmrc`: from two, a file rewritten between them had
    the user confirm a script they were never shown (LWSM-1604).

    Both halves of the fingerprint are load-bearing. Content alone would let a
    confirmed `npm run dev` authorise `npm run deploy`, which reads the same
    file. Argv alone would let `./start.sh` be rewritten after confirmation,
    which is the re-arm ADR-0003 asks for and ADR-0005's merge already detects
    as *Changed*.
    """
    if compose.is_compose_up(argv) and compose.compose_files(project):
        return compose_fingerprint(project, compose.command(project, argv)), ()
    digest = hashlib.sha256()
    for argument in argv:
        digest.update(argument.encode("utf-8", "surrogateescape"))
        digest.update(b"\0")

    # An explicit marker per material kind rather than just skipping: without
    # one, a launcher that was deleted between two calls fingerprints
    # identically to `npm run dev`, which has no file at all — two different
    # situations reading as one. A third kind needs a third marker for the same
    # reason, so a script's bytes cannot collide with a manifest string.
    # Resolved here because `launcher_path` returns the path as written and
    # `bounded_regular_bytes` opens with `O_NOFOLLOW`, which would read a launcher
    # that is itself a symlink as missing (LWSM-1352).
    candidate = launcher_path(project, argv)
    try:
        target = candidate.resolve() if candidate is not None else None
    except OSError:
        target = None
    content = bounded_regular_bytes(target) if target is not None else None
    if content is not None:
        # `bun app.ts`: its settings may load a file of their own first. Before
        # the script, whose bytes have no length to end them.
        settings = _settings(project, argv)
        digest.update(_settings_material(settings))
        # Nothing for a command that names none, so an earlier yes to it holds.
        for name in named_files(project, argv):
            named = _resolved_bytes(project / name, most=MAX_NAMED_BYTES)
            # `check_read_files` refuses one it cannot read.
            digest.update(framed(b"named " + os.fsencode(name), named or b""))
        digest.update(b"\0content\0")
        digest.update(content)
        return digest.hexdigest(), _settings_shown(settings)

    parts = _npm_parts(project, argv)
    if parts is not None:
        digest.update(b"\0npm-script\0")
        digest.update(_npm_material(parts))
        return digest.hexdigest(), _npm_shown(parts)

    digest.update(b"\0nofile\0")
    return digest.hexdigest(), ()


class _Setting(NamedTuple):
    """One settings file, as read."""

    name: str
    # None where there is none, or where it cannot be read, which
    # `check_launcher` refuses.
    content: bytes | None
    # Named in the question, and what it holds is not shown.
    hidden: bool


_Settings = tuple[_Setting, ...]

# The most lines a settings file the question shows may have, blank ones aside: Qt
# takes seconds over half a million (LWSM-1636).
MAX_SETTINGS_LINES = 5000


def _settings(project: Path, argv: tuple[str, ...]) -> _Settings:
    return tuple(
        _Setting(
            name,
            _resolved_bytes(project / name) if is_there(project / name) else None,
            _is_hidden(project / name),
        )
        for name in settings_files(argv)
    )


def _is_hidden(path: Path) -> bool:
    """Whether `path` is an `.env` file, which may hold passwords, or one Yarn
    writes, which is long; or a link that leads to or through one."""
    for _ in range(_MAX_SYMLINK_HOPS):
        if path.name.startswith((".env", ".pnp")) or path.name.endswith(".env"):
            return True
        if not path.is_symlink():
            return False
        path = path.parent / os.readlink(path)
    return True


def _settings_material(settings: _Settings) -> bytes:
    material = b""
    for name, content, _ in settings:
        marker = name.removeprefix(".").encode()
        if content is None:
            material += framed(b"no-" + marker, b"")
        else:
            material += framed(marker, content)
    return material


def _settings_shown(settings: _Settings) -> tuple[tuple[str, str], ...]:
    """Every line of each settings file but the blank ones, as (label, text) pairs.
    A hidden file is named only."""
    shown: list[tuple[str, str]] = []
    for name, content, hidden in settings:
        if content is None:
            continue
        if hidden:
            shown.append(
                (
                    name,
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "(this file is used; what it holds is not shown)"
                        )
                    ),
                )
            )
            continue
        shown += [(name, line) for line in _shown_lines(content)]
    return tuple(shown)


def _shown_lines(content: bytes) -> list[str]:
    text = content.decode("utf-8", "replace")
    return [line for line in text.splitlines() if line.strip()]


_NpmParts = tuple[tuple[tuple[str, str | None], ...], _Settings]
"""`_npm_parts`' reading: the three scripts in run order, then for a tool other
than `npm` the manifest's word on which version of it runs; and the bytes of
each settings file."""

# Read by pnpm, and by Yarn's launcher, which may name an address to fetch.
_TOOL_KEYS = ("packageManager", "devEngines")


def _npm_material(parts: _NpmParts) -> bytes:
    """Everything an `npm run <name>` argv runs that lives in the project, or
    another tool's `run <name>` (`is_script_run`).

    That is three `scripts` strings, not one — npm runs `pre<name>` and
    `post<name>` around `<name>` — plus the project's `.npmrc`, whose
    `script-shell` and `node-options` change what any of them executes. A
    `git pull` adding any of these ran new code under the old confirmation
    (LWSM-1363). Each part is framed by a marker and its length, and an absent one
    contributes a marker too, so adding one changes the hash.

    `npm` is on the PATH and runs no file of ours, so `launcher_path` returns
    `None` for it — but the string it executes is untrusted content living in
    the project, and ADR-0003 § Trust re-arms the gate *"whenever the launcher
    command or its content hash changes"*. A compromised transitive
    dependency's `postinstall` can rewrite `scripts.dev`, which changes what
    runs; without this the confirmation carried straight over to whatever it
    was rewritten to say (LWSM-1140).

    Only the chosen script and its two hooks, never the whole manifest:
    re-arming on every dependency bump would fire the confirmation dialog during
    ordinary development, and `validate_launcher` already records what happens
    to a rule that does that.

    Both files are resolved before reading, for the reason `launcher_fingerprint`
    resolves a launcher: `bounded_regular_bytes` opens with `O_NOFOLLOW`, so a
    symlinked `package.json` read as missing and hashed as a constant
    (LWSM-1364). Containment of the resolved target is `start()`'s check.

    Strings are encoded with `surrogatepass`: a JSON `"\\ud800"` decodes to a
    lone surrogate, which `surrogateescape` raises on (LWSM-1367).

    A failed read is `_npm_parts`' `None`, and `start()` refuses an `npm run`
    shape that has none, so an unreadable script is never a state the user can
    confirm (LWSM-1364).
    """
    scripts, settings = parts
    material = b""
    for _, value in scripts:
        if value is None:
            material += framed(b"absent", b"")
        else:
            material += framed(b"script", value.encode("utf-8", "surrogatepass"))
    return material + _settings_material(settings)


def _npm_shown(parts: _NpmParts) -> tuple[tuple[str, str], ...]:
    """What the trust dialog shows for `npm run <name>`: each script npm will
    run, then each line of the project's `.npmrc`, as (label, text) pairs
    (LWSM-1365), from the same reading `_npm_material` hashes. Another tool's
    settings files likewise.
    """
    scripts, settings = parts
    shown = tuple((key, value) for key, value in scripts if value is not None)
    return shown + _settings_shown(settings)


def _npm_parts(project: Path, argv: tuple[str, ...]) -> _NpmParts | None:
    """The scripts in run order, each `None` where absent, and the bytes of each
    settings file, `None` where there is none. `None` overall when any of it
    cannot be read, or the named script itself is missing.
    """
    if not is_script_run(argv):
        return None
    raw = _resolved_bytes(project / "package.json")
    if raw is None:
        return None
    try:
        data = json.loads(raw)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None
    scripts = data.get("scripts") if isinstance(data, dict) else None
    if not isinstance(scripts, dict) or not isinstance(scripts.get(argv[2]), str):
        return None
    found: list[tuple[str, str | None]] = []
    for key in (f"pre{argv[2]}", argv[2], f"post{argv[2]}"):
        value = scripts.get(key)
        if value is not None and not isinstance(value, str):
            return None
        found.append((key, value))
    if argv[0] != "npm":
        for key in _TOOL_KEYS:
            value = data.get(key)
            if value is not None and not isinstance(value, str):
                value = json.dumps(value)
            found.append((key, value))
    settings = _settings(project, argv)
    if any(one.content is None and is_there(project / one.name) for one in settings):
        return None
    return tuple(found), settings


def _resolved_bytes(path: Path, *, most: int | None = None) -> bytes | None:
    """`bounded_regular_bytes` of `path` with any symlink resolved first."""
    try:
        return bounded_regular_bytes(path.resolve(), most=most)
    except OSError:
        return None


def bounded_regular_bytes(path: Path, *, most: int | None = None) -> bytes | None:
    """The content of one regular file, or `None` when it is unreadable, not a
    regular file or over the cap (`most`, else the file's own). Reads launchers,
    `package.json` and `.npmrc`.

    `O_NOFOLLOW` and `O_NONBLOCK` because a symlink here would be read straight
    through, and a FIFO planted at `start.sh` would block the fingerprint
    forever.

    **On the LAST path component only.** `scanner.py::_open_source` opens
    every component with `O_PATH|O_DIRECTORY|O_NOFOLLOW` (LWSM-1332); this does
    not, so a directory on the way could be swapped by whoever can write its
    parent. What covers that on the start path is `validate_launcher`, which
    refuses the launch unless only we or root can replace the launcher and
    every directory up to the project root — so only the user could make the
    swap (security pass, 2026-10-01; LWSM-1368).
    """
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW)
    except OSError:
        return None
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            return None
        # Read to EOF or one past the cap. A single `os.read` may return short,
        # which would hash a prefix as though it were the file
        # (known-issue-056, LWSM-1321).
        data = b""
        most = _most_bytes(path) if most is None else most
        while len(data) <= most:
            chunk = os.read(fd, most + 1 - len(data))
            if not chunk:
                break
            data += chunk
    except OSError:
        return None
    finally:
        os.close(fd)
    # One byte past the cap, so "at the cap" and "over it" are distinguishable.
    # Over it is a refusal, never a prefix: a truncated read hashed as though it
    # were the whole file is the defect `validate_launcher` also refuses
    # (LWSM-1227). An oversize file therefore reaches `launcher_fingerprint`'s
    # `nofile` marker, which it shares with a launcher that does not exist — no
    # loss, because nothing can start one, and a marker of its own would still
    # collide oversize with oversize.
    return None if len(data) > most else data
