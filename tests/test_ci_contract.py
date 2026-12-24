"""The local gate and the GitHub run must stay the same run.

Two properties, and neither is enforceable by a comment — both were stated as
comments in `ci.yml` and `local-ci.sh` already, and both were violated anyway:

1. **The workflow adds no checks.** It prepares a machine and calls
   `scripts/local-ci.sh`. A check step added here and not to the script is one
   a developer cannot run before pushing, which is the whole failure the split
   exists to prevent.
2. **Both sides install the same tool versions.** This is the one that
   actually bit. On 2026-08-18 every push went red on two SC2015 findings while
   `./scripts/local-ci.sh` was green: the runner's apt shipped shellcheck 0.9,
   the developer had 0.11.0, and 0.11 relaxed SC2015 for `command -v` guards.
   The *steps* matched exactly. The tools did not, and nothing compared them.

Parsed with regexes rather than PyYAML on purpose: PyYAML is not a dependency
of this project, and `local-ci.sh` records why it must not become one just to
let a check read a file (a gate that fails because the gate is broken is worse
than one that admits it did not run).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import time
from collections.abc import Callable
from pathlib import Path

import pytest

from test_docs import ASSERTED, GOVERNED

pytestmark = pytest.mark.usefixtures("scratch_machine")

REPO = Path(__file__).resolve().parents[1]
WORKFLOW = REPO / ".github/workflows/ci.yml"
# LWSM-1021: builds and attaches the AppImage when a release is published.
RELEASE_WORKFLOW = REPO / ".github/workflows/release.yml"
TOOLS_ENV = REPO / "scripts/ci-tools.env"
LOCAL_CI = REPO / "scripts/local-ci.sh"
LIB = REPO / "scripts/lib.sh"

# Every `run:` step the workflow is allowed to have, by name. Preparing a
# machine is legitimate; checking the project is not. Adding a name here is
# meant to be uncomfortable — if the new step CHECKS anything, it belongs in
# scripts/local-ci.sh instead, and this list is the place that argument gets
# had.
PREPARATION_STEPS = frozenset(
    {
        "Install uv",
        "Install Python",
        "Install Qt runtime libraries",
        "Install shellcheck and actionlint",
        # After the gate, not before it, and it checks nothing: it keeps the
        # dependency cache when the gate fails (local-gate.md § 9).
        "Save the uv cache",
    }
)

# The one step that is allowed to run the project's own checks, and the exact
# command it is allowed to run.
GATE_STEP = "Run the gate"
GATE_COMMAND = "./scripts/local-ci.sh"


def pins() -> dict[str, str]:
    """`KEY=value` out of ci-tools.env, ignoring comments and blanks."""
    found = {}
    for line in TOOLS_ENV.read_text().splitlines():
        match = re.fullmatch(r"([A-Z][A-Z0-9_]*)=(\S+)", line.strip())
        if match:
            found[match.group(1)] = match.group(2)
    return found


def test_the_pin_file_declares_every_tool_the_gate_verifies() -> None:
    """The two sides of the pin, in one assertion.

    A pin nothing reads is decoration, and a `check_version` call against an
    undefined variable would abort the gate under `set -u` — after the tests
    have already passed, which is the worst place to find out.
    """
    # Version pins only. A checksum is not a version and `local-ci.sh` has no
    # `check_version` for one — it verifies the tool it FOUND, where the
    # workflow verifies the artifact it DOWNLOADS (LWSM-1266).
    declared = {key for key in pins() if key.endswith("_VERSION")}
    # Python's pin is `.python-version`, read into a variable (LWSM-1614).
    verified = {
        pin
        for tool, pin in re.findall(
            r'check_version (\w+) "\$(\w+)"', LOCAL_CI.read_text()
        )
        if tool != "python"
    }

    assert verified, "local-ci.sh verifies no tool versions at all"
    assert verified == declared, (
        f"ci-tools.env declares {sorted(declared)} but local-ci.sh verifies "
        f"{sorted(verified)}"
    )


@pytest.mark.parametrize(
    ("key", "pattern"),
    [
        # Each is the literal way the workflow's install step names that
        # version. They must interpolate the pin, never restate the number:
        # a hard-coded "0.11.0" here would pass today and rot silently.
        ("SHELLCHECK_VERSION", r"shellcheck-v\$\{SHELLCHECK_VERSION\}"),
        ("ACTIONLINT_VERSION", r"actionlint_\$\{ACTIONLINT_VERSION\}_linux_amd64"),
    ],
)
def test_the_workflow_installs_the_pinned_version(key: str, pattern: str) -> None:
    """The workflow must take its versions FROM the pin file, not repeat them.

    Interpolation is the property under test, not equality: two literals that
    happen to match today are two literals, and the next bump moves one.
    """
    text = WORKFLOW.read_text()

    assert key in pins(), f"{key} is not declared in scripts/ci-tools.env"
    assert re.search(pattern, text), (
        f"the workflow does not install {key} by interpolating the pin; "
        f"expected something matching {pattern!r}"
    )
    assert ". scripts/ci-tools.env" in text, (
        "the workflow interpolates the pins without sourcing ci-tools.env"
    )


@pytest.mark.parametrize("tool", ["SHELLCHECK", "ACTIONLINT"])
def test_the_workflow_verifies_each_downloaded_tarball(tool: str) -> None:
    """A pinned version is not a pinned artifact (LWSM-1266; actionlint since
    LWSM-1413, when `go install` gave way to its release tarball).

    The tarball is fetched over the network and then executed over the
    checkout, in a job that SHA-pins its two actions precisely to stop that.
    `zizmor` does not read `run:` payloads, so no tool asks this question.

    A stream piped straight into `tar` cannot be verified by anything, so the
    checksum has to be checked against a file on disk, before that file is
    extracted.
    """
    text = WORKFLOW.read_text()

    assert f"{tool}_SHA256" in pins(), (
        f"scripts/ci-tools.env pins no checksum for the {tool.lower()} tarball"
    )
    verified = re.search(
        rf'^ +echo "\$\{{{tool}_SHA256\}}  (\S+)" \| sha256sum -c -$', text, re.M
    )
    assert verified, (
        "the workflow does not verify the tarball against the pinned checksum"
    )
    extracted = re.search(rf'^ +tar -\w+ "{re.escape(verified[1])}"', text, re.M)
    assert extracted, f"the verified file {verified[1]} is not the one extracted"
    assert verified.start() < extracted.start(), "extracted before it was verified"
    assert not re.search(r"\| *tar ", text), (
        "a tarball is extracted straight out of the pipe, so nothing can "
        "have verified it"
    )


def test_no_tool_is_built_by_the_runner_s_go() -> None:
    """LWSM-1413: `go install` built actionlint with whatever Go the runner
    image shipped, and on 2026-10-08 that Go's toolchain fetch 404'd and the
    run went red. A release tarball has no such dependency."""
    commands = [
        line
        for line in WORKFLOW.read_text().splitlines()
        if not line.lstrip().startswith("#")
    ]
    assert not [line for line in commands if "go install" in line]


@pytest.mark.parametrize("workflow", [WORKFLOW, RELEASE_WORKFLOW], ids=lambda p: p.name)
def test_the_workflow_installs_the_pinned_uv(workflow: Path) -> None:
    """uv is pinned by literal, not by interpolation, and this test is why that
    is still a link rather than a coincidence.

    `setup-uv` takes its version as a `uses:` input, and a `uses:` input cannot
    read a shell variable — so the workflow has to repeat the number. Asserting
    equality here is what stops the two copies parting. uv decides which
    interpreter resolves and which pytest runs, so it matters more than the
    three linters put together.
    """
    pinned = pins()["UV_VERSION"]

    assert f'version: "{pinned}"' in workflow.read_text(), (
        f"ci-tools.env pins uv {pinned}, which {workflow.name} does not install"
    )


def test_the_workflow_runs_no_check_of_its_own() -> None:
    """`ci.yml` prepares a machine and hands over. It does not check anything.

    A check added here and not to `scripts/local-ci.sh` cannot be run before a
    push, which is precisely what having a local gate is for.
    """
    text = WORKFLOW.read_text()
    named_steps = re.findall(r"^      - name: (.+)$", text, re.M)

    assert GATE_STEP in named_steps, "the workflow never runs the gate"
    # A step needs no name, and an allowed one could grow a second command.
    _, *steps = re.split(r"^      - ", text, flags=re.M)
    for step in steps:
        commands = "\n".join(
            line for line in step.splitlines() if not line.lstrip().startswith("#")
        )
        if "run:" in commands:
            assert commands.startswith("name: "), f"an unnamed step runs: {commands}"
        if not commands.startswith(f"name: {GATE_STEP}\n"):
            ran = re.search(r"\buvx?\b +(tool +)?run\b|\buvx\b|\./scripts/", commands)
            assert not ran, f"a preparation step runs the project's code: {commands}"
    unexpected = [s for s in named_steps if s not in PREPARATION_STEPS | {GATE_STEP}]
    assert not unexpected, (
        f"ci.yml grew step(s) the local gate does not have: {unexpected}. "
        f"If they CHECK anything, move them into scripts/local-ci.sh; if they "
        f"only prepare the machine, add them to PREPARATION_STEPS here."
    )


def test_the_gate_step_runs_the_script_and_nothing_else() -> None:
    """The handover itself. A `run:` block that did more than call the script
    would be a check the developer cannot reproduce, however short.

    And with `LWSM_REQUIRE_ALL_TOOLS` at 1, which turns a check that did not run
    into a failure; the hook's side of that is tested below."""
    text = WORKFLOW.read_text()
    tail = text[text.index(f"- name: {GATE_STEP}") :]
    # Bounded at the next step, so a step after the gate is judged as its own
    # step and not read as part of this one's run block.
    tail = re.split(r"^      - name: ", tail, maxsplit=2, flags=re.M)[0]
    commands = [
        line.strip()
        for line in tail.splitlines()
        if line.strip() and not line.strip().startswith(("#", "-", "env:", "name:"))
    ]

    assert GATE_COMMAND in " ".join(commands), "the gate step does not call the script"
    assert "LWSM_REQUIRE_ALL_TOOLS: 1" in commands, "a skipped check passes on GitHub"
    extra = [c for c in commands if not re.fullmatch(r"(run: )?[\w:./-]+ ?\d*", c)]
    assert not extra, f"the gate step does more than call the script: {extra}"


