<!-- ants-spec-format: 1 -->
# LWSM-1029 — Give each project its own menu entries: open a file, open a page, run a command

**Status:** accepted (2026-12-04).
**Kind:** implement.
**Source:** ROADMAP LWSM-1029 (user-2026-08-03; scope decisions user-2026-12-04).
**Blocked by:** LWSM-1344 (shipped).  **Pairs with:** LWSM-1027.

**Layman:** Each project can have its own extra entries in its right-click menu, such as
*Edit prompts.md* or *Refresh stats now*, so nothing the old per-project tray
icons offered is lost.

## 1. Goal

After this ships, a project's right-click menu lists the actions the user
added for it, below the app's own entries. An action opens a file inside the
project, opens a web page, or runs a command in the project's folder, with the
command's output in that project's log. The user adds, changes, reorders and
removes actions in a small *Custom actions…* window opened from the same
menu. The actions are saved in `projects.json`; a command the user has not
confirmed in this app asks once before it runs.

## 2. Problem

1. **The per-project trays this app replaces carry actions it cannot do.**
   project-c's tray offers two *open this file in my editor* entries and
   project-d's a *refresh my data now* command. Without them, retiring those
   trays (LWSM-1027's remaining half) is a downgrade.
2. **`actions` is stored and never read.** `registry.ProjectRecord.actions`
   holds one `configfile.canonical_json` string per element, checked only for
   being a list of serialisable values (`registry._actions_or_reason`). Its
   docstring and `LWSM-1007-registry-persistence.md` § 4.2 leave the
   per-action schema and its load-time validation to this item.
3. **A command is code running.** `projects.json` is hand-editable, so it is
   also editable by anything running as this user. `design.md § Persistence`
   already says user-owned is not trusted: an action is validated before use,
   and (§ 3) a command the user never confirmed here is not run unasked.

## 3. Scope decisions (agreed with the user)

From the user, 2026-12-04 (recorded on LWSM-1029):

- **Actions are entries in the row's right-click menu.** The app has no
  detail pane, which `design.md § Custom project actions` assumed.
- **They are edited in a small per-project window**, *Custom actions…*, opened
  from that menu. Not by hand-editing the file, though a hand edit is read.
- **The tray keeps no per-project menu.** The 2026-08-03 decision recorded in
  `tray.py`'s module docstring stands; the roadmap bullet's *tray submenu* is
  withdrawn.
- **A command not confirmed in this app asks once.** Saving a command in the
  window confirms it. One that arrived any other way, or whose script changed
  since, asks *Run this?* first, as a launcher does (ADR-0003 § Trust).

Decided by the author, recorded so they are not re-argued:

- **A fixed 60-second limit, not a setting.** `design.md` asked for a
  settings-backed one. A command that needs longer is not what this feature is
  for, and LWSM-1034 set the same precedent with its fixed interval. The user
  may still ask for a setting.
- **One command at a time per project.** While one runs, that project's other
  commands are disabled. Per-action tracking buys nothing the user asked for.
- **A page action uses a tick-box, not a `{port}` placeholder.** The design's
  `{port}` text was always meant to be parsed rather than substituted; a
  boolean field gives that by construction, and is what the window shows.
- **An invalid action is kept, not erased.** It is left out of the menu, named
  in the window with its reason, and written back unchanged, as
  `ProjectRecord.unknown` keeps keys an older build cannot read.

## 4. Design

### 4.1 The stored shape — `projects.json`

Each element of a record's `actions` list is one JSON object:

```json
{"label": "Edit prompts.md", "kind": "open_file", "path": "prompts.md"}
{"label": "Admin page", "kind": "open_url", "url": "http://localhost/admin", "with_port": true}
{"label": "Refresh stats now", "kind": "run_command", "argv": ["python3", "refresh.py"], "needs_server": false}
```

| Key | Kinds | Type | Default | Rule |
|---|---|---|---|---|
| `label` | all | string | required | 1–60 characters after trimming; no character of Unicode category `Cc` or `Cf` |
| `kind` | all | string | required | `open_file`, `open_url` or `run_command` |
| `path` | `open_file` | string | required | 1–4096 characters, no NUL; relative to the project, or absolute |
| `url` | `open_url` | string | required | ≤ 2048 characters; § 4.3 |
| `with_port` | `open_url` | bool | `false` | `true`: the URL gets the project's running port (§ 4.3) |
| `argv` | `run_command` | list of strings | required | 1–64 elements, each 1–4096 characters, no NUL |
| `needs_server` | all | bool | `false` | `true`: the entry is disabled unless the row is running |

A project holds at most **10** actions (`MAX_ACTIONS`). `schema_version` stays
`1` and storage stays opaque, per `LWSM-1007-registry-persistence.md` § 4.2:
`registry.py` is unchanged, and validation is the new module's job (§ 4.2).
A key not in the table is ignored, and kept while its action is not edited. An element beyond the tenth is
invalid with a reason, and kept.

### 4.2 Reading it — `src/lwsm/actions.py`

A new core module. It may import `QtCore` (for `QUrl`) and never `QtWidgets`
(`coding-overrides.md` § O1).

```python
MAX_ACTIONS = 10
ACTION_TIMEOUT_SECONDS = 60.0

@dataclass(frozen=True)
class OpenFile:   label: str; path: str; needs_server: bool; stored: str = ""
@dataclass(frozen=True)
class OpenUrl:    label: str; url: str; with_port: bool; needs_server: bool; stored: str = ""
@dataclass(frozen=True)
class RunCommand: label: str; argv: tuple[str, ...]; needs_server: bool; stored: str = ""
@dataclass(frozen=True)
class Broken:     stored: str; reason: str

Action = OpenFile | OpenUrl | RunCommand

def parse(stored: tuple[str, ...]) -> tuple[Action | Broken, ...]:
    """One entry per stored element, in order. Never raises."""

def store(actions: Sequence[Action | Broken]) -> tuple[str, ...]:
    """The canonical strings for `ProjectRecord.actions`. A `Broken` is
    written back as its `stored` text."""

def needs_server(action: Action) -> bool:   # needs_server or with_port

def resolve_file(project: Path, action: OpenFile) -> Path:
    """§ 4.4's checks; raises `ActionRefused` with a sentence for the user."""

def build_url(action: OpenUrl, port: int | None) -> QUrl:
    """§ 4.3; raises `ActionRefused`."""

def command_fingerprint(project: Path, argv: tuple[str, ...]) -> str:
    """§ 4.7."""
```

`parse` sets `stored` to the element's text as read, and `store` writes a
non-empty `stored` unchanged, so an unedited save changes nothing (INV-2).
An action the window built or edited has `stored` empty and is written from
its fields alone.

`url_refusal` is § 4.3's check, which `parse` and `build_url` share. The
window's one-line summary of an entry is the window's own, so it is translated
(`actionsdialog.py`).

`parse` checks only the stored shape (§ 4.1's table and § 4.3's URL rules).
What can change between a save and a click (a file appearing, a port moving)
is checked when the entry is used, by `resolve_file` and `build_url`.

### 4.3 `open_url`

The URL is parsed with `QUrl(url, QUrl.ParsingMode.StrictMode)` and must be
valid, with scheme `http` or `https`, a non-empty host, and no user name or
password. With `with_port`, it must carry no port of its own, and
`build_url` calls `QUrl.setPort` with the row's `RowView.open_port`, the
port Open uses. On a row whose open port is not held by the project's own server
(`RowView.open_port_is_ours`), a `with_port` entry first asks
Open's disclosure question and opens nothing if the row changed meanwhile, as
`MainWindow._open_project` does (LWSM-1445). No string is ever substituted into the text. With no port to
use, the entry is disabled (§ 4.5) and `build_url` refuses.

### 4.4 `open_file`

`resolve_file` joins a relative `path` to the resolved project, resolves
symlinks, and refuses, with a reason, a result that is outside the project
(`os.path.commonpath`), missing, neither a directory nor a regular file, a file ending `.desktop`
or that `QMimeDatabase().mimeTypeForFile` reads as `application/x-desktop`,
or whose first line that is neither blank nor a comment is `[Desktop Entry]`,
or a regular file with any execute bit. The content check is there because
`QMimeDatabase` reads shared-mime-info, and where that is hidden it reads an
extensionless desktop entry as plain text (measured under the tests' pinned
`XDG_DATA_DIRS`). A directory is allowed and opens in
the file manager.
The resolved path is what is handed to the window's `_open_url`
(`QDesktopServices.openUrl` by default) as `QUrl.fromLocalFile`, so a
symlink swapped after the check reaches no file the check did not see.

### 4.5 The menu — `projectrow.ProjectRow`

Below the row's existing actions, after a separator: one `QAction` per valid
action, in stored order, then *Custom actions…*. Each entry:

- has the label as its text, with every `&` doubled so a label never
  creates a mnemonic (LWSM-1623's class);
- is disabled when `actions.needs_server(action)` holds and the row's status is not in
  `RUNNING_STATES`, when `with_port` holds and `open_port` is `None`, or,
  for a command, while that project has one running.

`RowView` gains `actions`, the record's stored strings, and `action_running`.
`ProjectRow.update_from` rebuilds the entries only when `actions` changes, so
an open menu is not rebuilt under the user each poll.

### 4.6 Running a command — `supervisor.py`, `controller.py`

`Supervisor.run_action(project, name, label, argv, port, browser, *, timeout,
on_done) -> ActionRun` spawns `argv` with `_spawn`'s settings: `cwd` the project,
`build_child_env(port, browser=browser)` (so `PORT` and `LWSM_MANAGED` are
set as for a launcher), stdin from `/dev/null`, `start_new_session=True`,
`close_fds=True`, and stdout and stderr on a descriptor from
`_open_log(log_path_for(project, name))`, the same file the log panel follows.
Before and after the child, the app writes one line to that file:
`--- Refresh stats now: started ---` and
`--- Refresh stats now: finished (exit 0) ---`, or `(stopped after 60 s)`,
with `; still running: pid N` added where a stop left a process.
Action runs are tracked in their own map, never `_registry.processes`,
so a run never reads as the project's server and Stop never signals it.
**A run takes no systemd scope** (decided at build, 2026-12-04): `_spawn`'s
scope exists so a server outlives the app (LWSM-1420), and a command is
stopped when the app closes, so the scope would add only its check.
`Supervisor.action_running(project)` answers whether one runs. The
controller passes `timeout=actions.ACTION_TIMEOUT_SECONDS`; `on_done` is
called once, from the watcher thread, with an `ActionOutcome` (exit code,
whether it timed out, whether the app was closing).

A waiter thread waits up to `ACTION_TIMEOUT_SECONDS`; past it, the group gets
`SIGTERM`, then `SIGKILL` after `GRACE_SECONDS`, as `stop` does.
`Supervisor.close` stops every action run with `SIGTERM`, then `SIGKILL`
after `KILL_TIMEOUT_SECONDS`: a command is a task asked for now, not a service
(`design.md` § Custom project actions; contrast ADR-0003).

`ProjectController.run_action(path, index)`, where `index` is the action's
position in `actions.parse(record.actions)` with `Broken` entries counted,
refuses while `path` is in its new `_action_running: set[Path]`. It then
checks the command's trust (§ 4.7): an unconfirmed one emits a new
`command_confirmation_required(path, index, fingerprint)` signal and starts
nothing. Otherwise it starts the run and adds the path. Completion reaches the GUI thread as a
queued signal carrying `(path, label, outcome)`; the slot removes the path,
emits `projects_changed` and `command_finished`, and the window says how it ended:
*Refresh stats now finished* as a status message, or *Refresh stats now failed
(exit 3)* / *was stopped after 60 seconds* at the project's row, until the next
click on Open or a menu entry there.
A running command never changes the row's state word.

### 4.7 Confirming a command — `stores.TrustStore`

The fingerprint is `actions.command_fingerprint(project, argv)`: a SHA-256
over the exact argv plus two kinds of file, each with its length:

- **every argument that names a regular file of the project**, found as the
  system finds it from the project's folder. It is the project's when it is
  written inside the folder or, with links followed, lies inside it, so
  `python3 /link/to/site/refresh.py` is bound to `refresh.py`. An argument too
  long to be a path names none.
- **the files that decide what its program runs without being named**
  (`trust.deciding_files`): the launchers' own table (LWSM-1023 § 4.6), so that
  `docker compose restart` is bound to the Compose files and `flask db upgrade`
  to `app.py`. An absent one counts as absent, so adding it
  asks again. The whole `package.json` counts, so a new dependency asks once
  more; a launcher's confirmation covers its script alone.
  For `node`, an argument may leave the ending out, and a `..` after a link is
  refused, both as in LWSM-1023 § 4.6.

**The project's own Python environment** (LWSM-1641). `.venv/bin/python script.py`
is accepted, though `python -m venv` and `uv` make that `python` a link to one
installed outside the project, which is refused for any other file. It is
accepted (`trust.environment_python`) only as the program, in the `bin` folder of
an environment inside the project (one with a `pyvenv.cfg`), and where both the
link's name and the name of what it leads to are Python's. That program, and every folder
on the way to it, meets the same checks on who may change them. The fingerprint
takes the place the link leads to and the bytes of `pyvenv.cfg`, so another Python
asks again. A program the user's account owns, as `uv` installs it, adds its size
and time of change; the system's own does not, since each update of it would ask
about every command. The start command keeps ADR-0003's refusal.

**Left out**, so that a change to it does not ask, and the question says that
the app cannot know every file: LWSM-1023 § 4.6's list; a file named inside an
argument (`--config=x.py`, the text of
`sh -c`) or by a module name (`python3 -m refresh`); a folder given to the
program (`make -C sub`); the packages of a Python environment; a program reached through another (`env npm …`); and
`server.js`, which `npm start` runs where `package.json` has no `start` script.

A command that rewrites a file it is bound to, as `npm install x` does
`package.json`, asks each time.

Each such file first goes through
`trust.validate_launcher`, which resolves it and refuses what ADR-0003
refuses for a launcher; a refusal starts nothing and becomes the status
message. `trust.bounded_regular_bytes` then reads the resolved target. All of
it has one time limit (`boundedpath.FILES_SECONDS`), and no answer is a refusal
too (LWSM-1695). So a script edited after confirmation asks again. `trust.launcher_confirmation` is not
reused: it hashes a named script only for `./script` and `<interpreter> <file>`, so
`python3 refresh.py --all` would be bound to its argv alone. `trust.json` gains one key:

```json
{"schema_version": 1, "confirmed": {...},
 "commands": {"/abs/project": ["<sha256 hex>", "..."]}}
```

At most 64 fingerprints per project, oldest dropped first.
`TrustStore.confirm_command(project, fingerprint)` and
`is_command_confirmed(project, fingerprint)` read and write it under the
store's lock, with `_load`'s refusals: a bad entry is dropped with a reason
and trusts nothing. *Forget trust* on the row (`forget_trust_action`) clears
both keys for that project.

Saving the window confirms each command whose argv the project did not have
before. A new label, a new place in the list, or **OK** on an unchanged form
confirms nothing, since the command may be a hand edit or its script may have
changed. A click on an unconfirmed
command shows a modal question naming the project, its folder and the `shlex.join` of the
argv, with **Run** and **Cancel**, Cancel the default. Its text scrolls, so the
buttons stay on the screen, and words above them say when there is more below. What
will run comes first, and a long project name is cut in the middle. It says when the app asks, not whether this command is
new or changed, since a yes is kept per command and not per menu entry. **Run** confirms and calls `run_action` again.

### 4.8 The window — `src/lwsm/actionsdialog.py`

`ActionsDialog(QDialog)`, modal, opened from *Custom actions…*. A list of the
project's actions, each with what it does (*Opens prompts.md*,
*Runs: python3 refresh.py*, by `shlex.join`), and a `Broken` one as
*Not usable: <reason>*, each shown whole and wrapped, with
**Add…**, **Edit…**, **Remove**, **Move up**, **Move down**, and **Save** /
**Cancel**. **Add…** and **Edit…** open a form: *Label*; *What it does*
(*Open a file* / *Open a web page* / *Run a command*); then, by kind, *File*
with **Browse…** (a `QFileDialog` starting in the project), *Web address*
with *Use the project's port*, or *Command* (split with `shlex.split`, shown
with `shlex.join`), each with its label showing; and *Only when the project is
running*. The form refuses **OK** with the reason `actions.parse` gives, shown
under the fields and announced, with focus put in the field it is about.
**Enter** in the list opens the chosen entry and never saves, and a button that
goes dead, such as **Move up** at the top, leaves focus in the list.

