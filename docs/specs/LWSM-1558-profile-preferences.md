<!-- ants-spec-format: 1 -->
# LWSM-1558 — Carry preferences and scan folders in the profile

**Status:** accepted (2026-12-07).
**Kind:** implement.
**Source:** ROADMAP LWSM-1558 (user-decision-2026-11-15; design choices 2026-12-07).
**Layman:** *Export profile* also saves your preferences and the folders the app looks in, and *Import profile* offers to load them back on a new PC.

## 1. Goal

After this ships, a profile written by *File > Export profile…* holds three
things: the project list it holds today, the user's portable preferences, and
the scan folders. *Import profile…* merges the projects as today, adds the
scan folders it does not already have, and asks one yes/no question before it
applies the preferences. A profile written by 0.7.0 still imports, and a
0.8.0 profile still imports into 0.7.0 as projects only.

## 2. Problem

1. **A profile carries projects only.** `registry.export_profile` writes
   `registry._encoded(path, records)`: `schema_version` and `projects`. A
   reinstall loses the theme, text size, refresh interval, log cap, error
   words, single-key shortcuts and update-check switch, all held in
   `settings.json` (`settings._payload`).
2. **Scan folders are lost too.** They live in their own file,
   `scanroots.scan_roots_path`, which nothing exports. On a new PC the first
   rescan asks for a folder again (`__main__`'s first-run branch, which calls
   `save_scan_roots`).

## 3. Scope decisions (agreed with the user)

- **One file: extend the profile rather than add a second export** (proposed
  in drafting, accepted by the user 2026-12-07 with the questions below). The
  roadmap's "one file" is the profile the File menu already writes.
- **Import asks before applying preferences** (user, 2026-12-07). One yes/no
  question, asked only when the file holds preferences.
- **The profile carries the scan folders** (user, 2026-12-07).
- **Scan folders are added without a question** (drafting, not the user):
  adding a folder changes only where the next Rescan looks, nothing is scanned
  or started by the import, and the user chose that the profile carries them.
- **Preferences are portable ones only** (drafting): window geometry,
  `maximized`, `update_skip`, the Update window's size and
  `tray_notice_shown` describe this machine's display or this install's
  history, so they are never exported.

## 4. Design

### 4.1 The file

The profile stays the registry's format (LWSM-1148) with three optional
top-level keys. `schema_version` stays 1: every key is additive, and
`registry.load_projects` already keeps an unknown top-level key in
`LoadResult.unknown` rather than refusing the file, so 0.7.0 reads a 0.8.0
profile as projects only.

```json
{
  "schema_version": 1,
  "projects": [ ... as today ... ],
  "preferences": {
    "theme": "midnight",
    "text_scale": 125,
    "poll_interval_ms": 1000,
    "log_max_mib": 5,
    "single_key_shortcuts": true,
    "error_markers": ["Traceback", "ERROR"],
    "update_check": true,
    "language": "pt_BR"
  },
  "scan_roots": ["/home/user/Projects", "/srv/sites"]
}
```

- `preferences`: exactly the keys in `PORTABLE_KEYS` (§ 4.2), with the names,
  types and ranges `settings.json` uses. Export writes all of them,
  but leaves `language` out while the app follows the system: 0.8.0 refuses
  `preferences` that hold a key it does not know. Import then leaves the current
  choice.
- `scan_roots`: absolute directory paths as strings, in the order
  `MainWindow.scan_roots()` returns them.
- `imported_theme`, not shown above: the theme `preferences` names, when that
  is one the user imported (LWSM-1630 § 4.13).
- Any key may be absent: a 0.7.0 profile has none, and import then does
  what it does today.

### 4.2 Reading preferences: one validator, two documents

`settings.load`'s per-field reads move into a function both documents use:

```python
# src/lwsm/settings.py
PORTABLE_KEYS: tuple[str, ...] = (
    "theme",
    "text_scale",
    "poll_interval_ms",
    "log_max_mib",
    "single_key_shortcuts",
    "error_markers",
    "update_check",
    "language",
)


def read_fields(
    document: Mapping[str, object],
    keys: Iterable[str],
    base: Settings,
    *,
    say_fallback: bool = True,
) -> tuple[Settings, list[str]]:
    """`base` with each of `keys` present in `document` read as `load` reads
    it; the reasons for every value refused. `say_fallback=False` leaves off
    what a refused value falls back to ("; using the default")."""


def portable_payload(settings: Settings) -> dict[str, object]:
    """`_payload` restricted to PORTABLE_KEYS, in its order, without `language`
    when none was chosen."""
```

