# ADR-0004: Derive running state by probing, not by remembering

- **Status:** Accepted
- **Date:** 2026-08-03
- **Deciders:** Project lead
- **Related:** [ADR-0002](0002-port-contract.md),
  [ADR-0003](0003-launch-via-project-scripts.md),
  [docs/discovery.md](../discovery.md)

## Context

`docs/discovery.md § Success criteria` #3 requires status to stay
truthful in three awkward cases: a server started from a terminal
must show as running; a server the manager started and someone
killed externally must show as stopped; and closing and reopening
the manager must neither lose nor invent state.

A manager that trusts its own memory — "I started it, therefore
it is running" — fails all three. A PID file fails differently:
PIDs are reused, and a stale file confidently names an unrelated
process.

The observable fact that actually matters to the user is
narrower and more durable than either: **is something listening
on that port right now, and what is it?**

The user also chose (2026-08-03) that a server the manager did
not start should be visible **and** stoppable, with a
confirmation step first.

## Decision

**The live TCP socket table is the source of truth for whether a
project is running. The manager's own bookkeeping only refines
that answer.**

Running means a listener that `localhost` reaches, because Open
goes to `localhost:<port>`. The pre-flight before a start
asks the wider question, whether anything is bound at all
(LWSM-1232). Our own child bound only on an address `localhost`
does not reach has bound, so it reads `running (wrong port)`, not
`starting` (LWSM-1500).

Each poll takes **one** socket-table snapshot and classifies
every project against it. Classification combines what the
`Supervisor` knows about a child it owns with two questions asked
of that snapshot: *what holds the effective port?* and *which ports
does this process group hold?* The controller answers the second
from the snapshot's holders and `Supervisor.owns_pid`. A port
several processes listen on, with no one of them standing for the
rest, has no holder; it is the group's only when every one of them
is in the group (LWSM-1694). The second
is what makes the post-flight check in ADR-0002 implementable.

**Seven derived states** — `stopped`, `starting`,
`running (managed)`, `running (wrong port)`, `running (foreign)`,
`port blocked`, `failed`. The list is exhaustive for states
*derived from observation*, and the UI renders each distinctly.
`stopping` is **not** among them: it is a transient overlay label
the controller applies while a stop is in flight
(`docs/design.md § State management`), never a conclusion drawn
from the socket table. The distinction matters because
`docs/standards/testing-overrides.md § T7` requires one test case per
derived state, and an overlay label has nothing to derive.

**Own child** is the process group this app started (ADR-0003),
not only its launcher. The rows that ask who holds a port come
first: a launcher that exits while its group serves has not exited.
"Live" in the table means the group is alive, so a wrapper that
forks its server and exits is `starting` until the server binds.

| Own child | Effective port held by | Child holds any port | State |
|---|---|---|---|
| live | that child's group | — | `running (managed)` |
| live | anyone else, or nobody | yes, a different port, or any port only on an address `localhost` does not reach | `running (wrong port)` — bound, but not where asked (ADR-0002) or not where Open looks (LWSM-1500) |
| live | nobody | no | `starting` — no deadline; see § Slowness is not failure |
| live | a process that looks like this project | no | `running (foreign)` — the user also started it by hand |
| live | any other process | no | `failed` (port taken after pre-flight) |
| just exited, stop **was** requested | — | — | as the `none` rows: a stop leaves no record |
| just exited, stop was **not** requested | a process in the project's own unit, or one that looks like this project | no | as the `none` rows: it respawned itself (LWSM-1054) |
| just exited, stop was **not** requested | any other process, or nobody | no | `failed` (exited on its own), for one poll |
| none | a process in the project's own systemd user unit | — | `running (managed)` — systemd's instance is the managed one (ADR-0003) |
| none | a process that looks like this project | — | `running (foreign)` |
| none | any other process | — | `port blocked` |
| none | nobody | — | `stopped` |

`unknown` is not an eighth state. A project with no port, or one no
poll has read yet, shows `unknown` because nothing was observed. One
exception: our own server still on a port override since cleared was
observed, and reads `running (wrong port)` (LWSM-1629).

