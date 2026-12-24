# ADR-0003: Launch sibling scripts via `subprocess` in a new session

- **Status:** Accepted
- **Date:** 2026-08-03
- **Deciders:** Project lead
- **Related:** [ADR-0002](0002-port-contract.md),
  [ADR-0004](0004-runtime-truth-from-probing.md)

## Context

The manager starts each sibling project by running **that
project's own launcher** — `./start.sh`, `./run.sh`,
`python3 serve.py`, `node serve.mjs`, `npm run dev` — so no
sibling has to change and each project's own setup work
(virtualenv creation, dependency install) still happens.

Those launchers are almost all **wrappers**: `start.sh` runs a
Python process as a child. Killing only the launcher leaves the
real server alive and still holding the port — the precise
failure this app exists to prevent. Stopping therefore has to
signal the whole **process group**, not one PID.

`docs/discovery.md` named Qt's `QProcess` for this. Verified on
this machine on 2026-08-03: **PySide6 6.11 does not expose
`QProcess.setChildProcessModifier`** (`hasattr(QProcess,
'setChildProcessModifier')` → `False`), which is the only hook
Qt offers for placing a child in a new session. Without it, a
`QProcess` child shares the manager's own process group, so a
group-kill would kill the manager. `QProcess` cannot meet the
requirement in this binding.

Alternatives considered:

- **`QProcess` running `setsid --wait <launcher>`.** Works, but
  `processId()` then returns `setsid`'s PID while the session
  leader is its child, so the manager must re-derive the group
  through `psutil` on every stop. Indirection for no gain.
- **`QProcess` with a single-PID kill.** Rejected: leaves
  orphaned servers holding ports.

## Decision

