<!-- ants-spec-format: 1 -->
# LWSM-1034 — Ask a running site whether it works, and show the answer on its row

**Status:** accepted (2026-10-07).
**Kind:** implement.
**Source:** ROADMAP LWSM-1034 (user-2026-08-03).
**Blocked by:** LWSM-1011 (shipped 2026-10-02).

For a project you choose, the app asks the site for a page every
ten seconds and shows the answer under its port, so a site that is running but
broken stops looking fine.

## 1. Goal

After this ships, a project can be marked from its row's right-click menu to
have its site checked. While that project reads `running`, the app sends an
HTTP `GET` for one page of it every ten seconds and shows the answer as words
on the last lines of the port cell: `HTTP 200` over `OK`, `HTTP 500` over
`server error`, `no response`. The
choice and the page are saved in `projects.json`. The answer is not saved and
never changes the row's state, colour or glyph.

## 2. Problem

1. **A port probe cannot see a broken server.** `ProjectController._classify`
   derives every state from one `ports.PortSnapshot`, which records only which
   ports are listening and who holds them. A server that binds and then fails
   every request reads `running`, exactly like a healthy one.
2. **Nothing in the app makes a request.** No module in `src/` imports
   `http.client` or `urllib`; Open hands `mainwindow.project_url` to the
   desktop and reads nothing back.
3. **A request is someone else's code running.** The `GET` is handled by the
   project's own server, so it must be opt-in per project, sent only to that
   project's own port on `localhost` or its own socket (LWSM-1020), and to a
   page the user chose.

## 3. Scope decisions (agreed with the user)

From the user, 2026-10-07 (notes on LWSM-1034):

- **Turned on from the row's right-click menu**, with a second item to change
  the page it asks for. The app has no per-project settings screen.
- **The answer is a new last line of the port cell.** The user first chose a
  second line under the state word; measured in the suite's font (DejaVu Sans
  9), that widens the state column from its 54 px floor to 73 px for
  `no response`, which pushes the widest row past the 600 px lens. The port
  cell's widest existing line, `(sources differ)`, is 91 px, so a line there
  widens no row. The user chose this instead.
- **Every ten seconds, fixed.** No new setting.
- **Words only.** A bad answer changes no state, colour or glyph, so
  ADR-0004's table is unchanged.

Decided by the author, recorded so they are not re-argued:

- **Only a project whose derived status is `running` is asked, and its answer
  shows only while its row reads `running`** (§ 4.2). `running (wrong port)` means the
  server is not on the port asked about, and `running (foreign)` is a server
  this app cannot vouch for, which is why LWSM-1141 keeps Open off those rows.
- **A redirect is an answer, not an instruction.** `HTTP 302` is shown and not
  followed, so the request can never leave `localhost:<port>`.
- **An imported profile cannot turn checking on or change the page.** Both
  fields join `registry.NEVER_IMPORTED_FIELDS`, for the reason that set exists:
  a profile is a file from somewhere else, and these two decide what request
  this app sends to a server.
- **The answer is kept in memory only.** It describes the server as it was a
  few seconds ago; saving it would show a stale answer after a restart.

## 4. Design

### 4.1 Asking: `src/lwsm/health.py`

A new core module importing no Qt at all, like `ports.py`.

```python
HEALTH_TIMEOUT_SECONDS = 2.0
HEALTH_DEADLINE_SECONDS = 5.0


@dataclass(frozen=True)
class Reply:
    code: int | None  # None: no HTTP answer
    https: bool | None  # what the server speaks; None: no clear answer


def ask(
    port: int,
    path: str,
    *,
    https: bool | None = None,
    timeout: float = HEALTH_TIMEOUT_SECONDS,
    deadline: float = HEALTH_DEADLINE_SECONDS,
) -> Reply:
    """GET `path` from localhost:`port`, over TLS where the server wants it."""
```