**Save** writes through `MainWindow._write_records` with
`replace(record, actions=actions.store(...))`, then confirms the new commands (§ 4.7).
**Cancel**, **Escape** and the window's close button write nothing, and ask
first when the list has changed, with *Keep editing* the default; the form asks
when more than one of its fields has. A held **Enter** acts once. Every control is reachable by keyboard and follows
`design-accessibility.md`'s check table.

## 5. Invariants

- **INV-1** — An action is refused by `parse` exactly when § 4.1's table or
  § 4.3's URL rules refuse it, and `parse` never raises.
  *Test:* `tests/test_actions.py` — one fixture per rule, each valid but for
  that rule, plus a property test over arbitrary JSON values, drawn from a
  seeded generator (the project has no Hypothesis).
  *Breaks when:* a missing `label`, a `kind` of `"shell"`, an empty `argv`,
  an `argv` element holding a NUL, or a `url` of `"file:///etc/passwd"`
  parses as valid; or a value of an unexpected type raises.

- **INV-2** — Stored actions round-trip byte-for-byte through
  `parse` then `store` when nothing was edited, invalid and unknown parts
  included.
  *Test:* `tests/test_actions.py` property test.
  *Breaks when:* a `Broken` element, or an unknown key on a valid one, is
  dropped by a save that did not touch it.

