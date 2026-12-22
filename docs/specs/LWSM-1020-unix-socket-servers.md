<!-- ants-spec-format: 1 -->
# LWSM-1020 — Track servers that listen on a unix socket

**Status:** accepted (2026-12-07).
**Kind:** feature.
**Source:** ROADMAP LWSM-1020 (cold-eyes-2026-08-03; user decision 2026-12-07 to build it for general users).
**Pairs with:** LWSM-1011 (the classifier this extends).
**Layman:** A project whose server listens on a socket file instead of a port can be given that file's path, and its row then shows running, stopped or blocked like any other.

## 1. Goal

After this ships, a project can be given a unix socket path from its row's
menu. While it has one, the poll decides its state from who listens on that
path instead of on a TCP port, using the same seven derived states and the
same snapshot. Start refuses when something already listens there, the health
check can ask the server over the socket, a foreign holder gets the same
disclosure, and Open is disabled with a reason, since a browser cannot open a
unix socket. A 0.7.0 build reading a 0.8.0 registry keeps the new field
untouched, and a 0.8.0 build reading a 0.7.0 registry behaves as today.

## 2. Problem

1. **A server on a unix socket is invisible.** `ports.PortProbe.snapshot`
   reads `psutil.net_connections(kind="tcp")` only, and
   `ProjectController._classify` returns `ProjectStatus.UNKNOWN` for a
   record whose `effective_port` is None. A gunicorn or uvicorn project bound
   to a socket file reads `unknown` while it runs, and if its files name a
   port it reads `stopped` while it runs.
2. **Start cannot tell the socket is taken.** `Supervisor.start`'s pre-flight
   asks `snapshot.is_bound(port)` only, so a second instance is spawned beside
   a running one and fails on its own.
3. **ADR-0004 records this as a known limitation** (its § Consequences,
   *Neutral*). The user decided on 2026-12-07 to support it for general users,
   though no project the author runs uses it.

## 3. Scope decisions (agreed with the user)

- **Build it for general users** (user, 2026-12-07).
- **The user types the path**, from a *Unix socket…* item in the row's menu.
  Detecting it from a project's files is deferred (user, 2026-12-07; § 9).
- **Open is greyed out on a socket project**, with a tooltip giving the
  reason (user, 2026-12-07; § 4.6).
- **A profile exports the path and an import never takes it** (user,
  2026-12-07; § 4.1).
- **A relative path is refused**; the user types the full path (user,
  2026-12-07; § 4.1).
- **The other wording the user sees** is a drafting choice (§ 15).

## 4. Design

### 4.1 The record field

`registry.ProjectRecord` gains one USER field:

```python
# The unix socket this project's server listens on, an absolute path, or None
# for a TCP project (LWSM-1020). While set, the socket decides the state and
# the port fields are kept but not used.
socket_path: str | None = None
```

- **Classified USER**, so a rescan preserves it (LWSM-1007 INV-1 requires
  every field in exactly one half).
- **In `NEVER_IMPORTED_FIELDS`**, with the words `"socket path was"`: it
  decides which socket the health check sends a request to, which is why
  `health_path` is there.
- **Written as `"socket_path": <string or null>`**, beside `health_path`.
- **Read by a new `_socket_path_or_reason`**, in `_health_path_or_reason`'s
  shape, through a new `socket_path_ok(value: str) -> bool`: a string that
  starts with `/`, holds no character below U+0020 and no U+007F, and is at
  most `MAX_SOCKET_PATH_BYTES = 107` bytes in UTF-8. A refused value loads as
  None with a reason; the row is kept. 107 is the kernel's limit:
  `sun_path` is 108 bytes with its terminating NUL, and binding a 108-byte
  path fails with `OSError: AF_UNIX path too long` (measured 2026-12-07,
  Python 3.13). Source: https://man7.org/linux/man-pages/man7/unix.7.html
