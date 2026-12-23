"""Docker Compose: a project's files, what they run, and what Docker is asked.

Core module — of Qt, only `message.py`'s marker
(`docs/standards/coding-overrides.md § O1`). Contract:
`docs/specs/LWSM-1628-compose-and-plain-php.md` §§ 4.2 to 4.8.

Everything that asks Docker takes an injected `run` (`Run`), so no test needs
Docker. The only commands here that change anything are `up`, which `command`
builds and `supervisor.py` runs, and `docker stop` in `stop`. Nothing is removed.

What Docker prints and what the project's files hold are text from somebody
else: parsed, type-checked and capped, and cleaned by `display_text` before anyone
sees it. `docker compose config` prints the values in `.env`, so neither its answer
nor its error is ever shown or logged.
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import selectors
import signal
import subprocess
import time
from collections.abc import Collection, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import NamedTuple, Protocol

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import boundedpath
from lwsm.applog import get_logger
from lwsm.configfile import display_message, display_text
from lwsm.message import Message, counted, why

log = get_logger(__name__)

# --------------------------------------------------------------------------
# The files and the command (§§ 4.2, 4.4)
# --------------------------------------------------------------------------

# In Compose's own order; the first that exists in each tuple is used. Source,
# 2026-12-22: https://github.com/compose-spec/compose-go/blob/main/cli/options.go
COMPOSE_FILES = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    "docker-compose.yaml",
)
OVERRIDE_FILES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)
# Compose reads it too: its values are put in the files above.
ENV_FILE = ".env"

# Given to every `up`: a `COMPOSE_REMOVE_ORPHANS=true` line in `.env` would make it
# remove containers that another Compose file in the folder made, and the option
# wins over the line. No other variable makes `up` remove or replace more. Source,
# 2026-12-22: https://github.com/docker/compose/blob/v5.8.1/cmd/compose/compose.go
_KEEP_ORPHANS = "--remove-orphans=false"

# What a scan records, and the start of every command this app takes as Compose.
UP = ("docker", "compose", "up", "--detach")
_UP_PREFIX = UP[:3]
_DETACH = frozenset({"-d", "--detach"})
_BUILD = "--build"


class NoComposeFile(Exception):
    """The project's folder holds none of `COMPOSE_FILES`."""


def compose_files(project: Path) -> tuple[str, ...]:
    """() when there is no main file, else (main,) or (main, override).

    A symlink counts as existing, so the trust gate can refuse it.
    """

    def first(names: tuple[str, ...]) -> tuple[str, ...]:
        return next(((n,) for n in names if os.path.lexists(project / n)), ())

    main = first(COMPOSE_FILES)
    return main + first(OVERRIDE_FILES) if main else ()


def is_compose_up(argv: tuple[str, ...]) -> bool:
    """Whether `argv` is the one command a Compose project may have: `docker
    compose up`, with only `-d`, `--detach` or `--build` after it."""
    return argv[:3] == _UP_PREFIX and all(
        word in _DETACH or word == _BUILD for word in argv[3:]
    )


def command(project: Path, argv: tuple[str, ...]) -> tuple[str, ...]:
    """`argv`, a `docker compose up`, as it is run: with its files named.

    Without `--file`, a `COMPOSE_FILE` line in `.env` makes Compose read files the
    trust gate never saw, and a missing file makes it search the parent folders.
    Raises `NoComposeFile`.
    """
    return command_on(_files_or_raise(project), argv)


def command_on(files: tuple[str, ...], argv: tuple[str, ...]) -> tuple[str, ...]:
    """`command` for files already looked up, so that a caller which checks them
    runs the ones it checked."""
    build = (_BUILD,) if _BUILD in argv[3:] else ()
    return (*_with_files(files), "up", "--detach", _KEEP_ORPHANS, *build)


def no_compose_file(project: Path) -> str:
    """What is said of a folder that holds none of `COMPOSE_FILES`."""
    return Message(
        QT_TRANSLATE_NOOP("Core", "%1 holds no Compose file (%2)"),
        project,
        ", ".join(COMPOSE_FILES),
    )


def _files_or_raise(project: Path) -> tuple[str, ...]:
    names = compose_files(project)
    if not names:
        raise NoComposeFile(no_compose_file(project))
    return names


def _with_files(files: tuple[str, ...]) -> tuple[str, ...]:
    named = (word for name in files for word in ("--file", name))
    return ("docker", "compose", *named)


# --------------------------------------------------------------------------
# Is it a web project? (§ 4.3)
# --------------------------------------------------------------------------

