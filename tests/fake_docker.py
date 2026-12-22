"""A stand-in for docker, for LWSM-1628's tests: it answers and starts nothing.

It gives the lines `docker ps` was seen to print for `compose.READ_COMMAND`
(Docker 29.9.2, 2026-12-22), so the tests need no Docker and touch nobody's
containers.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path

from lwsm.compose import UP_STATES, Completed

NO_DAEMON = (
    "failed to connect to the docker API at unix:///run/docker.sock; check if the "
    "path is correct and if the daemon is running: dial unix /run/docker.sock: "
    "connect: no such file or directory\n"
)
NO_PERMISSION = (
    "permission denied while trying to connect to the docker API at "
    "unix:///run/docker.sock\n"
)


def container(
    folder: Path | str,
    number: int = 1,
    *,
    state: str = "running",
    image: str = "acme/site",
    ports: str = "0.0.0.0:8080->80/tcp, [::]:8080->80/tcp",
    project: str = "site",
    oneoff: bool = False,
) -> list[str]:
    """One line's values, in `compose.READ_COMMAND`'s order."""
    return [f"{number:064x}", state, image, ports, project, str(folder), str(oneoff)]


class FakeDocker:
    """A `compose.Run`. `fails` maps a verb to what it does instead: an exception
    to raise, or the error text of a failed command."""

    def __init__(self, *containers: list[str]) -> None:
        self.containers = list(containers)
        self.asked: list[tuple[str, ...]] = []
        self.ports: list[int | None] = []
        self.fails: dict[str, Exception | str] = {}
        self.project_name = "site"
        # Called as `docker stop` returns: a port is let go before that.
        self.on_stop: Callable[[], object] = lambda: None
        # A reading waits here, so a test can hold one in flight.
        self.gate = threading.Event()
        self.gate.set()

    def __call__(
        self,
        argv: tuple[str, ...],
        *,
        timeout: float,
        cwd: Path = Path("/"),
        port: int | None = None,
    ) -> Completed:
        verb = next(
            word for word in argv if word in ("version", "ps", "config", "stop")
        )
        # Without `--all` docker lists only what is up.
        listed = [
            one for one in self.containers if "--all" in argv or one[1] in UP_STATES
        ]
        answer = "".join(json.dumps(one) + "\n" for one in listed)
        self.asked.append(argv)
        self.ports.append(port)
        if verb == "ps" and not self.gate.wait(30):
            raise AssertionError("the test never let the reading finish")
        failure = self.fails.get(verb)
        if isinstance(failure, Exception):
            raise failure
        if failure is not None:
            return Completed(1, "", failure)
        if verb == "ps":
            return Completed(0, answer, "")
        if verb == "config":
            return Completed(0, json.dumps({"name": self.project_name}), "")
        if verb == "stop":
            for one in self.containers:
                if one[0] in argv:
                    one[1], one[3] = "exited", ""
            self.on_stop()
        return Completed(0, "", "")