`load` calls `read_fields` with every known key, so `settings.json` keeps
today's behaviour. `read_fields` includes the `TEXT_SIZE_STEPS` check that
`load` runs after its field loop. A key absent from `document` leaves `base`'s value.

### 4.3 The profile's extra half

A new core module, `src/lwsm/profile.py` (QtCore at most, per
`coding-overrides.md` § O1):

```python
@dataclass(frozen=True)
class ProfileExtras:
    preferences: Mapping[str, object] | None  # validated values, PORTABLE_KEYS only
    scan_roots: tuple[Path, ...] | None
    reasons: tuple[str, ...]  # empty when all read cleanly
    theme: ThemeFile | None = None  # LWSM-1630 § 4.13


def extras_payload(
    settings: Settings, roots: Sequence[Path], theme: ThemeFile | None = None
) -> tuple[tuple[str, str], ...]:
    """The keys as (key, JSON text) pairs, the shape `_encoded`'s `unknown` takes."""


def read_extras(unknown: tuple[tuple[str, str], ...]) -> ProfileExtras:
    """The three keys from a profile's `LoadResult.unknown`; other keys ignored."""
```

`read_extras` refuses, with a reason each:

- `preferences` that is not an object, holds a key outside `PORTABLE_KEYS`,
  or holds a value `read_fields` refuses;
- `scan_roots` that is not a list of strings, holds more than
  `MAX_PROFILE_SCAN_ROOTS = 64` entries, or holds a path that is not
  absolute;
- `imported_theme` that `themefile.parse_theme` refuses.

A folder that is absolute but missing on this machine is not a refusal: it is
§ 4.5's skip.

`preferences` holds only the keys the file gives a non-null value; a `null`
reads as absent, as it does in `settings.json`.

A refusal's reason names the value and not a fallback: the import uses
nothing, so `read_extras` calls `read_fields` with `say_fallback=False`.

### 4.4 Export

`registry.export_profile` gains `extras: tuple[tuple[str, str], ...] = ()`,
passed to `_encoded` as its `unknown`. `MainWindow._export_profile` builds it
through a new seam, `profile_extras: Callable[[], tuple[tuple[str, str], ...]]`,
which `__main__` supplies from the live values Preferences is seeded from
(`controller.poll_interval_ms`, `supervisor.max_log_bytes`,
`window.single_key_shortcuts()`, `window.error_markers()`, the session's
`update_check`, the window's stored theme id (`follow-system` stays
`follow-system`, not the palette it resolves to here) and text scale through
two new public getters, `window.scan_roots()`).
Live values, not a re-read of `settings.json`, for `open_settings`' reason: a
save refused by one bad field leaves the applied values in memory only.
Export refuses, naming the count, when the session has more than
`MAX_PROFILE_SCAN_ROOTS` scan folders, so it never writes a profile its own
import refuses.

### 4.5 Import

`MainWindow._import_profile`, in this order:

1. `registry.load_projects` as today; any reason refuses the whole import, as
   today.
2. `profile.read_extras(loaded.unknown)`; any reason refuses the whole import
   the same way, before anything is written or asked.
3. If `preferences` is present, ask (`QMessageBox`, Yes and No, Escape is
   No): *"This profile also holds preferences: theme, text size, language,
   refresh interval, log size, error words, shortcuts and update checks. Use
   them instead of yours?"* The answer is held for step 5. When the profile brings a
   theme of its own, the same question is asked in `QuestionDialog`, which names
   the theme and warns about it (LWSM-1630 § 4.13).
4. The project merge, unchanged (`ImportTask`, `merge_imported`). The same
   worker looks at the scan folders, current and new
   (`profile.folders_on_disk`), and waits `FOLDER_SECONDS` for them: a disk
   that is asleep takes some ten seconds to answer (LWSM-1638).
5. In `_on_import_done`, only after `_apply_merge` returned without raising
   and the project list's save was not refused, and only when the file held
   `preferences` or `scan_roots`: hand the extras and the answer to a new seam,
   `apply_profile_extras`, with what step 4 found of the folders, and add the
   text it returns to the status message. `_write_records` catches a refused
   save and returns only a message, so it must also tell its caller the save
   was refused. A merge that needed no write counts as applied.

`__main__` supplies the seam. It shares one function with `open_settings`,
`apply_preferences(values, roots)`, which holds today's "apply, then save,
one message" body for the preferences and the scan folders, so an import and
Preferences' OK cannot apply or save differently. `values` is `None` when the
answer was No or the file held no preferences. The start-at-login write stays
in `open_settings`, outside the shared function, because a profile never
carries it (§ 9):

- **The profile's own theme**, when the answer was Yes: stored first, because
  `preferences` names it. If it cannot be stored, `theme` is left out of what is
  applied and the message says so (LWSM-1630 § 4.13).
