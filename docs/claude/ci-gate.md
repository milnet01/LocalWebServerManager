# The local CI gate — detail

Moved word for word out of `CLAUDE.md` on 2026-10-01, to keep the
always-loaded instructions under Claude Code's size limit.
`CLAUDE.md` § Before pushing and § Build and test points here and still holds the rules.

**The hook gates the commits being pushed, not your working tree**
(LWSM-1160). It checks each pushed tip out into a detached worktree and
runs the gate there, so uncommitted work neither hides a failure nor
invents one. Your tree is not touched, and the extra checkout costs
about five seconds. **So a push runs the pushed commit's own code**: its
`local-ci.sh`, what `uv sync` builds and its tests, as you. Pushing a
branch you have not read, such as a contributor's you are mirroring, runs
it (LWSM-1614).

**A branch that moves while the gate runs refuses the push** (LWSM-1639).
Over HTTPS, git sends the branch as it stands after the hook, not the commit
the hook was given, so a commit made meanwhile would go out neither scanned
nor gated. Push again. The hook refuses over any transport, though SSH and a
path send the commit named. **A push whose commits git cannot list is refused
too**, never read as "nothing to check".

**The gate runs without git's own variables.** Git sets `GIT_DIR` for a hook
run from a linked worktree, and with it set, every `git` the gate or a test
runs acts on the pushing checkout. The hook clears what
`git rev-parse --local-env-vars` lists before it starts the gate.

The hook decides docs-only **by the paths in the push, never by the
commit subject** (both sides of a rename, LWSM-1486), and `scripts/`, `.github/`, `src/` and `tests/` are
never exempt — a change to the checker must run the check.
`tests/test_ci_contract.py` asserts that, because an exemption that
grew to cover `scripts/` would let an edit to the gate skip the gate.

**Some markdown takes the FULL gate, and that was missed until
2026-08-19**: `CLAUDE.md`, `README.md`, every file under
`docs/standards/` and `docs/claude/`, the theme guide (`making-a-theme.md`), and
the two design documents that name theme ids
(`design-look-and-feel.md`, `design-accessibility.md`) are asserted
against by `tests/test_docs.py`, and
`CONTRIBUTING.md` by `tests/test_ci_contract.py`, so an edit to one can
redden the suite. `.claude/bump.json` takes the full gate for the same
reason, though it is not markdown. They never take the docs mode. The cost of learning this was a red CI run on
`5f1891f`, a markdown-only push that skipped the gate on the strength of
its paths and was caught by GitHub instead. **The carve-out list is
imported from `test_docs.ASSERTED`, never copied** — a standard added
there alone would otherwise leave the contract test green while the file
it governs skips the suite. And the test **runs** `docs_only()` rather
than reading it: its predecessor scanned the case arms as strings, which
can say which patterns are present but never which arm a path lands in.
Every assertion in it held while the escape went through.

**The hook runs the gate under CI's environment, not a developer's** — it
sets `LWSM_REQUIRE_ALL_TOOLS=1`, so a check that did not run and a tool at
a version CI does not install both REFUSE the push instead of warning about
it. Added 2026-08-21 (LWSM-1159), and it is the same argument the hook
already made for `--fast`: what runs here has to be what runs on GitHub.
Measured with actionlint off PATH, the identical tree exited **0** through
the hook and **1** under the workflow — so the push went out and GitHub
failed it, which is precisely the split the hook exists to close. Running
`./scripts/local-ci.sh` **by hand** is unaffected and stays lenient.

**`scripts/lib.sh` is sourced by `scripts/local-ci.sh` and
`scripts/local-release.sh`.** It holds what they share: the colour
variables, `step`, `fail` and the ERR trap that names the step that broke.
It runs nothing itself. Both scripts change into the repository root first
and source it by that relative path, so it works from the hook's scratch
checkout and from the workflow alike; a script that copies either one
elsewhere must copy it too.

**The tool VERSIONS are pinned in `scripts/ci-tools.env`, which both
the workflow and the gate read**, and the gate reports any tool whose
version differs from the pin as **TOOL DRIFT** — a warning locally, and
fatal under `LWSM_REQUIRE_ALL_TOOLS=1`, where a mismatch means CI did
not install what it promised. **Pinning the steps was never enough; a
gate is its tools.** Found the hard way on 2026-08-18: local shellcheck
0.11.0 passed `scripts/*.sh` while the runner's apt shipped 0.9, which
reports SC2015 on `command -v` guards that 0.11 accepts — so five
consecutive pushes went red against a green local run. To bump a tool,
change the version there; the workflow interpolates it and
`tests/test_ci_contract.py` fails if the two ever part. shellcheck and
actionlint are **downloaded release tarballs checked against a pinned
SHA-256**; actionlint was `go install`ed until a runner's Go failed to
fetch a newer toolchain on 2026-10-08 (LWSM-1413). actionlint runs the
`shellcheck` on PATH, so one pin governs both shell checks.