**Spawn launchers with Python's `subprocess.Popen(...,
start_new_session=True)`, and stop them by signalling the process
group.**

Specifics:

- `start_new_session=True` puts the child in a new session and
  process group whose **group ID equals the child's PID**, so the
  whole tree can be found by that ID and the manager's own group is
  never among it. The **Stop** bullet below says how it is signalled.
- The launcher is invoked as an **argument vector** (`["./start.sh"]`,
  `["npm", "run", "dev"]`) with `shell=False`, `cwd` set to the
  project directory. No string this app builds is handed to a shell.
  **This is not injection immunity, and an earlier version of this
  ADR wrongly claimed it was** (security review, 2026-08-03): a
  launcher *is* a shell script, and `npm run <script>` executes the
  `scripts.dev` **string** from an untrusted `package.json` through
  `/bin/sh`. Running a discovered launcher is running arbitrary code
  by nature — see § Trust below.
- **The child's environment is an allowlist, not an inheritance.**
  `PATH HOME USER LOGNAME SHELL LANG LC_* TERM TZ XDG_RUNTIME_DIR
  XDG_SESSION_TYPE DISPLAY XAUTHORITY WAYLAND_DISPLAY
  DBUS_SESSION_BUS_ADDRESS`,
  plus `PORT` (ADR-0002), `LWSM_MANAGED` and, where there is a link file,
  `LWSM_OPEN_URL_FILE` (both ADR-0006), and, where the
  project has a browser chosen, `BROWSER` naming it (LWSM-1586). Passing
  `os.environ` through would hand every scanned project —
  including a hostile one — `SSH_AUTH_SOCK` (a live signing
  oracle), API keys and cloud credentials, all readable afterwards
  from `/proc/<pid>/environ` by any other local process. A manager
  that starts things on your behalf must not also be a credential
  broker.
  `PATH` keeps only its absolute entries, and `os.defpath` replaces it
  when none is left. A relative entry would let a bare `npm` or `node`
  name a file inside the project that the trust gate never read.
  **The display and session-bus variables stay in, on purpose**
  (LWSM-1325, user decision 2026-09-28). Removing them is not a
  boundary: the session bus is a fixed socket at
  `/run/user/<uid>/bus`, reachable by any process the user runs
  whatever its environment says. And removing them breaks every dev
  server that opens a browser tab on start. The trust confirmation
  below is the protection, not the environment.
  `XAUTHORITY` joined them for the same reason (LWSM-1424, 2026-11-02).
  It names the X cookie's file and is not the cookie. Without it
  Xwayland refuses the client, so `DISPLAY` alone opens no X11 window.
  Removing it is no boundary either: Xwayland's `-auth` argument shows
  the same path to any process that lists it.

### Trust: a discovered launcher is untrusted until confirmed

Anything in a scan root is auto-listed, and a hostile directory —
cloned, unzipped, or written by another project's `postinstall` —
is visually indistinguishable from a real project. One click then
runs it as the user, and start-at-login (LWSM-1027) makes that zero
clicks at every login.

So **Start is gated by a one-time per-project confirmation** showing
the resolved absolute launcher path and the exact argv. The gate
**re-arms** whenever the launcher command or its content hash
changes — ADR-0005's merge already detects *Changed*, so this reuses
a signal that exists rather than adding one. Nobody can answer at login, so a
project marked to start then is asked about when it is marked, and again when its
start command changes (LWSM-1641); unconfirmed, it is not started. A launcher that is a
symlink pointing outside its project, or that is group- or
other-writable, is refused outright.

**The file's own mode is not the whole of it** (LWSM-1226,
2026-09-02). Replacing a file needs write permission on its
directory, not on the file, so a `0755` launcher in a
group-writable directory can be swapped by unlink-and-create
after it was confirmed — which is the thing the mode check
exists to stop. So a group- or other-writable parent is refused
too, unless it carries the sticky bit: `/tmp` is `1777`, and
with it set only the owner may unlink. Ownership is checked for
the same reason — a file we do not own can be rewritten by
whoever does, whatever its mode says — and root is allowed,
since a root-owned launcher in a directory we control is the
ordinary shape of a system-installed one.

**A command is accepted only where the file that decides what it runs is
known** (LWSM-1636): `yarn dev` beside a file called `dev` is refused, and never
bound to that file. A program written with a path is bound to the project files
its command names too (LWSM-1664). The accepted shapes, and what a yes leaves
out, are in [LWSM-1023](../specs/LWSM-1023-more-server-kinds.md) § 4.6.

The confirmation is not security theatre only if it shows what will
actually run: the project's folder, the resolved path and argv, never a
friendly summary. All of it is there to scroll through, with the buttons
always in view, and the question says when what runs has changed since the
last yes.
**A Compose project is confirmed by its files** (LWSM-1628 § 4.4): the main
Compose file, its override file and `.env` are all hashed, and a change to any
asks again. The dialog names them, never shows what `.env` holds, and says what
is not checked: the Dockerfile, the images, and files these ones point to.

One thing is said in words instead: where a port the user set changes the
command (ADR-0002's amendment), the argv shown is the one confirmed, and a
sentence under it names that port.
- stdout and stderr are **merged and redirected to a per-project
  file** under `$XDG_STATE_HOME/localwebservermanager/logs/`
  (falling back to `~/.local/state` when unset), not
  to a pipe the manager holds. A reader thread tails that file
  into the project's `LogBuffer` via a queued Qt signal. Merging
  keeps the ordering the user would have seen in a terminal.
  **A file rather than a pipe is deliberate:** a child inheriting
  a pipe dies of `SIGPIPE` the moment it writes after the manager
  has exited, which would make "children are left running" below
  false in practice and break re-adoption. A file has no reader
  to lose. It also means a **re-adopted** server (started before
  this manager, or before this manager run) still has a readable
  log if it was started by *a* manager — and honestly has none if
  it was started from a terminal, which the UI states rather than
  showing an empty panel.
- **Stop** enumerates the group, sends `SIGTERM` to each member
  through its handle, waits a grace period (default 5 s), then
  enumerates again and sends `SIGKILL` to each member **while our
  child is still unreaped**. A process that joined the group after the
  first enumeration gets `SIGKILL` with no grace. Stop runs on a **worker thread** — a 5-second wait on
  the UI thread would freeze the window. **Restart** is stop
  followed by start, with the same pre-flight port check.

  **Never signal a bare integer** (security review, 2026-08-03). An
  earlier version escalated when "anything is alive **or** the port
  is still bound", and that `or` fires precisely when our child is
  already gone and something *else* holds the port — the everyday
  `running (wrong port)` case. `Popen.poll()` has reaped the PID by
  then, so `os.killpg(child.pid, …)` targets a number the kernel is
  free to have reissued, and a recycled PID that happens to lead a
  group takes out an unrelated one.

  Two rules follow. Signal through **`psutil.Process` handles**
  (`terminate()` / `kill()`), which raise `NoSuchProcess` on PID
  reuse — verified in psutil 7.2.2 that `_send_signal` calls
  `_raise_if_pid_reused()`, which `os.kill` and `os.killpg` cannot.
  And **do not reap the managed child until the stop sequence
  ends**, so its PID cannot be recycled while still in use as a
  process-group id. "The port is still bound" is a reason to *warn*,
  never a reason to signal.
- On manager exit (the deliberate Quit, not window-close),
  children are **left running** by design — servers outlive the
  window, and ADR-0004 lets a later session re-adopt them. Two
  things make this true. The first is the log-file redirection
  above. The second is a **systemd scope per server**
  (LWSM-1420). Plasma runs a desktop launch as a transient user
  service with `KillMode=control-group`. When the manager exits,
  systemd kills everything left in that cgroup, and a new session
  does not leave the cgroup. So each server is spawned through
  `systemd-run --user --scope --quiet --collect
  --expand-environment=no --`, which moves
  it into its own scope and execs it in place: the PID, process
  group and psutil handle stay the server's. Without
  `--expand-environment=no`, systemd 258 and later replace a `${NAME}` in
  the command, so what runs is not what was confirmed; the option is left
  out only for a systemd older than 254, which does not know it and
  replaces nothing. `scope_prefix`
  checks by running `true` that way. Where that fails, the server
  launches plainly, as before, and the cause is logged at
  WARNING. Only a successful check is remembered for the
  supervisor's life; a failed one is asked again at the next
  start (amended 2026-11-05, LWSM-1446). A check that failed once,
  just after login say, would otherwise leave every later server
  unscoped, to die on Quit. A retry costs a failing
  `systemd-run` per start, up to its 2 s timeout while one hangs.
  **A Stop clicked before the Quit is still carried out**: the exit
  waits for the servers and foreign processes being stopped, as long
  as the grace period and `SIGKILL` take, and begins each
  `systemctl stop` and Compose Stop still queued, though a Compose
  Stop still waiting on Docker may be left (LWSM-1628 § 6). A `systemctl`
  start or restart not begun yet is dropped.

### Service-managed projects are the exception

**Amended 2026-08-03, before implementation, per ADR-0001's
review-gate carve-out.** Not every project is started by running
a script. `project-a` is driven by an **enabled
systemd user unit**, `project-a.service` — verified via
`systemctl --user list-unit-files`, and its own tray applet
drives it with `systemctl --user is-active / stop / restart`.

Spawning `node serve.mjs` directly for that project would be
actively wrong: systemd already has an instance on port 4321, so
the manager would either collide with it or create a second,
unsupervised copy that systemd knows nothing about. The port
probe would then report a state neither party controls.

So the Scanner recognises a **`systemd` launcher kind**, and for
those projects every verb goes through the service manager
instead of `subprocess`:

| Verb | Process-managed | Service-managed | Compose-managed |
|---|---|---|---|
| start | `Popen(start_new_session=True)` | `systemctl --user start <unit>` | `docker compose --file <file> … up --detach` |
| stop | `SIGTERM` → `SIGKILL` to the group | `systemctl --user stop <unit>` | `docker stop <the project's own containers>` |
| restart | stop then start | `systemctl --user restart <unit>` | stop then start |
| liveness | our child's PID | the socket table; `systemctl --user show` only detects a start that ended | `docker ps`, by the folder in Compose's labels |
| logs | our per-project log file | `journalctl --user -u <unit> -f` | the log file while the start runs or after it failed, else `docker compose logs` |