- **`ProjectRecord.effective_port` is None while it is set**, so code that
  asks for a port gets none and cannot probe, pass or claim an unused one. A
  new property, `endpoint`, is the normalised `socket_path`, else
  `effective_port`; whatever serves both kinds of project reads that.
- **Compared, never resolved.** Two spellings are the same socket when
  `os.path.normpath` makes them equal. Symlinks are not followed: the path is
  matched as the server wrote it (§ 6).

`schema_version` stays 1. § 14 gives every file's compatibility.

### 4.2 Setting it

A row menu item, *Unix socket…*, beside *Change port…*, in
`MainWindow.change_health_page`'s shape: one text field, empty clears it, a
value `socket_path_ok` refuses is refused with a status message naming the
rule, and the save goes through `_write_records`. Status messages:

- set: *"%1 is tracked by its socket %2 from the next poll"*;
- cleared: *"%1 is tracked by its port again"*;
- refused: *"A socket path starts with / and is at most 107 bytes"*.

*Change port…* is disabled while a path is set: its message says which port
the next start uses, and that start uses none.

Nothing detects a socket path from a project's files (§ 9).

### 4.3 The snapshot

`ports.PortSnapshot` gains two fields, defaulted so every existing fake
still constructs:

```python
# Of the socket paths this snapshot was asked about, the ones a server is
# listening on, as normalised absolute paths (LWSM-1020).
sockets: frozenset[str] = frozenset()
# Who listens on each of those, where one process or one server can be named.
socket_holders: Mapping[str, int] = field(default_factory=dict)


def socket_bound(self, path: str) -> bool: ...
def socket_holder(self, path: str) -> int | None: ...
```

`snapshot` normalises each asked path with `os.path.normpath`, and
`socket_bound` and `socket_holder` normalise their argument the same way, so a
caller passes a `socket_path` as stored.

`SupportsSnapshot.snapshot` and `PortProbe.snapshot` gain one parameter:

```python
def snapshot(self, sockets: Collection[str] = ()) -> PortSnapshot: ...
```

`PortProbe.snapshot(sockets)`:

1. **No paths asked:** exactly today's read, one
   `psutil.net_connections(kind="tcp")` call, and `/proc/net/unix` is not
   opened. A user with no socket project pays nothing.
2. **Paths asked:** one `psutil.net_connections(kind="all")` call. The TCP
   half is the entries with `family` in `(AF_INET, AF_INET6)` and `type ==
   SOCK_STREAM`, which is the set `kind="tcp"` returns, run through today's
   loop unchanged. One call keeps LWSM-1005 INV-3b, and psutil walks every
   process's descriptors once per call, so it costs less than a `tcp` call
   plus a `unix` call (§ 13).
3. **Which paths are listening** comes from reading `/proc/net/unix`
   directly. psutil reports `status == "NONE"` for every `AF_UNIX` entry, so
   it cannot tell a listener from a socket that is only bound, or from an
   accepted connection, which carries the listener's path (measured
   2026-12-07, psutil 7.2.2). A row counts when its `Flags` field has
   `__SO_ACCEPTCON` (`0x10000`) set, its `Type` is `0001` (stream) and it
   has a path that does not start with `@` (abstract). A row is split on
   whitespace into at most eight fields, since the path may hold spaces; one
   with fewer, or whose `Flags` is not hex, is skipped. The file is read
   before step 2's call: a server that binds between the two is then missed
   until the next poll, where read after it would be held by nobody and a
   start of ours would read `failed`.
4. **Who holds it** comes from psutil's `AF_UNIX` entries that have a pid,
   matched to step 3's rows by inode: `os.readlink(f"/proc/{pid}/fd/{fd}")`
   reads `socket:[<inode>]`, and an entry whose link cannot be read is
   skipped. `laddr` is not used: psutil gives `''` for a path holding a space
   (measured 2026-12-07, psutil 7.2.2). A row's relative path is what the
   server passed to `bind`, so it is joined to its holder's working directory
   (`psutil.Process(pid).cwd()`); one with no holder, or whose directory
   cannot be read, is skipped. The result is normalised and kept only if it
   is an asked path.
