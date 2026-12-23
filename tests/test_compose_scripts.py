"""A project whose own start script runs `docker compose up` (LWSM-1633).

It is a script project, launcher rule 1, whose server Docker runs. These tests run
a real script, a real supervisor and a stand-in `docker` program, so they need no
Docker and touch no container. Those that choose every outcome themselves are in
`test_controller.py`.
"""

from __future__ import annotations

import contextlib
import json
import os
import signal
import socket
import sys
import time
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path

import pytest

from lwsm import controller as controller_module
from lwsm import supervisor as supervisor_module
from lwsm.controller import ProjectController, ProjectStatus
from lwsm.ports import PortProbe, PortSnapshot
from lwsm.registry import ProjectRecord
from lwsm.stores import StartedStore
from lwsm.supervisor import Supervisor, _alive
from lwsm.trust import launcher_fingerprint

pytestmark = pytest.mark.gui

# What Docker's root process does here: a program of nobody's group that listens on
# the port and is told to end only through docker. Its number is in `numbers` before
# it takes the port, and in `pid` while docker calls it up: `gap` seconds after it
# has the port, and until `gap` seconds after it let go.
CONTAINER = """
import os, socket, sys, time
from pathlib import Path
here = Path(__file__).parent
with open(here / "numbers", "a") as numbers:
    print(os.getpid(), file=numbers)
server = socket.create_server(("127.0.0.1", int(sys.argv[1])))
time.sleep(float((here / "gap").read_text()))
(here / "new").write_text(str(os.getpid()))
(here / "new").rename(here / "pid")
while True:
    time.sleep(60)
"""

# `docker compose up` in both forms, `docker ps` and `docker stop`. In the
# foreground, one SIGTERM makes it stop the container, which takes as long as
# `seconds` says; a SIGKILL leaves the container up, as with the real one.
DOCKER = """
import json, os, signal, subprocess, sys, time
from pathlib import Path
here = Path(__file__).parent
words = sys.argv[1:]
with open(here / "asked", "a") as asked:
    print(json.dumps(words), file=asked)
pid = here / "pid"

def alive(number):
    try:
        stat = Path(f"/proc/{number}/stat").read_text()
    except (FileNotFoundError, ProcessLookupError):
        return False
    return stat.rpartition(")")[2].split()[0] not in "ZX"

def end(*_):
    time.sleep(float((here / "seconds").read_text()))
    if pid.exists():
        number = int(pid.read_text())
        os.kill(number, signal.SIGKILL)
        # A signalled process may hold its port a while longer on a busy machine,
        # and docker calls no container ended that still has its port (LWSM-1661).
        while alive(number):
            time.sleep(0.01)
        time.sleep(float((here / "gap").read_text()))
        pid.unlink()

if words[0] == "ps":
    up = pid.exists()
    ports = f"127.0.0.1:{(here / 'port').read_text()}->80/tcp" if up else ""
    state = "running" if up else "exited"
    if (here / "folder").exists():
        folder = (here / "folder").read_text()
        print(json.dumps(["1" * 64, state, "acme/site", ports, "site", folder, ""]))
elif words[0] == "stop":
    end()
elif words[:2] == ["compose", "up"]:
    signal.signal(signal.SIGTERM, lambda *_: (end(), sys.exit(0)))
    (here / "folder").write_text(os.getcwd())
    subprocess.Popen(
        [sys.executable, here / "container.py", (here / "port").read_text()],
        cwd=here, start_new_session=True, stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL,
    )
    while not pid.exists():
        time.sleep(0.01)
    while "-d" not in words and pid.exists():
        time.sleep(0.02)
"""


class StandIn:
    """The folder that holds the stand-in `docker` and what it did."""

    def __init__(self, folder: Path, port: int, seconds: float) -> None:
        folder.mkdir()
        self.folder = folder
        (folder / "container.py").write_text(CONTAINER, encoding="utf-8")
        (folder / "port").write_text(str(port), encoding="utf-8")
        (folder / "seconds").write_text(str(seconds), encoding="utf-8")
        (folder / "gap").write_text("0", encoding="utf-8")
        program = folder / "docker"
        program.write_text(f"#!{sys.executable}\n{DOCKER}", encoding="utf-8")
        program.chmod(0o700)

    @property
    def container(self) -> int | None:
        with contextlib.suppress(FileNotFoundError):
            return int((self.folder / "pid").read_text(encoding="utf-8"))
        return None

    @property
    def numbers(self) -> set[int]:
        """The process number of every container there has been."""
        with contextlib.suppress(FileNotFoundError):
            text = (self.folder / "numbers").read_text(encoding="utf-8")
            return {int(number) for number in text.split()}
        return set()

    @property
    def asked(self) -> list[list[str]]:
        with contextlib.suppress(FileNotFoundError):
            text = (self.folder / "asked").read_text(encoding="utf-8")
            return [json.loads(line) for line in text.splitlines()]
        return []

    def end(self) -> None:
        if self.container is not None:
            with contextlib.suppress(ProcessLookupError):
                os.kill(self.container, signal.SIGKILL)