It uses `http.client.HTTPConnection("localhost", port, timeout=timeout)`,
sends `GET <path>` with `User-Agent: LocalWebServerManager/<__version__>
health check` and `Connection: close`, reads the status line and closes without
reading the body. `http.client` follows no redirect. The code is `None` on
`OSError` (refused, reset, timeout) and on `http.client.HTTPException` (a reply
that is not HTTP). Any other exception propagates to the caller.
`timeout` applies to each socket operation; `deadline` to the whole call, at
which a timer shuts the socket down so a blocked read returns and the answer
is `None` (review-code 2026-10-08 L02-L5).

The connection host is the literal `"localhost"` and `path` is only the
request target, so `path` cannot change where the request goes. `path` is
validated before it reaches here (§ 4.3).

**A server that speaks only https (LWSM-1632).** `https` is what the server is
already known to speak. When it is not known, the request goes in plain http.
A second one follows over TLS only when the first ended as a TLS server ends it:
the connection closed with no reply, a TLS alert record, or a `400`
(`health._answer` names the servers and their sources). If the handshake
succeeds, the server speaks https, and its code is the answer. If it fails, the
first code stands. The server is then taken for an http one only when it
answered the handshake with something that is no TLS record. A timeout, a closed
connection or a TLS alert is no clear answer, and is not remembered. One
`deadline` covers both requests.

The certificate is not checked, because a server on this computer usually has a
self-signed one, and the request carries no cookie, password or other secret.
That exception is for loopback addresses only: a peer on any other address is
refused before the handshake. `speaks_https(port)` asks the same question for
Open, only when the user clicks it and only of a server not yet known, with the
handshake as its answer and a limit of `OPEN_TIMEOUT_SECONDS` a step.

### 4.2 Scheduling: `controller.py`

```python
HEALTH_INTERVAL_MS = 10_000
HEALTH_THREADS = 4


@dataclass(frozen=True)
class HealthAnswer:
    code: int | None  # None: no HTTP answer
```

`ProjectController` gains:

- `_health_timer`, a `QTimer` at `HEALTH_INTERVAL_MS`, started by
  `start_polling` and stopped by `stop`. Its tick is `check_health_once`.
- `_health_pool`, its own `QThreadPool` capped at `HEALTH_THREADS`, never the
  snapshot pool (capped at one so polls cannot overlap) or the service pool.
- `_health_in_flight: set[Path]` and `_health: dict[Path, tuple[int, str,
  HealthAnswer]]`, the answer keyed by the port and page it was asked for.

`check_health_once` starts one task per record where all hold: `health_check`
is set; the **derived** status in `_statuses` is `RUNNING` (not the optimistic
overlay); `effective_port` is not `None`; and the path is not in
`_health_in_flight`. A project still waiting on its last answer is skipped,
not queued, as `poll_once` skips.

The task runs `health.ask(port, record.health_path or "/", https=known)` and
emits the path, port, page and code, with the server asked and whether it speaks
https. `run()` lets nothing escape, on `_SnapshotTask`'s two-layer
pattern: an exception from `ask` is logged at warning and emitted as "no answer
to show", which removes any stored answer and clears the in-flight mark.

The slot, on the owning thread, returns at once after `stop()`. Otherwise it
clears the in-flight mark and stores the answer **only if** the record still
has `health_check` set, still has the derived status `RUNNING`, and still has that port and that
page. It then emits `projects_changed` only if the stored answer changed.

A stored answer is removed when a poll's classification moves the project out
of `RUNNING`, when `set_records` replaces a record whose `health_check` is off
or whose effective port or page differs, and when the record leaves the list.

`known` is `known_https(path, port)`: what this running server said before, kept
in `_https`, in memory only (LWSM-1632). It is kept against the port and the
holder's PID and start time, so another server on the port is asked again. A
server whose process cannot be named, such as a container or another user's, is
not remembered, since nothing would show that it had been replaced.

`stop()` gives `_health_pool` the bounded wait and `abandon_pool` treatment it
gives `_service_pool`.

`RowView` gains:

```python
health_check: bool = False
health_path: str = "/"
health: HealthAnswer | None = None  # None: nothing to show
```

