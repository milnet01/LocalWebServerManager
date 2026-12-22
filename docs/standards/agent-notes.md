# Agent notes — LocalWebServerManager

Purpose: so that a helper agent of the author's knows this project's
commands without each brief repeating them. An agent reads only the section
named after it.

## doc-writer

- **Set-up in a new worktree:** `uv sync --locked --extra dev`.
- **Format:** `uv run ruff format <file>` on every Markdown file you write.
  The gate's `ruff format --check` reads the Python blocks in Markdown.
- **Doc check:** `./scripts/local-ci.sh --docs`.
- **This repository is public:** author-private facts go only in the
  gitignored `docs/private/`.