- **Preferences**, when the answer was Yes: applied live exactly as
  Preferences applies them, plus `window.set_theme(…, save=False)` and
  `window.set_text_scale(…, remember=False)`, so neither saves on its own,
  then saved through one `save_field` call. Only the keys `preferences`
  holds change; every other setting stays as it is. `update_check` applies
  only to an AppImage, the one install Preferences offers it to (LWSM-1548).
  What is saved is what applied: a theme id with no palette here is saved as
  the default the window shows, and a text size the desktop cannot apply is
  not saved. The message names each.
- **Scan folders**: the union, the current folders (`window.scan_roots()`, the
  list Preferences is seeded from) first in their order, then
  each new folder that is a directory on this machine and whose
  `scanroots.scan_root_problem` is None, in file order; a duplicate is
  compared by resolved path. A folder that is missing or has a problem is
  skipped and named in the message, once however it is spelled. One that did not
  answer in time is named apart, since it may be there. The union
  stops at `MAX_PROFILE_SCAN_ROOTS` folders, so the next export is not
  refused; a usable folder past it is named as not added. Saved through
  `save_scan_roots`. Nothing is rescanned.

The message adds, after the merge summary: *"Preferences loaded."* or
*"Preferences not changed."* (only when the file held them), and *"Added N
scan folders"* with the skipped ones named, when any were new.

## 5. Invariants

- **INV-1** — Export writes `preferences` with exactly `PORTABLE_KEYS`, less
  an unchosen `language`, and `scan_roots` with the session's folders, and never a geometry, `maximized`,
  `update_skip`, Update-window or `tray_notice_shown` key.
  *Test:* `tests/test_profile.py`, export a session whose settings hold every
  key, read the file back as JSON.
  *Breaks when:* `extras_payload` serialises `_payload` whole.

- **INV-2** — A 0.7.0-shaped profile (no `preferences`, no `scan_roots`)
  imports exactly as it does today: no question asked, no setting and no scan
  folder changed.
  *Test:* `tests/test_mainwindow.py`, import a fixture written without the two
  keys with a question seam that fails the test if called; the
  `apply_profile_extras` seam records no call.
  *Breaks when:* step 3 asks whenever the profile loads, rather than when
  `preferences` is present.

- **INV-3** — A 0.8.0 profile loads in the 0.7.0 loader as projects only: the
  two keys arrive in `LoadResult.unknown` and `LoadResult.reasons` is empty.
  *Test:* `tests/test_registry.py`, `load_projects` on an exported 0.8.0
  fixture.
  *Breaks when:* `schema_version` is bumped, or a key is written in a shape
  `encode_each` cannot keep.

- **INV-4** — A profile whose `preferences` or `scan_roots` is refused
  imports nothing: no project merged, no setting, no folder, and the status
  line names the reason.
  *Test:* `tests/test_mainwindow.py`, one fixture per refusal in § 4.3 (a
  `text_scale` of 130, a `geometry` key, a relative folder), each with valid
  projects; the merge seam records no start.
  *Breaks when:* step 2 runs after the merge, or refuses only the extras.

- **INV-5** — Preferences change only on Yes: answering No (or Escape) leaves
  every setting as it was, while the projects and new scan folders still
  import.
  *Test:* `tests/test_mainwindow.py`, the same profile imported twice with the
  question seam answering No then Yes; the apply seam's `bool` is False then
  True, and `tests/test_main.py` checks `apply_preferences` receives
  `values=None` for False.
  *Breaks when:* the answer is not passed through, or the seam applies
  preferences regardless of it.

- **INV-6** — Preferences read from a profile pass the same checks as
  `settings.json`: a value `settings.load` refuses, the profile refuses.
  *Test:* `tests/test_settings.py`, parametrised over every `PORTABLE_KEYS`
  entry with the refused values the existing `load` tests use, through both
  `load` and `read_extras`; the refusal sets match.
  *Breaks when:* `read_extras` validates with its own copy of the rules.

- **INV-7** — Imported scan folders are added, never replace: every current
  folder stays, in its order, and a folder already present (by resolved path),
  missing on this machine, or with a `scan_root_problem` is not added.
  *Test:* `tests/test_profile.py`, the union function with a current list, a
  profile list holding a duplicate spelling, a missing folder and two new ones.
  *Breaks when:* the union replaces the list, or compares unresolved strings.

- **INV-8** — Nothing from the extras is applied unless the project merge was
  applied: a merge that fails, is abandoned, or whose save of the project list
  is refused applies no preference and adds no folder.
  *Test:* `tests/test_mainwindow.py`, `_on_import_failed`, an `_apply_merge`
  that raises, and a project-list save that raises `RegistryError`; the apply
  seam records no call.
  *Breaks when:* extras are applied in step 3, before `_apply_merge`, or
  after a refused save.