- **INV-3** — No string is substituted into a URL: with `with_port`, the port
  comes only from `QUrl.setPort`, and a stored URL carrying user info or a
  scheme other than `http`/`https` is refused, as is one carrying a port
  when `with_port` is set.
  *Test:* `tests/test_actions.py`.
  *Breaks when:* `"http://localhost:0@evil.example/"` or
  `"http://localhost:8080/"` with `with_port` parses as valid, or
  `build_url(…, 8080)` yields a host other than the stored one.

- **INV-4** — `resolve_file` hands back only an existing path inside the
  resolved project that is a directory, or a regular file with no execute bit
  and not a desktop entry (§ 4.4); the path opened is the one it returned.
  *Test:* `tests/test_actions.py` with a `tmp_path` project: `../x`, an
  absolute path outside, a symlink pointing outside, `run.desktop`, an extensionless
  desktop entry, a `0o755`
  file, a missing file; and `tests/test_mainwindow.py` checking the
  `_open_url` argument.
  *Breaks when:* any of those is opened.

- **INV-5** — A command runs in the project folder with
  `build_child_env`'s environment, in its own session, with its output and the
  two marker lines appended to `log_path_for(project, name)`.
  *Test:* `tests/test_supervisor.py`, running a small Python script that
  prints its cwd, whether it leads its own session, and `PORT`.
  *Breaks when:* the child inherits the app's cwd, session or full
  environment, or writes anywhere but that log.