# Images that serve other programs and not a browser: databases, caches, queues,
# search engines, storage and cloud stand-ins, log collectors, mail catchers and
# database admin pages. The image's last path part, so `bitnami/postgresql` and
# `ghcr.io/x/redis` are found too. Checked against Docker Hub's official images,
# 2026-12-22: https://github.com/docker-library/official-images/tree/master/library
BACKING_IMAGES = frozenset(
    """
    postgres postgresql postgresql-repmgr postgis pgvector timescaledb
    timescaledb-ha pgbouncer pgpool cockroach yugabyte
    mysql mysql-server mariadb mariadb-galera percona percona-server proxysql
    mssql oracle-xe oracle-free
    mongo mongodb mongodb-community-server mongodb-atlas-local couchdb couchbase
    cassandra scylla neo4j arangodb orientdb rethinkdb dynamodb-local firebird
    crate cratedb aerospike aerospike-server
    influxdb clickhouse clickhouse-server questdb victoria-metrics
    redis redis-stack redis-stack-server redis-cluster redis-sentinel valkey
    keydb dragonfly memcached etcd consul zookeeper cp-zookeeper
    rabbitmq kafka cp-kafka cp-server cp-schema-registry redpanda nats activemq
    activemq-artemis activemq-classic mosquitto eclipse-mosquitto emqx pulsar beanstalkd
    gearmand elasticmq
    elasticsearch opensearch solr meilisearch typesense qdrant weaviate chroma
    milvus sonic manticore
    minio azurite localstack localstack-pro
    logstash fluentd fluent-bit telegraf kapacitor
    mailhog mailpit maildev mailcatcher inbucket smtp4dev greenmail
    adminer phpmyadmin pgadmin4 pgadmin mongo-express redis-commander redisinsight
    phpredisadmin dbgate cloudbeaver kafka-ui akhq kafdrop
    """.split()
)
# Microsoft names SQL Server's image `server`, as many a web program's is.
_SQL_SERVER = re.compile(r"(?:^|/)mssql/server(?:[:@]|$)")

# The standard container ports of the same programs. A port web servers use too
# (8080, 8123, 9000) is left out: a hidden web project is worse than a listed queue.
BACKING_PORTS = frozenset(
    {
        1025,  # mail catchers
        1433,  # SQL Server
        1521,  # Oracle
        1883,  # MQTT
        2181,  # ZooKeeper
        2379,  # etcd
        3306,  # MySQL, MariaDB
        4222,  # NATS
        5432,  # PostgreSQL
        5433,  # YugabyteDB
        5672,  # AMQP
        5984,  # CouchDB
        6379,  # Redis
        6432,  # PgBouncer
        7687,  # Neo4j
        8025,  # MailHog and Mailpit pages
        9042,  # Cassandra
        9092,  # Kafka
        9200,  # Elasticsearch
        9300,
        11211,  # memcached
        11300,  # beanstalkd
        15672,  # RabbitMQ's page
        26257,  # CockroachDB
        26379,  # Redis Sentinel
        27017,  # MongoDB
        33060,  # MySQL X
        61616,  # ActiveMQ
    }
)

_MAX_PORT = 65535


def is_backing_image(image: str | None) -> bool:
    """Whether `image`'s last path part, without tag or digest, is known to serve
    other programs."""
    if image is None:
        return False
    if _SQL_SERVER.search(image):
        return True
    name = image.rpartition("/")[2].partition("@")[0].partition(":")[0].lower()
    return name in BACKING_IMAGES


def is_backing(image: str | None, container_port: int) -> bool:
    """Whether a published port serves other programs and not a browser.

    `container_port` is 0 where a file gives a variable for it: then the image
    alone decides.
    """
    return is_backing_image(image) or container_port in BACKING_PORTS


@dataclass
class _Service:
    """One service, as the text of the files gives it."""

    image: str | None = None
    # (host port or None, container port or 0), in file order.
    ports: list[tuple[int | None, int]] = field(default_factory=list)
    has_profiles: bool = False
    on_host_network: bool = False
    # Holds something the reader does not follow, so nothing is said of it.
    unclear: bool = False
    # That something may be, or may add, its published ports.
    ports_unclear: bool = False


@dataclass
class _Reading:
    """What the files read so far say, one file after the other."""

    services: dict[str, _Service] = field(default_factory=dict)
    # A top-level key adds services the reader cannot see.
    unclear: bool = False
    # The text gives ports the reader puts in no service: under an `x-` key a
    # service may merge in, in an old file with no `services:`, or in a file
    # this one includes.
    stray_ports: bool = False