**`uv` is the exception to the interpolation**, because `setup-uv` takes
its version as a `uses:` input and a `uses:` input cannot read a shell
variable. The workflow repeats the literal and the contract test asserts
the two are equal — the test is doing the job interpolation does for the
other three.

There is no compile step. `scripts/local-ci.sh` runs, in order: the
tool-version check against `scripts/ci-tools.env`, `uv sync --locked`, the
version lockstep check, `ruff check`, `ruff format --check`,
`python -m compileall src tests` (the syntax gate), `pyright` over
`src/` at its standard level (LWSM-1066), an
entry-point resolution check, `pytest`, `shellcheck`, and
`actionlint` + `yamllint`. A check whose tool is missing is
reported as an explicit **SKIP**, never folded into the pass —
**each tool is tracked separately**, because sharing one flag
between `actionlint` and `yamllint` made a missing `actionlint`
report a clean pass (reproduced and fixed 2026-08-06).

**`yamllint` runs `--strict` against `.yamllint.yml`, not `-d relaxed`**
(2026-08-18). Two changes, and both were needed to make CI *fully*
clean rather than merely passing. The config raises `line-length` to
**100**, because 80 is the wrong limit for a file whose central security
practice is pinning every action to a 40-character commit SHA — 63
characters of a pinned `uses:` line are spoken for before the action is
named, and `actions/checkout` fit inside 80 by a single character while
`astral-sh/setup-uv` did not. Neither the SHA nor the trailing version
comment can be shortened: the comment must stay trailing or dependabot
stops rewriting it. And `--strict` makes a warning exit non-zero,
because yamllint's default is to report one and exit 0 — which is how an
82-character line sat in the CI annotations of runs everyone read as
green. **Turn a warning class fatal only once its count is zero**; the
alternative is a gate people learn to push past.

`-c` and `-d` are mutually exclusive, so reverting to `-d relaxed`
silently discards the config *and* the raised limit together.

In CI, a SKIP is **fatal**: the workflow sets
`LWSM_REQUIRE_ALL_TOOLS=1`, so the machine that is supposed to
hold every tool cannot report green on a degraded run. **The
`pre-push` hook sets it too** (LWSM-1159) — a local run standing in
for CI has to answer the question CI will ask. What stays lenient is
running the script **by hand**: a missing linter should not stop you
testing your own change, and that is the only case the asymmetry was
ever for.

`.python-version` is committed and names an **exact patch release**,
and the gate sets `UV_PYTHON_PREFERENCE=only-managed`, so a developer's
machine and the runner resolve the **same** interpreter: uv's own build
of that release. The gate checks it like a tool, against
`.python-version`. `requires-python` is only a floor, and
`filterwarnings = ["error"]` would turn any divergence into a red build
that does not reproduce locally. Until 2026-10-10 the file said `3.13`:
GitHub took the newest 3.13 (3.13.16) while this machine used the
distro's 3.13.15, and nothing compared them (LWSM-1413). **To bump
Python**, close the app first: the very next `uv` command after
`.python-version` changes (not only the gate) rebuilds `.venv`, which the
installed app runs from (measured 2026-10-10).

**The gate pins the rest of the environment the runner has**: `LC_ALL`
and `TZ`, and it clears `PYTEST_ADDOPTS`, `PYTHONPATH`, `VIRTUAL_ENV`
and their kin, which a developer's shell carries and the runner's does
not. **The test order is seeded from the commit**, so the pre-push run
and GitHub's run of the same commit shuffle the tests the same way, and an
order-dependent failure often shows before the push. A pull request's run
tests a merge commit, which has another seed. **The tests run on several
processes** (pytest-xdist, LWSM-1329); the Tests step in
`scripts/local-ci.sh` says how many and why, and how to change it. Which
tests share a process differs between runs, even under one seed.
**A tool a test needs is
installed on the runner too** (`desktop-file-utils`), or that test
skips on GitHub alone (LWSM-1413).

**What `--docs` runs** (moved from `CLAUDE.md` § Before pushing on
2026-10-15). It is the docs-only mode, not the whole gate, because a full
gate on every typo fix trains people to skip it. `--docs` runs the
steps up to and including the format check, which reads every `.md`
because ruff formats the Python blocks inside markdown; among them, the
version lockstep reads `ROADMAP.md`. It does **not** run the suite, which
is why a file the suite reads takes the full gate.
