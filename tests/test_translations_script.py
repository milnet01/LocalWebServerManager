"""LWSM-1554: `scripts/translations.sh`, on a tree of its own.

What it extracts is `test_translatable.py`'s, and that a `.qm` it builds is read
by the app is `test_translated.py`'s.
"""

from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

pytestmark = pytest.mark.usefixtures("scratch_machine")

REPO = Path(__file__).resolve().parents[1]


def _run(tree: Path, *args: str) -> subprocess.CompletedProcess[str]:
    bash = shutil.which("bash")
    assert bash
    script = tree / "scripts/translations.sh"
    script.parent.mkdir(exist_ok=True)
    shutil.copy(REPO / "scripts/translations.sh", script)
    return subprocess.run(
        [bash, str(script), *args], capture_output=True, text=True, check=False
    )


@pytest.mark.parametrize("code", ["en", "de-DE", "German", "../de"])
def test_a_language_the_app_would_not_load_is_refused(tmp_path, code) -> None:
    done = _run(tmp_path, "update", code)
    assert done.returncode == 2
    assert repr(code) in done.stderr
    assert not list(tmp_path.rglob("*.ts"))


@pytest.mark.parametrize("args", [(), ("deploy",), ("build", "a", "b")], ids=repr)
def test_a_command_it_does_not_have_says_how_to_use_it(tmp_path, args) -> None:
    done = _run(tmp_path, *args)
    assert done.returncode == 2
    assert done.stderr.startswith("usage: ")


def test_with_no_language_there_is_nothing_to_build(tmp_path) -> None:
    """The template is English already, and must not be offered as a language.
    The AppImage build runs this, so it must not fail either."""
    folder = tmp_path / "src/lwsm/translations"
    folder.mkdir(parents=True)
    shutil.copy(REPO / "src/lwsm/translations/lwsm.ts", folder)

    done = _run(tmp_path, "build", str(tmp_path / "out"))

    assert done.returncode == 0, done.stderr
    assert list((tmp_path / "out").iterdir()) == []


def test_a_built_translation_is_not_committed() -> None:
    git = shutil.which("git")
    assert git
    done = subprocess.run(
        [git, "check-ignore", "-q", "src/lwsm/translations/lwsm_de.qm"],
        cwd=REPO,
        check=False,
    )
    assert done.returncode == 0