class WebProject(NamedTuple):
    """What the Compose files say to launcher rule 13."""

    found: bool
    # The first fixed host port of the web services.
    port: int | None
    # Why it may have missed a web service, where it may: text it does not follow,
    # a service with `profiles`, or one that publishes nothing because it is on
    # the computer's own network.
    unclear: bool
    profiled: bool = False
    on_host_network: bool = False


def web_project(files: Iterable[Sequence[str]]) -> WebProject:
    """Read the files' lines, main first, and look for a web service (§ 4.3).

    No YAML parser: this asks three questions of a file, and what it cannot
    follow makes no web service. Every step is linear in the text.
    """
    read = _Reading()
    for lines in files:
        _read_services(lines, read)
    unclear = read.unclear
    found = profiled = on_host_network = False
    port: int | None = None
    for service in read.services.values():
        unclear = unclear or service.unclear
        if service.unclear:
            continue
        web = _web_ports(service)
        if service.has_profiles:
            profiled = profiled or bool(web)
        elif web:
            found = True
            port = next((host for host in [port, *web] if host is not None), None)
        elif service.on_host_network and not is_backing_image(service.image):
            on_host_network = True
    return WebProject(found, port, unclear, profiled, on_host_network)


class HostPorts(NamedTuple):
    """What a Compose file says to a project that another launcher rule found."""

    ports: tuple[int, ...]
    # None was read, and the text may give one the reader does not follow.
    unclear: bool


def web_host_ports(lines: Sequence[str]) -> HostPorts:
    """Every fixed host port of the web services in one file, read as
    `web_project` reads.

    A service with `profiles` counts where no web service is without: the
    project's own script may name the profile. One holding text the reader does
    not follow counts too, by the ports it writes out.
    """
    read = _Reading()
    _read_services(lines, read)
    services = read.services.values()
    web = [service for service in services if _web_ports(service)]
    always = [service for service in web if not service.has_profiles]
    ports = tuple(
        host
        for service in always or web
        for host in _web_ports(service)
        if host is not None
    )
    unclear = read.stray_ports or any(
        service.ports_unclear and not is_backing_image(service.image)
        for service in services
    )
    return HostPorts(ports, unclear and not ports)


def _web_ports(service: _Service) -> list[int | None]:
    """The host ports `service` publishes, but for those of a database or queue."""
    return [
        host
        for host, container in service.ports
        if not is_backing(service.image, container)
    ]


def _read_services(lines: Sequence[str], read: _Reading) -> None:
    """Add one file's services to `read`, and what it could not place."""
    inside = False  # under the top-level `services:`
    service_indent: int | None = None
    property_indent: int | None = None
    current: _Service | None = None
    ports: _PortList | None = None
    for line in lines:
        text = _without_comment(line).rstrip()
        body = text.lstrip(" ")
        if not body:
            continue
        indent = len(text) - len(body)
        if indent == 0:
            if body.startswith(("---", "...", "- ")):
                continue
            key, value = _key_value(body)
            inside = key == "services"
            one_line = inside and not _opens(value)
            read.unclear = read.unclear or key == "include" or one_line
            if key == "include" or not inside or one_line:
                read.stray_ports |= key == "include" or _names_ports(value)
            service_indent = property_indent = current = ports = None
            continue
        if not inside:
            read.stray_ports |= _names_ports(body)
            continue
        if service_indent is None:
            service_indent = indent
        if indent <= service_indent:
            key, value = _key_value(body)
            property_indent = ports = None
            if key is None:
                current, read.unclear = None, True
                read.stray_ports |= _names_ports(body)
                continue
            current = read.services.setdefault(key, _Service())
            current.unclear = current.unclear or key == "<<" or not _opens(value)
            current.ports_unclear |= _names_ports(value)
            continue
        if current is None:
            continue
        if property_indent is None:
            property_indent = indent
        is_item = body == "-" or body.startswith("- ")
        if indent > property_indent or is_item:
            # A list item may sit at its key's own indent.
            if ports is not None:
                ports.add(body, is_item)
            continue
        ports = _read_property(current, body)


def _names_ports(text: str) -> bool:
    """Whether text the reader does not follow holds a `ports` key."""
    return _PORTS_KEY.search(text) is not None


_PORTS_KEY = re.compile(r"""(?<![\w.-])["']?ports["']?\s*:""")