**A Docker Compose project** (LWSM-1628) is classified by the containers
Compose labels with its folder, in place of an own child: their ports are
held by Docker's root process, whose owner the socket table cannot name.
Docker is asked only while there is something to ask about, and until its
answer is in, the row keeps its state rather than read `port blocked`. The
table and the times it is asked are
[LWSM-1628](../specs/LWSM-1628-compose-and-plain-php.md) §§ 4.5 and 4.6.
Such a row needs no disclosure: the label ties the server to the folder.

**A project whose own start script runs `docker compose up`** (LWSM-1633)
keeps the table above until a container of its own serves on its port. While
that container's Compose project is up, the row follows the Compose table
instead. Docker is asked
only while the holder of its port cannot be named and its folder holds a
Compose file ([LWSM-1628](../specs/LWSM-1628-compose-and-plain-php.md) § 4.10).

The project's own unit is the one the scanner bound, one adopted
this session, or one passing ADR-0003's rule for adopted units.
That rule's answer is kept per unit and project until the next
Rescan, so a poll does not ask `systemctl` every second, and a unit
file edited since is checked again after one (LWSM-1501).
Membership of any unit is not enough: terminals run as user
services on this machine (measured 2026-10-02), so a server started
in one sits in the terminal's unit.

Three rules the table depends on:

- **"Looks like this project"** is a plausibility test: the
  holder's executable path, its working directory, or an absolute
  path on its command line lies under the project directory. The
  command line is what names the project when an interpreter is the
  executable and the working directory is home, which is how
  XDG-autostart units run (measured 2026-10-02). Without it, any unrelated process on port 5000
  would make project-d read as running, and the pre-flight warning
  that discovery success criterion 4 requires could never fire. With
  no live child of ours, a holder that fails the test — or whose PID
  cannot be resolved at all — is `port blocked` (beside a live child
  it is `failed`, per the table): the project is not running, something is
  in its way, and Start is refused with that explanation.

  **It is a display heuristic with no security value: no trust
  decision rests on it, and it never skips a disclosure** (security
  review, 2026-08-03). `chdir()` is
  free: any local process can `cd` into a project directory and
  bind its port, and the manager will then label it
  `running (foreign)`, show an uptime for it, and — as originally
  designed — enable **Open in browser**. That is localhost phishing
  with this app's credibility behind it. So Open, and a Stop or
  Restart through a unit, on a server this app did not start first
  show a disclosure naming the holder: its executable path, uid,
  cmdline, start time and unit. The cmdline is shown escaped, with a
  run of nine or more space separators written as `\s{n}`, and
  clipped at `MAX_COMMAND_CHARS` (LWSM-1523). Stopping a foreign set shows the
  set instead (below). The disclosure is skipped where our own
  child's group holds the port, and for Stop and Restart wherever we
  hold a live child, since those signal our child and never the
  holder. A `running (managed)` row that is a systemd instance still
  shows it. Open, Stop and Restart each refuse, with a message, when a
  disclosure that named no holder is followed by a row that names one:
  nothing is opened, stopped or restarted on a disclosure that did not
  cover it. For a *managed* server, identity is
  the recorded child PID **plus its `create_time`**, never the
  working directory.
- **An exited child is remembered for exactly one classification**,
  and which of `stopped` / `failed` it produces is decided by
  **whether the app asked it to stop** — that flag is the only
  thing separating a clean shutdown from a crash, since both look
  identical from the socket table. After that one poll the record
  is discarded and the project is classified from the socket
  table alone. Otherwise a once-failed project would read
  `failed` forever, including after the user starts it from a
  terminal. The UI keeps showing the last failure's log tail
  after the state clears; the *log* is history, the *state* is
  not.