`rows` fills `health` only when the stored answer's port and page match the
record's current ones and `_status_of` is `RUNNING`, so a row under a
`starting` or `stopping` overlay shows no health line.

### 4.3 The file format

Two optional keys per project object, written after `browser`:

```json
{
  "path": "/srv/project-a",
  "name": "Project A",
  "browser": null,
  "health_check": true,
  "health_path": "/health"
}
```

`schema_version` stays `1` under LWSM-1007 § 4.2's compatibility rule: both
keys are optional and a file without them loads as before. An older build keeps
them through `ProjectRecord.unknown` (LWSM-1218).

`ProjectRecord` gains `health_check: bool = False` and `health_path: str | None
= None`, where `None` means `/`. Both are in `USER_FIELDS`, so a rescan keeps
them, and both are in `NEVER_IMPORTED_FIELDS`, with `_NEVER_IMPORTED_WORDS`
entries `"health check setting was"` and `"health check page was"`.

```python
MAX_HEALTH_PATH_CHARS = 512
HEALTH_PATH_PATTERN = re.compile(r"\A/[A-Za-z0-9\-._~!$&'()*+,;=:@/%?]*\Z")


def health_path_ok(value: str) -> bool:
    """The one test the loader and the menu both apply."""
```

| Key | Type | Default when absent | Refused when |
|---|---|---|---|
| `health_check` | `true` / `false` / `null` | `false` | not `true`, `false` or `null` (`_bool_or_reason`; `null` loads as `false` with no reason, as `hidden` does) |
| `health_path` | string or `null` | `null` | not a string; longer than `MAX_HEALTH_PATH_CHARS`; or not matched by `HEALTH_PATH_PATTERN` |

A refusal follows LWSM-1007 § 4.2's blanket rule: the field takes its default
and one reason is reported. Both are user fields, so a refusal adds to
`LoadResult.user_fields_refused`, which is the existing rule for every user
field. The pattern's character set is RFC 3986's path-and-query characters, so
a space, a control character, a `#` and every non-ASCII character are refused.

### 4.4 The row

`projectrow.ProjectRow` gains two actions on its `ActionsContextMenu`, after
the existing two:

- `health_action`, checkable: `Check that the site &answers`, checked from
  `RowView.health_check`. Triggering it calls
  `MainWindow.set_project_health_check(path, on)`.
- `health_page_action`: `Change the page it &checks…`. Triggering it calls
  `MainWindow.change_health_page(path)`, which asks through
  `MainWindow._ask_health_page(name, current) -> str | None` (a
  `QInputDialog` whose question is plain text, and the seam tests replace). `None` (cancelled)
  changes nothing. An empty answer stores `None`. An answer `health_path_ok`
  refuses is not saved, and `MainWindow.set_status_message` says
  `A page starts with / and has no spaces`.

Both setters follow `set_project_browser`: `replace` the record, then
`_write_records` with a translated status message naming the project.

**The port cell.** When `RowView.health` is set, the cell's text, which is
`port_cell_text`'s, gains a last line: `HTTP %1` with the code substituted by `str.replace` as
`port_text` does, or `no response` when `code` is `None`. Under `HTTP %1`
goes `code_meaning`'s word for the code's class (LWSM-1418): `OK` for 200–299,
`redirects` for 300–399, `not found` for 404, `refused` for the rest of
400–499, `server error` for 500–599, and no line outside 200–599. A bare
`HTTP 302` read as an error to the user on a site that only redirected. The
word gets its own line because `HTTP 500 server error` on one is 132 px, wider
than the cell's widest line. All are translated. The cell's accessible name
joins the confidence line with a space, as today, and the health lines with
`, ` then a space: `port 5005 (confirmed), HTTP 500 server error`. While
`RowView.health_check` is on, the cell keeps the width and height of the
largest answer, so one that comes or goes moves no button (LWSM-1659).

**The detail.** `port_detail` gains one last sentence when `health` is set:
`The site answered HTTP %1 (%2) to %3.` with the word, `The site answered
HTTP %1 to %2.` for a code with none, or `The site gave no HTTP answer to %1.`,
the page going through `configfile.display_text`.