def _read_property(service: _Service, body: str) -> _PortList | None:
    """One `key: value` of a service; the open list when it is `ports:`."""
    key, value = _key_value(body)
    if key in ("extends", "<<"):
        # What `<<` merges in is in this file, so `stray_ports` answers for it.
        service.unclear = True
        service.ports_unclear |= key == "extends"
    elif key == "image":
        # An alias stands for a value the reader does not look up, and what a tag
        # makes of one it does not know.
        service.unclear = service.unclear or value.startswith(("*", "!"))
        service.image = _unquoted(_without_anchor(value))
    elif key == "profiles":
        service.has_profiles = True
    elif key == "network_mode":
        service.on_host_network = _unquoted(_without_anchor(value)) == "host"
    elif key == "ports":
        if _opens(value):
            return _PortList(service)
        inner = _without_variables(value)
        if inner.startswith("[") and inner.endswith("]") and "{" not in inner:
            for item in inner[1:-1].split(","):
                _add_short(service, _unquoted(item.strip()))
        else:
            service.unclear = service.ports_unclear = True
    return None


class _PortList:
    """The items of an open `ports:` list, put into their service as they come."""

    def __init__(self, service: _Service) -> None:
        self._service = service
        self._long: dict[str, str] = {}
        self._has_items = False
        # Where this item's port sits in the service's list, once it has one.
        self._at: int | None = None

    def add(self, body: str, is_item: bool) -> None:
        if is_item:
            self._long, self._at, self._has_items = {}, None, True
            body = body[1:].lstrip(" ")
            if body.startswith(("{", "*", "[", "!", "<<")):
                self._service.unclear = self._service.ports_unclear = True
                return
            key, value = _key_value(body)
            if key is None:
                _add_short(self._service, _unquoted(_without_variables(body)))
                return
        else:
            key, value = _key_value(body)
        if key is None:
            if not self._has_items:
                # An alias, or a list in brackets, on a line of its own.
                self._service.unclear = self._service.ports_unclear = True
            return
        if key == "<<":
            # What it merges in may be the port.
            self._service.unclear = self._service.ports_unclear = True
            return
        self._long[key] = _unquoted(_without_variables(value))
        self._settle()

    def _settle(self) -> None:
        """Put this long item in the service's list, or take it out again."""
        ports = self._service.ports
        container = _container_port(self._long.get("target", ""))
        tcp = self._long.get("protocol", "tcp").lower() == "tcp"
        if self._at is not None:
            del ports[self._at]
            self._at = None
        if container is not None and tcp:
            self._at = len(ports)
            ports.append((_one_port(self._long.get("published", "")), container))


def _add_short(service: _Service, text: str) -> None:
    """One `[[IP:]HOST:]CONTAINER[/PROTOCOL]`, its variables already `$`."""
    mapping, _, protocol = text.partition("/")
    if protocol and protocol.lower() != "tcp" and not protocol.startswith("$"):
        return
    fields = mapping.rsplit(":", 2)
    container = _container_port(fields[-1])
    if container is not None:
        host = _one_port(fields[-2]) if len(fields) > 1 else None
        service.ports.append((host, container))


def _container_port(text: str) -> int | None:
    """The port, a range's first one, 0 for a variable, or None for neither."""
    if text.startswith("$"):
        return 0
    return _one_port(text.partition("-")[0])


def _one_port(text: str) -> int | None:
    if not (text.isascii() and text.isdigit() and len(text) <= 5):
        return None
    port = int(text)
    return port if 1 <= port <= _MAX_PORT else None


def _opens(value: str) -> bool:
    """Whether a key with this value opens a block: nothing, or an anchor."""
    return not value or (value.startswith("&") and " " not in value)


def _without_anchor(value: str) -> str:
    return value.partition(" ")[2].lstrip() if value.startswith("&") else value


def _key_value(body: str) -> tuple[str | None, str]:
    """`key: value`, or (None, "") for text that is no such pair."""
    if body[:1] in ("'", '"'):
        end = body.find(body[0], 1)
        rest = body[end + 1 :].lstrip(" ")
        if end < 0 or not rest.startswith(":") or rest[1:2] not in ("", " "):
            return None, ""
        return body[1:end], rest[1:].strip()
    key, colon, value = body.partition(": ")
    if colon:
        return key.rstrip(), value.strip()
    return (body[:-1].rstrip(), "") if body.endswith(":") else (None, "")


def _unquoted(value: str) -> str:
    if len(value) > 1 and value[0] in "'\"" and value[-1] == value[0]:
        return value[1:-1].strip()
    return value


def _without_comment(line: str) -> str:
    """The line up to a `#` that starts it or follows a space, outside quotes."""
    quote = ""
    previous = " "
    for at, char in enumerate(line):
        if quote:
            quote = "" if char == quote else quote
        elif char == "#" and previous in " \t":
            return line[:at]
        elif char in "'\"" and previous in " \t[{,":
            quote = char
        previous = char
    return line


