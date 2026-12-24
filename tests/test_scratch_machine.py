"""LWSM-1709 — `conftest.py`'s `scratch_machine` keeps the scripts a test runs off
the user's git settings, other repositories, the network and the desktop. And the
session bus every test is kept off, which no test asks for (LWSM-1710).
"""

from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest


def _run(*argv: str, cwd: Path) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=cwd, capture_output=True, text=True, check=False)


def test_git_reads_no_setting_and_no_repository_of_the_users(
    tmp_path: Path, monkeypatch, request
) -> None:
    """The user's side is planted first: settings that sign every commit and run
    a hook, and a `GIT_DIR` naming another repository."""
    settings = tmp_path / "gitconfig"
    settings.write_text("[commit]\n\tgpgsign = true\n[core]\n\thooksPath = /hooks\n")
    other, work = tmp_path / "other.git", tmp_path / "work"
    work.mkdir()
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(settings))
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", str(settings))
    monkeypatch.setenv("GIT_DIR", str(other))

    request.getfixturevalue("scratch_machine")

    assert _run("git", "init", "-q", ".", cwd=work).returncode == 0
    assert (work / ".git").is_dir()
    assert not other.exists(), "git acted on the repository GIT_DIR named"
    for setting in ("commit.gpgsign", "core.hooksPath"):
        read = _run("git", "config", "--get", setting, cwd=work)
        assert read.stdout == "", f"git read the user's {setting}"


def test_git_reaches_no_remote_but_a_path(tmp_path: Path, scratch_machine) -> None:
    for remote in ("https://example.invalid/x.git", "git@example.invalid:x.git"):
        done = _run("git", "ls-remote", remote, cwd=tmp_path)
        assert done.returncode != 0
        assert "not allowed" in done.stderr, done.stderr


@pytest.mark.parametrize("program", ["gh", "podman", "uv", "kbuildsycoca6"])
def test_a_program_that_leaves_the_test_fails_instead(
    tmp_path: Path, scratch_machine, program: str
) -> None:
    done = _run("sh", "-c", f"{program} anything", cwd=tmp_path)
    assert done.returncode == 97, done.stderr
    assert f"test stand-in: {program}" in done.stderr


def test_no_test_is_given_the_users_session_bus() -> None:
    """A window that follows the system's theme asks the bus on every build."""
    kind, _, path = os.environ["DBUS_SESSION_BUS_ADDRESS"].partition("=")
    assert kind == "unix:path"
    assert not Path(path).exists(), "a program a test starts reaches the user's bus"