**A Compose-managed project** (LWSM-1628) is one whose command is
`docker compose up`. Its containers belong to Docker, not to a process
group of ours, so a signal cannot stop them. They keep running when the
app quits, and nothing the app runs ever removes one. The contract is
[LWSM-1628](../specs/LWSM-1628-compose-and-plain-php.md) §§ 4.4 to 4.9.
A process-managed project whose start script runs that command is stopped
both ways: its group first, with `docker stop`'s time limit in place of the
grace period, then those of its containers that count as the script's (§ 4.10
there).

Which `<unit>`: for stop and restart, the unit of the port's
holder when the holder can be named, and none when that process is
in no unit; else a unit adopted earlier this session; else the
bound unit. The user's service manager, which listens for a service
that its own `.socket` unit starts, is a holder nobody can name. Start takes an adopted unit ahead of the bound unit and
the detected launcher, but the user's own start command ahead of all three
(next paragraph). Adoptions last for the session only. Every unit that
stop or restart drives, and an adopted unit that start drives, is
first checked by the rule for adopted units below. Where systemd no
longer knows the adopted unit, as after a stop of one that
`systemd-run` made, start forgets it and takes the next in that order
(LWSM-1693).

**A start command the user chose wins over any unit** (amended 2026-12-23,
LWSM-1641), whichever came first, a Rescan's binding included: a unit is a
detected field, and ADR-0005 puts user intent first. Start and a login start run
the command, through the trust gate. The unit stays the project's own for as
long as it runs: its row reads `running`, and Stop stops it by `systemctl`.
Restart then stops the unit and starts the command. The pre-flight check still
refuses a start while the unit holds the port. Going back to the detected
command goes back to the unit.