def _without_variables(text: str) -> str:
    """The text with each `${…}`, nested ones included, as one `$`."""
    if "${" not in text:
        return text
    kept: list[str] = []
    depth = at = 0
    while at < len(text):
        if text.startswith("${", at):
            if not depth:
                kept.append("$")
            depth += 1
            at += 2
            continue
        if not depth:
            kept.append(text[at])
        elif text[at] == "}":
            depth -= 1
        at += 1
    return "".join(kept)


# --------------------------------------------------------------------------
# Running one docker command
# --------------------------------------------------------------------------

COMPOSE_READ_SECONDS = 5
# How long a start whose reading shows no server may be a passing moment, and how
# often Docker is asked for that long. The pace is under the poll's second, so that
# a timer a little early does not skip one.
COMPOSE_SETTLE_SECONDS = 4
COMPOSE_SETTLE_PACE = 0.8
COMPOSE_READ_TIMEOUT = 5
COMPOSE_STOP_TIMEOUT = 60
# `config` may read files over a network, so it is given longer than a reading.
COMPOSE_CONFIG_TIMEOUT = 30

# Far more than thousands of containers need. An answer past it is refused, not
# cut: half of one would read as stopped containers.
MAX_ANSWER_BYTES = 4 * 1024 * 1024
_CHUNK = 64 * 1024


class Completed(NamedTuple):
    returncode: int
    stdout: str
    stderr: str


class Run(Protocol):
    """Run one docker command and wait. Raises `FileNotFoundError` with no docker,
    another `OSError`, or `subprocess.TimeoutExpired`.

    `port` is the port the user set, or None: passed as `PORT`.
    """

    def __call__(
        self,
        argv: tuple[str, ...],
        *,
        timeout: float,
        cwd: Path = ...,
        port: int | None = None,
    ) -> Completed: ...