5. **Holders follow the TCP rules.** One pid holds it. Several pids are one
   server when `_master_of` names its root, as for pre-fork workers. A row
   with an absolute path that no entry matches (another account's socket) is
   held with no holder, as LWSM-1366 does for a port.
6. **The file must still be a socket.** An asked path from steps 3 to 5 is
   kept only if `os.stat(path)` succeeds and `stat.S_ISSOCK` holds. A
   listener whose file was deleted is unreachable, and a `/proc/net/unix` row
   forged by a path containing a newline names a file that is not there.
7. **If the `kind="all"` call raises**, one `kind="tcp"` call reads the TCP
   half instead, and every asked path that steps 3 and 6 keep is held with no
   holder. psutil raises `RuntimeError` on a `/proc/net/unix` line it cannot
   split, which any local user can write by binding a path that holds a
   newline and a space (measured 2026-12-07, psutil 7.2.2). Anything else
   raised becomes `ProbeError`, as today.

### 4.4 Classification

`ProjectController` collects the asked paths, the `socket_path` of every
record that has one, and passes them to the probe on each poll. In
`_classify`, a record with a `socket_path` replaces only the lines that read
the port and its holder:

```python
if record.socket_path is not None:
    held = snapshot.socket_bound(record.socket_path)
    holder = snapshot.socket_holder(record.socket_path) if held else None
else:
    ...  # today's port lines, unchanged
```

Every row of ADR-0004's table then reads as it does for a port, with *the
socket* in place of *the effective port*:

| ADR-0004 state | For a socket project |
|---|---|
| `running (managed)` | our child's group, or the project's own unit, holds the socket |
| `running (wrong port)` | our live child holds no socket at the path but holds a TCP port that `localhost` reaches, or one only on another address (`_our_ports`, `_bound_off_localhost`, unchanged) |
| `starting` | our live child, nobody holds the socket, and our child holds no TCP port |
| `running (foreign)` | a holder that looks like the project |
| `failed` | a live child of ours and a holder that does not look like the project; or our child exited on its own this tick, unless the socket is now held by the project's own unit or by something that looks like the project |
| `port blocked` | no child of ours and a holder that does not look like the project, or one with no pid |
| `stopped` | no child of ours and nobody holds the socket |

The declared-port rule (`_declared_holder`) does not apply: a socket project
has one path. A record with neither a socket path nor a port still reads
`unknown`. A child that holds the socket and a TCP port reads
`running (managed)`, because the holder check comes first.

`_resolve_holders` asks its unit, "looks like" and usage questions about the
socket's holder exactly as about a port's. `_holder_pids`, which fills
`ProjectController._holders`, reads the socket's holder as `_classify` does,
so the disclosure, the foreign stop and the usage figure work as for a port,
with § 4.6's wording. `_overlay_ends` waits on a socket record as on one with
a port; today it ends the overlay at once for a record with no port.

**No port is learned.** While `socket_path` is set, `confirmed_port` is not
written (LWSM-1038): a TCP port the child bound instead is the wrong-port
case, not this project's port. `usual_start_seconds` is learned as today.

### 4.5 Start, stop and claims

`Supervisor.start` gains `socket: str | None = None`; `ManagedProcess` stores
it. So does `started.json`: `StartedEntry` gains `socket`, written as
`"socket"` beside `"port"`, and `_started_entry` refuses an entry whose
`"socket"` is neither null nor an absolute path string, as it does a bad
`"port"`. A server adopted after a relaunch keeps its socket. For a socket record the controller passes `port=None` and the path, so:

- `PORT` is not set in the child's environment (`build_child_env`) and no TCP
  pre-flight runs, whatever port the record holds;
- the pre-flight calls `snapshot((socket,))` and, when `socket_bound`, raises
  a new `SocketAlreadyBound(path, holder)`, a `SupervisorError` beside
  `PortAlreadyBound`. The controller shows *"%1: %2 is in use by %3 — free
  it, or change this project's socket"*, with `_holder_phrase` for %3, and
  does not emit `port_taken`, whose handler offers *Change port…*;
- `_port_after_stop` gets the socket twin it has for a port: a socket still
  held after the stop is reported, never signalled: *"%1 stopped, but %2 is
  still in use"*.

A stale socket file with no listener does not refuse a start. The app never
deletes it: nothing is ever written into a project directory
(`docs/design.md` § Persistence).

**Claims (ADR-0005).** `registry.port_claims` keys each record by its
endpoint: the normalised `socket_path` when set, else `effective_port`. Its
third element becomes `int | str`, and both callers name a path as a path.
Two records on one socket get the same earliest-`added` tie-break and Start
refusal as two on one port, and a socket project's unused port claims nothing.

### 4.6 The row, Open and the disclosure

`RowView` gains `socket_path: str | None`. For a socket record:

- the port cell shows the path through `display_text` in place of the port.
  A long one is elided from its start, so it widens the column no further than
  the widest port line does; the cell's tooltip and the row's accessible name
  carry the whole path;
- `open_port` is None, and the Open button is disabled with the tooltip
  *"This project serves on a unix socket, which a browser cannot open"*;
- every dialog line reading *"%1's port is held…"* reads *"%1's socket is
  held…"* instead: `_disclose_dialog`'s first line, shown before Stop and
  Restart, and the three intros of `_confirm_tree_dialog`, shown before the
  foreign stop. Open's disclosure cannot be reached. The foreign tooltip
  `_apply_button_state` sets on Stop and Restart says *the socket* for *the
  port*. Open keeps its own reason above in every state, so its foreign and
  unconfirmed tooltips never show on a socket row.

### 4.7 Health check

`health.py` gains `ask_socket(socket_path, path, *, timeout, deadline) -> int
| None`, sharing `ask`'s body through a connection argument. The connection
is a `http.client.HTTPConnection` subclass whose host is the literal
`"localhost"` (so the `Host` header is `localhost`) and whose `connect` opens
an `AF_UNIX` stream socket with the timeout and connects to `socket_path`.
Redirects are reported, not followed, as `ask` does. `check_health_once`
calls `ask_socket` for a socket record and `ask` otherwise. The answer is
shown against the socket path and page it was asked for, as LWSM-1034 INV-6
does for a port.

### 4.8 The ADR-0004 amendment the build adds

The *Neutral* bullet that says only TCP listeners are probed is deleted, and
this subsection is added after § Slowness is not failure:

```markdown
### Unix-socket servers — amended 2026-12-07 (LWSM-1020)

A project can be given a unix socket path, which the user sets. While it has
one, the socket decides its state: the table above applies with "the socket"
in place of "the effective port", and the declared-port rule does not apply.
The poll's one snapshot reads the unix socket table as well whenever any
project has a path: one `psutil.net_connections(kind="all")` call, with
`/proc/net/unix` deciding which sockets are listening, since psutil reports
no state for them. A listener counts only while its path on disk is still a
socket. Holders, "looks like", the disclosure and the foreign stop follow the
rules above unchanged. Open is disabled for such a project: a browser cannot
open a unix socket.
```

## 5. Invariants

- **INV-1** — A stream socket listening at an asked path reads
  `socket_bound` with this process as its holder; one only bound there, and
  one closed, read not bound.
  *Test:* `tests/test_ports.py::test_a_listening_unix_socket_is_bound_and_named`,
  real sockets under `tmp_path`: a listener with an accepted connection, a
  bound-only socket, the listener again after `close`, and a listener in a
  directory whose name holds a space.
  *Breaks when:* listening is taken from psutil's entries alone, whose status
  is `NONE` for every unix socket, so the bound-only socket reads bound; or
  holders are matched by `laddr`, which psutil empties for a path with a space.

- **INV-2** — A listener bound with a relative path is matched to the
  absolute path its holder's working directory makes of it.
  *Test:* `tests/test_ports.py::test_a_relatively_bound_socket_is_matched_through_its_holders_cwd`,
  a child process that changes into `tmp_path` and binds `app.sock`, and a
  socket only bound as `app.sock` in another directory, which reads not bound.
  *Breaks when:* the relative path is compared as written, so `app.sock`
  never equals the asked `<tmp_path>/app.sock`; or entries are matched by
  path, so the bound-only `app.sock` reads listening.

- **INV-3** — An asked path whose file is not a socket on disk reads not
  bound, even while `/proc/net/unix` lists a listener for it.
  *Test:* `tests/test_ports.py::test_a_listener_whose_file_is_gone_is_not_bound`,
  a live listener whose file is unlinked, and a fake `/proc/net/unix` row
  naming a path with no file.
  *Breaks when:* step 6's `S_ISSOCK` check is dropped, so a forged row or a
  deleted file makes the project read held.

- **INV-4** — With no paths asked, `snapshot()` makes one
  `net_connections(kind="tcp")` call and never opens `/proc/net/unix`. With
  paths asked, it makes one `net_connections` call, with `kind="all"`, and its
  TCP fields equal what the `kind="tcp"` read gives over the same entries.
  When that call raises, one `kind="tcp"` call follows (step 7).
  *Test:* `tests/test_ports.py::test_no_socket_paths_reads_tcp_only`,
  `::test_socket_paths_still_make_one_call` and
  `::test_a_failing_all_read_falls_back_to_tcp`, with `net_connections` and
  `open` monkeypatched to recorders.
  *Breaks when:* the unix read runs on every poll, or the socket half makes a
  second `net_connections` call.

- **INV-5** — A listening socket that no psutil entry with a pid matches has
  no holder, and one held by two processes that are not one server has none
  either.
  *Test:* `tests/test_ports.py::test_an_unnamed_socket_listener_has_no_holder`,
  fake entries.
  *Breaks when:* the first pid seen is taken as the holder.

- **INV-6** — A socket record derives each of ADR-0004's seven states from
  the socket alone, as § 4.4's table says, including `running (managed)` for
  a child holding the socket and a TCP port, and `running (wrong port)` for a
  child holding only a TCP port.
  *Test:* `tests/test_controller.py::test_each_derived_state_has_its_socket_row`,
  parametrised per `testing-overrides.md` § T7, each case a record with both a
  `socket_path` and a port whose TCP state would derive a different answer.
  *Breaks when:* `_classify` reads `effective_port` for a socket record.

- **INV-7** — A socket record learns no `confirmed_port`, from a port our
  child holds or from a server we did not start (LWSM-1038 § 4.3, steps 1
  and 2).
  *Test:* `tests/test_controller.py::test_a_socket_project_learns_no_port`,
  with a child of ours holding a TCP port, and with a `running (foreign)`
  holder of the socket on a record that has a port.
  *Breaks when:* either step writes a port for a socket record.

- **INV-8** — Starting a socket record never sets `PORT` and never runs the
  TCP pre-flight, and a held socket refuses the start with
  `SocketAlreadyBound` naming its holder.
  *Test:* `tests/test_supervisor.py::test_a_held_socket_refuses_the_start`,
  `tests/test_controller.py::test_a_socket_project_starts_without_port`, a
  record whose port is held by a stranger and whose socket is free.
  *Breaks when:* the record's port is still passed, so the stranger's port
  refuses a start that should run.

- **INV-9** — On a socket row, Open is disabled with § 4.6's tooltip, the
  port cell shows the path, and the disclosure says *socket*.
  *Test:* `tests/test_mainwindow.py::test_a_socket_row_shows_its_path_and_cannot_open`,
  `::test_the_disclosure_names_the_socket`.
  *Breaks when:* Open is enabled on `running`, its rule today, and builds a
  URL from a port the server does not use.

- **INV-10** — `ask_socket` returns the status code an HTTP server on a unix
  socket sends, with `Host: localhost`, does not follow a redirect, and
  returns None for a missing socket file.
  *Test:* `tests/test_health.py::test_a_socket_health_check_reads_the_status_code`,
  `::test_a_socket_redirect_is_reported_and_not_followed`,
  `::test_a_missing_socket_is_no_answer`, an `http.server` thread on a socket
  under `tmp_path`.
  *Breaks when:* `connect` falls back to TCP, or the host is built from the
  path.

- **INV-11** — A `socket_path` that `socket_path_ok` refuses (relative, a
  control character, 108 bytes, not a string) loads as None with a reason and
  keeps the row; a record without the key loads as None; a valid one round-trips.
  *Test:* `tests/test_registry.py::test_a_bad_socket_path_loses_only_itself`,
  `::test_write_then_load_round_trips` extended with the field.
  *Breaks when:* a refused value drops the row, or a 108-byte path is accepted
  and every start then fails at `bind`.

- **INV-12** — An import never takes `socket_path`, on either branch, and
  says so when the profile carried one.
  *Test:* `tests/test_registry.py::test_an_import_never_takes_a_socket_path`.
  *Breaks when:* the field is left out of `NEVER_IMPORTED_FIELDS`, so a
  profile someone hands the user points the health check at any socket.

- **INV-13** — A build without the field keeps a record's `socket_path` key
  through a load and a save. This is how 0.7.0 treats a 0.8.0 registry.
  *Test:* `tests/test_registry.py::test_a_key_this_build_does_not_know_survives_a_round_trip`
  (existing, LWSM-1218). Run by hand on 2026-12-07 against `main` at 0.7.0: a
  record `{"path": …, "name": "site", "socket_path": "/run/user/1000/site.sock"}`
  loaded, saved and loaded again gave `unknown == (('socket_path',
  '"/run/user/1000/site.sock"'),)` and no reasons.
  *Breaks when:* an older build drops unknown record keys on save, so a
  downgrade erases the path.

- **INV-14** — Two records with one socket path get ADR-0005's claim: the
  later-added one's Start is refused naming the other, and a socket record's
  unused port claims nothing.
  *Test:* `tests/test_registry.py::test_a_socket_path_is_claimed_like_a_port`,
  `tests/test_controller.py::test_a_claimed_socket_refuses_the_later_start`.
  *Breaks when:* `port_claims` keys by `effective_port` alone.

- **INV-15** — A socket start's `started.json` entry carries its socket, and
  a server adopted from that entry has it in its `ManagedProcess`.
  *Test:* `tests/test_supervisor.py::test_an_adopted_socket_server_keeps_its_socket`.
  *Breaks when:* the entry drops the socket, so stopping an adopted server
  never reports its socket still held.

- **INV-16** — A socket record's holder in `_holders`, which the foreign stop
  signals, is its socket's holder, never its port's.
  *Test:* `tests/test_controller.py::test_a_socket_projects_holder_is_its_sockets`,
  a stranger on the record's port and a lookalike on its socket.
  *Breaks when:* `_holder_pids` reads `effective_port` for a socket record, so
  a foreign Stop disclosed for the socket signals whoever holds the unused port.

## 6. Failure modes

- **The server binds a spelling the user did not type** (through a symlinked
  directory, say). The path never matches and the row reads `stopped` while
  it runs; Start then refuses nothing and the second instance fails at
  `bind`, visibly in its log. The user types the spelling the server uses.
- **A relative bind by another account's process, or one whose working
  directory changed after binding**, cannot be placed. It reads not bound.
- **Socket activation** (a systemd `.socket` unit): the listener belongs to
  the service manager, which does not look like the project, so the row reads
  `port blocked`. The same is true for a TCP socket unit today.
- **A stale socket file** with no listener reads `stopped` and does not refuse
  Start. A server that refuses to replace it fails, visibly in its log.
- **`/proc/net/unix` unreadable** (a container without `/proc`, hidepid):
  `ProbeError`, and the poll holds every row's state as it does today
  (LWSM-1005 INV-4b). TCP projects are held with them, but only while a socket
  project exists.
- **A forged `/proc/net/unix` row** from a path containing a newline: kept out
  by step 6 unless a real socket file exists at the forged path. If one does,
  the row reads held. That is a display and a Start refusal, never a signal:
  stopping still needs a named holder and the disclosure. A forged line
  psutil cannot split makes its read raise: step 7 then holds every listening
  socket project with no holder until that socket closes, and TCP projects
  are tracked as usual.

## 7. Tests

- `tests/test_ports.py` — INV-1 to INV-5. INV-1 to INV-3 use real sockets
  under `tmp_path`; INV-3's forged row and INV-4 and INV-5 use fakes.
- `tests/test_controller.py` — INV-6, INV-7, INV-8 (the controller half),
  INV-14 (the Start refusal), INV-16.
- `tests/test_supervisor.py` — INV-8 (the pre-flight half), INV-15.
- `tests/test_mainwindow.py` — INV-9.
- `tests/test_health.py` — INV-10.
- `tests/test_registry.py` — INV-11 to INV-14.

Each new test is seen failing against the code before this item, and
INV-6's parametrisation asserts every derived state has a case.

## 8. Alternatives considered (and rejected)

- **Detecting the path from the project's files** (`--uds`, `--bind unix:`,
  `unix:` in a launcher). Lost for this item: it needs a new detection rule, a
  detected field with provenance (LWSM-1385) and corpus fixtures, while a
  user-set field is one menu item. § 9 keeps it.