**Before a unit's start** the port or socket is looked at, as before any start,
but it is refused only where a process that can be named is in the way, is
neither the unit's own nor the user's service manager, and the unit is not
`active` or `reloading`. `activating` is not enough: a unit waiting for its next
try reads so, and `systemctl start` then answers 0. A unit started by its own `.socket` unit has the service manager on its
port before it runs. In every other case `systemctl` decides, and its answer is
what the user is told.

**A unit's stop does not wait for its start.** systemd replaces a pending start
by it (`systemctl(1)`, `--job-mode=`, by default `replace`), so Stop is the way
out of a start that hangs: before that start has its port, the unit it goes to is
the adopted or bound one above. Where a start was at work the stop is sent again after
it, for one that had only just been sent. systemd may have forgotten the unit by
then and refuse, which does not undo the first stop.

**A stop leaves the service's `.socket` unit listening**, so the next connection
starts the service again. The app says so in place of "stopped", and the row reads
`port blocked`.

Port probing is unchanged — ADR-0004 classifies from the socket
table either way, which is precisely the benefit of deriving
state from observation rather than from ownership. A
service-managed project is never `running (foreign)` merely
because this manager did not spawn it: a holder in the project's
own unit is `running (managed)` (ADR-0004's service row).

**Detection:** a unit whose name matches the project is only a
candidate. It binds by the location rule below, and the registry
records it once bound. A unit can also be adopted from the port's
holder, under the rule below for adopted units. Because unit naming
is a convention rather than a rule, a wrong guess here is
correctable in the UI like any other detected field (ADR-0005).

**Delivering a port to a service-managed project needs a drop-in,
not an environment variable.** systemd does not inherit the
caller's environment, so `PORT=5999 systemctl --user start <unit>`
starts the service with no `PORT` at all and the reassignment
silently does nothing — the exact failure ADR-0002 exists to
prevent, arriving through a channel that ADR's author did not
consider. Verified 2026-08-03 against a real unit, which sets its
port with `Environment=` in the unit file itself.

So for a service-managed project the manager writes a **drop-in it
owns**:

```
$XDG_CONFIG_HOME/systemd/user/<unit>.d/50-lwsm-port.conf
[Service]
Environment=PORT=<effective port>
Environment=LWSM_MANAGED=1
Environment="LWSM_OPEN_URL_FILE=<link file>"
```

The last line is there only when the server gets an Open link file
(ADR-0006 § The Open link file).

`$XDG_CONFIG_HOME` falls back to `~/.config` when unset or not
absolute. Then `systemctl --user daemon-reload` before starting, on
every Start even when the bytes are unchanged, since an earlier reload
may have failed; then `systemctl --user show -p DropInPaths` must list
the file, under any spelling that reaches it (LWSM-1461), or the start is refused, because the app's `$XDG_CONFIG_HOME`
can differ from the user manager's (review-code 2026-10-08 L05-M1,
L05-L3). A unit
made by `systemd-xdg-autostart-generator` reads the drop-in too: measured
2026-10-07 on one, with `systemctl --user show -p DropInPaths -p
Environment` (LWSM-1388). Notes that make this safe rather than clever:

- **It is not a write into a sibling project.** The drop-in lives
  in the *user's* systemd configuration, so
  `docs/standards/coding-overrides.md § O3` still holds — the project
  directory remains read-only to this app. It is, however, a third
  kind of write beyond the two config files in § Persistence, and
  is named here for that reason.
- **The filename is owned and namespaced** (`50-lwsm-port.conf`),
  so the manager can remove exactly its own override and never
  touch a drop-in someone else wrote.
- **A drop-in `Environment=` adds a variable rather than replacing
  the unit's list**, which is what makes this compose: a unit that
  already sets its own port variable keeps it as the default, and
  a compliant server prefers `PORT` over it by the precedence in
  ADR-0002 case 5. Nothing in the project's own unit needs editing.
  One unit shape defeats it: settings from `EnvironmentFile=`
  override `Environment=` (systemd.exec(5)), so a unit that sets
  `PORT` that way keeps its own port.
- **It is written before a start or restart and removed after any
  successful start, restart or stop from this app** (LWSM-1387),
  **and after one systemd rejected** (L05-M3): nothing is starting
  to read it. It is also removed when a start is refused before
  any verb ran, because the reload failed or systemd did not read
  the file (LWSM-1449). A verb that timed out keeps it, since
  systemd may still be starting the unit, and the next verb that succeeds or
  the app's next start removes it. Otherwise
  the unit's next logon start is on its own settings, even when the
  app quits with the unit still running. systemd reads the drop-in
  only when it starts the unit, so the running server keeps its
  port. The cost: a restart systemd makes itself, such as
  `Restart=on-failure`, is on the unit's own port. A removal that
  fails is logged; the verb still succeeded. A drop-in a crash or a
  quit left behind, with its verb still out, is removed when the app
  next starts, before any verb (LWSM-1593).
- **Removing the override removes the file** and reloads, rather
  than writing the old value back — so the project returns to
  exactly its packaged default rather than to whatever the manager
  believed the default was.

**A companion process must read the *unit's* environment, not its
own.** Verified during adoption on 2026-08-03: a service-managed
project's tray applet derived its URL from `STATS_PORT` in its own
environment, which is not where the service's port comes from —
systemd supplies that from the unit plus any drop-in. The applet
would have kept opening the old port, and POSTing to it, while the
server was perfectly healthy somewhere else: confidently wrong,
with nothing broken to notice.

The general rule for service-managed projects is that **the unit
is the source of truth for the runtime environment**, so anything
that needs to know the port asks
`systemctl --user show <unit> -p Environment` rather than reading
its own. That project's fix was verified adversarially — a forged
`PORT` planted in the applet's own environment did not move it —
which is the right shape of test, because reading the correct
value and ignoring the wrong one are two different properties.