def capture(
    argv: tuple[str, ...], *, env: dict[str, str], timeout: float, cwd: Path
) -> Completed:
    """Run `argv` with both outputs read to a limit: `subprocess.run` has none.

    Killed, plugin and all, at its time limit or past `MAX_ANSWER_BYTES`. Its own
    session, so the kill reaches its group and nothing else; the leader is not
    yet reaped then, so its number cannot name another process (ADR-0003).
    """
    deadline = time.monotonic() + timeout
    with subprocess.Popen(  # noqa: S603 - fixed commands, their values checked
        argv,
        cwd=str(cwd),
        env=env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        start_new_session=True,
    ) as process:
        try:
            out, err = _read_both(process, argv, timeout, deadline)
            try:
                code = process.wait(max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                # It names what was left of the limit, and the user is told that.
                raise subprocess.TimeoutExpired(argv, timeout) from None
        except BaseException:
            with contextlib.suppress(OSError):
                os.killpg(process.pid, signal.SIGKILL)
            raise
    return Completed(
        code, out.decode("utf-8", "replace"), err.decode("utf-8", "replace")
    )


def _read_both(
    process: subprocess.Popen[bytes],
    argv: tuple[str, ...],
    timeout: float,
    deadline: float,
) -> tuple[bytes, bytes]:
    taken: dict[int, bytearray] = {}
    with selectors.DefaultSelector() as selector:
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                taken[pipe.fileno()] = bytearray()
                selector.register(pipe.fileno(), selectors.EVENT_READ)
        while selector.get_map():
            left = deadline - time.monotonic()
            if left <= 0:
                raise subprocess.TimeoutExpired(argv, timeout)
            for key, _ in selector.select(left):
                chunk = os.read(key.fd, _CHUNK)
                if not chunk:
                    selector.unregister(key.fd)
                    continue
                taken[key.fd] += chunk
                if len(taken[key.fd]) > MAX_ANSWER_BYTES:
                    raise OSError(
                        Message(
                            QT_TRANSLATE_NOOP("Core", "its answer is too large to read")
                        )
                    )
    out, err = taken.values()
    return bytes(out), bytes(err)


# --------------------------------------------------------------------------
# Asking Docker what runs (§ 4.5)
# --------------------------------------------------------------------------

_LABEL = "com.docker.compose."
_FIELDS = (
    "{{json .ID}}",
    "{{json .State}}",
    "{{json .Image}}",
    "{{json .Ports}}",
    *(
        f'{{{{json (.Label "{_LABEL}{name}")}}}}'
        for name in ("project", "project.working_dir", "oneoff")
    ),
)
# One JSON list of strings per container.
READ_COMMAND = (
    "docker",
    "ps",
    "--all",
    "--no-trunc",
    "--filter",
    f"label={_LABEL}project",
    "--format",
    f"[{','.join(_FIELDS)}]",
)

UP_STATES = frozenset({"running", "restarting", "paused"})
_ENDED_STATES = frozenset({"exited", "dead"})

# An id goes on a command line, so nothing but hexadecimal is one.
_ID = re.compile(r"[0-9a-f]{12,64}")
# Compose's own rule for a project name; this one goes on a command line too.
_PROJECT_NAME = re.compile(r"[a-z0-9][a-z0-9_-]{0,254}")
# `0.0.0.0:8080->80/tcp`, `[::]:3000-3005->3000-3005/tcp`; the host part is cut
# off first. A port with no `->` is not published.
_MAPPING = re.compile(r"(\d{1,5})(?:-(\d{1,5}))?->(\d{1,5})(?:-(\d{1,5}))?/tcp")
# The ports of one container that are looked at, so that a wide range costs
# little.
MAX_PORTS = 1024
_MAX_PATH_CHARS = 4096


@dataclass(frozen=True)
class Container:
    id: str
    state: str
    image: str
    ports: tuple[tuple[int, int], ...]  # (host, container), TCP only
    project: str
    # The folder Compose was run in, resolved where it could be in time; None for
    # text that is no path.
    folder: str | None
    oneoff: bool  # `docker compose run`: a task, not the server

    @property
    def up(self) -> bool:
        return self.state in UP_STATES


class DockerError(Exception):
    """Docker did not do what it was asked. The text is a sentence for the user."""

    def __init__(self, sentence: str, *, timed_out: bool = False) -> None:
        super().__init__(sentence)
        self.timed_out = timed_out


class _Folders:
    """Resolves the folders of one reading, within one time limit for them all.

    A folder on a dead network share answers only at its limit. One not resolved
    in time stands as it is written, which still finds a project whose folder was
    typed without a link.
    """

    def __init__(self, known: Mapping[str, str] | None = None) -> None:
        """`known`: folders resolved already."""
        self._left = boundedpath.RESOLVE_SECONDS
        self._known = dict(known or {})

    def __call__(self, folder: str) -> str:
        if folder not in self._known:
            began = time.monotonic()
            found = boundedpath.resolve(folder, self._left) if self._left > 0 else None
            self._left -= time.monotonic() - began
            self._known[folder] = found or folder
        return self._known[folder]


def read(run: Run) -> tuple[Container, ...]:
    """Every container of every Compose project, from one command."""
    return _read(run, _Folders())


def read_own(run: Run, projects: Iterable[Path]) -> dict[Path, tuple[Container, ...]]:
    """One reading, as each project's own containers."""
    paths = {path: str(path) for path in projects}
    # Before the containers' folders and with time of their own: a stranger's folder
    # on a dead share must not cost a project behind a link its containers.
    resolved = boundedpath.resolve_all(paths.values())
    known = {text: resolved.get(text, text) for text in paths.values()}
    found = _read(run, _Folders(known))
    return {path: own(found, known[text]) for path, text in paths.items()}


def _read(run: Run, folders: _Folders) -> tuple[Container, ...]:
    done = _asked(run, READ_COMMAND, COMPOSE_READ_TIMEOUT)
    try:
        # Not `splitlines`: it also ends a line at characters JSON leaves as they
        # are inside a string.
        rows = [json.loads(line) for line in done.stdout.split("\n") if line.strip()]
    except (ValueError, RecursionError):
        rows = [None]
    containers: list[Container] = []
    for row in rows:
        if (
            not isinstance(row, list)
            or len(row) != len(_FIELDS)
            or not all(isinstance(value, str) for value in row)
        ):
            raise DockerError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "Docker did not answer in a form this app can read"
                    )
                )
            )
        identifier, state, image, ports, project, folder, oneoff = row
        if _ID.fullmatch(identifier) is None:
            continue
        can_be_path = folder.startswith("/") and len(folder) <= _MAX_PATH_CHARS
        containers.append(
            Container(
                identifier,
                state,
                image,
                _published(ports),
                project,
                folders(folder) if can_be_path else None,
                oneoff == "True",
            )
        )
    return tuple(containers)


def _published(text: str) -> tuple[tuple[int, int], ...]:
    """The (host, container) TCP ports in `docker ps`'s `.Ports`."""
    found: dict[tuple[int, int], None] = {}
    for part in text.split(",", MAX_PORTS)[:MAX_PORTS]:
        match = _MAPPING.fullmatch(part.rpartition(":")[2].strip())
        if match is None:
            continue
        host, host_end, container, _ = (int(group or 0) for group in match.groups())
        for step in range(max(host_end - host, 0) + 1):
            if len(found) >= MAX_PORTS or host + step > _MAX_PORT:
                break
            found[(host + step, container + step)] = None
    return tuple(found)