## 5. Invariants

- **INV-1** — `health.ask` reports the status code a real local server sends,
  does not follow a redirect, and reports `None` for a refused connection, a
  timeout and a reply that is not HTTP. An interim reply (1xx other than 101)
  is skipped for the status that follows it; a server sending more than
  `MAX_INTERIM_REPLIES` of them gets `None` (LWSM-1458).
  *Test:* `tests/test_health.py`, against an `http.server` thread on port 0
  answering 200, 500 and 302 to a different port, a closed port, a socket that
  accepts and never replies (with a 0.2 s timeout), one that replies
  `hello\r\n`, one that sends a valid status line a byte at a time,
  cut off at its `deadline`, one that sends 103 and 100 before a 503, and
  one that sends only 103s.
  *Breaks when:* `urllib.request.urlopen` is used, which follows the 302 and
  raises on the 500; or an `except` names only `ConnectionRefusedError`, so a
  timeout escapes; or the deadline timer is never started, so a trickling
  server holds the call; or the status `getresponse` returns is reported
  as it is, so a 103 Early Hints reads as the answer.

- **INV-2** — The request goes to `localhost:<port>` whatever `path` holds.
  *Test:* `tests/test_health.py`, `ask(port, "@example.invalid/")` against the
  local server records one request whose target is `@example.invalid/`.
  *Breaks when:* the URL is built as `f"http://localhost:{port}{path}"` and
  parsed, which turns that path into a request to `example.invalid`.

- **INV-3** — Each refusal in § 4.3's table drops that field to its default,
  adds exactly one reason, and names the field in `user_fields_refused`; a
  file without either key loads with `health_check is False` and `health_path
  is None`.
  *Test:* `tests/test_registry.py`, parametrised over `"yes"`, `1`, `"health"`
  (no leading slash), `"/a b"`, `"/a#b"`, `"/é"`, `"/a\n"` and a 513-character
  path, plus the absent case.
  *Breaks when:* `health_path` is checked only for type, which lets `"health"`
  and a newline through to the request line.

- **INV-4** — A record with both fields set round-trips through
  `save_projects` and `load_projects`, a rescan keeps them, and
  `merge_imported` keeps the current record's values and reports each one the
  profile carried.
  *Test:* `tests/test_registry.py::test_write_then_load_round_trips` extended,
  plus one merge case and one import case.
  *Breaks when:* the fields are classified `DETECTED` (a rescan clears them),
  or left out of `NEVER_IMPORTED_FIELDS` (a profile turns checking on).

- **INV-5** — `check_health_once` asks only for a record with `health_check`
  set whose derived status is `RUNNING`, and never twice at once for one
  project.
  *Test:* `tests/test_controller.py`, a fake `ask` counting calls, over records
  in each derived state with the check on and off, a `RUNNING` record under a
  `STOPPING` overlay (asked), and two ticks with one blocked call outstanding.
  *Breaks when:* the test reads `_status_of`, which returns the overlay; or the
  in-flight mark is cleared on start instead of on the answer.

- **INV-6** — An answer is shown only for the port and page it was asked for,
  and only while `_status_of` is `RUNNING`.
  *Test:* `tests/test_controller.py`, four cases: the answer arrives after the
  page changed, after the port changed, and after a poll moved the project to
  `stopped`, and a stored answer under a `STOPPING` overlay; `rows()` carries
  `health is None` in each.
  *Breaks when:* the slot stores the answer keyed by path alone, or `rows`
  reads the derived status instead of `_status_of`.

- **INV-7** — No answer is delivered after `stop()` returns, and the wait on
  `_health_pool` is bounded by `STOP_WAIT_MS` when a health call never
  returns. The pools are waited on one after another; LWSM-1005 INV-16 states the total.
  *Test:* `tests/test_controller.py`, LWSM-1005 INV-16's shapes applied to
  the health pool: a completed call before `stop()`, a blocked one, and
  `test_the_process_exits_promptly_when_a_health_check_hangs`, which measures
  the process.
  *Breaks when:* `stop()` waits on the snapshot and service pools only. Only
  the process test sees that: `stop()` still returns at once, and the hang
  moves to `~QThreadPool` at exit (measured: the two in-process tests stayed
  green against it).