**A unit name is untrusted input** (security review, 2026-08-03):

- **Validate it** against
  `^[A-Za-z0-9@:_.\\\-]{1,255}\.(service|socket|target|timer)\Z`
  (`\Z`, not `$`, which also matches before a trailing newline —
  LWSM-1273), reject a leading `-`, and pass `--` before it. A name beginning
  with `-` is consumed by `systemctl` as an *option* — `--host=`,
  `-M`, `--machine=` all redirect which manager is driven. The
  project's own `coding.md § 7` already mandates the `--`
  separator; it simply was not carried into this table.

  **The class admits `\` on purpose** (LWSM-1006, 2026-08-08).
  `systemctl` accepts only the *escaped* form of a unit name, and
  `app-ai\x2dprompts\x2dtray@autostart.service` — a real unit on
  the author's machine — fails a class with no backslash in it. So
  without this the escaping step is dead code and every such
  project falls through to a script launcher, spawning a second
  instance of a server systemd already owns: the exact hazard
  § Service-managed projects exists to prevent. Widening costs
  nothing — a backslash is inert in an `execve` argv, and the
  leading-`-` rejection plus the `--` separator remain the actual
  defence.
- **Bind by `FragmentPath`, not by directory name.** Matching on
  the project's directory name means `mkdir <scan root>/project-a`
  — an empty directory with no code in it — is enough to make the
  UI present a row whose Start and Stop drive somebody else's
  service. The unit is bound to a row only when its `FragmentPath`
  or `WorkingDirectory` resolves inside that project directory.
- **A unit adopted from the port's holder binds by the same rule,
  plus one anchor** (LWSM-1012): an absolute path in its `ExecStart`
  command line naming a file inside the project. A directory does
  not count: an autostarted editor opening the project would pass.
  `systemctl` prints that line with no quotes, so a path with spaces
  is looked for on disk, piece by piece (LWSM-1638).
  A file does count, so an autostarted editor opened on a file inside
  the project binds as its unit. That is accepted, as the
  `WorkingDirectory` rule already accepts an editor started in the
  project: a Stop or Restart through the unit first shows ADR-0004's
  disclosure, which names the unit (LWSM-1499, user decision
  2026-11-05). Adoption reads the
  unit off the holder's cgroup, and that unit may be a container the
  holder merely runs in, such as an autostarted IDE hosting a
  terminal. XDG-autostart units have a `FragmentPath` generated under
  `/run/user`, and often a home-directory `WorkingDirectory`
  (measured 2026-10-02 with `systemctl --user show`). Without the
  command-line anchor, every autostarted server would be refused.
  Relative tokens never count: they would resolve against this app's
  own working directory. A unit that fails the rule, or cannot be
  read, is neither driven nor remembered.

## Consequences

**Positive:**

- Stopping a project stops the whole tree, so ports are actually
  released — the single most important correctness property of
  the Stop button. The one exception is a launcher that calls
  `setsid` to daemonise: its server leaves the group, survives
  Stop, and is reported only as the port still being bound
  (review-code 2026-10-01).
- Service-managed projects are driven by the thing that already
  owns them, rather than fought with.
- No sibling project has to change to be launchable, which was
  the point of using their own scripts.
- `shell=False` plus an argument vector removes shell-injection
  and quoting bugs from paths like `<scan root>/…`.

**Negative:**

- The Qt-native convenience of `QProcess` (`readyReadStandardOutput`,
  `finished`) is replaced by a reader thread per running server
  and explicit reaping. That is real code the project now owns
  and must test.
- Thread-to-UI handoff must be queued signals; a direct widget
  touch from the reader thread would be a crash. This is a
  standing review item for any code in `Supervisor`.

**Neutral:**

- Unix-only, via `os.killpg` and session semantics. The project
  is openSUSE/KDE-targeted and cross-platform support is out of
  scope, so this costs nothing today. Should that change, the
  process-group logic is the port surface, isolated in
  `Supervisor`.