def resolved_project(project: Path) -> str:
    """The project's folder as `Container.folder` spells one."""
    return boundedpath.resolve(project) or str(project)


def own(containers: Iterable[Container], folder: str) -> tuple[Container, ...]:
    """The containers of the project in `folder`: by folder, since two projects
    may share a name, and without one-off tasks."""
    return tuple(one for one in containers if one.folder == folder and not one.oneoff)


def web_ports(containers: Iterable[Container]) -> frozenset[int]:
    """§ 4.6's *published*: the host ports the up containers publish, without the
    ones that serve other programs."""
    return frozenset(
        host
        for one in containers
        if one.up
        for host, container in one.ports
        if not is_backing(one.image, container)
    )


def serving_projects(
    containers: Iterable[Container], ports: Collection[int | None]
) -> frozenset[str]:
    """The names of the Compose projects with a container that serves on one of
    `ports` (§ 4.10)."""
    return frozenset(
        one.project for one in containers if web_ports((one,)).intersection(ports)
    )


def failing(containers: Sequence[Container], *, started: bool) -> bool:
    """§ 4.6's `failed`: a web container keeps restarting, or after a Start here
    one has ended while another is up."""
    if any(
        one.state == "restarting" and not is_backing_image(one.image)
        for one in containers
    ):
        return True
    return (
        started
        and any(one.state in _ENDED_STATES for one in containers)
        and any(one.up for one in containers)
    )


def log_command(project_name: str, tail: int) -> tuple[str, ...] | None:
    """What follows a Compose project's output, or None for a name Compose would
    not have given. Run from `/`, so that it reads no project file."""
    if _PROJECT_NAME.fullmatch(project_name) is None:
        return None
    return (
        "docker",
        "compose",
        "--project-name",
        project_name,
        "logs",
        "--follow",
        "--tail",
        str(tail),
    )


# --------------------------------------------------------------------------
# Start's checks, and Stop (§§ 4.7, 4.8)
# --------------------------------------------------------------------------


def _asked(run: Run, argv: tuple[str, ...], timeout: float) -> Completed:
    """`run`'s answer; `DockerError` with § 4.8's sentence when it gave none."""
    try:
        done = run(argv, timeout=timeout)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise _no_answer(exc) from None
    if done.returncode != 0:
        raise DockerError(_sentence(done.stderr))
    return done


def _cleaned(exc: Exception) -> str:
    """What `exc` says, by `display_text`: of a `Message` each value, so that it can
    still be translated."""
    return display_message(why(exc))


def _no_answer(exc: Exception) -> DockerError:
    """What a docker command that could not run to its end is told as."""
    if isinstance(exc, subprocess.TimeoutExpired):
        return DockerError(
            Message(
                counted(
                    "Core",
                    "Docker did not answer within %1 seconds",
                    None,
                    round(exc.timeout),
                ),
                f"{exc.timeout:g}",
            ),
            timed_out=True,
        )
    if isinstance(exc, FileNotFoundError):
        return DockerError(
            Message(
                QT_TRANSLATE_NOOP("Core", "Docker did not answer: it is not installed")
            )
        )
    return DockerError(_did_not_answer(_cleaned(exc)))


def _did_not_answer(because: str) -> str:
    return Message(QT_TRANSLATE_NOOP("Core", "Docker did not answer: %1"), because)


def _sentence(error: str) -> str:
    """§ 4.8's last three rows, from what docker wrote."""
    # What the daemon answered came over a connection, so a refusal in it is not
    # about reaching Docker: `docker stop` can be denied one container.
    said = [
        line
        for line in error.lower().splitlines()
        if not line.strip().startswith("error response from daemon")
    ]
    # First: a refusal mentions connecting too.
    if any("permission denied" in line and "connect" in line for line in said):
        return Message(
            QT_TRANSLATE_NOOP(
                "Core",
                "Your account may not use Docker. An administrator can add it to the "
                '"docker" group; log out and in afterwards. Anyone in that group has '
                "full control of this computer.",
            )
        )
    if any("failed to connect" in line or "cannot connect" in line for line in said):
        return Message(
            QT_TRANSLATE_NOOP(
                "Core", "Docker is not running. Start it, then try again."
            )
        )
    line = next((one.strip() for one in error.splitlines() if one.strip()), "")
    if line:
        return _did_not_answer(display_text(line))
    return Message(QT_TRANSLATE_NOOP("Core", "Docker did not answer"))