- **INV-8** — An exception other than those INV-1 names leaves that project
  checkable on the next tick.
  *Test:* `tests/test_controller.py`, a fake `ask` that raises `RuntimeError`
  once and then returns 200; the second tick stores `HealthAnswer(200)`.
  *Breaks when:* the exception escapes `run()`, which PySide6 swallows, so the
  in-flight mark is never cleared.

- **INV-9** — The port cell ends with `HTTP <code>` and its class word, or
  `no response`, exactly when `RowView.health` is set, and its accessible name
  ends `, HTTP <code> <word>` or `, no response`.
  *Test:* `tests/test_projectrow.py::test_the_answer_is_the_port_cells_last_line`,
  four cases (`None`, `HealthAnswer(500)`, `HealthAnswer(302)`,
  `HealthAnswer(None)`), asserting `row._port.text()` and its accessible name;
  `::test_the_answer_says_what_its_code_means` on each class boundary, 404,
  and a code either side of 200–599; `::test_the_detail_says_what_the_code_means`
  on the detail sentence.
  *Breaks when:* the line is added to the state cell, the accessible name
  keeps a raw newline, or a class boundary moves by one.

- **INV-10** — A row with the widest port wording, the long name, the browser
  picker and a `no response` line still ends inside the 600 px band.
  *Test:* `tests/test_projectrow.py`, built as
  `test_the_widest_port_wording_still_fits_one_lens_view` is, then the row's
  `update_from` called with that row's `RowView` replaced to carry
  `health=HealthAnswer(None)`; it asserts the cell reads `port 65535\n(sources
  differ)\nno response` before measuring.
  *Breaks when:* the health line goes under the state word, which measured
  73 px against the state column's 54 px floor.

- **INV-11** — The two menu items save the field and nothing else, and a page
  `health_path_ok` refuses is not saved.
  *Test:* `tests/test_mainwindow.py`, triggering `health_action` and
  `health_page_action` with `_ask_health_page` replaced, for `"/health"`, `""`,
  `None` and `"health"`, asserting the saved record each time.
  *Breaks when:* the menu path skips `health_path_ok`, which lets the UI store
  what the loader would refuse, so the next start drops the page and reports
  it.

- **INV-12** — A page holding a control character or markup reaches the
  tooltip and the accessible description as plain text with the control
  character replaced.
  *Test:* `tests/test_projectrow.py`, a `RowView` with `health_path`
  `"/<b>x</b>\u0007"` and `health=HealthAnswer(None)`.
  *Breaks when:* `port_detail` puts `health_path` in without `display_text`.

- **INV-13** — `health.py` imports no Qt.
  *Test:* `tests/test_layering.py::test_the_health_module_imports_no_qt_at_all`,
  and `health.py` added to `CORE_MODULES`, whose own check sees `QtWidgets`
  only and so would pass a `QObject`.
  *Breaks when:* the module grows a `QObject` to emit from.

- **INV-14** — `health.ask` reports the code of a server that speaks only https,
  whichever way it refuses plain http, and sends a server that speaks http
  nothing but its one plain request. A `400` is the exception: a server not yet
  known to speak http is then offered a handshake, and only a reply that is no
  TLS record makes it known (LWSM-1632).
  *Test:* `tests/test_health.py`, against a real TLS server refusing in each of
  the three ways, and an `http.server` that records how each connection began.
  A TLS server that leaves a handshake unanswered is not taken for http, and
  then answers; a raw socket answers the handshake in each way a server may.
  *Breaks when:* one of the three refusals is not recognised, TLS is tried
  after an ordinary answer, or any failed handshake reads as http.

