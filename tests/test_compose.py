"""LWSM-1628 — Docker Compose: which files, what they run, what Docker is asked.

Contract: `docs/specs/LWSM-1628-compose-and-plain-php.md` §§ 4.2 to 4.8. No test
here runs docker: `fake_docker.FakeDocker` answers for it.
"""

from __future__ import annotations

import json
import logging
import subprocess
import sys
import time
from pathlib import Path

import psutil
import pytest

from core_translator import core_translated
from fake_docker import NO_DAEMON, NO_PERMISSION, FakeDocker, container
from lwsm import compose
from lwsm.compose import Completed, DockerError
from lwsm.configfile import display_text
from lwsm.message import shown, why


@pytest.fixture
def project(tmp_path: Path) -> Path:
    directory = tmp_path / "site"
    directory.mkdir()
    (directory / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    return directory


# --- § 4.2, § 4.4: the files and the command ----------------------------------


def test_the_first_name_of_each_kind_is_the_one_compose_reads(tmp_path: Path) -> None:
    """§ 4.2. `docker-compose.yml` comes before `.yaml`: Compose 5.8.1 was seen
    to read it so."""
    assert compose.compose_files(tmp_path) == ()
    for name in (*compose.COMPOSE_FILES, *compose.OVERRIDE_FILES):
        (tmp_path / name).touch()
    for main, override in zip(
        compose.COMPOSE_FILES, compose.OVERRIDE_FILES, strict=True
    ):
        assert compose.compose_files(tmp_path) == (main, override)
        (tmp_path / main).unlink()
        (tmp_path / override).unlink()
    assert compose.COMPOSE_FILES[2:] == ("docker-compose.yml", "docker-compose.yaml")

    # An override without a main file is nothing; a link counts as a file.
    (tmp_path / "compose.override.yml").touch()
    assert compose.compose_files(tmp_path) == ()
    (tmp_path / "compose.yaml").symlink_to("nowhere")
    assert compose.compose_files(tmp_path) == ("compose.yaml", "compose.override.yml")


def test_the_command_names_its_files(project: Path) -> None:
    """INV-5 of LWSM-1628: a `COMPOSE_FILE` line in `.env` cannot choose another
    file, because the command names them, and there is none without a main file.
    Nor can a `COMPOSE_REMOVE_ORPHANS` line make it remove a container: Compose
    lets the option win over it."""
    (project / ".env").write_text(
        "COMPOSE_FILE=other.yaml\nCOMPOSE_REMOVE_ORPHANS=true\n", encoding="utf-8"
    )
    typed = ("docker", "compose", "up")

    assert compose.command(project, typed) == (
        *("docker", "compose", "--file", "compose.yaml", "up", "--detach"),
        "--remove-orphans=false",
    )
    (project / "compose.override.yml").touch()
    assert compose.command(project, (*typed, "-d", "--build")) == (
        *("docker", "compose", "--file", "compose.yaml"),
        *("--file", "compose.override.yml", "up", "--detach"),
        *("--remove-orphans=false", "--build"),
    )
    (project / "compose.yaml").unlink()
    with pytest.raises(compose.NoComposeFile):
        compose.command(project, typed)


@pytest.mark.parametrize(
    ("words", "accepted"),
    [
        ("docker compose up", True),
        ("docker compose up -d", True),
        ("docker compose up --build --detach", True),
        ("docker compose -f other.yaml up", False),
        ("docker compose up web", False),
        ("docker compose up --file=other.yaml", False),
        ("docker compose down", False),
        ("docker-compose up", False),
    ],
)
def test_only_a_plain_up_is_a_compose_project(words: str, accepted: bool) -> None:
    assert compose.is_compose_up(tuple(words.split())) is accepted


# --- § 4.3: is it a web project? -----------------------------------------------


@pytest.mark.parametrize(
    ("image", "port", "backing"),
    [
        ("postgres", 6000, True),
        ("postgres:16-alpine", 6000, True),
        ("docker.io/bitnami/postgresql:16", 6000, True),
        ("registry.example.com:5000/x/Redis@sha256:00", 1234, True),
        ("mcr.microsoft.com/mssql/server:2022-latest", 9999, True),
        ("eclipse-mosquitto:2", 9001, True),
        ("quay.io/minio/minio", 9001, True),
        ("localstack/localstack", 4566, True),
        ("mcr.microsoft.com/azure-storage/azurite", 10000, True),
        ("crate", 4200, True),
        ("acme/store", 5432, True),
        (None, 3306, True),
        ("acme/server", 8080, False),
        ("acme/postgres-dashboard", 3000, False),
        ("registry.example.com:5000/site", 80, False),
        ("nginx", 80, False),
        (None, 0, False),
        ("postgres", 0, True),
    ],
)
def test_backing_services_are_known_by_image_or_by_port(
    image: str | None, port: int, backing: bool
) -> None:
    """INV-2 of LWSM-1628."""
    assert compose.is_backing(image, port) is backing


def services(text: str) -> compose.WebProject:
    return compose.web_project([("services:\n" + text).splitlines()])


@pytest.mark.parametrize(
    ("text", "port"),
    [
        ('  web:\n    ports:\n      - "8080:80"\n', 8080),
        ("  web:\n    ports:\n    - 127.0.0.1:8080:80/tcp # local\n", 8080),
        ('  web:\n    ports: ["8080:80", "8443:443"]\n', 8080),
        ("  web:\n    ports:\n      - target: 80\n        published: 8080\n", 8080),
        ('  "web":\n    ports:\n      - published: "8080"\n        target: 80\n', 8080),
        ("  web: &site # main\n    ports:\n      - 8080:80\n", 8080),
        ('  web:\n    ports:\n      - "80"\n', None),
        ('  web:\n    ports:\n      - "8000-8010:80"\n', None),
        ('  web:\n    ports:\n      - "${WEB_PORT:-8080}:80"\n', None),
        ('  web:\n    ports:\n      - "${WEB_PORT}:${INNER:-80}"\n', None),
        # The first fixed one, in file order, and never the database's.
        (
            "  db:\n    image: postgres\n    ports:\n      - 5432:5432\n"
            "  a:\n    ports:\n      - 80\n"
            "  b:\n    ports:\n      - 9001:80\n",
            9001,
        ),
        # Another list first, and a block between.
        (
            "  web:\n    build: .\n    environment:\n      - 9999:1\n"
            "    ports:\n      - 8080:80\n",
            8080,
        ),
    ],
)
def test_a_web_service_and_its_port(text: str, port: int | None) -> None:
    """§ 4.3, and INV-3 of LWSM-1628."""
    assert services(text) == compose.WebProject(True, port, False)


@pytest.mark.parametrize(
    ("text", "unclear"),
    [
        ("  web:\n    build: .\n", False),
        ("  web:\n    ports:\n      - 53:53/udp\n", False),
        (
            "  web:\n    ports:\n      - target: 53\n        published: 53\n"
            "        protocol: udp\n",
            False,
        ),
        ("  web:\n    image: &db postgres\n    ports:\n      - 6000:6000\n", False),
        ("  web:\n    extends: base\n    ports:\n      - 8080:80\n", True),
        ("  web:\n    <<: *base\n    ports:\n      - 8080:80\n", True),
        ("  web: {ports: ['8080:80']}\n", True),
        ("  web:\n    ports:\n      - {target: 80}\n", True),
        ("  web:\n    ports: *ports\n", True),
        ("  web:\n    ports:\n      *ports\n", True),
        ('  web:\n    ports:\n      ["8080:80"]\n', True),
        ("  web:\n    image: *db\n    ports:\n      - 6000:6000\n", True),
        ("  web:\n    ports: !reset []\n", True),
        ("  db:\n    image: postgres\ninclude:\n  - other.yaml\n", True),
    ],
)
def test_what_makes_no_web_service(text: str, unclear: bool) -> None:
    """§ 4.3. Text the reader cannot follow says so, for the skip's reason."""
    assert services(text) == compose.WebProject(False, None, unclear)


def test_what_keeps_a_web_service_out_is_named() -> None:
    """§ 4.3, for the skip's reason: a plain `up` does not start a service with a
    profile, and Docker names no port of one on the computer's own network. A
    database is no web service either way."""
    left_out = compose.WebProject(False, None, False)
    web = "  web:\n    build: .\n"
    ports = "    ports:\n      - 8080:80\n"
    profile, host = "    profiles: [debug]\n", '    network_mode: "host"\n'
    database = "  db:\n    image: postgres\n"

    assert services(web + profile + ports) == left_out._replace(profiled=True)
    assert services(web + host) == left_out._replace(on_host_network=True)
    assert services(web + "    network_mode: bridge\n") == left_out
    assert services(database + host) == left_out
    assert services(database + profile + "    ports:\n      - 5432:5432\n") == left_out


def test_the_override_file_adds_to_a_service() -> None:
    """§ 4.3: a service's image and ports are the union over both files."""
    main = "services:\n  web:\n    build: .\n  db:\n    image: postgres\n".splitlines()
    override = (
        "services:\n  db:\n    ports:\n      - 6000:6000\n"
        "  web:\n    ports:\n      - 8080:80\n"
    ).splitlines()

    assert compose.web_project([main]).found is False
    assert compose.web_project([main, override])[:3] == (True, 8080, False)


def test_a_hostile_compose_file_is_read_in_linear_time() -> None:
    """The scanner caps a line at 4096 characters and a file at 256 KB; the lines
    here fill both, in each place a value is read. Far under a second is linear,
    minutes is not. The last item is found, so the list was open all along."""
    listed = [
        "      - " + "'" * 4000 + "\n",
        "      - " + "8:" * 2000 + "\n",
        "      - " + "${" * 2000 + "\n",
        "      - target: " + "${" * 2000 + "\n",
        "        published: " + "${a}" * 1000 + "\n",
        " " * 4000 + "x\n",
    ]
    closing = ["    ports: [" + "${" * 2000 + "\n", "    " + "a: " * 1300 + "\n"]
    web = ["services:\n", "  web:\n", "    ports:\n"]

    began = time.process_time()
    found = compose.web_project([[*web, *listed * 10, "      - 8080:80\n"]])
    compose.web_project([[*web, *closing * 32]])

    assert time.process_time() - began < 2
    assert found.port == 8080


# --- § 4.5: what Docker says --------------------------------------------------


def test_a_reading_is_one_command_and_types_every_value(project: Path) -> None:
    docker = FakeDocker(
        container(project, 1, ports="0.0.0.0:80->8080/tcp, 9000/tcp, 53:53->53/udp"),
        container(project, 2, ports="[::]:3000-3002->4000-4002/tcp", state="paused"),
        container("relative/folder", 3),
        # No id Docker gives: it would go on a command line.
        ["--all", *container(project, 4)[1:]],
    )

    found = compose.read(docker)

    assert docker.asked == [compose.READ_COMMAND]
    assert [one.id[-1] for one in found] == ["1", "2", "3"]
    assert found[0].ports == ((80, 8080),)
    assert found[1].ports == ((3000, 4000), (3001, 4001), (3002, 4002))
    assert (found[1].up, found[1].folder) == (True, str(project))
    assert found[2].folder is None


def test_a_project_reached_through_a_link_is_found(project: Path) -> None:
    """§ 4.5: the label is resolved, since Compose writes the folder as typed."""
    link = project.with_name("link")
    link.symlink_to(project)

    found = compose.read(FakeDocker(container(link)))

    assert compose.own(found, compose.resolved_project(project)) == found


def test_a_linked_project_is_found_beside_dead_folders(
    project: Path, dead_mount
) -> None:
    """A stranger's folder on a dead share used up the time of the whole reading, so
    a project reached through a link lost its containers and read `stopped`.

    Dies on asking the containers' folders first, and on forgetting a project's."""
    link = project.with_name("link")
    link.symlink_to(project)
    dead = [container(f"{dead_mount.path}/{at}", at) for at in range(1, 4)]
    docker = FakeDocker(*dead, container(project, 8), container(link, 9))

    found = compose.read_own(docker, (Path(dead_mount.path) / "mine", link))

    assert [one.id[-1] for one in found[link]] == ["8", "9"]
    assert dead_mount.held == []


def test_a_wide_port_range_is_cut(project: Path) -> None:
    wide = ", ".join(["0.0.0.0:1-65535->1-65535/tcp"] * 3000)

    found = compose.read(FakeDocker(container(project, ports=wide)))

    assert len(found[0].ports) == compose.MAX_PORTS


def test_a_line_ends_only_at_a_newline(project: Path) -> None:
    """Docker's JSON leaves U+0085 and U+2028 as they are, and either may stand
    in a folder's name."""
    odd = project.with_name(f"a{chr(0x85)}b{chr(0x2028)}c")
    line = json.dumps(container(odd), ensure_ascii=False)

    found = compose.read(lambda *_a, **_k: Completed(0, line + "\n", ""))

    assert found[0].folder == str(odd)


def test_dead_folders_share_one_time_limit(project: Path, monkeypatch) -> None:
    """A folder on a dead share costs its wait once for a whole reading, and the
    projects read after it are still found."""
    waited: list[float] = []

    def resolve(folder: str, seconds: float = 2.0) -> None:
        waited.append(seconds)
        time.sleep(seconds)

    monkeypatch.setattr(compose.boundedpath, "RESOLVE_SECONDS", 0.05)
    monkeypatch.setattr(compose.boundedpath, "resolve", resolve)
    dead = [container(f"/dead/{at}", at) for at in range(1, 6)]
    docker = FakeDocker(*dead, container(project, 9))

    found = compose.read_own(docker, (project, project.parent / "other"))

    assert sum(waited) < 0.1
    assert [one.id[-1] for one in found[project]] == ["9"]
    assert found[project.parent / "other"] == ()


@pytest.mark.parametrize(
    "line",
    ["not json", "{}", '["a"]', "[1, 2, 3, 4, 5, 6, 7]", "[" * 100_000],
    ids=["text", "an object", "too short", "numbers", "deep"],
)
def test_an_answer_in_another_form_is_a_failure(line: str) -> None:
    """Never half a reading: a container left out would read as stopped."""
    with pytest.raises(DockerError, match="did not answer"):
        compose.read(lambda *_a, **_k: Completed(0, line + "\n", ""))


# --- § 4.7: Start's checks and Stop -------------------------------------------


def start(docker: FakeDocker, project: Path, *, podman: bool = False) -> None:
    compose.start_checks(docker, project, "Site", port=None, podman=podman)


def test_stop_names_only_its_own_containers(project: Path) -> None:
    """INV-7 of LWSM-1628."""
    docker = FakeDocker(
        container(project, 1),
        container(project, 2, oneoff=True),
        container(project.parent / "other", 3),
        container(project, 4, state="exited"),
        container(project, 5, state="restarting"),
    )

    compose.stop(docker, project, "Site")

    changing = [argv for argv in docker.asked if argv != compose.READ_COMMAND]
    assert changing == [("docker", "stop", f"{1:064x}", f"{5:064x}")]

    # Nothing left running: no command that changes anything.
    docker.asked.clear()
    compose.stop(docker, project, "Site")
    assert docker.asked == [compose.READ_COMMAND]


def test_a_docker_stop_is_in_the_log(project: Path, caplog) -> None:
    """design.md § Observability, as for a signal (LWSM-1635)."""
    docker = FakeDocker(container(project, 1), container(project, 2, state="exited"))
    with caplog.at_level("INFO", logger="lwsm.compose"):
        compose.stop(docker, project, "Site")
        compose.stop(docker, project, "Site")
    assert [one.getMessage() for one in caplog.records] == [
        "docker stop for Site: 000000000000"
    ]


def test_a_shared_project_name_refuses_start(project: Path) -> None:
    """INV-8 of LWSM-1628. The other folder's container is stopped, which is
    when nothing else would show that `up` replaces it."""
    other = project.parent / "elsewhere" / "site"
    docker = FakeDocker(container(other, state="exited"))

    with pytest.raises(DockerError) as refused:
        start(docker, project)

    assert str(other) in str(refused.value)
    # Its own, or another name, is no reason.
    docker.containers = [
        container(project, state="exited"),
        container(other, 2, project="shop"),
    ]
    start(docker, project)


def test_start_reads_the_containers_last(project: Path) -> None:
    """§ 4.7: `config` may take 30 seconds, and another folder's container made
    meanwhile is one `up` would replace."""
    docker = FakeDocker()

    start(docker, project)

    assert [compose.READ_COMMAND, "config" in docker.asked[-2]] == [
        docker.asked[-1],
        True,
    ]


@pytest.mark.parametrize(
    ("verb", "failure", "message", "at_stop"),
    [
        (
            "version",
            FileNotFoundError(2, "No such file or directory", "docker"),
            "Site runs in Docker, and Docker is not installed. Install Docker and "
            "its Compose plugin, then press Start again.",
            False,
        ),
        (
            "version",
            "docker: unknown command: docker compose\n",
            "Docker is installed, but its Compose plugin is not. Install the "
            "plugin; most systems call it docker-compose-plugin, "
            "docker-compose-v2 or docker-compose.",
            False,
        ),
        (
            "ps",
            NO_PERMISSION,
            "Your account may not use Docker. An administrator can add it to the "
            '"docker" group; log out and in afterwards. Anyone in that group has '
            "full control of this computer.",
            True,
        ),
        ("ps", NO_DAEMON, "Docker is not running. Start it, then try again.", True),
        (
            "ps",
            "Cannot connect to the Docker daemon at tcp://localhost:2375.",
            "Docker is not running. Start it, then try again.",
            True,
        ),
        (
            "ps",
            "\none\x1btwo\nthree\n",
            f"Docker did not answer: one{chr(0xFFFD)}two",
            True,
        ),
        ("ps", "", "Docker did not answer", True),
        (
            "ps",
            subprocess.TimeoutExpired("docker", 5),
            "Docker did not answer within 5 seconds",
            True,
        ),
    ],
)
def test_each_docker_problem_has_its_message(
    project: Path, verb: str, failure: Exception | str, message: str, at_stop: bool
) -> None:
    """INV-12 of LWSM-1628."""
    docker = FakeDocker()
    docker.fails[verb] = failure

    with pytest.raises(DockerError) as at_start:
        start(docker, project)
    assert str(at_start.value) == message
    if at_stop:
        with pytest.raises(DockerError) as stopping:
            compose.stop(docker, project, "Site")
        assert str(stopping.value) == message


def test_podman_is_named_only_where_docker_is_missing(project: Path) -> None:
    docker = FakeDocker()
    docker.fails["version"] = FileNotFoundError()
    with pytest.raises(DockerError, match="cannot use Podman instead"):
        start(docker, project, podman=True)


def test_what_config_says_is_never_repeated(project: Path, caplog) -> None:
    """Its answer and its error hold values from `.env`: in no message, and in no
    line of the log."""
    fails, answers = FakeDocker(), FakeDocker()
    fails.fails["config"] = 'invalid value "hunter2" for ports'
    answers.project_name = "hunter2 is no project name"

    for docker in (fails, answers):
        with (
            caplog.at_level(logging.DEBUG),
            pytest.raises(DockerError, match="docker compose config") as refused,
        ):
            start(docker, project)
        assert "hunter2" not in str(refused.value) + caplog.text


def test_a_stop_that_takes_too_long_is_still_stopping(project: Path) -> None:
    docker = FakeDocker(container(project))
    docker.fails["stop"] = subprocess.TimeoutExpired("docker", 60)
    with pytest.raises(DockerError, match="Site is still stopping"):
        compose.stop(docker, project, "Site")


@pytest.mark.parametrize(
    "text",
    [
        '  web:\n    image: !override postgres:16\n    ports:\n      - "9999:9998"\n',
        '  web:\n    image: !reset null\n    ports:\n      - "9999:9998"\n',
        "  web:\n    ports:\n      - target: 80\n        <<: *p\n",
        "  web:\n    ports:\n      - published: 8080\n        <<: *p\n"
        "        target: 80\n",
    ],
    ids=["tagged image", "reset image", "merge after", "merge between"],
)
def test_a_tag_or_a_merge_the_reader_cannot_follow_is_unclear(text: str) -> None:
    """LWSM-1640 (review 10.3, 10.4): a tagged database read as a web service, and
    the folder with a merged port was left out with no reason."""
    found = services(text)

    assert not found.found
    assert found.unclear


def test_docker_s_reading_of_the_files_is_in_the_app_log(project: Path, caplog) -> None:
    """LWSM-1640 (review 10.2)."""
    caplog.set_level(logging.INFO, logger="lwsm")
    start(FakeDocker(), project)

    assert "docker compose config for Site" in caplog.text


@pytest.mark.integration
def test_a_command_that_closes_its_output_and_stays_names_the_whole_limit() -> None:
    """LWSM-1640 (review 10.5): the user was told what was left of the limit, as in
    "did not answer within 0.0312 seconds"."""
    with pytest.raises(subprocess.TimeoutExpired) as late:
        run_python(
            "import os, time; os.close(1); os.close(2); time.sleep(60)", timeout=0.75
        )

    assert late.value.timeout == 0.75


def test_the_log_command_takes_no_option_for_a_name() -> None:
    assert compose.log_command("site", 9) == (
        *("docker", "compose", "--project-name", "site", "logs"),
        *("--follow", "--tail", "9"),
    )
    for name in ("", "--help", "Site", "a b", "a\n"):
        assert compose.log_command(name, 9) is None


# --- running one command --------------------------------------------------------


def run_python(code: str, timeout: float = 30) -> Completed:
    return compose.capture(
        (sys.executable, "-c", code), env={}, timeout=timeout, cwd=Path("/")
    )


@pytest.mark.integration
def test_a_command_is_read_to_its_end_and_never_past_its_limits() -> None:
    done = run_python(
        "import sys; print('out'); print('err', file=sys.stderr); exit(3)"
    )
    assert done == (3, "out\n", "err\n")

    with pytest.raises(OSError, match="too large"):
        run_python("while True: print('x' * 1000)")


@pytest.mark.integration
def test_a_command_past_its_time_is_ended_with_its_children(tmp_path: Path) -> None:
    """The child holds both pipes, as the Compose plugin does, and would outlive
    a kill of the leader alone."""
    pid_file = tmp_path / "pid"
    child = (
        "import os, time; "
        f"open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(60)"
    )
    with pytest.raises(subprocess.TimeoutExpired):
        run_python(
            "import subprocess, sys; "
            f"subprocess.run([sys.executable, '-c', {child!r}])",
            timeout=3,
        )

    pid = int(pid_file.read_text(encoding="utf-8"))
    deadline = time.monotonic() + 20
    while psutil.pid_exists(pid) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not psutil.pid_exists(pid)


@pytest.mark.parametrize(
    "error",
    [
        "Error response from daemon: cannot stop container: 0a1b: permission denied",
        "Error response from daemon: cannot connect to the shim: permission denied",
        "WARNING: Error loading config file: open /x/config.json: permission denied",
    ],
)
def test_one_container_that_may_not_be_stopped_is_not_about_the_account(
    project: Path, error: str
) -> None:
    """LWSM-1638. The reading before it worked, so the account can use Docker,
    and joining its group would hand over the computer for nothing."""
    docker = FakeDocker(container(project))
    docker.fails["stop"] = error + "\n"

    with pytest.raises(DockerError) as refused:
        compose.stop(docker, project, "Site")

    assert str(refused.value) == f"Docker did not answer: {error}"


# --- LWSM-1478: what the window can say in the user's language -----------------


def _refusal(docker: FakeDocker, project: Path, *, podman: bool = False) -> DockerError:
    with pytest.raises(DockerError) as refused:
        start(docker, project, podman=podman)
    return refused.value


@pytest.mark.gui
@pytest.mark.parametrize(
    ("verb", "failure", "said"),
    [
        ("version", FileNotFoundError(), "Site runs in Docker, and Docker is not"),
        ("version", "no", "Docker is installed, but its Compose plugin is not."),
        ("ps", NO_DAEMON, "Docker is not running. Start it, then try again."),
        ("ps", NO_PERMISSION, "Your account may not use Docker."),
        ("ps", "", "Docker did not answer"),
        ("ps", FileNotFoundError(), "Docker did not answer: it is not installed"),
        (
            "ps",
            subprocess.TimeoutExpired("docker", 5),
            "Docker did not answer within 5 seconds",
        ),
        ("config", "no", "Docker Compose cannot read Site's files."),
        (
            "config",
            subprocess.TimeoutExpired("docker", 30),
            "Docker Compose did not finish reading Site's files within 30 seconds",
        ),
        # Docker's own words, cleaned, inside a sentence of ours.
        (
            "ps",
            "bad\x9bword\n",
            "Docker did not answer: bad\N{REPLACEMENT CHARACTER}word",
        ),
        (
            "ps",
            OSError(5, "bad\x9bword"),
            "Docker did not answer: [Errno 5] bad\N{REPLACEMENT CHARACTER}word",
        ),
    ],
)
def test_a_docker_refusal_is_told_in_the_users_language(
    qapp, project: Path, verb, failure, said
) -> None:
    docker = FakeDocker()
    docker.fails[verb] = failure
    refusal = _refusal(docker, project)

    assert str(refusal).startswith(said)
    with core_translated():
        assert shown(why(refusal)) == f"<{refusal}>"


@pytest.mark.gui
def test_the_podman_sentence_is_one_whole_sentence(qapp, project: Path) -> None:
    docker = FakeDocker()
    docker.fails["version"] = FileNotFoundError()
    refusal = _refusal(docker, project, podman=True)

    assert str(refusal) == (
        "Site runs in Docker, and Docker is not installed. Install Docker and its "
        "Compose plugin, then press Start again. This version cannot use Podman "
        "instead."
    )
    with core_translated():
        assert shown(why(refusal)) == f"<{refusal}>"


@pytest.mark.gui
def test_a_folder_nobody_can_name_is_translated_inside_the_refusal(
    qapp, project: Path
) -> None:
    refusal = _refusal(FakeDocker(container("not a path")), project)

    assert "called site from another folder, and starting" in str(refusal)
    assert "COMPOSE_PROJECT_NAME" in str(refusal), "it outranks a name: line"
    with core_translated():
        said = shown(why(refusal))
    assert said.startswith("<Site was not started")
    assert said.count("<") == 1, "one sentence, which a translator can word whole"


@pytest.mark.gui
def test_a_missing_file_is_translated_and_its_folder_cleaned(
    qapp, tmp_path: Path
) -> None:
    """The bound is on the folder, so the sentence round it stays whole."""
    folder = tmp_path / ("a\x9bb" + "c" * 200)
    folder.mkdir()
    refusal = _refusal(FakeDocker(), folder)

    cleaned = display_text(str(folder))
    assert len(cleaned) < len(str(folder)) and "\x9b" not in cleaned
    assert str(refusal) == (
        f"{cleaned} holds no Compose file "
        "(compose.yaml, compose.yml, docker-compose.yml, docker-compose.yaml)"
    )
    with core_translated():
        assert shown(why(refusal)) == f"<{refusal}>"


@pytest.mark.gui
def test_a_late_docker_stop_is_told_in_the_users_language(qapp, project: Path) -> None:
    docker = FakeDocker(container(project))
    docker.fails["stop"] = subprocess.TimeoutExpired("docker", 60)
    with pytest.raises(DockerError) as late:
        compose.stop(docker, project, "Site")

    said = "Site is still stopping: Docker had not finished after 60 seconds"
    assert str(late.value) == said
    with core_translated():
        assert shown(why(late.value)) == f"<{said}>"


@pytest.mark.gui
@pytest.mark.integration
def test_an_answer_too_large_is_translated_inside_the_refusal(qapp) -> None:
    def endless(_argv, *, timeout: float, **_kwargs: object) -> Completed:
        return run_python("while True: print('x' * 1000)", timeout)

    with pytest.raises(DockerError) as refused:
        compose.read(endless)

    assert (
        str(refused.value) == "Docker did not answer: its answer is too large to read"
    )
    with core_translated():
        assert shown(why(refused.value)) == (
            "<Docker did not answer: <its answer is too large to read>>"
        )