- **INV-6** — A command still running after `ACTION_TIMEOUT_SECONDS` is
  stopped as a group, and every running command is stopped by
  `Supervisor.close`, while a server started by the same supervisor survives
  `close`.
  *Test:* `tests/test_supervisor.py` with the timeout patched short and a
  child that ignores `SIGTERM` and spawns a grandchild.
  *Breaks when:* the child or its grandchild is alive once the stop sequence
  after the timeout or `close` has ended, or the server does not survive `close`.

- **INV-7** — An action run is never in `_registry.processes`, so it is never
  the project's server for Stop, Restart, status or `started.json`.
  *Test:* `tests/test_supervisor.py`.
  *Breaks when:* a project with only a command running reads as supervised,
  or Stop signals the command.

- **INV-8** — A second `run_action` on a project whose command is running is
  refused, and the refusal ends when that command ends.
  *Test:* `tests/test_controller.py`.
  *Breaks when:* two commands of one project run at once, or the project
  stays blocked after its command exits.

- **INV-9** — A command whose fingerprint is not confirmed for its project
  never starts without the user's **Run**; Cancel, Escape and closing the
  question all start nothing and confirm nothing.
  *Test:* `tests/test_mainwindow.py` with `trust.json` edited to drop the
  fingerprint, and with the script's bytes changed after confirming a
  three-argument command that names it.
  *Breaks when:* the child starts, or the fingerprint is saved, without **Run**.