- **Connecting to the socket to see if it answers.** Lost: it is a request to
  someone else's server on every poll, it names no holder, and ADR-0004 makes
  the socket table the truth.
- **A second `net_connections(kind="unix")` call.** Lost: two descriptor
  walks per poll where one does, and it breaks LWSM-1005 INV-3b.
- **psutil alone, without `/proc/net/unix`.** Lost: psutil gives no listening
  state for unix sockets, so a bound-only socket or a leftover accepted
  connection would read as a running server.
- **Resolving symlinks on both sides.** Lost for now: a `realpath` per entry on
  every poll, for a case the user fixes by typing the server's spelling.
- **Deleting a stale socket file before a start.** Lost: the app never writes
  in a project directory.

## 9. Out of scope

- Detecting a socket path from a project's files — deferred; not yet queued.
- Abstract sockets (`@name`) — deferred; not yet queued.
- Passing the socket path to the child, as `PORT` carries a port
  (ADR-0002) — deferred; not yet queued.
- Port lookup (LWSM-1041) for a socket path — deferred; not yet queued.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1 | `tests/test_ports.py::test_a_listening_unix_socket_is_bound_and_named` |
| INV-2 | `tests/test_ports.py::test_a_relatively_bound_socket_is_matched_through_its_holders_cwd` |
| INV-3 | `tests/test_ports.py::test_a_listener_whose_file_is_gone_is_not_bound` |
| INV-4 | `tests/test_ports.py::test_no_socket_paths_reads_tcp_only`, `::test_socket_paths_still_make_one_call`, `::test_a_failing_all_read_falls_back_to_tcp` |
| INV-5 | `tests/test_ports.py::test_an_unnamed_socket_listener_has_no_holder` |
| INV-6 | `tests/test_controller.py::test_each_derived_state_has_its_socket_row` |
| INV-7 | `tests/test_controller.py::test_a_socket_project_learns_no_port` |
| INV-8 | `tests/test_supervisor.py::test_a_held_socket_refuses_the_start`, `tests/test_controller.py::test_a_socket_project_starts_without_port` |
| INV-9 | `tests/test_mainwindow.py::test_a_socket_row_shows_its_path_and_cannot_open`, `::test_the_disclosure_names_the_socket` |
| INV-10 | `tests/test_health.py::test_a_socket_health_check_reads_the_status_code`, `::test_a_socket_redirect_is_reported_and_not_followed`, `::test_a_missing_socket_is_no_answer` |
| INV-11 | `tests/test_registry.py::test_a_bad_socket_path_loses_only_itself`, `::test_write_then_load_round_trips` |
| INV-12 | `tests/test_registry.py::test_an_import_never_takes_a_socket_path` |
| INV-13 | Partial: `tests/test_registry.py::test_a_key_this_build_does_not_know_survives_a_round_trip` checks this build's mechanism; nothing runs 0.7.0's code in CI |
| INV-14 | `tests/test_registry.py::test_a_socket_path_is_claimed_like_a_port`, `tests/test_controller.py::test_a_claimed_socket_refuses_the_later_start` |
| INV-15 | `tests/test_supervisor.py::test_an_adopted_socket_server_keeps_its_socket` |
| INV-16 | `tests/test_controller.py::test_a_socket_projects_holder_is_its_sockets` |
| § 6, symlinked spelling and socket activation | **nothing** — accepted limits, stated to the user |