- **INV-15** — The unchecked certificate is accepted from a loopback address
  only, and no request carries a cookie or password (LWSM-1632).
  *Test:* `tests/test_health.py`: with `_is_loopback` answering no, the TLS
  server sees no handshake; and two requests to a server that sets a cookie
  carry only the headers `health` sends.
  *Breaks when:* the peer's address is not checked before the handshake.

- **INV-16** — What a server speaks is remembered for that server alone
  (LWSM-1632).
  *Test:* `tests/test_controller.py`: a second check of one server sends no plain
  request; another holder on the port is asked again; a holder that cannot be
  named is not remembered.
  *Breaks when:* the answer is kept against the project or the port alone.

## 6. Failure modes

- **The server is slow.** `ask`'s timeout applies to each socket operation,
  so a server that sends its status line a byte at a time resets it with
  every byte. `deadline` bounds the whole call, so such a server holds a
  thread for at most `HEALTH_DEADLINE_SECONDS` and four of them cannot hold
  the pool. The row reads `no response` once a call times out. Only that
  project's check waits: the in-flight mark skips it, and `stop()` abandons a
  call that outlives `STOP_WAIT_MS`.
- **One process changes its port from http to https without restarting**, as
  a proxy reloading its settings may: Open goes on using `http://` until the
  server's process ends, because only another process on the port is asked again.
  A health check, off by default, corrects this where the server answers plain
  http by closing the connection or with a TLS alert, but not with a `400`.
- **A holder that cannot be named is replaced while Open waits for its answer.**
  Neither server has a name to compare, so the page opens on the new one.
- **A server speaks https but wants a certificate from the client** and refuses
  the handshake without one: that is no clear answer, so Open uses `http://`.
- **More than `HEALTH_THREADS` projects are checked.** The pool queues the rest
  for that tick. The in-flight mark stops a project being asked twice.
- **A check is turned on.** The first answer appears at the next tick, within
  ten seconds plus the timeout. Until then the cell shows no health line.
- **The page has side effects.** The user chose it; the app sends one `GET`
  every ten seconds and nothing else.
- **An older build edits the file.** It keeps both keys as unknown and writes
  them back. It does not ask.
- **A hand edit breaks a key.** § 4.3's refusals apply: the field takes its
  default and is reported, and `registry.export_profile` refuses an export
  until a good value is saved (LWSM-1215).

## 7. Tests

The cases are named with each invariant in § 5:

- `tests/test_health.py` (new) — INV-1, INV-2, INV-14, INV-15.
- `tests/test_registry.py` — INV-3, INV-4.
- `tests/test_controller.py` — INV-5, INV-6, INV-7, INV-8, INV-16.
- `tests/test_projectrow.py` — INV-9, INV-10, INV-12.
- `tests/test_mainwindow.py` — INV-11.
- `tests/test_layering.py` — INV-13.

Each new test is seen to fail by breaking its rule once in a scratch copy, per
`docs/standards/testing-overrides.md` § T9. INV-1 and INV-2 run a real server
on port 0 on a thread, per `testing-overrides.md` § T3.

## 8. Alternatives considered (and rejected)

- **The answer under the state word.** The user's first choice; rejected after
  measuring that it pushes the widest row past the 600 px lens (§ 3).
- **A new state and colour for a bad answer.** Rejected by the user: it
  changes ADR-0004's table and the classifier for something words can say.
- **A setting for the interval.** Rejected by the user; ten seconds is fixed.
- **`urllib.request`.** It follows redirects, so a redirect could send the
  request off `localhost`, and it raises on a 4xx or 5xx, which is an answer
  this feature reports.
- **Asking on every one-second poll.** Ten times the requests to someone
  else's server, and a slow server would hold the poll's single thread.
- **Saving the last answer.** It would show a server's old answer after a
  restart (§ 3).
- **Asking `running (foreign)` and `running (wrong port)` rows.** Rejected
  (§ 3).

## 9. Out of scope