- **INV-10** — `trust.json`'s `commands` key is read with `_load`'s
  discipline: a malformed entry is dropped with a reason and confirms nothing,
  and a save by this build keeps `confirmed` unchanged.
  *Test:* `tests/test_stores.py`.
  *Breaks when:* a non-hex, short or non-string fingerprint confirms a
  command, or writing `commands` alters a launcher confirmation.

- **INV-11** — Imported profiles and scans still never bring actions:
  `registry.NEVER_IMPORTED_FIELDS` keeps `"actions"`, and
  `scanner.DetectedProject` has no `actions` field.
  *Test:* the existing `tests/test_registry.py` import tests, plus a new
  `tests/test_scanner.py` test asserting `"actions"` is not among
  `dataclasses.fields(DetectedProject)`.
  *Breaks when:* either set gains the field.

- **INV-12** — A menu entry's text never contains a mnemonic the label did not
  ask for, and an entry is disabled exactly under § 4.5's three conditions.
  *Test:* `tests/test_projectrow.py`.
  *Breaks when:* a label `"A&B"` shows as `AB` with B underlined, or a
  `needs_server` entry is enabled on a stopped row.

- **INV-13** — Every control in `ActionsDialog` and its form is reachable
  by Tab and has an accessible name.
  *Test:* `tests/test_actionsdialog.py`, on the pattern of
  `tests/test_settingsdialog.py::test_every_control_can_be_reached_from_the_keyboard`.
  *Breaks when:* a control is skipped by Tab or has no name.