## 11. Cross-doc impact

- `docs/decisions/0004-runtime-truth-from-probing.md` — § 4.8's amendment.
- `docs/specs/LWSM-1005-vertical-slice.md` § 4.2 — "exactly one
  `psutil.net_connections(kind="tcp")` call" becomes one call, `kind="tcp"`
  with no socket paths asked and `kind="all"` with some (INV-3b holds), plus
  a `kind="tcp"` call only after a `kind="all"` call raises.
- `docs/specs/LWSM-1034-health-check.md` § 2 item 3 — "sent only to that
  project's own port on `localhost`" gains "or its own socket".
- `docs/design.md` § Persistence — `socket_path` in the record list.
- `docs/specs/LWSM-1428-remember-started-servers.md` § 4.1 — the entry's
  `"socket"` key.
- `docs/claude/module-map.md` — the `ports.py` and `health.py` entries.
- `CHANGELOG.md` — the user-visible entry.
- Builds after LWSM-1558, which also edits `registry.py`.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1020-unix-socket-servers-loop-log.md`. That file is not published.

## 13. Resource cost

No new state beyond one field per record, and no new dependency. With no
socket project, a poll costs exactly what it does today. With one, the poll's
`net_connections` call becomes `kind="all"`, plus one read of
`/proc/net/unix`, one `stat` per asked path and one `readlink` per unix socket
entry psutil names a pid for. On one development machine
(psutil 7.2.2, one run each), `kind="tcp"` took 46 ms, `kind="unix"` 41 ms and
`kind="all"` 51 ms, by
`python -I -c 'import psutil,time;[print(k,round((lambda t:(psutil.net_connections(kind=k),time.perf_counter()-t)[1])(time.perf_counter())*1000)) for k in ("tcp","unix","all")]'`.
The figures vary per machine; the order is what the design rests on.

## 14. Migration / compatibility

| File | 0.8.0 reads a 0.7.0 file | 0.7.0 reads a 0.8.0 file |
|---|---|---|
| `projects.json` | no `socket_path` key: None, every project tracked by port as today | `socket_path` kept in the record's `unknown` and written back on save (INV-13); the row is tracked by its port, or reads `unknown` when it has none |
| exported profile | as `projects.json` | a new project from the profile takes none of its unknown keys and an existing one keeps its own (`merge_imported`), so the path is never imported, as in 0.8.0 |
| `started.json` | no `"socket"` key: None | `_started_entry` reads only the keys it names, so `"socket"` is ignored, and a socket start's `port: null` is already accepted |
| `trust.json`, `settings.json` | unchanged | unchanged |

A path set in 0.8.0 survives a downgrade and is honoured again after an
upgrade. A port override set in 0.7.0 meanwhile is kept, and is ignored while
the socket path is set.

## 15. Open questions

1. **Wording**, the user's to change: the three status messages in § 4.2,
   the start refusal and the after-stop warning in § 4.5, the tooltips and
   the dialog lines in § 4.6. The build uses the drafts above.