# --- the hook that makes "run the gate before pushing" more than a convention -

HOOK = REPO / ".githooks/pre-push"


def test_the_pre_push_hook_exists_and_is_executable() -> None:
    """`core.hooksPath` is per-clone and cannot be committed, so what is
    checkable is that the file a clone points AT is present and runnable.

    A hook that is not executable is silently ignored by git — no error, no
    output, and the push it was meant to gate goes through looking normal.
    """
    assert HOOK.is_file(), "the pre-push hook is missing"
    assert HOOK.read_text().startswith("#!"), "the hook has no shebang"
    assert HOOK.stat().st_mode & 0o111, (
        "the pre-push hook is not executable; git ignores it silently"
    )


def test_the_hook_runs_the_same_gate_and_does_not_shortcut_it() -> None:
    """`--fast` drops the integration tests, so a hook using it would pass a
    push that GitHub then fails — reintroducing the split this whole
    arrangement exists to close."""
    # The INVOCATION, not the file: the hook's comments explain why --fast is
    # wrong here, and a naive scan of the whole text fails on its own
    # reasoning. The first version of this test did exactly that.
    invocations = [
        line.strip()
        for line in HOOK.read_text().splitlines()
        if GATE_COMMAND in line and not line.strip().startswith("#")
    ]

    assert invocations, "the hook does not run the gate"
    for call in invocations:
        assert "--fast" not in call, f"the hook runs a reduced gate: {call}"


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_the_hook_exempts_docs_but_never_the_gate_s_own_inputs() -> None:
    """The exemption is by path, and these four directories decide what the
    gate CHECKS — scripts/ holds the gate itself, .github/ is what actionlint
    reads, and src/tests are the suite. Exempting any of them would let a
    change to the checker skip the check.

    RUN, not scanned. The scan asserted the four names were absent from the
    `case` body, and held while `*.md` — where `*` matches `/` — exempted
    markdown inside every one of them (2026-10-01 review, L7-M2). Markdown is
    the probe because that is the arm that leaked.

    `.claude/bump.json` too: the version recipe, which this file asserts
    against, sat under the `.claude/*` exemption (L7-M1).
    """
    assert _hook_says_docs_only(["docs/design.md"]), (
        "docs/ is not exempt, so the exemption is dead"
    )
    for never in ("scripts/", ".github/", "src/", "tests/"):
        for name in ("notes.md", "x.sh"):
            assert not _hook_says_docs_only([never + name]), (
                f"{never + name} takes the docs-only exemption; a change there "
                f"must always run the gate"
            )
    assert not _hook_says_docs_only([".claude/bump.json"]), (
        "the version recipe skips the suite that asserts against it"
    )


