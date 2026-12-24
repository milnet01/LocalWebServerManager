# Contributing to LocalWebServerManager

Thanks for considering a contribution. This project follows a
disciplined, document-driven workflow — please read this file
before opening an issue or PR so we're on the same page.

**The app runs and is released** as an AppImage on the
[releases page](https://github.com/milnet01/LocalWebServerManager/releases);
the Status section of [README.md](README.md) says what it does.
Bug reports against a release are welcome, as is work on an item
that is already scoped.

## Quick orientation

- **`ROADMAP.md`** — what's planned, with stable IDs.
- **`CHANGELOG.md`** — what's shipped (Keep-a-Changelog).
- **`docs/standards/`** — where this project differs from the
  shared standards it follows, one `*-overrides.md` file each;
  its `README.md` is the index.
- **`docs/specs/`** — per-feature specs.
- **`docs/decisions/`** — Architecture Decision Records.
- **`ROADMAP.md`** — what is in flight and what is next.

## Reporting bugs

Open an issue using the **Bug report** template. Please
include:

- The project version (`grep '^version' pyproject.toml`, or the
  latest release tag once there is one).
- Steps to reproduce — minimal, deterministic.
- What you expected vs what happened.
- Logs, stack traces, or screenshots if relevant.

If the bug already has a corresponding `known-issue-NNN` in
`docs/known-issues.md`, mention it.

## Suggesting a feature

Open an issue using the **Feature request** template. Be
explicit about the user story ("a person who … wants to … so
that …"). Features that fit the existing roadmap are easier to
land than features that require a design refresh.

## Translating the app

1. Run `uv sync --extra dev`, then `./scripts/translations.sh update de`, with
   your language's code in place of `de`. It makes
   `src/lwsm/translations/lwsm_de.ts`.
2. Translate it in Qt Linguist or a text editor. Keep each `%1` and `%2`; they
   may change places. An `&` goes before the letter that Alt presses, and no two
   in one window may be the same. Some sentences ask for one wording per plural
   form.
3. Run `./scripts/translations.sh build`, start the app with `uv run lwsm`, and
   choose the language in Preferences.
4. Commit the `.ts` file. The `.qm` files are built, never committed.

## Submitting a pull request

Before opening a PR:

1. Make sure the change is anchored in a roadmap item with a
   stable ID. If there isn't one, propose it as an issue first
   so we can agree on scope.
2. Commit subjects are `<ID>: <description>`; the rest of this
   project's commit rules are in `docs/standards/commits-overrides.md`.
3. Follow `docs/standards/coding-overrides.md` for the project's
   coding conventions.
4. Follow `docs/standards/testing-overrides.md` for test discipline:
   tests fail before code that makes them pass.

   The shared standards these files override live on the
   maintainer's machine; `docs/standards/README.md` explains.
5. **Install the pre-push hook once per clone**, and it runs the
   gate for you:

   ```bash
   git config core.hooksPath .githooks
   ```

   `core.hooksPath` is a local setting and cannot be committed,
   so this is the one step a checkout cannot do for you.

   The gate is `./scripts/local-ci.sh` — tool versions against
   `scripts/ci-tools.env`, a locked dependency sync, version
   lockstep, lint, format check, syntax, type check (pyright),
   entry-point resolution, tests, shellcheck and workflow YAML. CI runs that same script rather than restating its
   steps, and the script pins the Python, locale, time zone and
   test order both sides use, so the two cannot drift apart.

   **Running it by hand is more forgiving than CI**, and that is
   deliberate: a missing tool is reported as a SKIP and a tool at
   the wrong version as TOOL DRIFT, and it still finishes with
   "Local CI passed" so you can test your own change. CI and the
   hook both set `LWSM_REQUIRE_ALL_TOOLS=1`, where either is
   fatal. So the hook, not a hand run, is what tells you whether
   CI will agree.

   **A docs-only change runs only the documentation checks**
   (`./scripts/local-ci.sh --docs`), with exceptions. `CLAUDE.md`,
   `README.md`, `CONTRIBUTING.md`, `docs/design-look-and-feel.md`,
   `docs/design-accessibility.md`, `docs/making-a-theme.md` and everything
   under `docs/standards/` and `docs/claude/` are asserted against by the suite, so
   editing one can turn it red — they always run the full gate.
   `scripts/`, `.github/`, `src/` and `tests/` always do too: a
   change to the checker must run the check. Where the
   maintainer's machine-wide hook is installed, every push is also
   scanned for secrets first, whatever it touches. That hook is not
   in this repository: in a clone without it, the hook prints
   `NO SECRET SCAN on this machine` and the push goes ahead.

PRs that don't follow the standards may be asked to update
before review.

## Code of conduct

This project follows the [Contributor Covenant 2.1](CODE_OF_CONDUCT.md).
Report a problem privately through the channel it names.

## Questions

Open a `Question` issue (use the feature-request template and
prefix the title with `[question]`).