class RootHeldProbe(PortProbe):
    """The real port table, but the stand-in's containers have no owner in it, as
    Docker's root process has none for this user, up or not."""

    def __init__(self, docker: StandIn) -> None:
        super().__init__()
        self._docker = docker

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        found = super().snapshot(sockets)
        # Read after the table: a container is in `numbers` before it has the port.
        hidden = self._docker.numbers
        named = {port: pid for port, pid in found.holders.items() if pid not in hidden}
        return replace(found, holders=named)


class Site:
    """A project whose `start.sh` is `script`, under a real supervisor."""

    def __init__(self, qtbot, tmp_path: Path, port: int, script: str) -> None:
        self.docker = StandIn(tmp_path / "bin", port, seconds=0.2)
        self.folder = tmp_path / "site"
        self.folder.mkdir()
        (self.folder / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
        start = self.folder / "start.sh"
        start.write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
        start.chmod(0o700)
        argv = ("./start.sh",)
        self.probe = probe = RootHeldProbe(self.docker)
        self.supervisor = Supervisor(probe=probe, log_dir=tmp_path / "logs")
        self.supervisor.trust.confirm(
            self.folder, launcher_fingerprint(self.folder.resolve(), argv)
        )
        self.controller = ProjectController(
            [ProjectRecord(path=self.folder, name="site", port=port, argv=argv)],
            probe,
            self.supervisor,
        )
        self.controller.set_poll_interval_ms(50)
        self.said: list[str] = []
        self.controller.action_failed.connect(
            lambda _path, text: self.said.append(text)
        )
        self._qtbot = qtbot

    def reads(self, status: ProjectStatus) -> None:
        self._qtbot.waitUntil(
            lambda: self.controller.rows()[0].status is status, timeout=20000
        )

    def start(self) -> None:
        self.controller.start_polling()
        self.reads(ProjectStatus.STOPPED)
        self.controller.start_project(self.folder)
        self.reads(ProjectStatus.RUNNING)

    def verbs(self) -> set[str]:
        return {words[0] for words in self.docker.asked}

    def close(self) -> None:
        for path in self.supervisor.running():
            self.supervisor.stop(path, grace=0.5)
        self.controller.stop()
        self.controller.close_supervisor()
        controller_module.wait_for_abandoned_pools(20000)
        self.docker.end()


@pytest.fixture
def site(qtbot, tmp_path: Path, monkeypatch):
    built: list[Site] = []

    def build(script: str) -> Site:
        with socket.create_server(("127.0.0.1", 0)) as free:
            port = free.getsockname()[1]
        monkeypatch.setenv("PATH", f"{tmp_path / 'bin'}:{os.environ['PATH']}")
        built.append(Site(qtbot, tmp_path, port, script))
        return built[-1]

    yield build
    for one in built:
        one.close()


@pytest.mark.integration
@pytest.mark.parametrize(
    "script",
    [
        pytest.param("docker compose up", id="foreground"),
        pytest.param("docker compose up -d", id="detached"),
        pytest.param("exec docker compose up", id="exec"),
        pytest.param("docker compose up -d; exec sleep 60", id="detached and stays"),
    ],
)
def test_a_script_that_runs_compose_is_followed_and_stopped(site, script: str) -> None:
    """INV-18 and INV-19 of LWSM-1628, with real processes: the row reads
    `running` while the container serves, and Stop leaves none up."""
    one = site(script)
    seen: list[ProjectStatus] = []
    one.controller.projects_changed.connect(
        lambda: seen.append(one.controller.rows()[0].status)
    )
    one.start()
    assert one.controller.rows()[0].managed
    one.controller.stop_project(one.folder)
    one.reads(ProjectStatus.STOPPED)

    assert one.docker.container is None, "a container was left up"
    assert one.supervisor.running() == frozenset()
    assert one.said == []
    assert ProjectStatus.FAILED not in seen
    assert ProjectStatus.PORT_BLOCKED not in seen
    assert one.verbs() <= {"compose", "ps", "stop"}


@pytest.mark.integration
@pytest.mark.parametrize("script", ["docker compose up", "docker compose up -d"])
def test_docker_a_while_behind_the_port_is_no_blocked_port(site, script: str) -> None:
    """LWSM-1661: Docker calls a container up some time after its port is taken, and
    ended some time after it is free. The row says neither `failed` nor `port
    blocked` meanwhile."""
    one = site(script)
    (one.docker.folder / "gap").write_text("0.7", encoding="utf-8")
    seen: list[ProjectStatus] = []
    one.controller.projects_changed.connect(
        lambda: seen.append(one.controller.rows()[0].status)
    )
    one.start()
    one.controller.stop_project(one.folder)
    one.reads(ProjectStatus.STOPPED)

    assert one.docker.container is None, "a container was left up"
    assert one.said == []
    assert {ProjectStatus.STARTING, ProjectStatus.STOPPING} <= set(seen)
    assert not {ProjectStatus.FAILED, ProjectStatus.PORT_BLOCKED} & set(seen)


@pytest.mark.integration
def test_a_script_gets_longer_than_the_usual_grace_to_stop_its_container(
    site, monkeypatch
) -> None:
    """INV-19 of LWSM-1628: its `docker compose up` stops the container itself. Killed
    at the usual grace it would leave that to the app's own `docker stop`."""
    monkeypatch.setattr(supervisor_module, "GRACE_SECONDS", 0.3)
    one = site("docker compose up")
    (one.docker.folder / "seconds").write_text("1.5", encoding="utf-8")
    one.start()
    one.controller.stop_project(one.folder)
    one.reads(ProjectStatus.STOPPED)
    assert one.docker.container is None
    assert one.verbs() == {"compose", "ps"}
    assert one.said == []


@pytest.mark.integration
def test_a_script_whose_restart_a_quit_cut_off_is_offered_next_time(
    site, tmp_path: Path
) -> None:
    """INV-9 of LWSM-1428 (LWSM-1642), from the Restart to the next launch's offer."""
    one = site("docker compose up")
    record = tmp_path / "started.json"
    one.supervisor.started = StartedStore(record)
    one.start()
    one.controller.restart_project(one.folder)
    one.controller.stop()
    one.controller.freeze_started_record()
    one.controller.close_supervisor()
    assert one.docker.container is None, "the stop half was not finished"

    relaunch = Supervisor(
        probe=one.probe, log_dir=tmp_path / "logs", started=StartedStore(record)
    )
    assert relaunch.adopt() == frozenset()
    controller = ProjectController(one.controller.records(), one.probe, relaunch)
    offered: list[object] = []
    controller.restore_offered.connect(offered.append)
    controller.offer_restore(entry.project for entry in relaunch.not_adopted)
    try:
        controller.poll_once()
        one._qtbot.waitUntil(lambda: bool(offered), timeout=20000)
        assert offered == [(one.folder,)]
    finally:
        controller.stop()
        controller.close_supervisor()


@pytest.mark.integration
def test_quitting_while_a_script_is_stopped_still_ends_it(site, monkeypatch) -> None:
    """INV-20 of LWSM-1628: it ignores the first signal. The quit waits for it no
    longer than for any other server, and it is dead then."""
    monkeypatch.setattr(supervisor_module, "GRACE_SECONDS", 0.5)
    monkeypatch.setattr(controller_module, "STOP_WAIT_MS", 100)
    one = site("trap '' TERM\ndocker compose up -d\nwhile :; do sleep 0.1; done")
    one.start()
    (script,) = one.supervisor._entries().values()
    one.controller.stop_project(one.folder)
    one._qtbot.waitUntil(lambda: one.supervisor.is_stopping(one.folder), timeout=20000)

    began = time.monotonic()
    try:
        one.controller.freeze_started_record()
        one.controller.stop()
        one.controller.close_supervisor()
        assert not _alive(script.handle), "the script outlived the quit"
        assert time.monotonic() - began < 10
    finally:
        if _alive(script.handle):
            os.killpg(script.pid, signal.SIGKILL)
