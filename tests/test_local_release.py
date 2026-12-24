"""`scripts/local-release.sh` — the only gate that runs before a release.

The release workflow attaches the AppImage only after a release is published.
This file had
no tests at all until LWSM-1265, which is why the defect it locks — a failed
query reported as a clean answer — could sit in the one script whose whole
purpose is to refuse a release that is not ready.

The functions are executed rather than read, for `test_ci_contract`'s reason:
what is under test is which verdict a given state produces, and reading the
text can only say which verdicts exist.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent
RELEASE = REPO / "scripts/local-release.sh"


def _run(*argv: str, cwd: Path) -> str:
    return subprocess.run(
        argv, cwd=cwd, capture_output=True, text=True, check=True
    ).stdout.strip()


def _gh_stub(behaviour: str) -> str:
    """A `gh` that answers as a real one would in the named state.

    `release view` exits non-zero for an absent release AND for a gh that
    cannot reach anything, which is the ambiguity the code has to resolve — so
    a stub is the only way to drive both sides of it.
    """
    return (
        "#!/usr/bin/env bash\n"
        f'case "$*:{behaviour}" in\n'
        "  'release view '*':published') exit 0 ;;\n"
        "  'release view '*':clean') exit 1 ;;\n"
        "  'release list '*':clean') exit 0 ;;\n"
        "  *) exit 1 ;;\n"
        "esac\n"
    )


def _git_failing_on(binaries: Path, subcommand: str) -> None:
    """Put a `git` in `binaries` that fails `subcommand` and runs the rest.

    It prints nothing and exits non-zero, as git does when it cannot read the
    repository — the shape that reads as an empty answer if only the output is
    examined.
    """
    real = shutil.which("git")
    assert real, "git is not on PATH"
    shim = binaries / "git"
    shim.write_text(
        f'#!/bin/sh\n[ "$1" = {subcommand} ] && exit 128\nexec {real} "$@"\n'
    )
    shim.chmod(0o755)


def _tag_status(
    repo: Path, tag: str, gh: str, tmp_path: Path, *, git_fails: str | None = None
) -> list[str]:
    """Run the script's OWN `tag_status()` and return the verdicts it emitted.

    `block`, `skip` and `ok` are stubbed to print, so the test reads the
    decision rather than the formatting. `git_fails` names a git subcommand
    that fails.
    """
    body = re.search(r"^tag_status\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M)
    assert body, "the release script has no tag_status() to run"

    # PATH is narrowed to this directory so the function finds the `gh` this
    # test chose. `bash` has to be in it as well as `git`: the stub's shebang is
    # `env bash`, which searches PATH, and a stub that cannot start exits 127 —
    # which the function reads as "no such release", passing the test for a
    # reason unrelated to what it claims to measure.
    binaries = tmp_path / f"bin-{gh}"
    binaries.mkdir(parents=True)
    for tool in ("git", "bash"):
        found = shutil.which(tool)
        assert found, f"{tool} is not on PATH"
        if tool == "git" and git_fails:
            _git_failing_on(binaries, git_fails)
        else:
            (binaries / tool).symlink_to(found)
    if gh != "absent":
        stub = binaries / "gh"
        stub.write_text(_gh_stub(gh))
        stub.chmod(0o755)

    script = (
        "set -Eeuo pipefail\n"
        'block() { printf "BLOCK %s\\n" "$1"; }\n'
        'skip()  { printf "SKIP %s\\n" "$1"; }\n'
        'ok()    { printf "OK %s\\n" "$1"; }\n'
        f"{body.group(0)}\n"
        'tag_status "$1"'
    )
    # bash by absolute path: PATH below holds only the shims, and the point of
    # that is to control which `gh` the function finds, not which shell runs it.
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [bash, "-c", script, "_", tag],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": str(binaries)},
    )
    assert done.returncode == 0, f"tag_status() failed: {done.stderr}"
    return done.stdout.splitlines()


def _repo_with_remote(tmp_path: Path, *, reachable: bool) -> Path:
    _run("git", "init", "-q", "--bare", "origin.git", cwd=tmp_path)
    work = tmp_path / "work"
    _run("git", "init", "-q", "work", cwd=tmp_path)
    _run(
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "--allow-empty",
        "-m",
        "first",
        cwd=work,
    )
    target = "origin.git" if reachable else "no-such-remote.git"
    _run("git", "remote", "add", "origin", str(tmp_path / target), cwd=work)
    return work


pytestmark = [
    pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed"),
    pytest.mark.usefixtures("scratch_machine"),
]


def test_an_unreachable_remote_is_a_skip_and_never_an_all_clear(tmp_path) -> None:
    """A query that failed has not answered (LWSM-1265).

    `git ls-remote` against a remote it cannot reach prints nothing and exits
    non-zero — indistinguishable from "no such tag" if only the output is read.
    The verdict may then say the version is free, which is the one thing this
    script's own rule forbids: a check that did not run must not print like one
    that came back clean.
    """
    repo = _repo_with_remote(tmp_path, reachable=False)

    verdicts = _tag_status(repo, "v9.9.9", "clean", tmp_path)

    assert any(v.startswith("SKIP") for v in verdicts), verdicts
    assert not any(v.startswith("OK") for v in verdicts), verdicts


def test_a_gh_that_cannot_reach_the_repository_is_a_skip(tmp_path) -> None:
    """`release view` fails for an absent release and a broken gh alike."""
    repo = _repo_with_remote(tmp_path, reachable=True)

    verdicts = _tag_status(repo, "v9.9.9", "broken", tmp_path)

    assert any("release existence" in v and v.startswith("SKIP") for v in verdicts), (
        verdicts
    )
    assert not any(v.startswith("OK") for v in verdicts), verdicts


def test_every_question_answered_and_nothing_found_reads_as_free(tmp_path) -> None:
    """The other half, deliberately here: the all-clear must still be reachable.

    Without this, a `tag_status` that skipped unconditionally would satisfy
    both tests above.
    """
    repo = _repo_with_remote(tmp_path, reachable=True)

    verdicts = _tag_status(repo, "v9.9.9", "clean", tmp_path)

    assert verdicts == [
        "OK v9.9.9 is free — no local tag, no remote tag, no release"
    ], verdicts


@pytest.mark.parametrize("gh", ["broken", "absent"])
def test_a_repository_with_no_remote_can_still_read_as_free(tmp_path, gh) -> None:
    """LWSM-1490: with no `origin` there is no remote tag AND no release to
    collide with — releases.md § 4 calls that a legitimate state. The function
    said so for the tag but still asked `gh`, which cannot reach a repository
    that has no remote, so the verdict was a SKIP there forever.
    """
    repo = tmp_path / "work"
    _run("git", "init", "-q", "work", cwd=tmp_path)

    verdicts = _tag_status(repo, "v9.9.9", gh, tmp_path)

    assert verdicts == [
        "OK v9.9.9 is free — no local tag, no remote tag, no release"
    ], verdicts


def test_a_tag_that_exists_blocks(tmp_path) -> None:
    """The check's actual job, so a refusal to answer cannot stand in for it."""
    repo = _repo_with_remote(tmp_path, reachable=True)
    _run("git", "tag", "v9.9.9", cwd=repo)

    verdicts = _tag_status(repo, "v9.9.9", "clean", tmp_path)

    assert any(v.startswith("BLOCK") for v in verdicts), verdicts
    assert not any(v.startswith("OK") for v in verdicts), verdicts