- **INV-14** — A command's fingerprint changes with the bytes of each file
  § 4.7 names, and a file `validate_launcher` refuses refuses the command. The
  one exception is § 4.7's Python environment, whose interpreter is bound as said
  there.
  *Test:* `tests/test_actions.py`, "the command fingerprint", with a script
  named through a link to the project, one past a link (`link/../run.sh`), and
  each tool's file; and `::test_the_project_s_own_python_environment_is_accepted`,
  `::test_a_changed_python_environment_asks_again`,
  `::test_no_other_link_out_of_the_project_is_accepted`,
  `::test_the_system_s_python_asks_again_only_where_the_link_changes`.
  *Breaks when:* `python3 /link/to/site/refresh.py` runs a changed
  `refresh.py` unasked, or `npm run refresh` a changed `package.json`.

## 6. Failure modes

| Assumption broken | What happens |
|---|---|
| `projects.json` hand-edited into an invalid action | Left out of the menu, shown in the window as *Not usable* with its reason, kept on save (INV-2) |
| The opened file or folder vanished | `resolve_file` refuses; a message at the row names the file |
| The project stops while a `needs_server` command runs | The command runs on; it is not the server (INV-7) |
| The command never exits | Stopped at 60 s; the log and a message at the row say so (INV-6) |
| The log file cannot be opened | `run_action` refuses with the error at the row; nothing runs |
| The command's `argv[0]` is not found | `Popen` raises; reported as *failed to start* with the error |
| `trust.json` cannot be written | As for launchers: the confirmation lasts until the app closes, reason shown |
| *Ask before starting again* on a project whose folder does not answer | What is kept under the path as given is withdrawn, and `TrustStore.revoke` raises `TrustNotWithdrawn`; the window says the project may still start without asking |
| The app quits mid-command | The group is stopped (INV-6); the log keeps the output so far |
| An older build saves `trust.json` | It drops `commands`; each command asks once again (the safe direction) |
| An older build saves `projects.json` | It keeps `actions` opaque and unchanged |