- **A project's `declared` port is probed as well as its
  effective one, whenever the two differ.** Without this, the
  whole `running (wrong port)` case evaporates the moment the app
  restarts: a non-adopting project asked for 5999 is still
  sitting on its hard-coded 5005, nothing holds 5999, and the
  table would say `stopped` — then Start would cheerfully spawn a
  duplicate. Probing both ports means a restarted manager
  re-adopts it as `running (foreign)` on the port it really
  holds, when that holder looks like the project, and reads
  `stopped` otherwise. This costs nothing extra: both ports
  are read from the same snapshot.

### Slowness is not failure — amended 2026-08-03

The original rule gave `starting` a **15-second** deadline, after
which a child that had bound nothing was called `failed`. That is
wrong, and adoption work found it by accident: a managed project
parses a large data file before it binds and **takes about 40
seconds**, so the manager would have reported a perfectly healthy
launch as a failure and shown the user a lie — the precise defect
this whole ADR exists to prevent, reintroduced by a constant.

That is no longer a single lucky catch: the adoption campaign
finished with **two independently measured projects** past the old
deadline — ~40 s and ~45 s to bind — the second found because a
fixed `sleep` in the verification prompt produced a false negative
on it (2026-08-06).

No deadline can be right here. Bind time depends on the project's
own work, ranges over an order of magnitude between a static
server and a cold `npm run dev`, and is not knowable in advance.
A number chosen by the manager is a guess about someone else's
program.

So the rule is now:

- **While our child is alive and has bound nothing, the project is
  `starting` — with no deadline**, and the UI shows the elapsed
  time. That is the honest description: it *is* starting, and it
  has not failed at anything.
- **`failed` requires evidence, not a timer**: the group exited on
  its own, or the port was taken after the pre-flight (the table's
  two `failed` rows). An exit is a fact; a
  stopwatch is an opinion.
- A **soft threshold** (30 s, fixed; user 2026-10-08) changes the
  *label* to `starting`, `slow — 42s`. It informs; it never
  reclassifies. A genuinely hung server sits visibly in
  `starting` with a rising counter, which is both true and
  obvious, rather than being mislabelled `failed` at an arbitrary
  moment. **Stop stays usable on a `starting` row**, for our own
  child and for a start through a unit, so a start that never binds
  can be cancelled (LWSM-1372, LWSM-1527).
- **Where no poll can see a unit's server** (no known port, or a
  socket that cannot be read), the unit's own state ends
  `starting`: once it is up, once it has ended, or when systemd
  cannot be asked (LWSM-1693).
- **Bind time is learned, exactly as the port is** (LWSM-1038).
  Once a project has been observed binding in ~40 s, the app knows
  that and can say "usually ready in about 40 seconds" instead of
  implying something is wrong. The same principle as
  `confirmed_port`: observe the project rather than assume it.
  Built by [LWSM-1403](../specs/LWSM-1403-usual-start-time.md).

The log panel streams throughout, so the user is never staring at
a bare spinner — the slow project's own output is the progress
indicator, and it is more informative than any state name.

Consequences of the rule:

- **Nothing about runtime state is persisted, with one exception.**
  On startup the manager knows the registry (paths, ports, user
  overrides) and derives everything else by probing. A relaunch of
  the manager therefore re-adopts servers correctly by construction,
  including ones started before it existed. **The exception,
  amended 2026-10-29 (LWSM-1428):** `started.json` records the
  launcher PID and start time of each server this manager
  started: `create_time`, plus `since_boot` and `boot_id`, which no
  clock step moves. A relaunch takes back as its own only an entry
  whose process still matches, so a server it started reads
  `running`, not `running (foreign)`. The record never decides a
  state on its own: the probe still does.
- **Foreign servers are shown, labelled, and guarded.** A
  `running (foreign)` project displays as running with a marker
  that it was started outside the app. Stop is enabled but asks
  for confirmation first, because the app is signalling something
  it did not create.