def test_a_tag_only_the_remote_has_blocks(tmp_path) -> None:
    """Pushed from another clone, so this one has no such tag."""
    repo = _repo_with_remote(tmp_path, reachable=True)
    _run("git", "tag", "v9.9.9", cwd=repo)
    _run("git", "push", "-q", "origin", "v9.9.9", cwd=repo)
    _run("git", "tag", "-d", "v9.9.9", cwd=repo)

    assert _tag_status(repo, "v9.9.9", "clean", tmp_path) == [
        "BLOCK tag v9.9.9 is already on the remote — people may have fetched it"
    ]


def test_a_release_already_published_blocks(tmp_path) -> None:
    """With no tag anywhere, so only GitHub's answer can stop it."""
    repo = _repo_with_remote(tmp_path, reachable=True)

    assert _tag_status(repo, "v9.9.9", "published", tmp_path) == [
        "BLOCK release v9.9.9 is already published"
    ]


def test_a_failed_local_tag_query_is_a_skip_and_never_an_all_clear(
    tmp_path,
) -> None:
    """`git tag -l` that failed printed nothing, which read as "no local tag"
    (2026-10-08 review, L10-L3) — LWSM-1265's defect on the local half.
    """
    repo = _repo_with_remote(tmp_path, reachable=True)

    verdicts = _tag_status(repo, "v9.9.9", "clean", tmp_path, git_fails="tag")

    assert any(v.startswith("SKIP") for v in verdicts), verdicts
    assert not any(v.startswith("OK") for v in verdicts), verdicts


def _tree_state(repo: Path, tmp_path: Path, *, git_fails: str | None) -> list[str]:
    """Run the script's OWN `tree_state()`; return its verdicts and TREE_CLEAN."""
    body = re.search(r"^tree_state\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M)
    assert body, "the release script has no tree_state() to run"

    binaries = tmp_path / "bin-tree"
    binaries.mkdir()
    for tool in ("bash", "sed"):
        found = shutil.which(tool)
        assert found, f"{tool} is not on PATH"
        (binaries / tool).symlink_to(found)
    if git_fails:
        _git_failing_on(binaries, git_fails)
    else:
        found = shutil.which("git")
        assert found, "git is not on PATH"
        (binaries / "git").symlink_to(found)

    script = (
        "set -Eeuo pipefail\n"
        'block() { printf "BLOCK %s\\n" "$1"; }\n'
        'skip()  { printf "SKIP %s\\n" "$1"; }\n'
        'ok()    { printf "OK %s\\n" "$1"; }\n'
        f"{body.group(0)}\n"
        "tree_state\n"
        'printf "TREE_CLEAN=%s\\n" "$TREE_CLEAN"'
    )
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [bash, "-c", script],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": str(binaries)},
    )
    assert done.returncode == 0, f"tree_state() failed: {done.stderr}"
    return done.stdout.splitlines()


def test_a_failed_status_query_never_reads_as_a_clean_tree(tmp_path) -> None:
    """`git status --porcelain` that failed printed nothing, which read as a
    clean tree (2026-10-08 review, L10-L3). TREE_CLEAN=1 is what lets
    `--dry-bump` try the bump on HEAD as the tree you have, so a wrong
    "clean" there tests a tree you would not release.
    """
    repo = _repo_with_remote(tmp_path, reachable=True)

    lines = _tree_state(repo, tmp_path, git_fails="status")

    assert "TREE_CLEAN=0" in lines, lines
    assert not any(v.startswith("OK") for v in lines), lines


def test_a_clean_tree_still_reads_as_clean(tmp_path) -> None:
    """The other half: a tree_state() that never said clean would pass above."""
    repo = _repo_with_remote(tmp_path, reachable=True)

    lines = _tree_state(repo, tmp_path, git_fails=None)

    assert lines == ["OK clean", "TREE_CLEAN=1"], lines


# --- LWSM-1264: the dry bump has to unwind from anywhere ----------------------


def _bump_repo(
    tmp_path: Path, *, missing_third: bool = False, post_check: str = ""
) -> Path:
    """Two version-bearing files and a recipe naming both, in that order.

    `missing_third` adds a recipe path that is not in the repository, so the
    write loop fails on its third file. `post_check` goes into the recipe.
    """
    work = tmp_path / "bump"
    work.mkdir()
    _run("git", "init", "-q", ".", cwd=work)
    (work / "first.txt").write_text('version = "0.1.0"\n')
    (work / "second.txt").write_text('version = "0.1.0"\n')
    entry = (
        '{{"path": "{}", "pattern": "version = \\"{{OLD}}\\"",'
        ' "replace": "version = \\"{{NEW}}\\""}}'
    )
    names = ["first.txt", "second.txt"] + (["missing.txt"] if missing_third else [])
    (work / "recipe.json").write_text(
        '{"version_source": "first.txt", "version_pattern": "x", "files": ['
        + ", ".join(entry.format(n) for n in names)
        + "], "
        + f'"post_check": {json.dumps(post_check)}'
        + "}"
    )
    _run("git", "add", "-A", cwd=work)
    _run(
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "commit",
        "-q",
        "-m",
        "first",
        cwd=work,
    )
    return work


def _worktrees(repo: Path) -> list[str]:
    listing = _run("git", "worktree", "list", "--porcelain", cwd=repo)
    return [line for line in listing.splitlines() if line.startswith("worktree ")]


