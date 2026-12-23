<!-- ants-spec-format: 1 -->
# LWSM-1403 — Learn each project's usual start time and show it while starting

**Status:** accepted (2026-12-05).
**Kind:** implement.
**Source:** ROADMAP LWSM-1403 (user-decision-2026-10-08).
**Amends:** nothing. [LWSM-1038 § 9](LWSM-1038-confirmed-ports.md#9-out-of-scope) named this work as not yet queued; this is it.

Layman: once the app has watched a project start, a starting row says how long that
project usually takes, and it calls the start slow only once it runs well past
that time.

## 1. Goal

After this ships, `projects.json` stores a `usual_start_seconds` for each
project the app has started and seen come up. A starting row reads
`starting` and `12s of about 40s` instead of a bare counter. The row calls a start
slow only once it has run half again as long as usual, so a project that
always takes 40 seconds no longer reads `slow — 35s` on every start.
This is ADR-0004 § Slowness is not failure's third bullet: "Bind time is
learned, exactly as the port is."

## 2. Problem

1. **Every slow project looks wrong on every start.** `projectrow.state_text`
   switches to `starting (slow — Ns)` at `SLOW_START_SECONDS`, the same fixed
   threshold for every project (LWSM-1402). A project that always takes longer
   than that is labelled slow every time it starts, which is the "implying
   something is wrong" ADR-0004 warns against.
2. **Nothing is learned.** `ProjectController._starting_since` holds when each
   starting row began, and `_track_starting` drops the entry when the row stops
   starting. The time it took is never kept.

## 3. Scope decisions (agreed with the user)

- **Spec-first, and after 0.3.0**: the user, 2026-10-08. It adds a saved
  field, which `CLAUDE.md` § Review cadence rule 2 puts before the build.
- **Settled in ADR-0004** and cited rather than re-argued: the time is learned
  by observing the project, as `confirmed_port` is (LWSM-1038), and the
  label informs without ever reclassifying the row.
- **Decided by the author, not the user**, and recorded so they are not
  re-argued:
  - The field is classified DETECTED, beside `confirmed_port` (§ 4.1).
  - Only a start seen to go from `starting` to `running (managed)` is measured
    (§ 4.3). A start that failed, was stopped, or was adopted after a relaunch
    teaches nothing.
  - The stored value is the mean of the old value and the new measurement,
    rounded up (§ 4.3), so one unusually slow start moves it halfway.
  - A rescan that changes the project's launcher clears it (§ 4.4).
  - The row's wording in § 4.5. The user sees it, and it is cheap to change
    after the build; the handoff names it as theirs to adjust.

## 4. Design

### 4.1 The record

```python
# registry.py — ProjectRecord gains one field, classified DETECTED.
usual_start_seconds: int | None = None

USUAL_START_RANGE = (1, 3600)
```

`DETECTED_FIELDS` gains `"usual_start_seconds"`. DETECTED because the machine
observes it and the user never types it, which gives it LWSM-1038 § 4.1's
import behaviour unchanged: `merge_imported` clears it on an appended record
through `_detected_half_cleared`, so a profile never carries one machine's
timing to another. `export_profile` writes it as stored.

### 4.2 The file format

One optional key per project object, written after `confirmed_port`:

```json
{"path": "/srv/project-e", "name": "Project E", "port": null,
 "confirmed_port": 5002, "usual_start_seconds": 41, "port_override": null}
```

`schema_version` stays `1`, under LWSM-1007 § 4.2's compatibility rule: the key is
optional, and a file without it loads as before. An older build keeps it through
`ProjectRecord.unknown` (LWSM-1218).

| Key | Type | Default when absent | Refused when |
|---|---|---|---|
| `usual_start_seconds` | int or `null` | `null` | not an int (a `bool` is not one), or outside `USUAL_START_RANGE` |

A refusal takes the default and reports one reason, under LWSM-1007 § 4.2's
rule. The field is detected, so it never adds to `LoadResult.user_fields_refused`
and never blocks a profile export.

### 4.3 Measuring a start

`ProjectController._track_starting` already drops a row's `_starting_since`
entry when the row stops reading `starting`. It runs from each poll, after
`_settle_overlay`, and from `_set_overlay` and `_clear_overlay`. Only the
poll's call measures, and only when the row's status from that poll is
`RUNNING`. That is
ADR-0004's `running (managed)`, which a server in our own process group reads,
and so does one in the project's own systemd unit.
A server that only looks like the project reads `running (foreign)` and is not
measured: its start was not this one.

The measurement is `now - _starting_since[path]`, from the controller's own
`_clock`, rounded to whole seconds and raised to at least 1. It is accurate to
within one poll, since the poll is where the change is seen. A measurement
above `USUAL_START_RANGE`'s top is not recorded.

The new value is the measurement when the record has none, and otherwise
`(old + measured + 1) // 2`. A value equal to the stored one changes nothing.
A different one replaces the record (`replace(record, usual_start_seconds=…)`).

A row leaving `starting` for any other status changes nothing. Only an entry
set while the row carried this app's own `starting` overlay is measured: a
Start, through our child or the project's unit, or a Restart through our child,
which stops and then starts. A Restart through the unit is not measured: systemd
stops the old server itself, so the time would hold that stop too. A server
`supervisor.adopt()` took back at launch can read `starting` on the first poll,
and its entry then dates from that poll, not from its start.

When a poll replaced any record, the window saves through the path
LWSM-1038 § 4.3 built for `confirmed_port`: one controller signal, answered by
the window's single writer, which saves only where the records differ from
the last load. Whether that signal keeps its name or is renamed to cover both
fields is the implementer's call. A failed save is logged by the writer's
existing warning, and the value stays in memory for this session.

### 4.4 When it is cleared

| Event | `usual_start_seconds` |
|---|---|
| A rescan leaves `argv` and `unit` unchanged | kept |
| A rescan changes `argv` or `unit` | cleared |
| A rescan finds a new project | `None` |
| An import adds a record | `None` (`_detected_half_cleared`) |
| An import changes an existing record | kept (detected fields are never imported) |
| A start fails, is stopped, or no poll sees it | kept |
| The user changes the start command | cleared |
| The command, `argv` or `unit` changes while a start is at work | as above, and that start teaches nothing |

`_detected_half_applied` adds the field to `_NOT_COPIED` and sets it by the
first two rows, comparing the `argv` and `unit` it finally applies: a scan that
could not ask systemd keeps a unit project's stored launch fields, so it keeps
the time. A changed launcher is a different start, so the old time no
longer describes it.

The window's rebase after a rescan or import (`_with_current_confirmation`)
takes `usual_start_seconds` from the current record while `argv` and `unit`
are unchanged, whatever its port check decides for `confirmed_port`. Otherwise a time
learned while the merge runs is overwritten by the merge's stale copy.

### 4.5 The row

`controller.RowView` gains `usual_start_seconds: int | None`, copied from the
record.

`projectrow`'s slow threshold for a row becomes
`max(SLOW_START_SECONDS, usual + usual // 2)` when `usual_start_seconds` is
set, and `SLOW_START_SECONDS` otherwise.

`state_text` for a starting row, first match wins, each string translated
and its numbers put in by `str.replace` as today. The row shows the state word
in the state column and the counter after the port, in the room kept for the
CPU and memory figure, so that a start moves no button (LWSM-1643). A counter
too long for that room shows its seconds alone; the port cell's tooltip has the
full text.

| Condition | Full text | Counter |
|---|---|---|
| at or past the row's slow threshold | `starting (slow — 75s)` | `slow — 75s` |
| `usual_start_seconds` set | `starting (12s of about 40s)` | `12s of about 40s` |
| otherwise | `starting (12s)` | `12s` |

`state_spoken`, which changes once rather than every second:

| Condition | Spoken |
|---|---|
| at or past the row's slow threshold | `starting (slow)` (unchanged) |
| `usual_start_seconds` set | `starting, usually about 40 seconds` |
| otherwise | the state word (unchanged) |

## 5. Invariants

- **INV-1** — `usual_start_seconds` round-trips through save and load. A
  refused value loads as `None` with exactly one reason and leaves
  `user_fields_refused` empty.
  *Test:* `tests/test_registry.py`, the round-trip test extended with the
  field, plus one case each for `"40"`, `true`, `0` and `3601`.
  *Breaks when:* the loader accepts a `bool` as an int, or records the refusal
  as a user-field refusal and so blocks a profile export (LWSM-1215).

- **INV-2** — A rescan keeps `usual_start_seconds` while `argv` and `unit` are
  unchanged, and clears it when either changes.
  *Test:* `tests/test_registry.py`, three merge cases with the existing fake
  scan: same launcher; a new `argv`; a new `unit`; and a scan that could not
  ask systemd. `tests/test_mainwindow.py`: a time learned while a rescan merges
  survives the rebase, including one that changes the port.
  *Breaks when:* the field is left to `_detected_half_applied`'s generic copy,
  which raises because the scan has no such attribute, or is kept
  unconditionally, or the window's rebase leaves it out.

- **INV-3** — An imported new record arrives with no `usual_start_seconds`.
  *Test:* `tests/test_registry.py`, `merge_imported` with a profile record
  carrying the field.
  *Breaks when:* the field is classified USER, or left out of
  `DETECTED_FIELDS`.

- **INV-4** — A start of ours that reaches `running` records its time: the
  measurement when none was stored, then `(old + measured + 1) // 2`.
  *Test:* `tests/test_controller.py`, a fake clock and supervisor: a first
  start measured at 40 s stores 40; a second at 61 s stores 51.
  *Breaks when:* the controller stores only the latest measurement (the second
  case reads 61), or measures from the poll's own time rather than
  `_starting_since`.

- **INV-5** — Nothing else records a time: a start that ends `failed`, a row
  that ends `running (foreign)`, a server adopted at launch that reads
  `starting` and then `running`, a Restart through the unit, and a measurement
  above `USUAL_START_RANGE` each leave the field unchanged.
  *Test:* `tests/test_controller.py`, five cases from a record with
  `usual_start_seconds=40`.
  *Breaks when:* the drop in `_track_starting` records on every exit from
  `starting`, or on any of `RUNNING_STATES`. The foreign case isolates the
  second: it is in `RUNNING_STATES` and is not `RUNNING`.

- **INV-6** — The window saves once per change of `usual_start_seconds` and
  not on a poll that changed nothing.
  *Test:* `tests/test_mainwindow.py`, an injected save counted across a start
  that comes up and two further polls.
  *Breaks when:* the window never hears of the change, which leaves the time in
  memory only.

- **INV-7** — A starting row's text and spoken form follow § 4.5's tables,
  with the slow threshold moved by the usual time.
  *Test:* `tests/test_projectrow.py`, `state_text` and `state_spoken` for a
  row with `usual_start_seconds=40` at 12 s, 45 s and 60 s, and for one with
  `usual_start_seconds=10` at 20 s.
  *Breaks when:* the threshold ignores the usual time (45 s reads slow), or
  drops the floor (the 10 s project reads slow at 15 s, sooner than a project
  with no history).

- **INV-8** — The widest new wording still fits one lens view.
  *Test:* `tests/test_projectrow.py`, beside
  `test_the_widest_port_wording_still_fits_one_lens_view`: the row
  at 3599 s of about 3600 s.
  *Breaks when:* the row grows for the counter, which is to take the shorter
  wording instead.

## 6. Failure modes

- **The save fails.** Logged by the window's writer; the time stays in memory
  and is learned again next session.
- **An older build loads the file.** It keeps the key through
  `ProjectRecord.unknown` and writes it back unchanged (LWSM-1218).
- **A loaded machine slows the poll.** The measurement is late by the delay;
  the mean halves the effect of one such start.
- **A start through systemd.** Measured the same way, where its server reads
  `running (managed)`.

## 7. Tests

- INV-1, INV-2, INV-3: `tests/test_registry.py`; INV-2's rebase case in
  `tests/test_mainwindow.py`.
- INV-4, INV-5: `tests/test_controller.py`.
- INV-6: `tests/test_mainwindow.py`.
- INV-7, INV-8: `tests/test_projectrow.py`.

§ 10 names each test.

## 8. Alternatives considered (and rejected)

- **Keep only the latest time.** One cold start after a reboot would then set
  the next start's promise. The mean costs nothing more on disk.
- **The median of the last few starts.** Steadier, but stores a list per
  project, a larger on-disk shape for a number shown as "about".
- **Keep it in the state directory, beside `started.json`.** It is an
  observation like `confirmed_port`, and ADR-0004 says it is learned "exactly
  as the port is". One place for both keeps import, export and rescan rules in
  one table.
- **Measure from the click rather than from `_starting_since`.** The counter
  the user sees starts at `_starting_since`, so the promise is measured on the
  same clock as the number beside it.

## 9. Out of scope

- Showing the usual time anywhere but a starting row, such as a tooltip on a
  stopped row — not queued.
- An action to forget a learned time — not queued. A launcher change clears it.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1 | `tests/test_registry.py`, the round-trip test and `test_a_bad_usual_start_time_loads_as_none` |
| INV-2 | `tests/test_registry.py::test_a_rescan_keeps_the_usual_start_time_until_the_launcher_changes`, `tests/test_mainwindow.py::test_a_start_time_learned_during_a_rescan_survives_it` |
| INV-3 | `tests/test_registry.py::test_an_imported_project_arrives_with_no_usual_start_time` |
| INV-4 | `tests/test_controller.py::test_a_start_of_ours_teaches_its_usual_time` |
| INV-5 | `tests/test_controller.py::test_only_a_start_of_ours_that_comes_up_is_measured` |
| INV-6 | `tests/test_mainwindow.py::test_the_window_saves_a_learned_start_time_once` |
| INV-7 | `tests/test_projectrow.py::test_a_starting_row_says_its_usual_time` |
| INV-8 | `tests/test_projectrow.py::test_the_widest_starting_wording_still_fits_one_lens_view` |
| § 4.5 the wording itself | **nothing mechanical** — copy, read by the user once built |

## 11. Cross-doc impact

- `docs/decisions/0004-*.md` § Slowness is not failure: "Not built yet:
  LWSM-1403 holds it" becomes a pointer to this spec.
- `docs/specs/LWSM-1007-registry-persistence.md` § 4.2: a pointer to § 4.2
  here for the new key.
- `docs/specs/LWSM-1038-confirmed-ports.md` § 9: its third bullet names this
  item.
- `docs/claude/module-map.md`: the registry and controller entries name the
  field.
- `CHANGELOG.md`: one *Added* entry.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1403-usual-start-time-loop-log.md`. That file is not published.

## 13. Resource cost

One integer per record and no new system call: the measurement reads
`_starting_since` and the poll's own statuses. A save happens
only when a learned time changes, at most once per start.
