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
from collections.abc import Collection
from dataclasses import replace
from pathlib import Path

import pytest

from lwsm.controller import ProjectController, ProjectStatus
from lwsm.ports import PortProbe, PortSnapshot
from lwsm.registry import ProjectRecord
from lwsm.supervisor import Supervisor
from lwsm.trust import launcher_fingerprint

pytestmark = pytest.mark.gui

# What Docker's root process does here: a program of nobody's group that listens on
# the port and is told to end only through docker. Its number is in `pid` while it
# is up.
CONTAINER = """
import os, socket, sys, time
from pathlib import Path
server = socket.create_server(("127.0.0.1", int(sys.argv[1])))
here = Path(__file__).parent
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

def end(*_):
    time.sleep(float((here / "seconds").read_text()))
    if pid.exists():
        os.kill(int(pid.read_text()), signal.SIGKILL)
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
        program = folder / "docker"
        program.write_text(f"#!{sys.executable}\n{DOCKER}", encoding="utf-8")
        program.chmod(0o700)

    @property
    def container(self) -> int | None:
        with contextlib.suppress(FileNotFoundError):
            return int((self.folder / "pid").read_text(encoding="utf-8"))
        return None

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
    """The real port table, but the stand-in's container has no owner in it, as
    Docker's root process has none for this user."""

    def __init__(self, docker: StandIn) -> None:
        super().__init__()
        self._docker = docker

    def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot:
        found = super().snapshot(sockets)
        hidden = self._docker.container
        named = {port: pid for port, pid in found.holders.items() if pid != hidden}
        return replace(found, holders=named)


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
def test_a_script_that_runs_compose_is_followed_and_stopped(
    qtbot, tmp_path: Path, monkeypatch, script: str
) -> None:
    """INV-18 and INV-19 of LWSM-1628, with real processes: the row reads
    `running` while the container serves, and Stop leaves none up."""
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    docker = StandIn(tmp_path / "bin", port, seconds=0.2)
    monkeypatch.setenv("PATH", f"{docker.folder}:{os.environ['PATH']}")
    site = tmp_path / "site"
    site.mkdir()
    (site / "compose.yaml").write_text("services: {}\n", encoding="utf-8")
    (site / "start.sh").write_text(f"#!/bin/sh\n{script}\n", encoding="utf-8")
    (site / "start.sh").chmod(0o700)
    argv = ("./start.sh",)
    probe = RootHeldProbe(docker)
    supervisor = Supervisor(probe=probe, log_dir=tmp_path / "logs")
    supervisor.trust.confirm(site, launcher_fingerprint(site.resolve(), argv))
    controller = ProjectController(
        [ProjectRecord(path=site, name="site", port=port, argv=argv)],
        probe,
        supervisor,
    )
    controller.set_poll_interval_ms(50)
    said: list[str] = []
    controller.action_failed.connect(lambda _path, text: said.append(text))
    seen: list[ProjectStatus] = []
    controller.projects_changed.connect(
        lambda: seen.append(controller.rows()[0].status)
    )

    def reads(status: ProjectStatus) -> None:
        qtbot.waitUntil(lambda: controller.rows()[0].status is status, timeout=20000)

    try:
        controller.start_polling()
        reads(ProjectStatus.STOPPED)
        controller.start_project(site)
        reads(ProjectStatus.RUNNING)
        assert controller.rows()[0].managed
        controller.stop_project(site)
        reads(ProjectStatus.STOPPED)
        assert docker.container is None, "a container was left up"
        assert supervisor.running() == frozenset()
        assert said == []
        assert ProjectStatus.FAILED not in seen
        assert ProjectStatus.PORT_BLOCKED not in seen
        verbs = {words[0] for words in docker.asked}
        assert verbs <= {"compose", "ps", "stop"}
    finally:
        for path in supervisor.running():
            supervisor.stop(path, grace=0.5)
        controller.stop()
        controller.close_supervisor()
        docker.end()