def _dry_bump(repo: Path) -> subprocess.CompletedProcess[str]:
    body = re.search(r"^dry_bump\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M)
    assert body, "the release script has no dry_bump() to run"

    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = (
        "set -Eeuo pipefail\n"
        'fail() { printf "FAILED %s\\n" "$1" >&2; exit 1; }\n'
        "trap 'fail \"dry bump\"' ERR\n"
        'block() { printf "BLOCK %s\\n" "$1"; }\n'
        'skip()  { printf "SKIP %s\\n" "$1"; }\n'
        'ok()    { printf "OK %s\\n" "$1"; }\n'
        f"{_function(RELEASE, 'recipe_py')}\n"
        f"{body.group(0)}\n"
        "dry_bump 0.1.0 0.2.0 recipe.json"
    )
    return subprocess.run(
        [bash, "-c", script], cwd=repo, capture_output=True, text=True, check=False
    )


def test_a_write_that_fails_part_way_leaves_nothing_behind(tmp_path) -> None:
    """The write loop runs under the ERR trap (LWSM-1264).

    A failure on the third file leaves through `fail`, so cleanup placed
    after the loop never runs. Armed on EXIT before the first write, it
    unwinds from anywhere: no half-bumped file, and no worktree left over.
    """
    repo = _bump_repo(tmp_path, missing_third=True)

    done = _dry_bump(repo)

    assert done.returncode != 0, "a missing recipe path was not reported at all"
    assert (repo / "first.txt").read_text() == 'version = "0.1.0"\n', (
        "the user's tree was bumped"
    )
    assert len(_worktrees(repo)) == 1, "the dry-bump worktree was left behind"


def test_a_successful_dry_bump_checks_the_bump_and_leaves_the_tree_alone(
    tmp_path,
) -> None:
    """The normal path: post_check sees the bumped files, the user's do not.

    The post_check greps its own working directory for the new version, so
    this fails if the bump and the check ran in different trees.
    """
    repo = _bump_repo(tmp_path, post_check="grep -q 0.2.0 first.txt second.txt")

    done = _dry_bump(repo)

    assert done.returncode == 0, done.stderr
    assert "bumped first.txt" in done.stdout, done.stdout
    assert "OK post_check passed on the bumped tree" in done.stdout, done.stdout
    for name in ("first.txt", "second.txt"):
        assert (repo / name).read_text() == 'version = "0.1.0"\n', name
    assert len(_worktrees(repo)) == 1, "the dry-bump worktree was left behind"


def test_a_save_made_during_the_dry_bump_is_kept(tmp_path) -> None:
    """LWSM-1510: another session's write during the dry bump survives it.

    The dry bump used to write the user's tree and `git checkout --` the
    recipe paths afterwards. ROADMAP.md is one of them, and a roadmap_log
    render landing in that window was discarded. The post_check here stands
    in for that session, writing a recipe path in the user's tree.
    """
    saved = tmp_path / "bump" / "second.txt"
    repo = _bump_repo(tmp_path, post_check=f"echo saved > {saved}")

    done = _dry_bump(repo)

    assert done.returncode == 0, done.stderr
    assert saved.read_text() == "saved\n", "the other session's save was discarded"


# --- LWSM-1268: the trigger list and the sentence about it -------------------


WORKFLOW_PUSH_ONLY = """\
name: CI
on:
  push:
    branches: [main]
  pull_request:
    branches: [main]
jobs:
  gate:
    runs-on: ubuntu-latest
"""

WORKFLOW_WITH_TAGS = """\
name: CI
on:
  push:
    branches: [main]
    tags: ['v*']
jobs:
  gate:
    runs-on: ubuntu-latest
"""

WORKFLOW_JOB_NAMED_RELEASE = """\
name: CI
on:
  push:
    branches: [main]
jobs:
  release:
    runs-on: ubuntu-latest
"""


def _release_triggers(tmp_path: Path, workflow: str) -> str:
    body = re.search(
        r"^release_triggers\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M
    )
    assert body, "the release script has no release_triggers() to run"

    workflows = tmp_path / "workflows"
    workflows.mkdir(exist_ok=True)
    (workflows / "ci.yml").write_text(workflow)

    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [
            bash,
            "-c",
            f'set -Eeuo pipefail\n{body.group(0)}\nrelease_triggers "$1"',
            "_",
            str(workflows),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout


def test_a_job_named_release_is_not_a_release_trigger(tmp_path) -> None:
    """`^\\s+release:` matches a JOB called release (LWSM-1268).

    A job may legitimately be named that, and reading it as a trigger tells the
    author a release will cost a CI run it will not cost. Only the `on:` block
    answers the question being asked.
    """
    assert "release" not in _release_triggers(tmp_path, WORKFLOW_JOB_NAMED_RELEASE)


def test_a_tag_trigger_is_reported_once_it_exists(tmp_path) -> None:
    """The count and the sentence were unrelated: adding a `tags:` trigger
    moved the number and left the words saying there was no tag trigger."""
    assert "tag push" in _release_triggers(tmp_path, WORKFLOW_WITH_TAGS)


def test_a_push_only_workflow_declares_no_tag_or_release_trigger(tmp_path) -> None:
    """This project's own shape, so the reassuring sentence is still earned."""
    triggers = _release_triggers(tmp_path, WORKFLOW_PUSH_ONLY)

    assert "branch push" in triggers
    assert "tag push" not in triggers
    assert "release published" not in triggers


def test_a_one_line_on_is_read(tmp_path) -> None:
    """`on: [push, release]` was skipped outright by the block reader, so the
    script said "no tag trigger" about a workflow that has both (2026-10-01
    review, L7-L3).

    Dies on dropping the one-line branch of the `on:` reader.
    """
    triggers = _release_triggers(
        tmp_path, "name: CI\non: [push, release]\njobs:\n  a:\n    runs-on: x\n"
    )
    assert "tag push" in triggers
    assert "release published" in triggers


def test_a_push_with_no_filter_fires_on_tags(tmp_path) -> None:
    """A bare `push:` runs for every branch and every tag, and a `branches:`
    under `pull_request:` filters nothing on push (L7-L3).

    Dies on reading filters from the whole `on:` block instead of `push:`'s.
    """
    workflow = """\
name: CI
on:
  push:
  pull_request:
    branches: [main]
jobs:
  gate:
    runs-on: ubuntu-latest
"""
    assert "tag push" in _release_triggers(tmp_path, workflow)


def test_one_workflow_s_filter_does_not_hide_another_s_bare_push(tmp_path) -> None:
    """LWSM-1639: every workflow's `on:` block was read as one, so `branches:`
    in one file read as a filter on another file's bare `push:`, and the tag
    push that file runs on went unreported.

    Dies on reading the filters of all workflows together.
    """
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "all.yml").write_text(
        "name: All\non:\n  push:\njobs:\n  a:\n    runs-on: x\n"
    )
    assert _release_triggers(tmp_path, WORKFLOW_PUSH_ONLY) == "branch push, tag push"


def test_a_workflow_in_a_yaml_file_is_read_too(tmp_path) -> None:
    """LWSM-1672. GitHub runs `.yaml` as it runs `.yml`, so a tag trigger in one
    was left out and the release commit's push was called the only run."""
    workflows = tmp_path / "workflows"
    workflows.mkdir()
    (workflows / "publish.yaml").write_text(WORKFLOW_WITH_TAGS)
    assert "tag push" in _release_triggers(tmp_path, WORKFLOW_PUSH_ONLY)


def _changelog_content_lines(tmp_path: Path, changelog: str) -> int:
    """What the script's OWN `changelog_content_lines()` counts for 0.1.0."""
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [
            bash,
            "-c",
            "set -Eeuo pipefail\n"
            f"{_function(RELEASE, 'changelog_heading_re')}\n"
            f"{_function(RELEASE, 'changelog_content_lines')}\n"
            "changelog_content_lines 0.1.0",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr
    return int(done.stdout)


@pytest.mark.parametrize(
    ("body", "lines"),
    [
        ("### Added\n\n### Fixed\n", 0),
        ("### Added\n\n- **A thing** (LWSM-1234).\n  #12 is related.\n", 2),
    ],
    ids=["subheadings-only", "an-entry"],
)
def test_subheadings_alone_leave_a_release_section_empty(tmp_path, body, lines) -> None:
    """LWSM-1639: a dated section holding only `### Added` counted as having
    content, so a release with no notes passed the "dated but empty" stop.

    Dies on counting heading lines.
    """
    changelog = f"## [0.1.0] — 2026-10-01\n\n{body}\n## [0.0.9] — 2026-09-01\n\n- x\n"
    assert _changelog_content_lines(tmp_path, changelog) == lines


def _cited_ids(tmp_path: Path, changelog: str, *, env: dict | None = None) -> list[str]:
    body = re.search(r"^cited_ids\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M)
    assert body, "the release script has no cited_ids() to run"
    (tmp_path / "CHANGELOG.md").write_text(changelog, encoding="utf-8")
    (tmp_path / "ROADMAP.md").write_text(
        "- ✅ [LWSM-1234] **Shipped.**\n", encoding="utf-8"
    )
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [
            bash,
            "-c",
            "set -Eeuo pipefail\n"
            f"{_function(RELEASE, 'changelog_heading_re')}\n"
            f"{body.group(0)}\ncited_ids 0.1.0",
        ],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=env,
    )
    assert done.returncode == 0, done.stderr
    return done.stdout.split()


def test_only_this_roadmap_s_ids_count_as_shipping_claims(tmp_path) -> None:
    """Any ID-shaped token counted, so an advisory id or `UTF-8` on a bullet
    each became a "cited as shipped but in no roadmap" BLOCKER (L7-M5).
    Continuation prose stays a cross-reference.

    Dies on matching ID-shaped tokens without the roadmap's prefixes.
    """
    changelog = (
        "## [0.1.0] — 2026-10-01\n\n"
        "- **Fixed a thing** (LWSM-1234), see GHSA-4gg8-xxxx and UTF-8.\n"
        "  Also relates to LWSM-9999.\n"
    )
    assert _cited_ids(tmp_path, changelog) == ["LWSM-1234"]


@pytest.mark.parametrize("between", ["/", " ", ","])
def test_ids_one_character_apart_are_all_read(tmp_path, between) -> None:
    """LWSM-1639: the match took the character after an id with it, so the next
    id had no separator left before it and was skipped. An unshipped one then
    went unchecked under "all N cited IDs are ✅".

    Dies on a pattern that consumes the separators.
    """
    ids = ["LWSM-1", "LWSM-2", "LWSM-3"]
    changelog = f"## [0.1.0] — 2026-10-01\n\n- **Things** ({between.join(ids)}).\n"
    assert _cited_ids(tmp_path, changelog) == ids


def test_citations_are_read_only_from_a_fully_dated_heading(tmp_path) -> None:
    """The section check wants `YYYY-MM-DD` and the citation reader took any
    digit, so a heading the first rejected still had its bullets read as claims.
    One heading pattern now serves both.

    Dies on a heading pattern in `cited_ids` looser than the section check.
    """
    changelog = "## [0.1.0] - 2026-1\n\n- **A thing** (LWSM-1234).\n"
    assert _cited_ids(tmp_path, changelog) == []


def test_a_decision_record_link_is_not_a_roadmap_prefix(tmp_path) -> None:
    """LWSM-1535. The roadmap's prose links `[ADR-0003](...)`, so ADR became a
    prefix and a changelog bullet naming ADR-0003 was a "cited as shipped but
    not ✅" BLOCKER. Only an item line issues a prefix.

    Dies on taking prefixes from every bracketed token.
    """
    changelog = (
        "## [0.1.0] — 2026-10-01\n\n"
        "- **Signed updates** (LWSM-1234), as ADR-0003 decided.\n"
    )
    (tmp_path / "docs").mkdir()
    (tmp_path / "docs/roadmap").mkdir()
    (tmp_path / "docs/roadmap/old.md").write_text(
        "**Theme:** the buttons. [ADR-0003](docs/decisions/0003.md)\n",
        encoding="utf-8",
    )
    assert _cited_ids(tmp_path, changelog) == ["LWSM-1234"]


def _item_line(tmp_path: Path, roadmap: str) -> str:
    """Run the script's OWN `item_line()` for LWSM-7 over `roadmap`."""
    (tmp_path / "ROADMAP.md").write_text(roadmap, encoding="utf-8")
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [bash, "-c", f"{_function(RELEASE, 'item_line')}\nitem_line LWSM-7"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=True,
    )
    return done.stdout


@pytest.mark.parametrize(("mark", "shipped"), [("✅", 0), ("📋", 1)])
def test_only_an_item_s_own_mark_says_it_shipped(tmp_path, mark, shipped) -> None:
    """LWSM-1672. An open item whose headline holds ✅ passed as shipped. The line is
    `item_line`'s own, found in an archive, where grep would name the file first."""
    archive = tmp_path / "docs/roadmap"
    archive.mkdir(parents=True)
    (archive / "old.md").write_text(f"- {mark} [LWSM-7] **Show ✅ on a row.**\n")
    line = _item_line(tmp_path, "# Roadmap\n").strip()
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = f'{_function(RELEASE, "is_shipped")}\nis_shipped "$1"'
    done = subprocess.run([bash, "-c", script, "_", line], check=False)
    assert done.returncode == shipped


def test_the_item_line_is_found_past_a_prose_mention_of_the_id(tmp_path) -> None:
    """LWSM-1535. `grep -m1 -F "[ID]"` returned the first line naming the id,
    which may be another item's prose: a 📋 item read as ✅ when that prose
    carried the mark, and a ✅ item read as unshipped when it did not.

    Dies on matching any line that merely holds `[LWSM-7]`.
    """
    roadmap = (
        "- ✅ [LWSM-3] **Other.** Needed [LWSM-7] first, which is still\n"
        "  open. See also - ✅ [LWSM-7] in prose.\n"
        "- 📋 [LWSM-7] **The open item.**\n"
    )
    assert "📋" in _item_line(tmp_path, roadmap)
    assert "✅" not in _item_line(tmp_path, roadmap)


def test_the_em_dash_heading_is_found_under_the_c_locale(tmp_path) -> None:
    """`[—-]` matched the three-byte em dash as one character only under a
    UTF-8 locale; under `LC_ALL=C` the dated section was not found (L7-L2).

    Dies on going back to a bracket expression.
    """
    import os

    changelog = "## [0.1.0] — 2026-10-01\n\n- **Fixed** (LWSM-1234)\n"
    env = {**os.environ, "LC_ALL": "C"}
    assert _cited_ids(tmp_path, changelog, env=env) == ["LWSM-1234"]


# --- LWSM-1284: what the argument loop admits ---------------------------------


def _run_release_alone(
    tmp_path: Path, *args: str, path: str | None = None
) -> subprocess.CompletedProcess[str]:
    """Run a copy of the script with nothing of the project beside it but
    `lib.sh`, so one that gets past the guard under test finds nothing to check,
    build or sign, and stops there."""
    scripts = tmp_path / "alone/scripts"
    scripts.mkdir(parents=True)
    for script in (RELEASE, REPO / "scripts/lib.sh"):
        shutil.copy(script, scripts)
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    return subprocess.run(
        [bash, str(scripts / RELEASE.name), *args],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env=None if path is None else {**os.environ, "PATH": path},
    )


@pytest.mark.parametrize(
    "arg",
    ["1.2.3'+__import__('os').getcwd()+'", "1.2.3|.*", "1x.2.3", "1.2.3-beta"],
)
def test_a_version_that_is_not_one_is_refused_before_anything_runs(
    tmp_path, arg
) -> None:
    """The old `[0-9]*.[0-9]*.[0-9]*` glob admitted each of these, and the
    first then reached Python source through string interpolation. The loop
    refuses before any check runs, so this touches nothing."""
    result = _run_release_alone(tmp_path, arg)
    assert result.returncode == 2, result.stderr
    assert "unknown argument" in result.stderr


@pytest.mark.parametrize("arg", ["0.2.0-rc.1", "1.0.0-rc.12"])
def test_a_release_candidate_is_refused_with_its_reason(tmp_path, arg) -> None:
    """LWSM-1355, decided by the user 2026-10-01: refuse `-rc.N` until a
    pre-release is wanted. The loop used to admit it, and the version recipe
    and `check-version-drift.sh` read `X.Y.Z` only, so the post-check then
    reported "no version found" and a pre-release could never pass."""
    result = _run_release_alone(tmp_path, arg)
    assert result.returncode == 2, result.stderr
    assert "release candidates are not supported" in result.stderr
    assert "unknown argument" not in result.stderr


def test_a_missing_python_is_named_rather_than_blamed_on_the_recipe(tmp_path) -> None:
    """Every check reads the recipe through python3, so its absence surfaced as
    "recipe is not in the dialect cut-release reads"."""
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for tool in ("bash", "dirname", "git"):
        (bin_dir / tool).symlink_to(shutil.which(tool))
    result = _run_release_alone(tmp_path, path=str(bin_dir))
    assert result.returncode == 2, result.stderr
    assert "python3 is not on PATH" in result.stderr


# --- LWSM-1347: the CI tool pins against their latest releases ---------------


def _pin_status(tmp_path: Path, answer: str | None, pinned: str = "1.2.3") -> list[str]:
    """Run the script's OWN `pin_status()` against a `gh` answering `answer`
    as the latest tag (None: a gh that fails), in a tree pinning `pinned`.

    The failing `gh` prints the error body on stdout, as `gh api` does for an
    HTTP error, `--jq` or not (measured 2026-12-22)."""
    body = re.search(r"^pin_status\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M)
    assert body, "the release script has no pin_status() to run"
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/ci-tools.env").write_text(f"TOOL_VERSION={pinned}\n")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    for tool in ("bash", "sed"):
        found = shutil.which(tool)
        assert found, f"{tool} is not on PATH"
        (binaries / tool).symlink_to(found)
    stub = binaries / "gh"
    stub.write_text(
        "#!/usr/bin/env bash\n"
        '[ "$*" = "api repos/owner/tool/releases/latest --jq .tag_name" ] || exit 1\n'
        + (
            f"echo {answer}\n"
            if answer is not None
            else """echo '{"message":"Not Found","status":"404"}'; exit 1\n"""
        )
    )
    stub.chmod(0o755)
    script = (
        "set -Eeuo pipefail\n"
        'warn() { printf "WARN %s\\n" "$1"; }\n'
        'skip() { printf "SKIP %s\\n" "$1"; }\n'
        'ok()   { printf "OK %s\\n" "$1"; }\n'
        f"{body.group(0)}\n"
        'pin_status "$1" "$2"'
    )
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    done = subprocess.run(
        [bash, "-c", script, "_", "TOOL_VERSION", "owner/tool"],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": str(binaries)},
    )
    assert done.returncode == 0, f"pin_status() failed: {done.stderr}"
    return done.stdout.splitlines()


def test_a_pin_at_the_latest_release_is_ok(tmp_path) -> None:
    """A `v` prefix on the tag is not a difference: shellcheck tags `v0.11.0`
    and pins `0.11.0`."""
    (line,) = _pin_status(tmp_path, "v1.2.3")
    assert line.startswith("OK ")


def test_a_pin_behind_its_latest_release_warns(tmp_path) -> None:
    """LWSM-1347: a warning naming both versions, never a blocker."""
    (line,) = _pin_status(tmp_path, "1.2.13")
    assert (
        line
        == "WARN TOOL_VERSION is pinned at 1.2.3; owner/tool's latest release is 1.2.13"
    )


def test_a_failed_lookup_is_a_skip_and_never_up_to_date(tmp_path) -> None:
    """The script's one rule: "not checked" must not read as "clear".

    Dies on keeping what a failed `gh api` printed (LWSM-1639): the error body
    then read as a newer release."""
    (line,) = _pin_status(tmp_path, None)
    assert line.startswith("SKIP ")


def test_every_pin_in_the_tools_file_is_checked() -> None:
    """A pin added to scripts/ci-tools.env without a TOOL_REPOS row would never
    be checked, silently. SHA256 lines pin an artifact, not a version."""
    pinned = set(
        re.findall(
            r"^(\w+_VERSION)=", (REPO / "scripts/ci-tools.env").read_text(), re.M
        )
    )
    checked = set(re.findall(r'^\s+"(\w+_VERSION) ', RELEASE.read_text(), re.M))
    assert pinned and pinned == checked


# --- LWSM-1052: the AppImage builds and starts before anything is tagged -----


def _appimage_status(
    tmp_path: Path,
    *,
    runner: str | None,
    build_exit: int,
    uv: bool = True,
    info_exit: int = 0,
    flock: bool = True,
    python_exit: int = 0,
) -> list[str]:
    """Run the script's OWN `appimage_status()` in a tree whose
    `scripts/build-appimage.sh` exits `build_exit`, with `runner` (podman,
    docker, or None for neither) the only container tool on PATH. `uv` says
    whether a `uv` is on PATH too; `info_exit` is what `<runner> info` exits
    (non-zero is a daemon that is not running). `flock` says whether one is on
    PATH; `python_exit` is what the `python3 -c 'import tomllib'` probe exits
    (non-zero is a python older than 3.11)."""
    body = re.search(
        r"^appimage_status\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M
    )
    assert body, "the release script has no appimage_status() to run"
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts/build-appimage.sh").write_text(f"exit {build_exit}\n")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    (binaries / "bash").symlink_to(bash)
    if runner:
        stub = binaries / runner
        stub.write_text(f'#!/bin/sh\n[ "$1" = info ] && exit {info_exit}\nexit 0\n')
        stub.chmod(0o755)
    if uv:
        uv_stub = binaries / "uv"
        uv_stub.write_text("#!/bin/sh\nexit 0\n")
        uv_stub.chmod(0o755)
    if flock:
        flock_stub = binaries / "flock"
        flock_stub.write_text("#!/bin/sh\nexit 0\n")
        flock_stub.chmod(0o755)
    python_stub = binaries / "python3"
    python_stub.write_text(f"#!/bin/sh\nexit {python_exit}\n")
    python_stub.chmod(0o755)
    script = (
        "set -Eeuo pipefail\n"
        'block() { printf "BLOCK %s\\n" "$1"; }\n'
        'skip()  { printf "SKIP %s\\n" "$1"; }\n'
        'ok()    { printf "OK %s\\n" "$1"; }\n'
        f"{body.group(0)}\n"
        "appimage_status"
    )
    done = subprocess.run(
        [bash, "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": str(binaries)},
    )
    assert done.returncode == 0, f"appimage_status() failed: {done.stderr}"
    return done.stdout.splitlines()


@pytest.mark.parametrize("runner", ["podman", "docker"])
def test_an_appimage_that_builds_and_starts_is_ok(tmp_path, runner) -> None:
    (line,) = _appimage_status(tmp_path, runner=runner, build_exit=0)
    assert line.startswith("OK ")


def test_an_appimage_that_fails_blocks_the_release(tmp_path) -> None:
    """The point of LWSM-1052: a broken AppImage stops the release here, not
    in the release workflow after the tag and release are public."""
    (line,) = _appimage_status(tmp_path, runner="podman", build_exit=1)
    assert line.startswith("BLOCK ")


def test_no_container_runner_is_a_skip_and_never_ok(tmp_path) -> None:
    """The script's one rule: "not checked" must not read as "clear". The
    build is not attempted, so its stub's exit code does not matter."""
    (line,) = _appimage_status(tmp_path, runner=None, build_exit=0)
    assert line.startswith("SKIP ")


def test_a_missing_uv_is_a_skip_and_never_a_blocked_appimage(tmp_path) -> None:
    """LWSM-1547. No `uv` means the build could not run, which is not the same
    as a build that failed. The build's stub would exit 1, so a BLOCK here
    means the script tried it anyway."""
    (line,) = _appimage_status(tmp_path, runner="podman", build_exit=1, uv=False)
    assert line.startswith("SKIP ")


@pytest.mark.parametrize("runner", ["podman", "docker"])
def test_a_container_runner_that_cannot_run_is_a_skip(tmp_path, runner) -> None:
    """LWSM-1547. A stopped docker daemon is installed but cannot build; the
    check could not run, so it is a SKIP, not a BLOCK."""
    (line,) = _appimage_status(tmp_path, runner=runner, build_exit=1, info_exit=1)
    assert line.startswith("SKIP ")


@pytest.mark.parametrize(
    ("missing"), ["flock", "python"], ids=["no-flock", "python-before-3.11"]
)
def test_a_build_script_prerequisite_that_is_missing_is_a_skip(
    tmp_path, missing
) -> None:
    """LWSM-1574. build-appimage.sh needs `flock` and a python with `tomllib`.
    Without either it dies before building, which is a check that could not
    run: a SKIP, not a BLOCK. The build's stub would exit 1."""
    (line,) = _appimage_status(
        tmp_path,
        runner="podman",
        build_exit=1,
        flock=missing != "flock",
        python_exit=1 if missing == "python" else 0,
    )
    assert line.startswith("SKIP "), line


# --- LWSM-1545: the AppImage build's lock and file ownership -----------------

BUILD = REPO / "scripts/build-appimage.sh"
IN_CONTAINER = REPO / "scripts/_appimage-build.sh"


def _function(script: Path, name: str) -> str:
    body = re.search(rf"^{name}\(\) \{{.*?^\}}$", script.read_text(), re.S | re.M)
    assert body, f"{script.name} has no {name}() to run"
    return body.group(0)


def _waits_for(lock: Path) -> bool:
    """Whether some process is blocked asking for `lock`, as the kernel lists it
    (`-> FLOCK ... <device>:<inode>`)."""
    inode = f":{lock.stat().st_ino} "
    return any(
        "-> FLOCK" in line and inode in line
        for line in Path("/proc/locks").read_text().splitlines()
    )


def test_a_second_build_waits_for_the_first(tmp_path) -> None:
    """LWSM-1545. Two builds share dist/.appimage-build, the smoke image tag and
    the output file, so the second must wait and say so.

    Dies on removing the flock, or on taking it non-blocking and carrying on.
    """
    import fcntl

    lock = tmp_path / "build.lock"
    script = f'{_function(BUILD, "take_build_lock")}\ntake_build_lock "$1"'
    argv = ["bash", "-c", script, "_", str(lock)]
    with lock.open("w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        second = subprocess.Popen(argv, stderr=subprocess.PIPE, text=True)
        while second.poll() is None and not _waits_for(lock):
            time.sleep(0.05)
        assert second.returncode is None, "the second build did not wait"
    _, said = second.communicate()
    assert second.returncode == 0, said
    assert "waiting" in said

    free = subprocess.run(argv, capture_output=True, text=True, check=False)
    assert free.returncode == 0, free.stderr
    assert free.stderr == ""


def test_a_build_hands_its_files_back_to_the_user_who_ran_it(tmp_path) -> None:
    """LWSM-1545. Under rootful docker the container's root owns what it
    writes. The function must give /work and the AppImage the owner of the
    bind-mounted /work, which is the host user's under docker and root's (a
    no-op) under rootless podman. Stand-ins record what `stat` and `chown` were
    asked, and `stat` answers an owner nothing here has.

    Dies on dropping the chown, on chowning the wrong paths, or on taking the
    owner from anywhere but the mount.
    """
    work = tmp_path / "work"
    out = tmp_path / "out"
    work.mkdir()
    out.mkdir()
    (out / "x.AppImage").write_text("")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    record = tmp_path / "calls"
    (binaries / "chown").write_text(f'#!/bin/sh\necho chown "$@" >> {record}\n')
    (binaries / "chown").chmod(0o755)
    (binaries / "stat").write_text(
        f'#!/bin/sh\necho stat "$@" >> {record}\necho 4242:4343\n'
    )
    (binaries / "stat").chmod(0o755)
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = (
        f"{_function(IN_CONTAINER, 'hand_back_ownership')}\n"
        'hand_back_ownership "$1" "$2" "$3"'
    )
    subprocess.run(
        [bash, "-c", script, "_", str(work), str(out), "x.AppImage"],
        check=True,
        env={**os.environ, "PATH": f"{binaries}:/usr/bin"},
    )
    assert record.read_text().splitlines() == [
        f"stat -c %u:%g {work}",
        f"chown -R 4242:4343 {work}",
        f"chown 4242:4343 {out / 'x.AppImage'}",
    ]


def test_the_container_script_hands_ownership_back_even_when_it_fails() -> None:
    """The function is useless unless it runs on every exit, so it is trapped."""
    text = IN_CONTAINER.read_text()
    assert re.search(r"^trap .*hand_back_ownership.* EXIT$", text, re.M), text


# --- LWSM-1548: the release signing key stops a release it cannot sign -------


MISMATCH = "the signing key is missing or does not match the committed public key"


def test_the_mismatch_line_is_the_one_sign_release_prints() -> None:
    """`signing_key_status` BLOCKs only on check-key's own mismatch line, so the
    line it matches and the line `sign-release.py` prints are one pair."""
    assert f'print("{MISMATCH}")' in (REPO / "scripts/sign-release.py").read_text()


def _signing_key_status(
    tmp_path: Path, *, uv_exit: int | None, uv_says: str = ""
) -> list[str]:
    """Run the script's OWN `signing_key_status()` with a stub `uv` that prints
    `uv_says` and exits `uv_exit`, or no `uv` at all for None."""
    body = re.search(
        r"^signing_key_status\(\) \{.*?^\}$", RELEASE.read_text(), re.S | re.M
    )
    assert body, "the release script has no signing_key_status() to run"
    binaries = tmp_path / "bin"
    binaries.mkdir()
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    (binaries / "bash").symlink_to(bash)
    if uv_exit is not None:
        stub = binaries / "uv"
        stub.write_text(
            f"#!/bin/sh\necho \"$*\" > '{tmp_path}/uv-args'\n"
            f"echo '{uv_says}'\nexit {uv_exit}\n"
        )
        stub.chmod(0o755)
    script = (
        "set -Eeuo pipefail\n"
        'block() { printf "BLOCK %s\\n" "$1"; }\n'
        'skip()  { printf "SKIP %s\\n" "$1"; }\n'
        'ok()    { printf "OK %s\\n" "$1"; }\n'
        f"{body.group(0)}\n"
        "signing_key_status"
    )
    done = subprocess.run(
        [bash, "-c", script],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": str(binaries)},
    )
    assert done.returncode == 0, f"signing_key_status() failed: {done.stderr}"
    return done.stdout.splitlines()


@pytest.mark.parametrize(
    ("uv_exit", "uv_says", "verdict"),
    [
        (0, "the signing key matches the committed public key", "OK "),
        (1, MISMATCH, "BLOCK "),
        (None, "", "SKIP "),
        # LWSM-1574. `uv` failing (no network, a broken environment) and a
        # Python error also exit 1 or 2, and say nothing of the key.
        (1, "error: failed to resolve", "SKIP "),
        (2, "Traceback (most recent call last)", "SKIP "),
        (1, "", "SKIP "),
        (2, MISMATCH, "SKIP "),
    ],
    ids=[
        "matches",
        "missing-or-wrong",
        "no-uv",
        "uv-failed-exit-1",
        "python-error",
        "silent-exit-1",
        "wrong-exit-code",
    ],
)
def test_the_signing_key_check_blocks_a_release_it_cannot_sign(
    tmp_path, uv_exit, uv_says, verdict
) -> None:
    line = _signing_key_status(tmp_path, uv_exit=uv_exit, uv_says=uv_says)[-1]
    assert line.startswith(verdict), line


def test_the_signing_key_check_cannot_rewrite_the_lock_file(tmp_path) -> None:
    """LWSM-1639: plain `uv run` re-locks a stale `uv.lock`, a tracked file, and
    this script promises to change nothing git tracks.

    Dies on dropping `--locked`, and on asking for anything but the key check:
    the stand-in `uv` answers whatever it is asked.
    """
    line = _signing_key_status(tmp_path, uv_exit=0)
    assert line[-1].startswith("OK "), line
    asked = (tmp_path / "uv-args").read_text().split()
    assert "--locked" in asked
    assert asked[-2:] == ["scripts/sign-release.py", "check-key"]


# --- LWSM-1544: the smoke checks the display plugins and both Debians --------

SMOKE = REPO / "scripts/_appimage-smoke.sh"


def _code(script: Path) -> str:
    """The script without its comment lines, which run nothing."""
    lines = script.read_text().splitlines(keepends=True)
    return "".join(line for line in lines if not line.lstrip().startswith("#"))


def _check_plugins(tmp_path: Path, *, ldd_says: str, plugins: bool = True):
    """Run the smoke script's OWN `check_platform_plugins()` over a fake bundle
    whose stand-in `ldd` prints `ldd_says` for every plugin."""
    bundle = tmp_path / "squashfs-root/usr/lib/lwsm/_internal/PySide6/Qt"
    (bundle / "plugins/platforms").mkdir(parents=True)
    (bundle / "lib").mkdir()
    if plugins:
        (bundle / "plugins/platforms/libqxcb.so").write_text("")
        (bundle / "plugins/platforms/libqwayland-generic.so").write_text("")
    binaries = tmp_path / "bin"
    binaries.mkdir()
    (binaries / "ldd").write_text(f"#!/bin/sh\ncat <<'EOF'\n{ldd_says}\nEOF\n")
    (binaries / "ldd").chmod(0o755)
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = (
        'fail() { echo "FAIL $*" >&2; exit 1; }\n'
        f"{_function(SMOKE, 'check_platform_plugins')}\n"
        'check_platform_plugins "$1"'
    )
    return subprocess.run(
        [bash, "-c", script, "_", str(tmp_path / "squashfs-root")],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": f"{binaries}:{os.environ['PATH']}"},
    )


def test_a_platform_plugin_with_a_missing_library_fails_the_smoke(tmp_path) -> None:
    """LWSM-1544. The offscreen launch never loads libqxcb or libqwayland, so
    their libraries are checked with `ldd`.

    Dies on dropping the `not found` match, or on ignoring ldd's verdict.
    """
    done = _check_plugins(
        tmp_path,
        ldd_says="\tlibxkbcommon-x11.so.0 => not found\n\tlibc.so.6 => /lib/libc.so.6",
    )
    assert done.returncode == 1, done.stdout
    assert "libxkbcommon-x11.so.0" in done.stderr
    assert "libqxcb.so" in done.stderr


def test_platform_plugins_that_resolve_pass(tmp_path) -> None:
    done = _check_plugins(tmp_path, ldd_says="\tlibc.so.6 => /lib/libc.so.6")
    assert done.returncode == 0, done.stderr
    assert "platform plugins OK" in done.stdout


def test_a_bundle_with_no_platform_plugin_fails_the_smoke(tmp_path) -> None:
    """A check that finds nothing to check must not pass."""
    done = _check_plugins(tmp_path, ldd_says="", plugins=False)
    assert done.returncode == 1, done.stdout


def test_the_smoke_runs_the_plugin_check_after_the_launch() -> None:
    """The function is useless unless it is called, on the extracted bundle."""
    text = _code(SMOKE)
    call = text.find('\ncheck_platform_plugins "$EXTRACT')
    assert call > text.index('echo "smoke: launch OK'), (
        "the check does not run, or runs before the launch"
    )
    assert "--appimage-extract" in text


def test_the_smoke_looks_for_qt_s_own_translations() -> None:
    """LWSM-1554. Without them a message box's buttons stay English, and the app
    says nothing. The folder is where PyInstaller's PySide6 hook puts them."""
    assert "PySide6/Qt/translations/qtbase_*.qm" in _code(SMOKE)


def test_the_appimage_carries_the_translations() -> None:
    """LWSM-1554. Built before the freeze, added where the app looks, and looked
    for in what was frozen."""
    from lwsm import language

    where = "/".join(language.TRANSLATIONS_DIR.parts[-2:])
    text = _code(IN_CONTAINER)
    built = text.index("scripts/translations.sh build")
    added = text.index(f"--add-data /tmp/translations:{where}")
    assert built < added < text.index("\npyinstaller --onedir")
    assert text.index('"${TRANSLATION_ARGS[@]}"') > added
    assert f"*/{where}/" in text


def test_the_smoke_image_carries_the_two_host_libraries() -> None:
    """The xcb and wayland plugins are otherwise left to the host by design."""
    lines = re.findall(r"^SMOKE_PACKAGES\+?=.*$", BUILD.read_text(), re.M)
    script = "\n".join([*lines, 'echo "$SMOKE_PACKAGES"'])
    done = subprocess.run(
        ["bash", "-c", script], capture_output=True, text=True, check=True
    )
    assert {"libxkbcommon-x11-0", "libwayland-cursor0"} <= set(done.stdout.split())


def _smoke_on(tmp_path: Path, release: str, base: str) -> list[str]:
    """Run the build script's OWN `smoke_on()` with a stand-in container
    runner; return what the runner was asked, one call per line, with the
    Dockerfile it was fed."""
    binaries = tmp_path / "bin"
    binaries.mkdir(parents=True)
    record = tmp_path / "runner.log"
    (binaries / "runner").write_text(
        f'#!/bin/sh\necho "$@" >> {record}\n'
        f'[ "$1" = build ] && cat >> {record}\nexit 0\n'
    )
    (binaries / "runner").chmod(0o755)
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = (
        "set -euo pipefail\n"
        f"RUNNER={binaries}/runner WORK=/w DIST=/d ROOT=/r\n"
        "APPIMAGE=a.AppImage VERSION=1\n"
        'SMOKE_PACKAGES="pkg-a pkg-b"\n'
        f"{_function(BUILD, 'smoke_on')}\n"
        'smoke_on "$1" "$2"'
    )
    subprocess.run([bash, "-c", script, "_", release, base], check=True)
    return record.read_text().splitlines()


def test_the_smoke_image_is_built_from_an_empty_context(tmp_path) -> None:
    """LWSM-1574. The smoke Dockerfile copies nothing, so the build context must
    not be the work directory with the tools and caches (tens of MB, sent
    twice)."""
    (build,) = [
        line for line in _smoke_on(tmp_path, "13", "base") if line.startswith("build ")
    ]
    context = build.split()[-1]
    assert context == "/w/empty", build
    assert re.search(r'^mkdir -p .*"\$WORK/empty"', BUILD.read_text(), re.M)


def test_each_debian_gets_its_own_image_and_its_own_smoke_run(tmp_path) -> None:
    """LWSM-1544. Two releases must not share a tag, and the image a release is
    built from must be the one its smoke runs in.

    Dies on a shared tag, or on running the smoke in the other image.
    """
    seen = {}
    for release, base in (("13", "base@sha256:13"), ("12", "base@sha256:12")):
        calls = _smoke_on(tmp_path / release, release, base)
        build = next(c for c in calls if c.startswith("build "))
        run = next(c for c in calls if c.startswith("run "))
        tag = build.split("-t ")[1].split()[0]
        assert tag.endswith(f":{release}"), build
        assert f"FROM {base}" in calls, calls
        assert "pkg-a pkg-b" in "\n".join(calls)
        assert f" {tag} bash /scripts/_appimage-smoke.sh /artifact/a.AppImage 1" in run
        seen[release] = tag
    assert seen["13"] != seen["12"]


def test_both_debians_are_smoked_from_digest_pins() -> None:
    """The README promises Debian 12; the smoke covers it and Debian 13, each
    pinned by digest."""
    text = BUILD.read_text()
    pins = {
        m.group(1): m.group(2)
        for m in re.finditer(
            r'^SMOKE_BASE_(\d+)="docker\.io/library/debian@(sha256:[0-9a-f]{64})"$',
            text,
            re.M,
        )
    }
    assert set(pins) == {"13", "12"}, pins
    assert len(set(pins.values())) == 2
    assert re.search(r'^smoke_on 13 "\$SMOKE_BASE_13"$', text, re.M)
    assert re.search(r'^smoke_on 12 "\$SMOKE_BASE_12"$', text, re.M)


def test_the_appimage_is_written_under_a_temporary_name_and_renamed() -> None:
    """LWSM-1574. A killed or disk-full build must not leave a truncated file
    under the real name: the tool writes `.part` and `mv` publishes it once the
    tool has exited 0."""
    text = IN_CONTAINER.read_text()
    tool = re.search(r'^ARCH=x86_64 "\$TOOL".*?\n.*$', text, re.M)
    assert tool and '"/out/$APPIMAGE.part"' in tool.group(0), text
    assert re.search(r'^mv "/out/\$APPIMAGE.part" "/out/\$APPIMAGE"$', text, re.M)
    assert 'rm -f "$DIST/$APPIMAGE" "$DIST/$APPIMAGE.part"' in BUILD.read_text()


def test_a_failed_build_leaves_no_partial_file_behind(tmp_path) -> None:
    """LWSM-1574. The exit handler removes a leftover `.part`, which under
    rootful docker would be root's and the user could not delete."""
    out = tmp_path / "out"
    work = tmp_path / "work"
    out.mkdir()
    work.mkdir()
    (out / "x.AppImage.part").write_text("half")
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = (
        f"{_function(IN_CONTAINER, 'hand_back_ownership')}\n"
        'hand_back_ownership "$1" "$2" "$3"'
    )
    subprocess.run(
        [bash, "-c", script, "_", str(work), str(out), "x.AppImage"], check=True
    )
    assert not (out / "x.AppImage.part").exists()


# --- LWSM-1709: the whole script, so each check above is one it really makes --


def _release_checkout(tmp_path: Path, *, ready: bool) -> Path:
    """A committed project at 0.1.0 with a dated 0.2.0 section and a bare
    `origin` on disk. With `ready` false, everything a release stops on is wrong
    at once."""
    root = tmp_path / "project"
    (root / "scripts").mkdir(parents=True)
    for name in ("local-release.sh", "lib.sh", "check-version-drift.sh"):
        shutil.copy(REPO / "scripts" / name, root / "scripts")
    (root / ".claude").mkdir()
    shutil.copy(REPO / ".claude/bump.json", root / ".claude")
    cited = "LWSM-1" if ready else "LWSM-2, LWSM-3"
    files = {
        "scripts/build-appimage.sh": f"exit {0 if ready else 1}\n",
        "scripts/ci-tools.env": (
            "SHELLCHECK_VERSION=1.0.0\nACTIONLINT_VERSION=1.0.0\nUV_VERSION=1.0.0\n"
        ),
        ".python-version": "3.13.1\n",
        ".github/workflows/release.yml": "on:\n  release:\njobs:\n",
        "pyproject.toml": 'version = "0.1.0"\n',
        "src/lwsm/__init__.py": '__version__ = "0.1.0"\n',
        "README.md": "Current version: **0.1.0**\n",
        "ROADMAP.md": (
            "> **Current version:** 0.1.0\n\n"
            "- ✅ [LWSM-1] **Shipped.**\n- 📋 [LWSM-2] **Open.**\n"
        ),
        "CHANGELOG.md": f"## [0.2.0] — 2026-10-01\n\n- **A thing** ({cited}).\n",
    }
    for name, text in files.items():
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(text, encoding="utf-8")
    identity = ("-c", "user.email=t@t", "-c", "user.name=t")
    _run("git", "init", "-q", ".", cwd=root)
    _run("git", "add", "-A", cwd=root)
    _run("git", *identity, "commit", "-q", "-m", "first", cwd=root)
    _run("git", "init", "-q", "--bare", "origin.git", cwd=tmp_path)
    _run("git", "remote", "add", "origin", str(tmp_path / "origin.git"), cwd=root)
    if not ready:
        _run("git", "tag", "v0.2.0", cwd=root)
        _run("git", "push", "-q", "origin", "v0.2.0", cwd=root)
        (root / "README.md").write_text("Current version: **0.1.0** edited\n")
    return root


def _preflight(
    tmp_path: Path, *args: str, ready: bool
) -> subprocess.CompletedProcess[str]:
    """Run the whole script in `_release_checkout`, with `gh`, `uv` and `podman`
    answering for a release that is ready, or for one that is not. Each stand-in
    fails on a question the script is not known to ask."""
    root = _release_checkout(tmp_path, ready=ready)
    python_versions = '[{"implementation": "cpython", "version": "3.13.1"}]'
    answers = {
        "gh": (
            f"'release view v0.2.0') exit {1 if ready else 0} ;;\n"
            "'release list --limit 1') ;;\n"
            "'repo view --json visibility -q .visibility') echo PUBLIC ;;\n"
            "'api repos/'*'/releases/latest --jq .tag_name')"
            f" echo v{'1.0.0' if ready else '1.0.1'} ;;\n"
        ),
        "uv": (
            "'python list 3.13 --only-downloads --output-format json')"
            f" echo '{python_versions}' ;;\n"
            "'run --locked --quiet scripts/sign-release.py check-key')"
            f" {'exit 0' if ready else f"echo '{MISMATCH}'; exit 1"} ;;\n"
        ),
        "podman": "info) ;;\n",
    }
    binaries = tmp_path / "answers"
    binaries.mkdir()
    for name, cases in answers.items():
        stub = binaries / name
        stub.write_text(f'#!/bin/sh\ncase "$*" in\n{cases}*) exit 97 ;;\nesac\n')
        stub.chmod(0o755)
    return subprocess.run(
        ["bash", str(root / "scripts" / RELEASE.name), *args],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": f"{binaries}{os.pathsep}{os.environ['PATH']}"},
    )


@pytest.mark.integration
def test_everything_that_must_stop_a_release_does(tmp_path) -> None:
    """The functions above run alone, with `block` a stand-in, so a check the
    script never made, or a stop that did not fail it, passed them all.

    Dies on dropping any one check's call, and on a blocked run exiting 0.
    """
    done = _preflight(tmp_path, "0.2.0", ready=False)

    assert done.returncode == 1, done.stdout + done.stderr
    _, _, blocked = done.stdout.partition("NOT READY")
    said = [line[4:] for line in blocked.splitlines() if line.startswith("  - ")]
    expected = [
        "uncommitted changes",
        "local tag v0.2.0 already exists",
        "tag v0.2.0 is already on the remote",
        "release v0.2.0 is already published",
        "LWSM-2 is cited as shipped but is not ✅",
        "LWSM-3 is cited as shipped but appears in no roadmap",
        "the AppImage did not build",
        "the release signing key is missing",
    ]
    missing = [e for e in expected if not any(line.startswith(e) for line in said)]
    assert missing == [], done.stdout
    assert len(said) == len(expected), said
    assert "3 warning(s), none of them a blocker" in done.stdout, done.stdout


@pytest.mark.integration
def test_a_release_with_nothing_wrong_is_ready(tmp_path) -> None:
    """The other half: every check ran, answered, and stopped nothing."""
    done = _preflight(tmp_path, "0.2.0", "--dry-bump", ready=True)

    assert done.returncode == 0, done.stdout + done.stderr
    assert "READY to cut 0.2.0" in done.stdout, done.stdout
    assert "SKIPPED" not in done.stdout and "WARNING" not in done.stdout, done.stdout
    for answer in (
        "clean",
        "v0.2.0 is free — no local tag, no remote tag, no release",
        "dated section present, 1 lines of content",
        "all 1 cited IDs are ✅",
        "release-relevant triggers declared: release published",
        "SHELLCHECK_VERSION 1.0.0 is the latest release",
        ".python-version 3.13.1 is the newest Python 3.13 uv can install",
        "the AppImage builds and starts",
        "the release signing key matches the committed public key",
        "bumped a scratch worktree to 0.2.0; your tree was not written",
    ):
        assert f"  {answer}\n" in done.stdout, answer