- A per-project settings screen — deferred; not yet queued.
- A check on another host — deferred; not yet queued.
- Telling an answer that is a redirect to a login page from a working site —
  deferred; not yet queued.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1, INV-2 | `tests/test_health.py::test_the_status_code_is_what_the_server_sent`, `::test_a_redirect_is_reported_and_not_followed`, `::test_a_closed_port_is_no_answer`, `::test_a_server_that_never_replies_is_no_answer`, `::test_a_reply_that_is_not_http_is_no_answer`, `::test_an_early_hints_reply_is_skipped_for_the_final_answer`, `::test_a_server_sending_only_interim_replies_is_no_answer`, `::test_the_page_cannot_move_the_request_off_localhost` |
| INV-3, INV-4 | `tests/test_registry.py::test_a_bad_health_field_loses_only_itself`, `::test_a_file_without_the_health_keys_loads_with_checking_off`, `::test_write_then_load_round_trips`, `::test_a_rescan_never_writes_a_user_field`, `::test_an_import_never_takes_a_start_command_or_start_at_login` |
| INV-5 to INV-8 | `tests/test_controller.py::test_only_a_running_project_with_its_check_on_is_asked`, `::test_only_the_derived_running_state_is_asked`, `::test_a_running_project_under_a_stopping_overlay_is_still_asked`, `::test_a_project_still_waiting_is_not_asked_again`, `::test_an_answer_for_an_old_port_or_page_is_not_shown`, `::test_an_answer_is_dropped_once_a_poll_says_the_project_stopped`, `::test_an_answer_is_hidden_under_an_overlay_and_shown_after_it`, `::test_no_answer_is_delivered_after_stop`, `::test_stop_is_bounded_when_a_health_check_never_returns`, `::test_the_process_exits_promptly_when_a_health_check_hangs`, `::test_a_defect_inside_ask_leaves_the_project_checkable` |
| INV-9 to INV-12 | `tests/test_projectrow.py::test_the_answer_is_the_port_cells_last_line`, `::test_the_widest_port_wording_with_an_answer_still_fits_one_lens_view`, `tests/test_mainwindow.py::test_the_menu_turns_the_health_check_on_and_off`, `::test_the_menu_changes_the_page_it_checks`, `tests/test_projectrow.py::test_a_hostile_page_reaches_the_detail_as_plain_text` |
| INV-13 | `tests/test_layering.py` |
| INV-14, INV-15 | `tests/test_health.py::test_a_tls_server_is_asked_again_over_tls`, `::test_an_ordinary_server_sees_one_plain_request`, `::test_a_400_from_an_http_server_stays_its_answer`, `::test_a_tls_server_that_stalled_once_is_not_taken_for_http`, `::test_only_a_reply_that_is_not_tls_shows_an_http_server`, `::test_a_server_that_stalls_the_handshake_is_cut_off`, `::test_the_unchecked_certificate_is_for_loopback_only`, `::test_over_tls_a_redirect_is_not_followed_and_no_cookie_is_kept` |
| INV-16 | `tests/test_controller.py::test_a_server_that_speaks_only_https_is_asked_over_https`, `::test_another_server_on_the_port_is_asked_again`, `::test_a_server_that_cannot_be_named_is_not_remembered`, `::test_a_server_that_gave_no_clear_answer_is_asked_again` |
| § 4.3 both fields are USER | `tests/test_registry.py::test_every_record_field_is_classified`, and `::test_a_bad_health_field_loses_only_itself`, which asserts `user_fields_refused == frozenset({key})`, a set only USER fields enter |
| § 4.2 the ten-second interval | `tests/test_controller.py::test_polling_arms_the_health_check_every_ten_seconds` |
| § 4.4 the wording | **nothing** — copy, reviewed by reading |

## 11. Cross-doc impact

- `docs/specs/LWSM-1007-registry-persistence.md` § 4.2: the key list points
  here for `health_check` and `health_path`.
- `docs/claude/module-map.md`: a `health.py` entry, and the two fields under
  the registry entry.
- `CHANGELOG.md`: one *Added* entry.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1034-health-check-loop-log.md`. That file is not published.