- **INV-9** — Importing never trusts a project and never starts one: the
  trust store is untouched by an import, as today (`NEVER_IMPORTED_FIELDS`).
  *Test:* `tests/test_main.py`, the real `apply_profile_extras` that
  `__main__` builds, given preferences and folders, with a recording
  `Supervisor` and `TrustStore`; neither records a start or a write.
  *Breaks when:* the apply seam reaches `TrustStore` or `Supervisor.start`.

- **INV-10** — The union of scan folders an import saves holds at most
  `MAX_PROFILE_SCAN_ROOTS`, so an import never leaves a session whose next
  export refuses; the folders left out come back for the message to name.
  *Test:* `tests/test_profile.py`, `merged_scan_roots` with two places left
  and five new folders: two added, three in `over_limit`, and
  `extras_payload` takes the result.
  *Breaks when:* only the file's list is capped, not the union.

## 6. Failure modes

- **The settings file refuses the save** (a bad field in `settings.json`):
  the preferences are applied for this session and the message says they could
  not be saved, as Preferences' OK does today (`save_field`'s gate).
- **The scan-roots save fails**: the folders apply for this session; the same
  one message names it.
- **A newer app's profile** with a key this build does not know inside
  `preferences`: refused by INV-4, because applying a subset could leave a
  combination the newer app never wrote. Projects-only import of such a file
  is not offered; the reason names the key.
- **A hand-edited profile** with a huge `scan_roots`: refused past 64 entries.
- **The window closes during the question**: the import is abandoned before
  the merge starts; nothing is written.
- **A rescan begins while the question is open**: the import is refused with
  a reason; nothing is written.
- **The project list's save is refused**: no preference or folder is applied
  (INV-8), and the message says so.

## 7. Tests

INV-1 to INV-10 each name their test on the invariant, and § 10 lists them. New file: `tests/test_profile.py`
(core, no QtWidgets). Each test is seen red against the pre-change tree
before the code that passes it lands; INV-3 is the exception, a conformance
test that the existing loader already passes, and it is said so in its
docstring.

## 8. Alternatives considered (and rejected)

- **A second file, *Export settings…***: two files to keep together on a
  move, and two menu pairs. Lost to the user's one-file goal.
- **Bump `schema_version` to 2**: 0.7.0 would refuse every new profile
  (`RegistryNewer`), losing the projects-only fallback for nothing; the keys
  are additive.
- **Copy `settings.json` whole into the profile**: carries geometry and
  install state to a different screen and install.
- **Apply preferences without asking**: the user chose to be asked.
- **Validate the profile's preferences with a copy of the rules**: two copies
  drift; § 4.2 shares one.

## 9. Out of scope

- Trust confirmations, custom actions, start-at-login and the learned start
  times: never carried, as today (`NEVER_IMPORTED_FIELDS`,
  `_detected_half_cleared`).
- Renaming the menu entries from *profile* to *settings*: deferred; not yet
  queued.
- Translating the reasons `read_extras` gives: tracked by LWSM-1478.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1 | `tests/test_profile.py` (export keys) |
| INV-2 | `tests/test_mainwindow.py` (0.7.0 fixture) |
| INV-3 | `tests/test_registry.py` (old loader reads new profile) |
| INV-4 | `tests/test_mainwindow.py` (refusal fixtures) |
| INV-5 | `tests/test_mainwindow.py`, `tests/test_main.py` |
| INV-6 | `tests/test_settings.py` (parametrised refusal parity) |
| INV-7 | `tests/test_profile.py` (union) |
| INV-8 | `tests/test_mainwindow.py` (failed merge, refused save) |
| INV-9 | `tests/test_main.py` (recording `Supervisor` and `TrustStore`) |
| INV-10 | `tests/test_profile.py` (union stops at the limit) |
| Export refuses past `MAX_PROFILE_SCAN_ROOTS` | `tests/test_profile.py` (`test_an_export_refuses_more_folders_than_its_own_import_takes`); no invariant names it |
| `profile.py` imports no QtWidgets | `tests/test_layering.py` |
| The question's wording and the message wording | **nothing** — a judgement on plain language |

## 11. Cross-doc impact

- `docs/design.md` § Persistence: the profile's two keys.
- `docs/claude/module-map.md`: `profile.py`.
- `README.md`: wherever it describes Export / Import profile.
- `CHANGELOG.md` `[Unreleased]`: one entry.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1558-profile-preferences-loop-log.md`. That file is not published.