## 7. Tests

Every test in § 5 except INV-11's, which locks what already holds, is
written before the code it locks and seen to fail against the code before
this item (`testing-overrides.md`).

- `tests/test_actions.py` (new): INV-1, INV-2, INV-3, INV-4, INV-14.
- `tests/test_supervisor.py`: INV-5, INV-6, INV-7.
- `tests/test_controller.py`: INV-8.
- `tests/test_mainwindow.py`: INV-4 (the opened path), INV-9.
- `tests/test_projectrow.py`: INV-12.
- `tests/test_stores.py`: INV-10.
- `tests/test_registry.py` and `tests/test_scanner.py`: INV-11.
- `tests/test_actionsdialog.py` (new): INV-13.

 Supervisor tests spawn
real children and are integration tests; each selects its own children by
PID, never by pattern (`CLAUDE.md` § Hard rule).

## 8. Alternatives considered (and rejected)

- **A detail pane** (`design.md`'s plan) — the app never grew one, and the
  user chose the menu (§ 3).
- **A tray submenu** — reverses the user's 2026-08-03 decision; the user kept
  it (§ 3).
- **`{port}` text in the URL** — needs either substitution, which
  `design.md` forbids, or a parser for a placeholder; `with_port` is neither.
- **Trusting every saved command** — a changed file would run new code on the
  first click; the user chose to ask (§ 3).
- **Reusing `check_launcher` for commands** — it refuses any argv that names
  no project file and is not `npm run`, which rules out commands like
  `python3 refresh.py --all` that the user writes themselves. Its fingerprint
  is not reused either (§ 4.7).
- **Validating in `registry.py` and dropping bad actions on load** — that
  erases what the user wrote on the next save, which the field's opaque
  storage exists to prevent.

## 9. Out of scope

- Retiring the sibling trays — LWSM-1027's remaining half.
- Showing an imported profile's refused actions on screen — rides with
  LWSM-1345's banner.
- A setting for the command time limit — deferred; not yet queued.
- Actions that need input (a prompt for an argument) — deferred; not yet queued.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1, INV-2, INV-3, INV-4, INV-14 | `tests/test_actions.py` |
| INV-5, INV-6, INV-7 | `tests/test_supervisor.py` |
| INV-8 | `tests/test_controller.py` |
| INV-9 | `tests/test_mainwindow.py` |
| INV-12 | `tests/test_projectrow.py` |
| INV-10 | `tests/test_stores.py` |
| INV-11 | `tests/test_registry.py` import tests; `tests/test_scanner.py` |
| INV-13 | `tests/test_actionsdialog.py` |
| `actions.py` imports no `QtWidgets` | `tests/test_layering.py` |

## 11. Cross-doc impact

- `docs/design.md` § Persistence: `actions` validated by `actions.parse` and
  kept when invalid, not rejected on load; `trust.json`'s `commands` key.
- `docs/design.md` § Custom project actions: menu not detail pane, no tray,
  `with_port` not `{port}`, fixed limit, the confirmation, and what an action
  runs shown in the window's list (§ 4.8) rather than in a tooltip and
  accessible description.
- `docs/specs/LWSM-1007-registry-persistence.md` § 4.2 and its § Out of scope:
  point at this spec for the schema.
- `docs/claude/module-map.md`: `actions.py`, `actionsdialog.py`.
- `coding-overrides.md` § O1's UI row and `tests/test_layering.py`'s
  `NON_CORE_MODULES`: `actionsdialog.py`; `CORE_MODULES`: `actions.py`.
- `CHANGELOG.md` [Unreleased], `README.md` feature list.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1029-custom-actions-loop-log.md`.

## 13. Resource cost

At most 10 actions and 64 confirmed fingerprints per project; one running
command per project, with one waiter thread each. Command output goes to the
existing log. No new dependency.

## 14. Migration / compatibility

None needed. Existing `actions` values are already lists of JSON values
(`_actions_or_reason`); any that do not match § 4.1 become `Broken` and are
kept. `trust.json` keeps `schema_version` 1; § 6 covers an older build.