def _hook_says_docs_only(paths: list[str]) -> bool:
    """Run the hook's OWN `docs_only()` over `paths`, and report its verdict.

    Executing the function rather than scanning its text, for the reason
    `test_layering.py` parses an AST rather than grepping. The sibling test
    above reads the case arms as *strings*, and a string can only say which
    patterns are present — never which arm a given path lands in. That gap is
    what shipped on 2026-08-19: `CLAUDE.md` matched the exemption's `*.md`, the
    push skipped the gate, and every assertion in that test still held.
    """
    body = re.search(r"^docs_only\(\) \{.*?^\}$", HOOK.read_text(), re.S | re.M)
    assert body, "the hook has no docs_only() to run"

    done = subprocess.run(
        ["bash", "-c", f"{body.group(0)}\ndocs_only"],
        input="".join(f"{path}\n" for path in paths),
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode in (0, 1), (
        f"docs_only() neither accepted nor refused: {done.returncode} {done.stderr}"
    )
    return done.returncode == 0


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_contributing_does_not_contradict_the_gate_it_describes() -> None:
    """The instructions a contributor follows must match what the hook does.

    Step 5 told contributors that "a green run locally is a green run in CI"
    and that "a docs-only change is exempt", full stop. Both are false: a hand
    run treats a missing tool and a version mismatch as warnings and still
    prints "Local CI passed", and the exemption has a carve-out for exactly
    the markdown the suite asserts against. A contributor editing a standard
    followed that sentence, skipped the gate and reddened CI — the measured
    2026-08-19 incident, re-enabled by the documentation (LWSM-1208).

    Asserted against `ASSERTED` for the sibling test's reason: naming the
    three files here would be a second copy of a list that can grow, and a
    standard added to `test_docs.py` alone would leave this green.
    """
    text = (REPO / "CONTRIBUTING.md").read_text(encoding="utf-8")

    # The COMMAND, not the setting's name. Two mutants proved the looser form
    # worthless: `core.hooksPath` also appears in the sentence explaining it,
    # and `docs/standards/` appears in steps 2 to 4, so both assertions passed
    # against a doc with the instruction and the carve-out removed.
    assert "git config core.hooksPath .githooks" in text, (
        "the enforcement mechanism is never given as a command, so the gate is "
        "left to a habit a contributor has to remember"
    )
    assert "LWSM_REQUIRE_ALL_TOOLS" in text, (
        "the doc does not say a hand run is more forgiving than CI, which is "
        "what the flag exists to make true"
    )

    # Scoped to the exemption's own paragraph. Elsewhere in the file these
    # paths are cited for what they SAY, which is a different claim.
    marker = "docs-only change runs only the documentation checks"
    assert marker in text, "the exemption is not described at all"
    carve_out = text[text.index(marker) :]
    for path in ASSERTED:
        name = path.relative_to(REPO).as_posix()
        folder = next(
            (f for f in ("docs/standards/", "docs/claude/") if name.startswith(f)),
            None,
        )
        stem = folder or name
        assert stem in carve_out, (
            f"{name} always runs the gate and CONTRIBUTING.md does not say so "
            "where it describes the exemption"
        )


def test_the_hook_never_exempts_a_markdown_file_the_suite_asserts_against() -> None:
    """A file the gate READS is a gate input, whatever its extension.

    `test_docs.py` asserts against `CLAUDE.md`, `README.md` and every standard,
    so an edit to one of them can redden the suite — which is precisely what
    happened on 2026-08-19. The push was markdown-only, the hook exempted it on
    that basis, and GitHub found a prose count `documentation-overrides.md § DOC1`
    forbids.
    The hook's own comment already made this argument for `scripts/` and
    `.github/`; nobody had made it for prose.

    `ASSERTED` is IMPORTED rather than restated. A copy of that list here is a
    second place to update, and a standard added to `test_docs.py` alone would
    leave this test green while the file it governs pushes ungated.
    """
    assert GOVERNED, "test_docs governs nothing, so this test proves nothing"

    # CONTRIBUTING.md beside ASSERTED: the test above this one reads it.
    for path in [*ASSERTED, REPO / "CONTRIBUTING.md"]:
        relative = path.relative_to(REPO).as_posix()
        assert not _hook_says_docs_only([relative]), (
            f"a push touching only {relative} skips the gate, but test_docs.py "
            f"asserts against it — so the check that would have caught the edit "
            f"is the one the edit skips"
        )

    # The other half, deliberately in the SAME test: a `docs_only()` that
    # exempted nothing would satisfy the loop above while silently deleting the
    # exemption, and every push would pay the full gate. Neither half holds
    # alone — the lesson LWSM-1149's vacuous geometry tests cost.
    assert _hook_says_docs_only(["docs/design.md"]), (
        "ordinary prose no longer takes the docs-only exemption"
    )

    # And a mixed push is not docs-only, however much of it is prose.
    assert not _hook_says_docs_only(["docs/design.md", "CLAUDE.md"]), (
        "a push carrying one governed file among many exempt ones skips the gate"
    )


def _hook_verdict(
    tmp_path: Path,
    changed: str,
    gate_extra: str = "",
    remote_sha: str | None = None,
    renamed_from: str | None = None,
    before_push: Callable[[Path], None] | None = None,
    env_extra: dict[str, str] | None = None,
    must_succeed: bool = True,
) -> str:
    """Run the REAL hook in a throwaway clone whose gate is a stub, pushing one
    commit that touches `changed`, and return everything the run printed.

    With `renamed_from`, the seed commit holds that file and the pushed commit
    renames it to `changed`, unaltered, so git's rename detection pairs them.

    Executing the hook rather than scanning it, for the reason
    `_hook_says_docs_only` gives above: a scrape can say a variable appears
    somewhere in the file, never that the gate was invoked *under* it.

    The stub records its environment and exits. A real gate would take fifteen
    seconds and answer nothing this test is asking.
    """
    repo = tmp_path / "clone"
    (repo / "scripts").mkdir(parents=True)
    (repo / ".githooks").mkdir()
    shutil.copy(HOOK, repo / ".githooks/pre-push")

    gate = repo / "scripts/local-ci.sh"
    gate.write_text(
        "#!/usr/bin/env bash\n"
        'printf "GATE-RAN REQUIRE=%s ARGS=[%s]\\n" '
        '"${LWSM_REQUIRE_ALL_TOOLS:-unset}" "$*"\n' + gate_extra
    )
    gate.chmod(0o755)

    # The machine-wide hook, stubbed: it records how it was called and what it
    # was fed. Pointing ANTS_GLOBAL_HOOKS here also keeps this test off the
    # developer's real hook, whose presence differs between here and CI.
    shared = tmp_path / "shared-hooks"
    shared.mkdir()
    (shared / "pre-push").write_text(
        '#!/usr/bin/env bash\nprintf "SCAN-RAN ARGS=[%s] STDIN=[%s]\\n" "$*" "$(cat)"\n'
    )
    (shared / "pre-push").chmod(0o755)

    def git(*args: str) -> str:
        done = subprocess.run(
            [
                "git",
                "-C",
                str(repo),
                "-c",
                "user.email=t@example.invalid",
                "-c",
                "user.name=test",
                *args,
            ],
            capture_output=True,
            text=True,
            check=True,
        )
        return done.stdout.strip()

    git("init", "-q", "-b", "main")
    (repo / "seed.txt").write_text("seed\n")
    if renamed_from:
        source = repo / renamed_from
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_text("a module long enough to be paired as a rename\n" * 8)
    git("add", "-A")
    git("commit", "-qm", "seed")
    base = git("rev-parse", "HEAD")

    target = repo / changed
    target.parent.mkdir(parents=True, exist_ok=True)
    if renamed_from:
        git("mv", renamed_from, changed)
    else:
        target.write_text("changed\n")
    git("add", "-A")
    git("commit", "-qm", "change")
    head = git("rev-parse", "HEAD")

    # Cleared, not inherited. CI sets LWSM_REQUIRE_ALL_TOOLS=1 for the whole
    # gate step, so pytest itself runs under it — a stub that merely inherited
    # the variable would report REQUIRE=1 on the runner whatever the hook did,
    # and this test would pass on GitHub while the defect it names shipped.
    env = {k: v for k, v in os.environ.items() if k != "LWSM_REQUIRE_ALL_TOOLS"}
    env["ANTS_GLOBAL_HOOKS"] = str(shared)
    env.update(env_extra or {})
    if before_push:
        before_push(repo)

    done = subprocess.run(
        ["bash", str(repo / ".githooks/pre-push"), "origin", "url"],
        cwd=repo,
        env=env,
        input=f"refs/heads/main {head} refs/heads/main {remote_sha or base}\n",
        capture_output=True,
        text=True,
        check=False,
    )
    if must_succeed:
        assert done.returncode == 0, f"the hook refused the push: {done.stderr}"
    return done.stdout + done.stderr


def test_the_hook_runs_the_gate_under_the_same_environment_as_github(
    tmp_path: Path,
) -> None:
    """A SKIP and a TOOL DRIFT are fatal on the runner and a warning locally,
    so the hook must invoke the gate the way the workflow does.

    That asymmetry is right for a developer running `./scripts/local-ci.sh` by
    hand — a missing linter must not stop them testing their own change. It is
    wrong at the one moment the local run is standing in for CI. Measured
    2026-08-21 with actionlint off PATH: the same tree exited 0 through the
    hook and 1 under the workflow's environment, so the push went out and
    GitHub failed it. The hook already makes exactly this argument for
    `--fast`, one line down, and stopped short of the environment.

    Both halves in ONE test on purpose: a hook that ran the gate on every push
    would satisfy the first assertion while deleting the exemption, and a hook
    that ran it on none would satisfy the second while deleting the gate.
    Neither holds alone — the lesson LWSM-1149's vacuous geometry tests cost.
    """
    ran = _hook_verdict(tmp_path / "code", "src/lwsm/thing.py")
    assert "GATE-RAN" in ran, f"the hook never ran the gate at all: {ran}"
    assert "REQUIRE=1" in ran, (
        "the hook runs the gate WITHOUT LWSM_REQUIRE_ALL_TOOLS=1, so a skipped "
        "check or a drifted tool passes a push that GitHub then fails — the "
        f"split this file exists to close: {ran}"
    )

    assert "ARGS=[]" in ran, f"a code push did not get the full gate: {ran}"

    docs = _hook_verdict(tmp_path / "docs", "docs/design.md")
    assert "ARGS=[--docs]" in docs, (
        "a docs-only push must run the documentation checks, not the full gate "
        f"and not nothing (local-gate.md § 6): {docs}"
    )
    assert "REQUIRE=1" in docs, f"the docs mode runs without CI's environment: {docs}"


def test_every_push_is_scanned_for_secrets_before_the_gate(tmp_path: Path) -> None:
    """local-gate.md § 2.1 item 1: a hook of its own still scans every push.

    Both kinds of push, in ONE test: the scan must not ride only on the
    branch that runs the full gate. And it must be handed git's refs, not an
    empty stdin — the hook reads stdin once for two consumers, and a scan fed
    nothing reports clean having scanned no commit at all.
    """
    for kind, changed in (("code", "src/lwsm/thing.py"), ("docs", "docs/design.md")):
        out = _hook_verdict(tmp_path / kind, changed)
        assert "SCAN-RAN ARGS=[--secrets-only origin]" in out, (
            f"a {kind} push was not scanned for secrets against the remote "
            f"being pushed to: {out}"
        )
        assert "STDIN=[refs/heads/main " in out, (
            f"the secret scan on a {kind} push was fed no refs: {out}"
        )
        assert out.index("SCAN-RAN") < out.index("GATE-RAN"), (
            f"the scan ran after the gate on a {kind} push: {out}"
        )


# --- the comparison itself ----------------------------------------------------


def check_version_harness(pinned: str, found: str) -> int:
    """Run `local-ci.sh`'s own `check_version` in isolation, and return how many
    tools it recorded as drifted.

    The function is extracted from the script rather than reimplemented here:
    a copy of the comparison would pass while the real one was broken, which is
    the whole failure mode this file exists to catch one level up.
    """
    import subprocess
    import textwrap

    text = LOCAL_CI.read_text()
    start = text.index("check_version() {")
    end = text.index("\n}\n", start) + len("\n}\n")
    function = text[start:end]

    script = textwrap.dedent("""\
        DRIFTED=(); YELLOW=''; RESET=''
        {function}
        check_version toolname '{pinned}' '{found}' >/dev/null
        printf '%s' "${{#DRIFTED[@]}}"
    """).format(function=function, pinned=pinned, found=found)

    return int(
        subprocess.run(
            ["bash", "-c", script], capture_output=True, text=True, check=True
        ).stdout
    )


@pytest.mark.parametrize(
    ("pinned", "found", "drifts", "why"),
    [
        ("1.7.12", "1.7.12", 0, "identical"),
        # The case that cost a red build. `go install …@v1.7.12` compiles the
        # tag in, so that binary says "v1.7.12"; the release binary says
        # "1.7.12". Same version, and reporting it as drift is a false alarm
        # that makes the whole check untrustworthy.
        ("1.7.12", "v1.7.12", 0, "a leading v is spelling, not version"),
        ("v1.7.12", "1.7.12", 0, "and the same the other way round"),
        ("0.11.0", "0.9.0", 1, "a real difference must still be caught"),
        ("1.7.12", "1.7.2", 1, "and a near miss is a difference"),
    ],
)
def test_a_leading_v_is_not_drift_but_a_different_number_is(
    pinned: str, found: str, drifts: int, why: str
) -> None:
    assert check_version_harness(pinned, found) == drifts, why


# --- the release recipe and the drift check must cover the same files ---------

RECIPE = REPO / ".claude/bump.json"
DRIFT = REPO / "scripts/check-version-drift.sh"


def recipe() -> dict:
    import json

    return json.loads(RECIPE.read_text())


def test_every_file_the_recipe_bumps_is_a_file_the_drift_check_reads() -> None:
    """The two halves of LWSM-1067, and neither works alone.

    A file the recipe bumps but the check does not read can be left at the old
    version silently — `post_check` is the recipe's only mechanical proof it
    finished, and it cannot prove anything about a file it never opens. A file
    the check reads but the recipe does not bump is the mirror: it fails every
    release and has to be edited by hand, which is what the recipe exists to
    stop.
    """
    bumped = {entry["path"] for entry in recipe()["files"]}
    text = DRIFT.read_text()
    # The source of truth is read directly rather than through `expect`, so it
    # is named separately here.
    # The label is always quoted and may contain spaces, so it is matched as a
    # quoted run rather than as \S+ — which swallowed half of
    # `"README current version"` and reported the path as "current".
    read = set(re.findall(r'^expect "[^"]*" (\S+)', text, re.M))
    read.add(recipe()["version_source"])

    assert bumped == read, (
        f"the recipe bumps {sorted(bumped)} but the drift check reads {sorted(read)}"
    )


def test_the_recipe_post_check_is_the_drift_script() -> None:
    """`post_check` is the release's only mechanical proof the bump landed
    everywhere. A recipe without one rests on a human re-reading the file
    list — the check that passes right up until it matters."""
    assert "check-version-drift.sh" in recipe().get("post_check", ""), (
        "the recipe's post_check does not run the drift script"
    )


def test_the_gate_runs_the_drift_check_too() -> None:
    """Not only at release time. A drift introduced today should fail today's
    push, rather than surfacing weeks later as a stopped release."""
    ran = re.search(
        r"^bash scripts/check-version-drift\.sh$", LOCAL_CI.read_text(), re.M
    )
    assert ran, "scripts/local-ci.sh does not run the version lockstep check"


def test_the_recipe_does_not_bump_a_historical_marker() -> None:
    """bump-recipe.md § Notes: a CHANGELOG heading for a shipped release states
    what happened once, and bumping it makes it false. The same argument bars
    the bind address `0.0.0.0` in ADR-0002, which a grep for the current
    version would otherwise have swept into the list."""
    bumped = {entry["path"] for entry in recipe()["files"]}

    assert "CHANGELOG.md" not in bumped, "the recipe would rewrite release history"
    assert not any("decisions" in path for path in bumped), (
        "an ADR is a dated record, not a version-bearing file"
    )


# --- the gate reads the working tree; CI reads the committed one -------------


@pytest.mark.parametrize(
    "path",
    [
        WORKFLOW,
        RELEASE_WORKFLOW,
        TOOLS_ENV,
        LOCAL_CI,
        LIB,
        HOOK,
        RECIPE,
        DRIFT,
        REPO / ".python-version",
        REPO / ".yamllint.yml",
    ],
    ids=lambda p: p.name,
)
def test_every_file_the_gate_depends_on_is_committed(path) -> None:
    """The third instance of one class in a day, and the cheapest to prevent.

    `scripts/local-ci.sh` reads the WORKING TREE; the runner reads the
    COMMITTED tree. A file that exists locally and is not committed makes the
    two different runs while looking like one — the same shape as the
    shellcheck version drift, arriving through git instead of through apt.

    `.claude/bump.json` landed under `.gitignore`'s `.claude/*` rule, so three
    tests here passed locally and failed on the runner with FileNotFoundError.
    Nothing local could have caught that, because locally the file is right
    there. This test is what makes the absence visible on the machine that
    can still fix it cheaply.
    """
    import subprocess

    rel = path.relative_to(REPO)
    tracked = subprocess.run(
        ["git", "ls-files", "--error-unmatch", str(rel)],
        cwd=REPO,
        capture_output=True,
    )

    assert tracked.returncode == 0, (
        f"{rel} is read by the gate but is not tracked by git — CI will not "
        f"see it. Check .gitignore."
    )


# --- LWSM-1269: which remote decides that a push adds nothing -----------------


def _hook_push_base(repo: Path, local_sha: str, remote_sha: str, remote: str) -> str:
    """Run the hook's OWN `push_base()` in `repo`, and report what it resolved.

    Executed rather than read, for `_hook_says_docs_only`'s reason: the property
    under test is which commits the function decides are new, and no amount of
    reading the text answers that.

    Returns the base it printed, or "" when it reported that the push adds
    nothing to that remote.
    """
    text = HOOK.read_text()
    body = re.search(r"^push_base\(\) \{.*?^\}$", text, re.S | re.M)
    assert body, "the hook has no push_base() to run"

    zero = re.search(r"^ZERO=(\S+)$", text, re.M)
    assert zero, "the hook declares no ZERO"

    done = subprocess.run(
        [
            "bash",
            "-c",
            f"set -Eeuo pipefail\nZERO={zero.group(1)}\n{body.group(0)}\n"
            f'push_base "$1" "$2" "$3"',
            "_",
            local_sha,
            remote_sha,
            remote,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode in (0, 1), (
        f"push_base() neither resolved nor refused: {done.returncode} {done.stderr}"
    )
    return done.stdout if done.returncode == 0 else ""


def _two_remote_repo(tmp_path: Path) -> tuple[Path, str]:
    """A commit that `backup` has and `origin` has never seen."""

    def run(*argv: str, cwd: Path) -> str:
        return subprocess.run(
            argv, cwd=cwd, capture_output=True, text=True, check=True
        ).stdout.strip()

    for bare in ("origin.git", "backup.git"):
        run("git", "init", "-q", "--bare", bare, cwd=tmp_path)
    work = tmp_path / "work"
    run("git", "init", "-q", "-b", "main", "work", cwd=tmp_path)
    # A real source file, not an empty commit: the diff has to be non-empty and
    # outside the docs-only exemption, or every case below ends at "nothing to
    # check" for a reason unrelated to the remote.
    (work / "src").mkdir()
    (work / "src" / "thing.py").write_text("x = 1\n")
    run("git", "add", "-A", cwd=work)
    run(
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
    run("git", "remote", "add", "origin", str(tmp_path / "origin.git"), cwd=work)
    run("git", "remote", "add", "backup", str(tmp_path / "backup.git"), cwd=work)
    # `-c core.hooksPath=` — this repo's own hook must not run inside its test.
    run(
        "git",
        "-c",
        "core.hooksPath=",
        "push",
        "-q",
        "backup",
        "HEAD:refs/heads/main",
        cwd=work,
    )
    run("git", "fetch", "-q", "backup", cwd=work)
    return work, run("git", "rev-parse", "HEAD", cwd=work)


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_a_second_remote_cannot_exempt_a_first_push_to_origin(tmp_path) -> None:
    """The question is what THIS remote is missing, not what any remote has.

    Asked of every remote at once, a commit sitting on a backup or a fork
    answers "already published" — so the hook contributed nothing to `changed`,
    added no tip, and could reach "nothing to check" with the gate never run.
    Those commits reach GitHub for the first time all the same.
    """
    repo, sha = _two_remote_repo(tmp_path)
    zero = "0" * 40

    assert _hook_push_base(repo, sha, zero, "origin"), (
        "a commit origin has never seen was treated as adding nothing"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_a_skewed_commit_date_cannot_move_the_push_base_past_unpushed_code(
    tmp_path,
) -> None:
    """15.1: `rev-list` orders by commit DATE, so `tail -n 1` named the last
    commit by date, not the oldest by ancestry. A merge whose two sides share an
    unpushed code commit E, with the side that reaches E last dated earlier than
    E, made the base E itself, and the diff then skipped E's code change.
    """

    def run(*argv: str, env: dict[str, str] | None = None) -> str:
        return subprocess.run(
            argv,
            cwd=tmp_path,
            capture_output=True,
            text=True,
            check=True,
            env={**os.environ, **(env or {})},
        ).stdout.strip()

    def commit(message: str, date: str) -> str:
        stamp = {
            "GIT_AUTHOR_NAME": "t",
            "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t",
            "GIT_COMMITTER_EMAIL": "t@t",
            "GIT_COMMITTER_DATE": date,
            "GIT_AUTHOR_DATE": date,
        }
        run("git", "commit", "-q", "--allow-empty", "-m", message, env=stamp)
        return run("git", "rev-parse", "HEAD")

    run("git", "init", "-q", "-b", "main")
    root = commit("root", "2020-01-01T00:00:00")
    run("git", "remote", "add", "origin", str(tmp_path))
    run("git", "update-ref", "refs/remotes/origin/main", root)
    code = commit("code", "2020-01-02T00:00:00")
    run("git", "branch", "side", code)
    late = commit("late side", "2020-01-04T00:00:00")
    run("git", "checkout", "-q", "side")
    commit("early side", "2020-01-01T12:00:00")
    stamp = {"GIT_COMMITTER_DATE": "2020-01-05T00:00:00"}
    run(
        "git",
        "-c",
        "user.email=t@t",
        "-c",
        "user.name=t",
        "merge",
        "-q",
        "--no-ff",
        "-m",
        "merge",
        late,
        env=stamp,
    )
    tip = run("git", "rev-parse", "HEAD")
    base = _hook_push_base(tmp_path, tip, "0" * 40, "origin")

    assert run("git", "rev-parse", base) == root, (
        f"the push base {base!r} is not the parent of the oldest unpushed commit"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_content_the_target_remote_already_has_adds_nothing(tmp_path) -> None:
    """The other half, deliberately in the same file: the exemption is real.

    Pushing a new ref NAME at content the remote already holds sends no new
    commits, so there is nothing for the gate to check. Without this, the test
    above is satisfied by a hook that simply always runs.
    """
    repo, sha = _two_remote_repo(tmp_path)
    zero = "0" * 40

    assert _hook_push_base(repo, sha, zero, "backup") == "", (
        "content the target remote already holds was treated as new"
    )


@pytest.mark.skipif(shutil.which("bash") is None, reason="bash is not installed")
def test_the_hook_asks_about_the_remote_git_named(tmp_path) -> None:
    """Scoping the question is worth nothing if the hook hard-codes the answer.

    Driven through the whole hook rather than through `push_base`, because $1
    is picked up outside it — a mutant replacing `${1:-origin}` with `origin`
    survives every test that calls the function directly.

    The scratch repo has no `scripts/local-ci.sh`, so the gate cannot start; the
    hook says it is about to run it, which is precisely the distinction under
    test.
    """
    repo, sha = _two_remote_repo(tmp_path)
    line = f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n"

    def run_hook(remote: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(HOOK), remote, str(tmp_path / f"{remote}.git")],
            cwd=repo,
            input=line,
            capture_output=True,
            text=True,
            check=False,
        )

    backup = run_hook("backup")
    assert backup.returncode == 0, backup.stderr
    assert "nothing to check" in backup.stderr, backup.stderr

    origin = run_hook("origin")
    assert "running ./scripts/local-ci.sh" in origin.stderr, (
        "the hook ignored the remote git named it and exempted a push origin "
        "has never seen"
    )


def test_a_worktree_that_will_not_go_away_is_reported_and_does_not_refuse_the_push(
    tmp_path: Path,
) -> None:
    """LWSM-1284: cleanup sent `git worktree remove`'s error to /dev/null, beside
    a comment saying a leftover "is a git failure worth seeing rather than
    hiding". A locked worktree makes a single `--force` refuse, which is the
    failure driven here — after a green gate, where it must not fail the push.
    """
    out = _hook_verdict(tmp_path, "src/x.py", gate_extra='git worktree lock "$PWD"\n')
    assert "GATE-RAN" in out
    assert "could not remove" in out, out


def test_a_gate_worktree_a_killed_hook_left_behind_is_swept(tmp_path: Path) -> None:
    """15.2: SIGKILL or power loss skips `cleanup`, so `.git/lwsm-gate.*` and its
    `.venv` stayed for good. A day-old one goes at the next push; a fresh one,
    which a concurrent push may be using, stays.

    Two old ones: a checkout with files in it, which only git removes, and the
    empty folder of a hook killed before `git worktree add`.
    """

    def leave_three(repo: Path) -> None:
        checkout = repo / ".git/lwsm-gate.OLD000"
        subprocess.run(
            ["git", "worktree", "add", "--detach", "--quiet", str(checkout)],
            cwd=repo,
            check=True,
        )
        (checkout / ".venv").mkdir()
        (checkout / ".venv/python").write_text("")
        for name, age in (
            ("lwsm-gate.OLD000", 2 * 86400),
            ("lwsm-gate.OLD111", 2 * 86400),
            ("lwsm-gate.NEW000", 0),
        ):
            leftover = repo / ".git" / name
            leftover.mkdir(exist_ok=True)
            when = time.time() - age
            os.utime(leftover, (when, when))

    _hook_verdict(tmp_path, "src/x.py", before_push=leave_three)

    git_dir = tmp_path / "clone" / ".git"
    assert not (git_dir / "lwsm-gate.OLD000").exists(), "a stale checkout stayed"
    assert not (git_dir / "lwsm-gate.OLD111").exists(), "a stale empty folder stayed"
    assert (git_dir / "lwsm-gate.NEW000").exists(), "a fresh gate directory was swept"


def test_a_failed_worktree_add_leaves_no_directory_behind(tmp_path: Path) -> None:
    """15.2: when `git worktree add` fails, git never knew the mktemp directory,
    so `worktree remove` could not take it and it stayed empty beside `.git`.
    """
    shim = tmp_path / "shim"
    shim.mkdir()
    real_git = shutil.which("git")
    (shim / "git").write_text(
        "#!/usr/bin/env bash\n"
        "if [[ ${1:-} == worktree && ${2:-} == add ]]; then exit 1; fi\n"
        f'exec {real_git} "$@"\n'
    )
    (shim / "git").chmod(0o755)

    out = _hook_verdict(
        tmp_path,
        "src/x.py",
        env_extra={"PATH": f"{shim}:{os.environ['PATH']}"},
        must_succeed=False,
    )
    assert "running ./scripts/local-ci.sh" in out and "GATE-RAN" not in out, (
        f"the stand-in git never refused the worktree: {out}"
    )

    left = list((tmp_path / "clone" / ".git").glob("lwsm-gate.*"))
    assert not left, f"a failed worktree add left {left}"


def test_the_gate_worktree_is_on_the_repository_s_own_disk(tmp_path: Path) -> None:
    """`mktemp -d` put the worktree, and the full `.venv` the gate's `uv sync`
    builds in it, under `$TMPDIR` — `/tmp`, which is RAM on this machine
    (2026-10-01 review, L7-M3). Beside the repository's git directory instead.

    Dies on going back to a bare `mktemp -d`.
    """
    out = _hook_verdict(tmp_path, "src/x.py", gate_extra='printf "WT=%s\\n" "$PWD"\n')
    worktree = next(line[3:] for line in out.splitlines() if line.startswith("WT="))
    common = (tmp_path / "clone" / ".git").resolve()
    assert Path(worktree).resolve().is_relative_to(common), (worktree, common)


def test_a_remote_commit_never_fetched_here_still_runs_the_gate(
    tmp_path: Path,
) -> None:
    """A force push over commits this clone never fetched hands the hook a
    remote sha it does not have, and `git diff` died with `fatal: bad object`
    and no word from the hook (2026-10-01 review, L7-L6). Treated as a push
    of everything the remote is not known to hold, which runs the gate.

    Dies on diffing against a remote sha that is not present.
    """
    out = _hook_verdict(tmp_path, "src/x.py", remote_sha="de" * 20)
    assert "GATE-RAN" in out, out
    assert "not fetched here" in out, out


def test_a_push_whose_commits_cannot_be_listed_is_refused(tmp_path: Path) -> None:
    """LWSM-1639: a failing `git rev-list` left `push_base` with no commit, which
    read as "the remote already holds this", so the hook said "nothing to check"
    and let the push out with no gate. Driven with a commit git cannot read.

    Dies on dropping the `|| return 2`, or on treating 2 as 1 in the caller.
    """
    repo, _ = _two_remote_repo(tmp_path)
    done = subprocess.run(
        ["bash", str(HOOK), "origin", "url"],
        cwd=repo,
        env={**os.environ, "ANTS_GLOBAL_HOOKS": str(tmp_path / "none")},
        input=f"refs/heads/main {'de' * 20} refs/heads/main {'0' * 40}\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert "nothing to check" not in done.stderr, done.stderr
    assert done.returncode != 0, "the hook passed a push it could not read"
    assert "could not list" in done.stderr, done.stderr


def _push_through_the_hook(
    tmp_path: Path, branch: str, gate: str
) -> tuple[subprocess.CompletedProcess[str], Path]:
    """A real `git push` of `branch` to a bare remote on disk, from a LINKED
    worktree, through the real hook with `gate` as its `local-ci.sh`.

    The linked worktree is on `side`, one commit ahead of `main`. Returns the
    push and the bare repository.
    """
    identity = ("-c", "user.name=test", "-c", "user.email=t@example.invalid")

    def git(*args: str, cwd: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *identity, *args],
            cwd=cwd,
            env={**os.environ, "ANTS_GLOBAL_HOOKS": str(tmp_path / "none")},
            capture_output=True,
            text=True,
            check=False,
        )

    repo, linked, bare = tmp_path / "clone", tmp_path / "linked", tmp_path / "o.git"
    (repo / "scripts").mkdir(parents=True)
    (repo / "hooks").mkdir()
    shutil.copy(HOOK, repo / "hooks/pre-push")
    script = repo / "scripts/local-ci.sh"
    script.write_text(f"#!/usr/bin/env bash\nset -e\n{gate}\n")
    script.chmod(0o755)
    for args in (
        ("init", "-q", "--bare", str(bare)),
        ("init", "-q", "-b", "main"),
        ("config", "core.hooksPath", str(repo / "hooks")),
        ("add", "-A"),
        ("commit", "-qm", "one"),
        ("worktree", "add", "-q", "-b", "side", str(linked)),
    ):
        done = git(*args, cwd=repo)
        assert done.returncode == 0, done.stderr
    done = git("commit", "-q", "--allow-empty", "-m", "two", cwd=linked)
    assert done.returncode == 0, done.stderr
    return git("push", str(bare), branch, cwd=linked), bare


def test_a_commit_made_while_the_gate_runs_refuses_the_push(tmp_path: Path) -> None:
    """LWSM-1639: over HTTPS, git sends the branch as it stands AFTER this hook
    (measured 2026-12-22 against `git http-backend`), so a commit made during
    the gate reached the remote with neither the scan nor the gate run on it.

    Dies on dropping `refuse_if_moved` from the end of the hook.
    """
    late = (
        f"git -C '{tmp_path / 'clone'}' -c user.name=t -c user.email=t@example.invalid"
        " commit -q --allow-empty -m late"
    )
    pushed, bare = _push_through_the_hook(tmp_path, "main", late)

    assert pushed.returncode != 0, f"the push went out: {pushed.stderr}"
    assert "refs/heads/main moved while this hook ran" in pushed.stderr, pushed.stderr
    assert not list((bare / "refs/heads").iterdir()), "the remote took the push"


@pytest.mark.parametrize(
    ("skipped", "said"), [(True, "gate skipped"), (False, "nothing to check")]
)
def test_a_commit_made_during_the_scan_refuses_a_push_with_no_gate(
    tmp_path: Path, skipped: bool, said: str
) -> None:
    """LWSM-1672. Both early ends of the hook left without asking whether the branch
    had moved, so a commit made during the secret scan could go out unscanned.

    Dies on dropping `refuse_if_moved` from either."""
    repo, sha = _two_remote_repo(tmp_path)
    scan = tmp_path / "hooks/pre-push"
    scan.parent.mkdir()
    scan.write_text(
        "#!/usr/bin/env bash\n"
        "git -c user.name=t -c user.email=t@example.invalid -c core.hooksPath="
        " commit -q --allow-empty -m late\n"
    )
    scan.chmod(0o755)
    # `backup` holds the pushed commit already, so there is nothing to gate.
    done = subprocess.run(
        ["bash", str(HOOK), "backup", "url"],
        cwd=repo,
        env={
            **os.environ,
            "ANTS_GLOBAL_HOOKS": str(scan.parent),
            "LWSM_SKIP_PREPUSH": "1" if skipped else "0",
        },
        input=f"refs/heads/main {sha} refs/heads/main {'0' * 40}\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert said in done.stderr, done.stderr
    assert "moved while this hook ran" in done.stderr, done.stderr
    assert done.returncode != 0, "a commit nobody scanned could go out"


def test_the_gate_s_git_reads_the_pushed_commit_from_a_linked_worktree(
    tmp_path: Path,
) -> None:
    """LWSM-1639: git sets `GIT_DIR` for a hook run from a linked worktree, and
    the gate inherited it. So the gate's `git rev-parse HEAD`, which seeds the
    test order, answered with the pushing worktree's commit, and a `git` run in
    a test's own temporary repository would have acted on this one.

    Dies on dropping the `unset` before the gate.
    """
    pushed, bare = _push_through_the_hook(
        tmp_path, "main", 'printf "GATE HEAD=%s\\n" "$(git rev-parse HEAD)"'
    )

    assert pushed.returncode == 0, pushed.stderr
    sent = (bare / "refs/heads/main").read_text().strip()
    out = pushed.stdout + pushed.stderr
    assert f"GATE HEAD={sent}" in out, out


@pytest.mark.parametrize("source", ["src/lwsm/x.py", "tests/test_x.py"])
def test_moving_code_into_docs_still_runs_the_full_gate(
    tmp_path: Path, source: str
) -> None:
    """LWSM-1486: `git diff --name-only` names only a rename's NEW path, so a
    push moving a module or a test under `docs/` listed `docs/...` alone and
    took `--docs`, while the suite lost a file. `src/` and `tests/` are never
    exempt, and the old side of a rename is as much a change as the new one.

    Dies on dropping `--no-renames` from the hook's diff.
    """
    out = _hook_verdict(tmp_path, "docs/notes.md", renamed_from=source)
    assert "GATE-RAN" in out, out
    assert "ARGS=[]" in out, out


def test_the_drift_check_takes_the_first_version_line_as_the_recipe_does(
    tmp_path: Path,
) -> None:
    """LWSM-1284: every `sed -n ...p` printed EVERY match, so a second
    `version = "x.y.z"` in another TOML table made a two-line value that
    matched nothing, while the recipe's `re.search` takes the first."""
    (tmp_path / "scripts").mkdir()
    shutil.copy(DRIFT, tmp_path / "scripts" / DRIFT.name)
    (tmp_path / "src/lwsm").mkdir(parents=True)
    (tmp_path / "pyproject.toml").write_text(
        '[project]\nversion = "1.2.3"\n\n[tool.other]\nversion = "9.9.9"\n'
    )
    (tmp_path / "src/lwsm/__init__.py").write_text('__version__ = "1.2.3"\n')
    (tmp_path / "README.md").write_text("Current version: **1.2.3** (x)\n")
    (tmp_path / "ROADMAP.md").write_text("> **Current version:** 1.2.3 (x)\n")

    done = subprocess.run(
        ["bash", str(tmp_path / "scripts" / DRIFT.name)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
    )
    assert done.returncode == 0, done.stderr


def test_under_ci_both_drift_and_skips_are_listed_before_the_run_fails(
    tmp_path: Path,
) -> None:
    """LWSM-1284: the drift block exited under LWSM_REQUIRE_ALL_TOOLS=1 before
    the skip block printed, so CI never listed the checks that also did not
    run. The summary is executed, extracted from the real script, with both
    lists preset — the whole gate would take a minute to reach it."""
    text = LOCAL_CI.read_text()
    start = text.index("# Reported BEFORE the pass/skip line")
    block = (
        'RED="" YELLOW="" GREEN="" RESET=""\n'
        "DRIFTED=(shellcheck-drifted)\nSKIPPED=(actionlint)\n" + text[start:]
    )
    script = tmp_path / "summary.sh"
    script.write_text(block)
    env = {**os.environ, "LWSM_REQUIRE_ALL_TOOLS": "1"}

    done = subprocess.run(
        ["bash", str(script)], capture_output=True, text=True, env=env
    )

    out = done.stdout + done.stderr
    assert done.returncode == 1, out
    assert "shellcheck-drifted" in out and "actionlint" in out, out


def test_a_run_that_fails_on_a_skip_does_not_say_it_passed(tmp_path: Path) -> None:
    """15.3: under LWSM_REQUIRE_ALL_TOOLS=1 a skipped check exits 1, but the
    headline above the red line still read "Local CI passed". Run from the real
    summary, as the test above does."""
    text = LOCAL_CI.read_text()
    start = text.index("# Reported BEFORE the pass/skip line")
    script = tmp_path / "summary.sh"
    script.write_text(
        'RED="" YELLOW="" GREEN="" RESET=""\nDRIFTED=()\nSKIPPED=(actionlint)\n'
        + text[start:]
    )

    def run(required: str) -> tuple[int, str]:
        env = {**os.environ, "LWSM_REQUIRE_ALL_TOOLS": required}
        done = subprocess.run(
            ["bash", str(script)], capture_output=True, text=True, env=env
        )
        return done.returncode, done.stdout + done.stderr

    code, out = run("1")
    assert code == 1, out
    assert "passed" not in out, out
    assert "Local CI FAILED" in out, out

    code, out = run("0")
    assert code == 0, out
    assert "Local CI passed, with 1 check(s) SKIPPED" in out, out


# --- LWSM-1413: the same interpreter, environment and order on both sides -----


def test_the_python_pin_names_one_exact_release() -> None:
    """`3.13` let GitHub take the newest 3.13 on the day (3.13.16 on
    2026-10-08) while this machine used the distro's 3.13.15. With
    filterwarnings=error, a difference there fails on one side only."""
    pinned = (REPO / ".python-version").read_text().strip()

    assert re.fullmatch(r"\d+\.\d+\.\d+", pinned), (
        f".python-version is {pinned!r}; it must name a patch release"
    )


def test_the_gate_checks_the_interpreter_and_takes_uv_s_build() -> None:
    """The same NUMBER from the distro is a different build; and a pin nothing
    checks is decoration."""
    text = LOCAL_CI.read_text()

    assert re.search(r"^export UV_PYTHON_PREFERENCE=only-managed$", text, re.M)
    # Read on a line of its own, then checked (LWSM-1614).
    assert re.search(r"pinned_python=\$\(tr [^)]*< \.python-version\)", text) and (
        'check_version python "$pinned_python"' in text
    ), "local-ci.sh does not check the interpreter against .python-version"


def test_the_gate_pins_the_environment_the_runner_has() -> None:
    """Locale, time zone and the variables a developer's shell carries that the
    runner's does not."""
    text = LOCAL_CI.read_text()

    assert re.search(r"^export LC_ALL=C\.UTF-8 TZ=UTC$", text, re.M)
    unset = re.search(r"^unset PYTEST_ADDOPTS .*$", text, re.MULTILINE)
    assert unset, "local-ci.sh does not clear PYTEST_ADDOPTS"
    # PYTHONOPTIMIZE strips `assert`, so a gate step written as one would pass
    # whatever it checked (LWSM-1491).
    for name in ("PYTHONPATH", "VIRTUAL_ENV", "PYTHONOPTIMIZE"):
        assert name in unset.group(0).split()


def test_the_entry_point_step_does_not_rest_on_assert() -> None:
    """LWSM-1491: `assert eps` vanishes under `python -O`, and a missing console
    script then passed the step. An explicit exit cannot be optimised away."""
    step = LOCAL_CI.read_text().split('step "Entry points resolve"', 1)[1]
    step = step.split("step ", 1)[0]
    assert "assert " not in step, step
    assert "SystemExit" in step, step


def test_the_test_order_is_seeded_from_the_commit() -> None:
    """The pre-push run and GitHub's run of one commit share an order, so an
    order-dependent failure shows up before the push."""
    text = LOCAL_CI.read_text()

    assert "git rev-parse --short=8 HEAD" in text
    assert "--randomly-seed=$((16#$head))" in text
    runs = re.findall(r"^ *uv run pytest .*$", text, re.M)
    assert runs, "the gate runs no tests"
    for run in runs:
        assert '"${order[@]}"' in run, f"this run is not given the seed: {run}"


def test_the_runner_has_every_tool_a_test_skips_without() -> None:
    """A test skipped on GitHub and run here is a check GitHub does not make.
    `desktop-file-validate` was the one (LWSM-1413)."""
    skipped_without = {
        tool
        for path in (REPO / "tests").glob("test_*.py")
        for tool in re.findall(
            r'which\("([^"]+)"\) is None', path.read_text(encoding="utf-8")
        )
    }
    # The runner image has bash. A tool added here needs a package in the workflow.
    assert skipped_without == {"bash", "desktop-file-validate"}
    assert re.search(r"^ +desktop-file-utils$", WORKFLOW.read_text(), re.M)


def test_the_usage_line_names_every_flag_the_gate_accepts() -> None:
    """The synopsis read `[--fast]` after `--docs` was added, so `--help`'s
    first line hid a flag the hook itself uses (2026-10-08 review, L10-L6).

    Read from the script's own `case` arms, so a flag added later is held to
    the same rule.
    """
    accepted = re.findall(r"^\s+(--[a-z-]+)\) ", LOCAL_CI.read_text(), re.M)
    assert accepted, "no flag arms found in local-ci.sh"
    done = subprocess.run(
        [str(LOCAL_CI), "--help"], capture_output=True, text=True, check=True
    )
    synopsis = done.stdout.splitlines()[0]
    missing = [flag for flag in accepted if f"[{flag}]" not in synopsis]
    assert not missing, f"usage line {synopsis!r} omits {missing}"


def test_the_release_upload_replaces_an_asset_already_there() -> None:
    """LWSM-1546. A re-run after an upload meets the asset it uploaded; without
    `--clobber`, `gh release upload` refuses it and the re-run fails.

    Dies on dropping the flag.
    """
    text = RELEASE_WORKFLOW.read_text()
    assert re.search(r"^\s+gh release upload --clobber \"\$TAG\"", text, re.M), text


def _release_jobs() -> dict[str, str]:
    """Each job in release.yml, by name, as the text of its block."""
    text = RELEASE_WORKFLOW.read_text()
    jobs = text[text.index("\njobs:\n") :]
    parts = re.split(r"^  ([A-Za-z0-9_-]+):\n", jobs, flags=re.M)
    return dict(zip(parts[1::2], parts[2::2], strict=True))


def test_only_a_job_that_runs_no_repository_code_can_write_to_the_release() -> None:
    """LWSM-1550. Write permission covered checkout, setup-uv and the whole
    build when one job did everything. A job holding `contents: write` must
    check nothing out and run no script from the repository; the build job
    holds read access only.

    Dies on giving the build job write access, or on folding the two back
    into one job.
    """
    jobs = _release_jobs()
    writers = {name: body for name, body in jobs.items() if "contents: write" in body}
    assert writers, "no job can attach the AppImage"
    for name, body in writers.items():
        assert "actions/checkout" not in body, f"{name} checks out code, can write"
        assert "./scripts/" not in body, f"{name} runs a repo script, can write"
    builders = [name for name, body in jobs.items() if "build-appimage.sh" in body]
    assert builders, "no job builds the AppImage"
    for name in builders:
        assert "contents: read" in jobs[name], f"{name} builds, not read-only"


# --- LWSM-1674: a queued run says how many of its steps are done -------------


def _reported(tmp_path: Path, body: str, *, installed: bool = True) -> list[str]:
    """Run `body` after sourcing the real `lib.sh`, and return what it told a
    stand-in `quiet-machine`, one entry per call."""
    binaries = tmp_path / "bin"
    binaries.mkdir()
    record = tmp_path / "calls"
    record.write_text("")
    if installed:
        stub = binaries / "quiet-machine"
        stub.write_text(f'#!/bin/sh\necho "$*" >> {record}\nexit 1\n')
        stub.chmod(0o755)
    bash = shutil.which("bash")
    assert bash, "bash is not on PATH"
    script = f"set -Eeuo pipefail\n. {LIB}\n{body}"
    result = subprocess.run(
        [bash, "-c", script],
        capture_output=True,
        text=True,
        check=False,
        env={**os.environ, "PATH": f"{binaries}:/bin" if installed else str(binaries)},
    )
    assert result.returncode == 0, result.stderr
    return record.read_text().splitlines()


def test_each_finished_step_is_reported_the_last_one_too(tmp_path) -> None:
    """The stand-in fails every call, so this also proves a failed report does
    not stop the gate."""
    calls = _reported(tmp_path, "give_total 2\nstep a\nstep b\nsteps_done")
    assert calls == ["tasks 2", "tasks +1", "tasks +1"]


def test_steps_without_a_total_report_nothing(tmp_path) -> None:
    """A script sourcing lib.sh inside a gate run, as these tests do, would
    otherwise add its steps to that gate's count."""
    assert _reported(tmp_path, "step a\nstep b\nsteps_done") == []


def test_the_steps_run_where_nothing_counts_them(tmp_path) -> None:
    """GitHub's runner and other machines have no `quiet-machine`."""
    _reported(tmp_path, "give_total 2\nstep a\nsteps_done", installed=False)


def test_the_docs_total_stops_where_the_docs_run_stops(tmp_path) -> None:
    """Both totals are read from the script, so an added step is counted. The
    marker the script passes must be a line it holds, once."""
    text = LOCAL_CI.read_text()
    marker = "if [[ $DOCS -eq 1 ]]; then"
    assert text.splitlines().count(marker) == 1
    assert f"steps_in scripts/local-ci.sh '{marker}'" in text
    before = text[: text.index(f"\n{marker}\n")]
    everything = len(re.findall(r'^step "', text, re.M))
    documentation = len(re.findall(r'^step "', before, re.M))
    assert 0 < documentation < everything
    out = subprocess.run(
        [
            "bash",
            "-c",
            '. "$1"; steps_in "$2" "$3"; echo; steps_in "$2"',
            "_",
            str(LIB),
            str(LOCAL_CI),
            marker,
        ],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    assert out == [str(documentation), str(everything)]