def start_checks(
    run: Run, project: Path, name: str, *, port: int | None, podman: bool
) -> None:
    """§§ 4.7 and 4.8's checks before `up`. Raises `DockerError`.

    `name` is the project's, cleaned for display. `podman` says whether it is
    installed, for the sentence about a missing Docker.
    """
    try:
        plugin = run(("docker", "compose", "version"), timeout=COMPOSE_READ_TIMEOUT)
    except FileNotFoundError:
        if podman:
            missing = QT_TRANSLATE_NOOP(
                "Core",
                "%1 runs in Docker, and Docker is not installed. Install Docker "
                "and its Compose plugin, then press Start again. This version cannot "
                "use Podman instead.",
            )
        else:
            missing = QT_TRANSLATE_NOOP(
                "Core",
                "%1 runs in Docker, and Docker is not installed. Install Docker "
                "and its Compose plugin, then press Start again.",
            )
        raise DockerError(Message(missing, name)) from None
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        raise _no_answer(exc) from None
    if plugin.returncode != 0:
        raise DockerError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "Docker is installed, but its Compose plugin is not. Install the "
                    "plugin; most systems call it docker-compose-plugin, "
                    "docker-compose-v2 or docker-compose.",
                )
            )
        )
    shared = _project_name(run, project, name, port)
    ours = resolved_project(project)
    # Read last, since `config` may take long: what is made after this is missed.
    for one in read(run):
        if one.project == shared and one.folder != ours:
            if one.folder is None:
                raise DockerError(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core",
                            "%1 was not started: Docker already has containers called "
                            "%2 from another folder, and starting would replace them. "
                            "Add a line such as name: my-site at the top of this "
                            "project's Compose file, or change COMPOSE_PROJECT_NAME "
                            "if its .env file sets that, or remove the other "
                            "containers.",
                        ),
                        name,
                        shared,
                    )
                )
            raise DockerError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "%1 was not started: Docker already has containers called "
                        "%2 from %3, and starting would replace them. Add a "
                        "line such as name: my-site at the top of this project's "
                        "Compose file, or change COMPOSE_PROJECT_NAME if its .env "
                        "file sets that, or remove the other containers.",
                    ),
                    name,
                    shared,
                    display_text(one.folder),
                )
            )


def _project_name(run: Run, project: Path, name: str, port: int | None) -> str:
    """The name Compose will give the project's containers.

    A failure is told without Compose's own words, which can quote `.env`.
    """
    try:
        files = _with_files(_files_or_raise(project))
        # Never its answer, which can hold `.env`'s values.
        log.info("docker compose config for %s", name)
        done = run(
            (*files, "config", "--format", "json"),
            timeout=COMPOSE_CONFIG_TIMEOUT,
            cwd=project,
            port=port,
        )
    except NoComposeFile as exc:
        raise DockerError(_cleaned(exc)) from None
    except subprocess.TimeoutExpired:
        raise DockerError(
            Message(
                counted(
                    "Core",
                    "Docker Compose did not finish reading %1's files "
                    "within %2 seconds",
                    None,
                    COMPOSE_CONFIG_TIMEOUT,
                ),
                name,
                COMPOSE_CONFIG_TIMEOUT,
            )
        ) from None
    except (OSError, ValueError) as exc:
        raise _no_answer(exc) from None
    try:
        answer = json.loads(done.stdout) if done.returncode == 0 else None
    except (ValueError, RecursionError):
        answer = None
    found = answer.get("name") if isinstance(answer, dict) else None
    if not isinstance(found, str) or _PROJECT_NAME.fullmatch(found) is None:
        raise DockerError(
            Message(
                QT_TRANSLATE_NOOP(
                    "Core",
                    "Docker Compose cannot read %1's files. To see why, run "
                    "docker compose config in its folder.",
                ),
                name,
            )
        )
    return found


def stop(
    run: Run, project: Path, name: str, among: Collection[str] | None = None
) -> None:
    """Stop the project's own running containers, and remove nothing. With `among`,
    only those of the Compose projects it names (§ 4.10).

    By id, from a reading made now, and chosen by folder: another folder's
    containers may share the project's name. Raises `DockerError`.
    """
    ids = tuple(
        one.id
        for one in own(read(run), resolved_project(project))
        if one.up and (among is None or one.project in among)
    )
    if not ids:
        return
    log.info("docker stop for %s: %s", name, " ".join(one[:12] for one in ids))
    try:
        _asked(run, ("docker", "stop", *ids), COMPOSE_STOP_TIMEOUT)
    except DockerError as exc:
        if not exc.timed_out:
            raise
        raise DockerError(
            Message(
                counted(
                    "Core",
                    "%1 is still stopping: Docker had not finished after %2 seconds",
                    None,
                    COMPOSE_STOP_TIMEOUT,
                ),
                name,
                COMPOSE_STOP_TIMEOUT,
            ),
            timed_out=True,
        ) from None