- **Stopping a foreign server signals a tree, not a group.**
  ADR-0003's group-wide stop is safe only because
  `start_new_session=True` made that child its own group leader.
  A foreign PID is usually **not** a group leader — its group is
  the terminal job that launched it, which may hold the user's
  shell and unrelated commands. So the foreign path instead
  resolves the holder PID, enumerates its **descendants** via
  `psutil.Process.children(recursive=True)`, names the whole set
  in the confirmation dialog, and signals exactly that set —
  through the retained `Process` objects, per ADR-0003, so a PID
  recycled meanwhile raises instead of killing a stranger.

  Several processes may share one socket, as a pre-fork server's
  workers and their master do, and `psutil` names one of them. The
  holder is then the topmost process above it that has the same
  socket open and is in the same process group (LWSM-1655). Where the
  port or socket is still held once the set has ended, the stop is
  reported as failed.

  **The set is re-enumerated after the user confirms, not before.**
  A modal dialog waits an unbounded time; processes die, PIDs get
  reused, and children spawned during the wait are missed. If the
  set changed while the dialog was open, the user is asked again
  rather than shown a stale list. A server whose children come and
  go changes on every read, so asking again never ends. After a
  second change the dialog says the set keeps changing, and a yes
  stops the set it shows with no read after it: a process that
  started since is not stopped (LWSM-1498, user decision
  2026-11-05). The handles still carry each start time, so nothing
  the user was not shown is signalled. And because a process chooses its
  own name, the dialog renders **pid / executable path /
  create-time as separate columns** — never one formatted sentence
  a hostile process can shape into "only one harmless thing will
  die". This dialog is the only guard on signalling something the
  app did not create, so it has to be unspoofable. Restart is not
  offered on such a row: its set can be stopped, but nothing of ours
  would start in its place.
- **An unattributable holder is reported, not guessed.** `psutil`
  resolves an owning PID only for processes the current user can
  see — measured on this machine 2026-08-03: 5 of 11 listening
  sockets were attributable and 6 were not. When the PID is
  unavailable the port shows as held by a process this user
  cannot inspect and no name is invented. With no live child of
  ours the project reads `port blocked` and Stop is disabled;
  beside a live child it reads `failed` and Stop reaches our child.

### Unix-socket servers — amended 2026-12-07 (LWSM-1020)

A project can be given a unix socket path, which the user sets. While it has
one, the socket decides its state: the table above applies with "the socket"
in place of "the effective port", and the declared-port rule does not apply.
While any project has a path, each poll also asks the kernel over netlink
`sock_diag` which unix sockets are listening. A listener counts only while the
file at the path is the one it is bound to. Where the kernel cannot be asked,
such a project reads `unknown` and the others are unaffected. Holders, "looks
like", the disclosure and the foreign stop follow the rules above unchanged. Open is disabled for such a project: a browser cannot
open a unix socket.

## Consequences

**Positive:**

- All three awkward cases in success criterion 3 are satisfied by
  the same mechanism rather than by three special cases.
- No PID files, no lock files, no stale-state recovery code, and
  nothing to clean up after a crash of the manager itself.
- A crash of the manager cannot orphan state, because there was
  no state to orphan.

**Negative:**

- A poll costs **one** socket-table read per tick, not one per
  project. It runs off the UI thread; the interval is
  settings-backed.
- **The default interval is 1 second**, not 2. Discovery success
  criterion 2 asks for a transition to be visible within 2
  seconds, and worst-case latency is one full interval plus probe
  time — at a 2 s interval that exceeds the budget it was meant
  to satisfy. At 1 s it fits with room to spare, and a socket-table
  read is cheap enough that the doubled rate is not worth
  optimising.
- Actions the user takes in the app apply an **optimistic
  overlay** so buttons feel immediate: pressing Start shows
  `starting` at once rather than waiting for the next poll. The
  overlay is a labelled layer over the derived state, discarded
  when a poll sent after the action reports the state it was
  heading for, or shows it can never get there, and never on a
  timer —
  its rules are in `docs/design.md § State management`, and it
  never becomes a second store.
- Two projects deliberately sharing a port cannot be told apart
  by probing alone. The registry treats a port as belonging to
  one project and flags duplicates at merge time (ADR-0005).
