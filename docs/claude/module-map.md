# Module map

Moved word for word out of `CLAUDE.md` on 2026-10-01, to keep the
always-loaded instructions under Claude Code's size limit.
`CLAUDE.md` § Module map points here and still holds the rules.

The modules below are the list; P03 and P05 each add to it, so no
count is written here (`documentation-overrides.md § DOC1`).

**`tests/test_layering.py` enforces the layering rule by parsing the AST, not
by grepping for the string** — every core module *documents* the rule in its
docstring, so a substring search reports all of them as violations. (Moved
from `CLAUDE.md` § Module map on 2026-10-15.)

- **`src/lwsm/__init__.py`** — the package docstring stating that
  rule, and `__version__`.
- **`src/lwsm/__main__.py`** — `main()`, plus the thin **`run()`**
  the `lwsm` console script and `python -m lwsm` actually name.
  `run()` is `main()` followed by
  `exit_without_waiting_for_abandoned_pools`, and the split is
  load-bearing: that call is an `os._exit` when a probe was
  abandoned, and while it sat inside `main()` **one abandoned probe
  ended the pytest run at 40 % of the suite with exit code 0** and
  a report that read as green (LWSM-1100). Anything that ends the
  process belongs behind `run()`, never in `main()`, which tests
  call in-process. In a frozen build, the AppImage, `run()` first puts
  back the launch `LD_LIBRARY_PATH`, and `main()` drops the bundle's Qt,
  AppImage and `_PYI_*` variables once the `QApplication` exists, so no
  program the app starts inherits them (LWSM-1021). An `argparse` parser, so
  `--version` and `--help` work and an unrecognised option exits
  2 rather than being ignored. Prints where it is logging to, and
  starts anyway — with a warning on stderr — when the log
  directory cannot be used. Since P02 it also opens the window,
  via **`build_window()`** — a deliberate seam: `main()` ends in a
  blocking `app.exec()`, so anything inside it is unreachable from
  an in-process test. `QApplication` is imported and constructed
  *inside* `main`, after `argparse`, so `--version` needs no
  display. `build_window` reads the settings before anything else and puts the
  app in their language through the `Translations` that `main` gives it
  (LWSM-1554), because a damaged project list asks a question before there is a
  window. A test that gives none stays in English.
  Since LWSM-1065 `main` also claims **`claim_single_instance`**'s socket in
  `$XDG_RUNTIME_DIR`, before logging: a second launch wakes the running copy
  and exits 0 without ever opening `app.log`. It sends its xdg-activation
  token, which the running copy checks with `activation_token` and keeps in
  `XDG_ACTIVATION_TOKEN` only while its window activates (LWSM-1521); its own
  launch token is dropped right after the first show. A second
  launch heard before the window exists is kept, and the latest one's token is
  acted on once the window is shown. A
  socket nobody answers on
  is a crashed copy's leftover and is replaced. **It sets no socket
  options** — with any set, Qt renames the socket into place and silently
  replaces a live copy's instead of failing (measured). On quit, `main`
  releases the socket before `controller.stop()` and closing the supervisor,
  which wait for every stop in flight (LWSM-1447). A relaunch can therefore run beside the quitting
  copy's last stops, and both write `app.log` meanwhile. `conftest.py` pins
  `XDG_RUNTIME_DIR`, or a test calling `main()` finds the developer's own
  open copy and returns early.
- **`src/lwsm/applog.py`** — the application log.
  `default_state_dir()`, `get_logger()`, `configure_logging()`,
  `configure_stderr_logging()` (the fallback the entry point uses
  when the file log is unavailable), and a
  `_NoFollowRotatingFileHandler` that writes only to a private
  regular file: `O_NOFOLLOW` 0600 inside a 0700 directory, and
  then an `fstat` requiring one link and our own ownership, so
  neither a symlink nor a **hard link** nor a **FIFO** planted at
  `app.log` can redirect or block the log. The last two were
  reproduced against the `O_NOFOLLOW`-only version on 2026-08-06.

Added at P02 (LWSM-1005), contract in
[`docs/specs/LWSM-1005-vertical-slice.md`](../specs/LWSM-1005-vertical-slice.md):

- **`src/lwsm/registry.py`** — core. `ProjectRecord`,
  `RegistryError`, `default_projects_path()`, `load_projects()`,
  and since LWSM-1007 also `LauncherKind`, `LoadResult`,
  `RegistryMissing`, `DETECTED_FIELDS`, `USER_FIELDS` and
  `save_projects()`; since LWSM-1385 `PortRule` and `PortFinding`,
  which records now store as `port_from` and `port_conflicts`. A unit's port
  has its source worded by `unit_source` and stored in English; `said_source`
  reads that back for a translation (LWSM-1650). Two detected
  fields are observations rather than scan results, so `_detected_half_applied`
  sets them by rule: `confirmed_port` (LWSM-1038), kept while `port` is, and
  `usual_start_seconds` (LWSM-1403), kept while `argv` and `unit` are. Returns a **`LoadResult`**, not a tuple: the file
  being unusable raises, one bad *record* never does, and
  `rows_refused` is carried **separately from `reasons`** because a
  field refusal keeps the row and only a row refusal may stop a
  write. A bad **port** loses the field, not the row. **Port ranges
  differ by field** — declared
  `port` is 1–65535 (a project may legitimately declare 80),
  `port_override` is ADR-0005's 1024–65535. Type checks use
  `type(v) is int`, because `isinstance(True, int)` is `True` and
  the file is hand-editable.
  Since LWSM-1148 it also holds the profile pair — `export_profile`,
  `merge_imported` and `user_half_applied` — on one claim: **a profile IS a
  `projects.json`**, same `schema_version`, same writer, same parser. That is
  why the item needed no format, no second parser and no migration, and why it
  was built rather than specced. The two merges are **mirrors**: a rescan
  refreshes the detected half and preserves the user half, an import does the
  reverse, and both are driven by `DETECTED_FIELDS` / `USER_FIELDS` so
  LWSM-1007 INV-1 keeps each complete. **One exception: an import never
  takes `NEVER_IMPORTED_FIELDS`** — `actions`, `launcher_override`,
  `start_at_login`, the fields that run something (LWSM-1344, LWSM-1369), and
  `health_check` / `health_path`, which decide what request is sent (LWSM-1034),
  and `socket_path`, which decides who gets it (LWSM-1020) —
  on either branch of `merge_imported`, nor a profile's `unknown` keys
  (LWSM-1404); the rescan's use of
  `user_half_applied` does. **`user_half_applied` takes the
  user half whole except `unknown`** (LWSM-1218; its docstring says why),
  where `_detected_half_applied` qualifies `port`: a scan's `None` means
  *unknown*, a profile's `None` is a real value. Taking the rest whole rests
  entirely on the window refusing an import whose load reported ANY refusal.
  Change one and you must change the other.
  **`export_profile`'s gate is not `save_projects`' gate**: there the risk is
  destroying a recoverable registry, here it is saving a profile that looks
  known-good and silently lost the rows the load refused.
  **A save never overwrites a change made outside the app** (LWSM-1434):
  `LoadResult.on_disk` is the digest of the bytes last read or written, and
  `save_projects` copies a file that no longer matches to
  `projects.json.edited-<time>` and returns that path for the window to show.
  `load_after_save` re-encodes the saved records to carry the digest forward,
  because `raw` is emptied after the first save. It also carries each refused
  user field until the user sets it again (`refused_values`, LWSM-1638), but for `added`, which only the app sets. A first-run load counts as "absent", so
  a file written by hand before the first save is set aside too, and
  `RegistryNotDurable.set_aside` carries the path when the exception replaces
  the return (LWSM-1495).
- **`src/lwsm/message.py`** — core, `QtCore` only (LWSM-1478). `Message`, a `str`
  holding a core sentence's English and the template and values it was built
  from, so the log and any caller matching on it read English and `shown()`
  translates it when it is drawn. Its docstring lists what loses the
  translation. A core module whose sentences reach the window imports
  `QT_TRANSLATE_NOOP` from `QtCore` to mark them, and that is all most of
  them use Qt for. `counted` marks one that says a number of
  anything, and the `Message` keeps the number, so `shown()` can take a plural
  form (LWSM-1554). A limit that never changes is marked too (LWSM-1651).
  **`Worded`** does the same for a sentence of the window's own: it holds the
  function that words it, and `shown()` calls that again. `together` runs such
  sentences on. Text that stays on screen is always one of the two, never a
  translated `str` (LWSM-1652); `tests/test_translatable.py` reads the source
  for one.
  `filled` and `shown` put direction marks round each value, and `isolated` or
  `left_to_right` round one drawn alone, only while the language on screen reads
  right to left (LWSM-1551); a `Message`'s own text never holds one. **Clean or
  escape a value before it is filled in**, or the cleaner takes the marks for a
  stranger's.
- **`src/lwsm/language.py`** — core, `QtCore` only (LWSM-1554). Which languages
  the app can show and which one it does: `available` lists the `.qm` files in
  `TRANSLATIONS_DIR`, `best_match` answers for the system's languages, and
  `Translations.apply` installs the app's translation and Qt's own and sets the
  default `QLocale`, which every number shown follows, and tells `message.py`
  whether the language reads right to left. It always sends
  `LanguageChange`, because Qt sends none when only the number format changed,
  and that event is what every open window redraws itself on. The entry point's
  `_speak` calls it, and sets the layout direction, which needs `QtGui`. A
  modal dialog of the window's own is not worded again, so a language that a
  profile's import brings waits until none is open (`speak_language` in
  `build_window`, LWSM-1652).
  `scripts/translations.sh` refreshes the `.ts` files and builds the `.qm` ones;
  none is committed, and with none the app is in English.
- **`src/lwsm/health.py`** — core, no Qt at all (LWSM-1034). `ask` and
  `ask_socket` (LWSM-1020), the one place the app makes a request to a
  project: an HTTP `GET` to `localhost:<port>` or to a unix socket,
  through `http.client`, which follows no redirect, reporting the status code
  or None. **A server that speaks only https is asked again over TLS**
  (LWSM-1632), its certificate unchecked and so on a loopback address only;
  `speaks_https` asks that question alone, for Open. The controller schedules
  `ask` every `HEALTH_INTERVAL_MS` on its own pool; the page is validated by
  `registry.health_path_ok` before it gets here.
- **`src/lwsm/ports.py`** — core. `PortProbe`,
  `PortSnapshot`, `ProbeError`, and the `SupportsSnapshot`
  Protocol the controller accepts so test fakes are the contract.
  One `psutil.net_connections` call per snapshot. It names one process for a
  socket several share, so `_first_holder` looks above it for the master
  (LWSM-1655). A port several processes listen on with no master among them has
  no holder; `shared` names them all, and `ProjectController._our_ports` counts
  the port as ours only when each one is (LWSM-1694). `free_port` picks a
  port to suggest from a snapshot (LWSM-1037). **`snapshot(sockets)` also
  says who listens on those unix sockets** (LWSM-1020), matched by the file
  at the path and never by name. A path for which `socket_unread` is true is
  unknown, not free: no socket could be read, or its own folder did not answer.
  **`ProjectRecord.effective_port` is None while `socket_path` is set**; code
  that serves both reads `ProjectRecord.endpoint`, and a row's port readers
  need no case of their own.
- **`src/lwsm/sockdiag.py`** — core, no Qt at all. `unix_listeners()`, the
  kernel's list of listening unix sockets over netlink (LWSM-1020). It raises
  rather than return part of a list, which would read as a stopped server.
- **`src/lwsm/controller.py`** — core, `QtCore` only.
  `ProjectController`, `ProjectStatus`, `RowView`. **A Start of ours that
  a poll sees reach `running (managed)` teaches the record its
  `usual_start_seconds`** (LWSM-1403): `_track_starting` times only a row
  whose clock began under a timed `_set_overlay`, and `_learn_start_times`
  folds the measurement in; `confirmed_ports_changed` then fires for the
  window to save, as it does for a confirmed port. **A port passed at a
  start for a reason since gone** (an override taken back, a declared port
  changed) **is not learned** from the server still running on it:
  `_started_on` remembers it for the session (LWSM-1629, LWSM-1635). Since LWSM-1010
  it also drives the buttons: `start_project`, `stop_project`,
  `restart_project`, and the **optimistic overlay**. **The overlay
  settles on the state it was heading *for*** — `starting` on
  running, `stopping` on stopped — never on any derived state:
  `design.md § State management` contains both readings, and only
  this one makes "a slow start keeps the overlay" true, since a
  server that has not finished binding reads as *stopped*. **Snapshots and
  actions are counted** (LWSM-1635): `_evidence_from` is the first snapshot
  whose state can end a project's overlay, `_over_from` the first sent after
  its stop reported, which ends it whatever it shows. A new action sets both
  through `_set_overlay`, and a new kind of command that ends on a worker
  reports through `_command_is_over`. **The supervisor names a project by its
  resolved folder**, a record by the path it was given, so its `running()`, and
  what an upkeep pass reports, are read through `_running` and `_records_of`. Polls every
  1000 ms **on a `QThreadPool` worker** (design.md § State
  management requires it). **`QRunnable` is not a `QObject`**, so
  the task holds a composed `_SnapshotSignals(QObject)` — a
  `Signal` declared on a bare `QRunnable` has no `emit`.
  `stop()` waits for the pool, and every test fixture calls it. Every pool it
  waits on goes through **`_join_or_abandon`**, so a pool added later cannot
  miss a step. Each task's `run` is **`_emit_or_log`** around a `_report`
  method: nothing leaves `run`, and a signaller already destroyed is a debug
  line. Its bounded-wait
  escape is **`abandon_pool`**, public since LWSM-1139 because the window's
  rescan pool needs the identical two lines and a second copy that forgot the
  `setParent(None)` would look right and hang on exit. It also keeps the
  signallers until the pool is reaped, so none is freed on a worker thread
  (LWSM-1637). **Nothing in a tick
  asks the OS on the GUI thread** (LWSM-1401), **except `supervisor.owns_pid`**:
  `_managed_paths`, `_our_ports`, `_owns` and `_bound_off_localhost` call it
  there. It reads `/proc` and process groups; a comparable walk took about a
  millisecond (measured 2026-11-05). It stays there by decision (LWSM-1460):
  nothing has been seen to block, and moving it adds a third thread reading
  the supervisor. The reap, the log rotation
  (LWSM-1136) and the process-group walk run as **`_do_upkeep`** on their own
  one-thread pool. That pool sits outside the snapshot's in-flight guard,
  since a log cap that lapses when the socket table is slow is not a cap. Its
  slot starts the snapshot, so a released slot is known before the snapshot
  that reads it. **`_resolve_holders`** finds each holder's unit, ADR-0003's
  `systemctl` binding and ADR-0004's "looks like" answer (LWSM-1450) inside
  the snapshot task; `_classify` reads those answers and asks only `owns_pid`. `RowView` carries
  **`managed`**, read once per render from `supervisor.running()`, because
  ADR-0004 derives state from the socket table and `status` therefore cannot say
  whose server it is. **`_UnitTurns`** orders the service
  verbs on one unit: a start or restart waits for the verbs before it, so the
  drop-in it writes is not removed by theirs, and is not sent once a later Stop
  was clicked; a stop waits for no start, and has a pool of its own
  (LWSM-1635). **`_held_as`** gives the
  folder the supervisor holds a project's child under, for every question about
  that child: a link may lead elsewhere since the Start. A Compose `up` is asked
  about by the record's path, which is what the supervisor keeps it by. **A named holder decides the log
  source** (`_log_unit`): a holder outside the project's own unit gives no
  journal, and the bound unit's journal is not shown as its output. `stop_project`
  catches what `stop_async` raises, as `start_project` does, so the row's
  `stopping` overlay and a restart's mark are cleared and the failure is
  reported. **`RowView.usage`** (LWSM-1556) is sampled by `_resolve_holders`
  through the controller's one `usage.UsageSampler`, kept for its life
  because a CPU rate needs the same process objects across polls; only a row
  in a running state shows it, and a changed figure alone emits
  `projects_changed`. `tests/conftest.py` swaps in a sampler that finds
  nothing, since the fakes name invented PIDs.
- **`src/lwsm/configfile.py`** — core. `ConfigFileError`,
  `MAX_FILE_BYTES`, `MAX_REASON_CHARS`, `quoted()`, `display_message()`
  (`display_text` on what a `Message` was filled with, so the app's own words
  are never cut), `read_bounded()`,
  `prepare_config_dir()`, `refuse_existing_target()`,
  `write_atomically()` (whose `sweep_stale=False` skips the stale-temporary
  sweep, for a folder the user chose), and **`load_json_object()`**: the one JSON
  config reader, used by `registry`, `settings` and the trust store, which
  raises `JsonFileRefused` naming the stage that failed so each caller keeps
  its own wording (LWSM-1357), and **`BoundedReasons`**, the capped reason
  list with its "and N more, not shown" tail that the scanner, the
  registry load, the merge and the import all use (LWSM-1361). **Extracted from `registry.py` by LWSM-1031,
  which needed a second config file** — every function in it was written
  after a measured defect (a FIFO that made the read block forever with no
  window and no log line, a symlink destroyed by `os.replace`, a
  `mkdir(parents=True, mode=0o700)` leaving every parent at the umask
  default, a 600 MB file peaking at 1214 MB RSS), so a second weaker copy
  for `settings.json` is what `coding.md § 1.3` forbids. `RegistryError`
  subclasses `ConfigFileError` and `save_projects` **converts rather than
  propagating**, because its contract and four tests promise the narrow
  type and `except RegistryError` does not catch a base-class instance.
- **`src/lwsm/settings.py`** — core. `Settings`, `LoadResult`,
  `SettingsError`, `default_settings_path()`, `load()`, `save()`.
  Minimal by design: `schema_version` plus the theme id, on the file
  **LWSM-1018 grows**. **`load()` never raises** — that is the one rule
  separating it from `registry.py`: a project list nobody can parse is a
  refusal the user must see, because the alternative is inventing projects
  (ADR-0005), while a preference nobody can parse has an obvious right
  answer. Every refusal still reports a reason, and `build_window` puts
  those in the status bar; a mutant logging them and never showing them
  survived every other test. It **does not check that a theme id names a
  theme** — a core module may not import `theme.py` (`§ O1`), and
  `theme.theme_for_id` owns the fallback.
- **`src/lwsm/profile.py`** — core (LWSM-1558; contract in
  [`docs/specs/LWSM-1558-profile-preferences.md`](../specs/LWSM-1558-profile-preferences.md)).
  A profile's half beside its projects: `extras_payload` writes the
  `preferences`, `scan_roots` and `imported_theme` keys, which `registry.export_profile` puts
  beside the projects, and `read_extras` reads them back out of the load's
  `unknown`. **The preferences are validated by `settings.read_fields`, the
  reader `settings.load` uses**, so a value one refuses the other refuses.
  `merged_scan_roots` adds imported folders after the current ones, by
  resolved path, skipping any missing here and stopping at
  `MAX_PROFILE_SCAN_ROOTS`. It asks the disk nothing: `folders_on_disk` does,
  in the import's worker, since a sleeping disk needs longer than the window may
  wait. Applying them is `__main__`'s
  `apply_preferences`, shared with Preferences' OK; the window asks first and
  hands over only after the project list's save was not refused.
- **`src/lwsm/appearance.py`** — core, no Qt at all. `high_contrast()`, and
  that is the whole surface. Added by LWSM-1244 for **Follow system**, and it
  holds the contrast preference alone because Qt already reports light/dark
  itself, live, through `QStyleHints`. Qt has no counterpart for contrast:
  measured against the pinned PySide6, the `ContrastPreference` enum exists
  and no accessor returns one, so the XDG settings portal is the only route.
  Read over `dbus-send`, which `placement.py` already needs — which is why
  no D-Bus binding is a dependency. **Every failure but a timeout answers False**, because
  a wrong True forces an assistive palette on someone who never asked and a
  wrong False leaves them where they already were. **A timeout alone answers
  None**: the portal starts on demand, so at login it may still be starting,
  and the window asks once more rather than keep False for the session. **Its
  wait is `placement.DBUS_TIMEOUT_S`**, read when called, so the KWin check and
  this read share one bound.
- **`src/lwsm/placement.py`** — core, and imports **no Qt
  at all**, not even `QtCore`: the arithmetic in it is ADR-0007's security
  boundary, and a boundary is worth testing with no display. `Rect`,
  `clamp_to_screens`, `centre_in`, `pair_or_none`, `on_wayland`,
  `placement_available`, `position_is_readable`, `kwin_script`,
  `run_kwin_script`, `drop_pending_scripts`, `place_window`. Added by
  LWSM-1033; the technique is transcribed from `OneUp/oneup/gui/placement.py`, **not** the
  `OneUp/updater.py` lines ADR-0007 once cited, which stopped resolving and
  were removed (LWSM-1060). **Restoring a position and centring are one operation
  with two targets**, so both go through `place_window` and the clamp cannot
  be forgotten by either. **A KWin script outlives the call that starts it**
  (LWSM-1654): a timer thread unloads it and deletes its file after
  `KWIN_SCRIPT_KEEP_S`, and `main`'s shutdown steps call
  `drop_pending_scripts` for what is still waiting. **Setting a position and READING one are not
  symmetric** — see the Wayland trap below, which is the item's whole shape.
  **At startup the window spends one `DBUS_TIMEOUT_S` on the bus, not one
  per question** (LWSM-1484): the KWin check gets what the contrast read
  left, and its no spares the position restore a wait of its own. No time
  left is "not asked", never a no (LWSM-1520): Centre stays offered and asks
  when used, and the check is asked once more after `KWIN_RETRY_MS`, which
  restores the remembered position on a yes.
- **`src/lwsm/theme.py`** — UI layer, and the **only** module
  allowed a colour literal; `test_layering.py` exempts it by an
  explicit allowlist and asserts it still holds the palette.
  Since LWSM-1031 it holds **eight palettes** — `THEMES`, `DEFAULT_THEME`
  (`midnight`, LWSM-1147) and `theme_for_id()`. The six are **transcribed**
  from `finbreak/src/finbreak/ui/theme.py`, never imported: a public repo
  cannot depend on a path outside it. **Every state token was solved for,
  not chosen** — a fixed hue per meaning, lightness walked *away* from the
  palette's surfaces until the worst of `window`/`base`/`alt_base` clears
  the floor, then stopped. **Walking from the far end instead returns
  near-white for every hue on a dark palette**, which is legible and
  carries no meaning at all; that draft passed every contrast check, which
  is why `test_the_state_tokens_are_distinguishable_from_the_body_text`
  exists. Four `muted_text` values diverge from finbreak, each recorded
  beside its value: finbreak tuned them against `window` alone and
  `alt_base` is darker. `high_contrast` is a flag **on the theme** rather
  than a set of ids beside it, because the floor a palette is judged
  against is a property of the palette. The follow-the-system rule
  (`FOLLOW_SYSTEM`, `resolve_theme_id`) is here too, beside the palettes it
  chooses between.
  The user's own themes are never added to `THEMES` (LWSM-1630):
  `imported_themes` makes a second mapping, which `theme_for_id` takes beside
  it, so whatever reads `THEMES` still means the built-in ones.
- **`src/lwsm/contrast.py`** — core, no Qt. The WCAG and CIEDE2000 arithmetic
  and its floors, moved here from the tests by LWSM-1630. `shortfalls(colours)`
  names every pair below its floor: the tests hold the built-in themes to it,
  and an import warns with it.
- **`src/lwsm/themefile.py`** — core, QtCore only (LWSM-1630; contract in
  [`docs/specs/LWSM-1630-custom-themes.md`](../specs/LWSM-1630-custom-themes.md)).
  `read_theme` turns a file that may be hostile into a `ThemeFile` or raises
  `ThemeRefused` with a plain sentence per problem; only a colour that matched
  the pattern and a cleaned name come out. `ThemeStore` keeps the imported
  ones in `themes/` beside `projects.json` and never raises when it is made,
  since `build_window` makes it before the window. Its `remove` sends any file
  that may be the user's only copy to the desktop's bin. **A colour token added to
  `Theme` needs an entry in `FALLBACKS`**, or every file made before it is
  refused.
- **`src/lwsm/themedialog.py`** — UI layer (LWSM-1630). The words of each
  theme question, and `QuestionDialog`, which shows them. `mainwindow` imports it
  inside its methods, because it imports `mainwindow`. **Every theme question is
  asked inside `MainWindow._in_readable_theme`**, which paints the app in
  Midnight when one of the user's own themes is in use. `QuestionDialog` also
  asks every question whose text can be long (`MainWindow._ask_long_question`):
  it scrolls, and a message box does not. A theme action that
  fails is said the same way, never in the banner. `discards_changes` asks
  before a window with unsaved changes closes, and `MainWindow.request_quit`
  gives up where one stays open. `main` runs `controls.Application`, which
  knows when a logout is ending it, and nothing is asked then. **A test that
  leaves such a window open hangs**: pytest-qt closes it, and nobody answers.
- **`src/lwsm/outline.py`** — UI layer, names no colour. **`OutlineStyle`**
  (LWSM-1337, LWSM-1349), a proxy over Fusion that paints each control's
  outline in `Mid` and a thick focus ring in `Highlight` after Fusion has
  drawn, so the shading stays; `install_outline_style` puts it on the
  application, before the palette. `focus_ring_width` is the one ring-width
  formula, shared with the row. `Theme.to_palette` binds `Mid` and
  `Highlight` to the `border` and `accent` tokens, so a theme switch needs
  nothing from this module.
- **`src/lwsm/mergetask.py`** — core. The work of a rescan and of a profile
  import, off the window's thread. `RescanContext` holds the scan roots, the
  scan function and the clock, all injected so `testing-overrides.md § T1`
  holds; the writer is `registry.ProjectsFile`, which every writer shares
  (LWSM-1358). `RescanTask` scans and merges; `ImportTask` merges a profile
  (LWSM-1517), because `merge_imported` resolves every project path, and one on
  a dead network mount froze the window. Both report through `MergeSignals`.
- **`src/lwsm/questiontext.py`** — core, no Qt. What keeps a name, a path or
  a command line someone else chose from forging the layout of a question:
  `no_layout_forgery`, and `shown_command`, which also clips it.
- **`src/lwsm/projectrow.py`** — UI layer. **`ProjectRow`**, one project's
  row, and the words it shows (`state_text`, `port_cell_text`, `port_detail`,
  `usage_text` and their neighbours). It imports nothing from `mainwindow`,
  which builds the rows and connects their `QAction`s.
  **`update_from`'s announcement is gated on the accessible NAME, not on
  `RowView` equality** (LWSM-1141): `managed` is the first field that renders as
  button enablement and as no text at all, so the view can change while nothing
  a screen reader reads out does. Any future non-textual field inherits that.
  **`BrowserPicker`** is the row's browser combo box (LWSM-1504). Qt marks
  a list's current item FOCUSED whether or not the list has focus, so every
  closed picker told the accessibility bus that "Auto" had the focus. It
  clears the closed popup list's current item, and `showPopup` puts it back
  on the chosen entry, which Qt's own `showPopup` does not once it is cleared.
  The clearing on close waits one event-loop turn: Qt reads that item after
  closing the list to learn what was picked (LWSM-1549).
  **`PortCell`** is the port label, which paints a side text in room it keeps
  at its far end: the CPU and memory figure (LWSM-1556), or while a project
  starts, how long it has been starting (LWSM-1643). So neither is an
  accessibility child or re-announces the row, and a start moves no button.
  `natural_widths` adds that room to the port text's own width, never to the label's size hint,
  which under the style sheet rises to the label's minimum width.
- **`src/lwsm/mainwindow.py`** — UI layer.
  Since LWSM-1033 it also owns
  **window geometry and Centre on screen** — `showEvent`/`eventFilter`,
  `_restore_size_and_state`, `_restore_position`, `closeEvent`, `centre_on_screen`, `_place_at`,
  `_screens` and two injected seams (`save_geometry`, which defaults to doing
  NOTHING for `save_theme`'s reason, and `place`, which defaults to the real
  function because ADR-0007 requires the verification to be behavioural).
  **The seams are named, never numbered**: the ordinals fell out of step with
  the constructor, which injects more than any count written down (LWSM-1281). **What is stored is a FRAME corner and a
  CLIENT size**, because those are what `move()` and `resize()` round-trip
  exactly; storing `normalGeometry()`'s corner and restoring it through
  `move()` walks the window two pixels down and right on every launch
  (measured). `normalGeometry`, never `geometry`, or a maximised window
  reopens filling the screen without being maximised — which the user cannot
  undo with the maximise button. The **View** menu is a third top-level menu
  for one action on purpose: "Centre on screen" is a verb, and every entry in
  Settings is a choice that then stays chosen.
  Since LWSM-1131 it also
  owns the **Rescan** seam: `summarise_merge` and the `QThreadPool` that
  `mergetask`'s two tasks run on. A rescan's result is a `MergeResult`
  carrying the scan's `skipped` and `units_unavailable`, which
  `_apply_rescan` hands the first-run dialog.
  **The write happens in the slot, never in `merge()`** — the merge
  runs on the pool thread and is handed no `LoadResult`, so the
  window is the only place the records and LWSM-1007's read-only
  gate are both in scope. Rows are created once
  and **updated in place**; rebuilding would drop keyboard focus
  and re-announce every unchanged row. The state glyph is
  decorative and excluded from the accessible name, which is
  built from the rendered cell strings.
  Since P04 it also owns the **layout**: `_align_columns` (LWSM-1145)
  and `_apply_default_geometry` (LWSM-1149), with `DEFAULT_VISIBLE_ROWS`
  and `MIN_VISIBLE_ROWS` as **counts of rows, never pixels** (`§ O7`).
  **Qt syncs nothing between sibling layouts** — each `ProjectRow` owns
  its own `QHBoxLayout`, which is why every row's buttons landed at a
  different x. One width per column, the widest cell winning, re-run
  after every `_sync_rows` and after a language or font change; it
  cannot be settled at construction, because rows are updated in place.
  `natural_widths` reads the rendered text and the stored floors and
  **never `minimumWidth()`** — `apply_column_widths` sets a FIXED width,
  so reading it back makes the column monotonic: it grows for a
  long-named project and never shrinks when that project leaves.
  The row list sits in a **`QScrollArea`**, which was not in LWSM-1149's
  filed scope and is the part that mattered most: without it the
  window's minimum height is every row it holds, so twenty projects give
  a window taller than the screen that cannot be shrunk.
  **The size floor (`_apply_size_floor`) follows only the set of rows, their
  names, the language, the text size and the screen** (LWSM-1637). It is
  measured from `ProjectRow.plain_size`, which counts the port cell at its
  widest, so a poll cannot move it. `_fit_window` is the one
  place that makes the window bigger, for the floor or the open log panel, or
  smaller again. `_users_size` gives the size the user had before it, or before
  the screen cut that short, and that is what `closeEvent` saves. **The state
  column never changes width for a state** (`projectrow.state_width`). Room for
  "running (wrong port)" on one line would put the buttons past the 600 px lens
  view, so a state longer than an ordinary start and stop's wraps, and every row
  keeps the height of the longest (LWSM-1659). A row with its health check on
  keeps the port cell's room for any answer. Qt never says a window is tiled;
  `_size_is_the_desktops` tells it by size.
  Since LWSM-1031 it also owns the **theme picker** — `_build_theme_menu`,
  `set_theme` and `ProjectRow.apply_theme`. **The swap goes to the
  APPLICATION palette, the window's style sheet and then every row**, which
  is the same three places `__init__` applies it and for the same reasons:
  a `self.setPalette` themes the frame and nothing inside it (LWSM-1118),
  and a row caches its own `Theme` **and its glyph colour**. LWSM-1111
  named that cache as the live edge the day the palette could change and
  predicted the fix would look like `retranslate()` — it does, both going
  through `_rerender`. **`save_theme` is an injected seam defaulting to doing
  NOTHING**: `confirm` and `open_url` default to
  the real behaviour safely because an untriggered test never reaches
  them, while this one would write to the developer's own `settings.json`
  the moment a test exercised the picker.
  Since LWSM-1146 it also owns the **menu bar** — `_build_menus`,
  `_retranslate_menus` and `_set_registry_writers_enabled`. It owns the BAR only; the
  settings dialog is LWSM-1018's and arrives through the injected
  **`open_settings`** seam, the same shape as `confirm` and `open_url`. Every label carries an `&` mnemonic so the bar is keyboard-
  reachable before LWSM-1040 lands, and the labels are set in
  `_retranslate_menus` rather than at construction so `LanguageChange` has one
  place to go. **The menu bar counts as chrome in `_apply_default_geometry`** —
  leave it out and the window opens one bar too short, so a list that fits
  scrolls; two LWSM-1149 geometry tests die on that mutant. Rescan is one
  control with two faces, which is why the enable/disable is a helper and not
  two call sites.
  Since LWSM-1139 **`shutdown()` is `controller.stop()`'s shape, both halves**:
  it sets `_stopped` (checked by `_on_rescan_done` and `_on_rescan_failed`, so a
  merge landing after teardown cannot save over the project list) and it TAKES
  the pool, waits, and hands a timed-out one to `abandon_pool`. Logging the word
  "abandoning" and returning leaves the pool parented, so `~QThreadPool` runs
  the unbounded join anyway — the claim in `__main__` was false for a day.
  Since LWSM-1040 it also owns **keyboard-first navigation** — `_filter`,
  `_apply_filter`, `_ordered_rows`, `_retranslate_filter` and the window's
  `keyPressEvent`, with `ProjectRow.matches` and `ProjectRow.keyPressEvent` on
  the row. **The filter box SHARES the Rescan strip** (user decision,
  2026-08-19) rather than taking a second one: every row of chrome is a row the
  list does not get, and `_apply_default_geometry` therefore measures the
  **strip**, not the button in it. The strip is now unconditional, because the
  filter is there whether or not the window has anything to rescan.
  **The two mechanisms share one keyboard by relying on Qt's propagation, not
  on a guard**: a `QLineEdit` consumes every digit and `/`, so typing `1` into
  the filter types rather than jumping, and no line in `keyPressEvent` says so.
  Escape is the deliberate exception — `QLineEdit` ignores it, which is what
  lets one handler clear the filter from inside the box and from anywhere else.
  **Enter CLICKS the row's enabled button** rather than calling the controller,
  so which action is legal in which state stays stated once in
  `_apply_button_state`. The one state it names is `STARTING`: Stop is live
  then, for our own child or a unit's pending start, to cancel a slow start (LWSM-1372), and Enter must not cancel the
  start it made (L06-M1).
  **Filtering hides rows, never rebuilds them** (INV-13), and `_sync_rows`
  re-applies the filter so a rescan cannot land a project into a list the user
  has narrowed. **A row that is about to go, hidden by the filter or dropped
  by a rescan, hands focus over first** (`_hand_focus_over`): to the next row
  that stays, else the previous one, else the filter box. Left to Qt, focus
  past the last row wraps to the filter box at the top, away from where a
  magnifier is looking.
  Since LWSM-1148 it also owns **profile export and import** — `_export_profile`,
  `_import_profile`, `summarise_import` and two injected seams,
  `choose_profile_to_save` / `choose_profile_to_open` (a real `QFileDialog` in a
  test hangs the run, which is `choose_directory`'s reason). **Both File-menu
  entries appear or neither**: exporting needs the `LoadResult` its gate reads
  and importing needs somewhere to write back to, so one condition covers both
  and states nothing untrue. **Import is disabled while a rescan is in flight**
  and export is not — a rescan that started first writes last, so a restored
  user half would be silently dropped; export only reads. Rescan is disabled
  while an import merges, for the same reason the other way round. `_apply_rescan`'s body
  became **`_apply_merge`**, shared by both, because the write gate, the
  `RegistryError` handling and the `self._load` refresh after a successful write
  are the same three rules either way — and a second copy is a second place to
  forget the refresh. It also carries over the row edits saved while either
  merge ran (`_with_current_user_half`, LWSM-1597). **The refresh is built by `registry.load_after_save`**,
  not by hand: a hand-built one dropped `unknown`, so the second save of a
  session erased top-level keys a newer build wrote (LWSM-1430).
  **`_finish_open`** is the second half of Open (LWSM-1632): a server not yet
  known to speak http or https is asked through `ProjectController.ask_https`,
  and the row is checked again before the browser opens. A test whose Open
  should really ask names the `asks_the_server` fixture.
  **`_holder_appeared_while_deciding`** is the window-side check Stop and
  Restart make after a disclosure, as Open does for itself: the controller reads
  a disclosure that named no holder as "nothing was disclosed" and compares
  nothing, so when the row now names a holder the window refuses with a message
  and signals nothing. It applies only to a foreign, running row, the one kind
  that asks first.

Added at P03 (LWSM-1006, which also lands LWSM-1050), contract in
[`docs/specs/LWSM-1006-scanner-detection.md`](../specs/LWSM-1006-scanner-detection.md):

- **`src/lwsm/scanner.py`** — core.
  `scan()`, `DetectedProject`, `ScanResult`,
  `Confidence`, `Deadline`, and the
  `SupportsUnitLookup` Protocol the systemd surface is injected
  through. **`LauncherKind` moved to `registry.py` with LWSM-1007**,
  and `PortRule` and `PortFinding` with LWSM-1385; all three are
  re-exported from here, so `scanner.LauncherKind` still
  resolves; the direction is `scanner` → `registry` and adding the
  reverse import stops the package importing at all, on either entry
  order. `tests/test_layering.py` asserts that by AST. **Everything it reads belongs to somebody else**, so
  every open goes through **one** function, `_open_source`
  (`O_RDONLY|O_NONBLOCK|O_NOFOLLOW`) — that single seam is what the
  tests patch to prove no file outside a candidate is ever touched.
  `port is None` means *unknown*; it is never a guess. **`_detect`
  holds the launcher rules in match order**, the framework rules
  (`_match_laravel` to `_match_go`, LWSM-1023) and then `_match_composer`
  (a `php -S` script, LWSM-1628) before `package.json`, and last
  `_match_compose`, whose reading of the files is `compose.web_project`;
  every argv a rule emits must be one `trust.launcher_path` names a
  file for, or `npm run <script>`. `_root_files` is the one listing of
  a candidate's directory.
  **`CORE_MODULES` in `tests/test_layering.py` now covers
  `applog.py` too**, and a source-invariant test fails on any file in
  `src/lwsm/` that is in neither `CORE_MODULES` nor `NON_CORE_MODULES`.
  Both lists are written by hand: a new module goes into one of them,
  and editing `coding-overrides.md § O1` alone changes nothing the test reads
  (LWSM-1335).
- **`src/lwsm/scanroots.py`** — core. The scan-roots file that
  says which directories a Rescan walks: `default_scan_roots()`,
  `named_scan_roots()` (only what the file itself names),
  `save_scan_roots()`, `scan_roots_path()`, `scan_root_fallback()`, and
  `_is_root_line()`, the one statement of which lines are directories.
  Moved out of `__main__.py` (LWSM-1359), where the reader and the writer
  each spelled that rule out. `with_hand_edit` merges a list about to be saved
  with what was changed in the file by hand since this app last read or wrote
  it (LWSM-1637).

Added at P05 (LWSM-1009, which also lands LWSM-1048 and the core
halves of LWSM-1046 and LWSM-1047). **No spec** — the first item
built under § Review cadence's build-first default:

- **`src/lwsm/supervisor.py`** — core; stop needs a worker thread and a plain
  `ThreadPoolExecutor` is enough for one. `Supervisor`,
  `ManagedProcess`, `StopOutcome`, `build_child_env`, `port_to_pass` (the
  one range rule for `PORT` and the port argument, which `start()` adds after
  the trust gate and only for `port_chosen`, through
  `trust.command_on_port`, LWSM-1629), `scope_prefix`
  (each server in its own systemd scope, ADR-0003), and the refusals `PortAlreadyBound` /
  `SocketAlreadyBound` / `AlreadyRunning`; the trust gate it calls is `trust.py`. **Stop signals the process
  *group*, not the descendants** — a launcher that double-forks
  leaves a server reparented to init, which `Process.children()`
  can no longer see while `start_new_session=True` guarantees it is
  still in the group. Every signal goes through a `psutil.Process`
  handle **captured at spawn**, which is what lets
  `_raise_if_pid_reused` fire at all. **Log rotation copies and
  truncates rather than renaming**, because the child holds a
  duplicate of our descriptor and a rename would leave it writing
  into an unlinked inode — which is also why the log is opened
  `O_RDWR` rather than `O_WRONLY`. **Which file an argv names is
  decided by POSIX, not by path arithmetic**: `trust.launcher_path`
  returns the script for `./start.sh`, `python3 serve.py` and
  `node serve.mjs`, and `None` for `npm run <script>` (`trust.is_script_run`), whose
  untrusted content is a string inside `package.json` that
  `launcher_fingerprint` hashes under its own marker
  (LWSM-1132, LWSM-1140). **Both halves of the registry are guarded under the
  lock across the whole operation, not at one end of it** (LWSM-1137/1138):
  `start()` RESERVES the key in `_Registry.starting` before it releases the lock
  for the pre-flight, the trust gate, the log open and the spawn — a set beside
  `processes` rather than a sentinel inside it, so `running()`, `_get` and
  `exited()` never see a row that is not a `ManagedProcess` — and `stop()` POPS
  the entry before it signals anything, so whoever pops owns the sequence and
  the log descriptor is closed exactly once. The reservation's discard lives in
  a `finally`: one that only ran on success would turn a single refused start
  into a project that can never start again this session.
  **Popping is not RESERVING, and for a while `stop()` only popped**
  (LWSM-1168) — the grace, kill and reap window ran with the project in
  neither map, so a Start arriving inside it passed the pre-flight and spawned
  a second child, after which the in-flight stop killed the old group and the
  manager reported its own new server as a stranger's. Reproduced by holding
  the window open at the `_on_wait` seam rather than racing for it. `stop()`
  now holds the key in `_Registry.stopping` for the whole sequence, discarded
  in the same `finally` shape and for the same reason. It gates `start()`
  alone: a second `stop()` still finds nothing and returns an empty outcome,
  which is what makes stop() idempotent. **`_key`** finds the folder a project is
  held under for the questions the window asks: outside the lock and within a time
  limit, since a dead network mount may never answer (LWSM-1635). `is_stopping`,
  asked for every row at every redraw, never looks at the disk at all.
- **`src/lwsm/trust.py`** — core. The trust gate, apart from the
  module that spawns: `validate_launcher` (the refusals no confirmation can
  lift), `launcher_confirmation` (the fingerprint and, for `npm run`, the
  dialog's text, from one read; `launcher_fingerprint` is its first half),
  `launcher_path` (which file an argv names; the two-word form is for the
  programs in `_INTERPRETER` and `_RUNS_BY_ENDING` and refused for any other;
  `refuse_two_readings` refuses a `..` that Node and others read otherwise than
  the system does; `_FIXED_FILES` is the one table of the
  files a program reads by a fixed name, for launchers and custom commands;
  `named_files` adds the project files that a program written with a path is given,
  and `check_read_files` holds them to the refusals, LWSM-1664; `_SHAPES` is the table of
  framework commands and their files, and `hugo_config` names Hugo's for
  `scanner` too, LWSM-1023), `port_arguments` (what to add to a command
  whose server ignores `PORT`, from `_SHAPES` and `_NPM_SCRIPTS`; its result
  is outside the fingerprint, so it stays pure and builds only from a fixed
  template and the port, LWSM-1629), `php_server` (reads the one `php -S`
  form the gate and the scanner accept) and `command_on_port` (what a start
  on a chosen port runs: `port_arguments` added, or PHP's own port replaced,
  LWSM-1628),
  `bounded_regular_bytes` (the one capped read of a launcher, `package.json`
  or `.npmrc`), `checked_launcher` (every refusal in one call, asked by
  `Supervisor.check_launcher` and by the *Start command…* window), and the refusals `LauncherRefused` / `LauncherUntrusted`.
  Their root, `SupervisorError`, is defined here so `supervisor.py` can import
  it and this module need not import `supervisor.py`; `supervisor.py` still
  names it. `stores.TrustStore` keeps the confirmations.
- **`src/lwsm/stores.py`** — core. The two small files the
  supervisor keeps: `TrustStore` (`trust.json`, the launchers the user
  confirmed; LWSM-1046) and `StartedStore` with `StartedEntry`
  (`started.json`, the servers a relaunch adopts back, or offers to start where
  a quit cut their Restart off; LWSM-1428), plus their
  `default_*_path` functions. Moved out of `supervisor.py` by LWSM-1492, with
  one shared reader and writer. A `TrustStore` verb returns why a change was
  not saved, `save_again` tries once more for one project, whose login start
  reads the file, and `revoke` raises `TrustNotWithdrawn` where it may have
  missed something. **The two stores fail differently on
  purpose**: both err safe, but `TrustStore` keeps its reasons in `reasons`
  for the window, bounded by `settings.MAX_REASONS` like a config file's, and
  `StartedStore` only logs.

Added at P04 (LWSM-1018). **No spec** — build-first, per § Review cadence:

- **`src/lwsm/settingsdialog.py`** — UI layer. `SettingsDialog`,
  `keyboard_focus_order`. **LWSM-1018 gave it three fields, not the four the
  bullet filed**, and both absences were settled with the user (2026-08-21)
  rather than dropped: *scan roots* stay in the `scan-roots` file (LWSM-1144) and the
  dialog edits that file in place, because copying them into `settings.json`
  buys a migration and a second owner for no user-visible gain; and there is no
  *slow-start threshold* to configure, because ADR-0004 § Slowness is not
  failure deleted the 15-second `starting` deadline on measured evidence, so a
  setting for it would re-introduce the defect that ADR reversed. LWSM-1475
  added a fourth: a check box that turns `/` and the number keys off, applied
  through `MainWindow.set_single_key_shortcuts`. LWSM-1036 added a fifth,
  the log panel's error markers, applied through
  `MainWindow.set_error_markers`. LWSM-1554 added the language, shown only while
  there is one beside English to choose, with a button under its note that copies
  where to report a translation mistake (LWSM-1696); a stored one this build does not have
  gets an entry of its own, so OK does not replace it. For the markers, `accept`
  refuses a list `settings.error_marker_problem` names a problem in, so nothing
  saved is thrown out at the next start. `_add_root` likewise refuses, with the folder
  named, a root `scanroots.scan_root_problem` says the file cannot store
  (LWSM-1598).
  **The dialog owns no I/O** — it is handed values and returns values, and
  `build_window` is the only scope where both config files and both live
  objects are in reach, which is what the `open_settings` seam was left for
  (LWSM-1146). `choose_directory` is an injected seam, for `confirm`'s
  reason: a real `QFileDialog` in a test hangs the run.
  OK applies and saves only the settings the user changed, and those an earlier
  save could not write; its folder changes are made to the list as it is by then,
  because an import can land while the dialog is open (LWSM-1670).
  The scan-roots list is a `controls.FocusTrueList`. `build_window` writes the
  `scan-roots` file only when OK changed the list, or when an earlier save of
  it failed, the first run's own save included, and keeps in it the folders
  added or removed by hand while the app ran, saying so (LWSM-1637). An edit
  taken in once is not taken in again, though the save then fails.
  **Both numbers apply without a restart** — `QTimer.setInterval` is honoured
  on a live timer, and `rotate_if_needed` re-reads `Supervisor.max_log_bytes`
  each poll. `settings.py` owns both defaults and `controller.POLL_INTERVAL_MS`
  / `supervisor.MAX_LOG_BYTES` are aliases of them, so the file's default and
  the code's default cannot drift.
  **A saved scan-roots file keeps the user's LEADING comment block and loses
  interleaved ones** — a stated loss, pinned by a test: re-attaching a comment
  to the wrong surviving line is worse than dropping it.

Added for LWSM-1637. **No spec** — build-first, per § Review cadence:

- **`src/lwsm/controls.py`** — UI layer. What every window's controls share for
  a magnifier user, importing nothing of the app's but `message.py`, so any UI
  module can use it. `keep_marks_off_clipboard` takes that module's direction
  marks out of whatever is copied (LWSM-1551).
  `WheelProofComboBox` and `WheelProofSpinBox` pass the wheel to the list behind
  them; `tests/test_layering.py` refuses Qt's own anywhere else.
  **`FocusTrueList`** (LWSM-1505), for `BrowserPicker`'s reason: a list's
  current item reported FOCUSED on the accessibility bus while another control
  had focus. It clears the current item when focus leaves and puts it back when
  focus returns, which Qt's own `focusInEvent` does not once it is cleared; when
  that item was removed, focus resumes on the one now in its row, or on the
  last. **So read the selection, never `currentRow`**, for what a button beside
  it acts on. `MIN_TARGET_PX` and `hold_target_floor` keep targets big enough,
  and `announce` says a message away from the focus. `is_held_enter` is the
  one rule for a repeated Enter; `act_once_on_enter` applies it to a dialog
  and every control in it but a box of several lines, since a button takes the
  key before its window. **`FormScroller`** holds a dialog's form, with the
  buttons outside it, and `open_within_screen`, called last in the dialog's
  `__init__`, or before it is run where it has no class, sizes the window for its words and stacks what is too wide for the
  screen (LWSM-1653). A message shown later goes through
  `FormScroller.make_room_for`, or it can appear out of view.
  `WrappingCheckBox` is the check box for a dialog, because Qt's draws one line
  and cuts it. **`WrappedLabel` is every label whose words wrap**, because from
  right to left Qt cuts the lines of its own (LWSM-1660). A message box needs
  nothing: its text can be selected, and Qt draws that right. `stack_where_narrow` turns a row of controls into a
  column where they would be squeezed. `wrapped` breaks a text the app draws
  itself, such as a row's state, where its script allows a break.

Added for LWSM-1008. **No spec** — build-first, per § Review cadence:

- **`src/lwsm/firstrun.py`** — UI layer. `FirstRunDialog`, `ask_first_run`,
  `describe`. With no `projects.json` yet, the first scan's projects are
  listed here, each ticked, before anything is written; Save returns every
  record, the unticked ones hidden and last (LWSM-1673), and Not now returns
  `None`, never `[]`, which would save an empty list. **When the scan's
  `units_unavailable` is true, no row is ticked** and each carries a note, because no project's unit was looked for, so nothing
  is added on a guess; `ask_first_run` takes it as `units_unavailable`. **It owns no I/O**: `MainWindow._apply_rescan` calls it through
  the injected `confirm_first_run` seam and writes through `_apply_merge`.
  `__main__.start_first_run` starts the scan once the window is shown, and asks
  for a folder first when no scan root exists.

Added for LWSM-1041. **No spec** — build-first, per § Review cadence:

- **`src/lwsm/portlookup.py`** — UI layer. `PortLookupDialog`, opened from
  View → *What's using a port...*. It shows the sentence
  `ProjectController.port_lookup` returns for the typed port; **it owns no
  answer**, so the wording is tested in `test_controller.py` without a display.
  The controller answers from the poll's last snapshot and drops it when a
  probe fails, so the lookup never answers from a table it has lost.
  `_fit_height` makes the window's minimum height follow the answer, because Qt
  sizes a word-wrapped label for its width only at first show (LWSM-1649).
  `mainwindow` imports it inside `_open_port_lookup`, because it imports
  `mainwindow` for `MIN_TARGET_PX`.

Added later, both core:

- **`src/lwsm/browsers.py`** (LWSM-1187) — the desktop's own registered
  `x-scheme-handler/http` handlers, and opening a URL in one. **It runs no
  command the user typed**: the candidates are entries this session would
  already run for a clicked link, so a per-project browser adds no surface
  ADR-0003's trust gate would have to cover.
- **`src/lwsm/service.py`** — ADR-0003's second column: a project whose server
  is a systemd **user** unit is driven with `systemctl --user`, never by
  spawning its launcher, and nothing here signals a process. It also writes
  this app's drop-in (`50-lwsm-port.conf`, with `LWSM_OPEN_URL_FILE` when
  the caller passes a link file, LWSM-1619) before a start and removes it after
  each successful or rejected verb, or when the start is refused before any
  verb runs: the one file this app writes outside its own config (LWSM-1028,
  LWSM-1387, L05-M3, LWSM-1449). A reload that timed out sets
  `UnitOutcome.timed_out`: `set_drop_in` and `clear_drop_in` then reload a
  second time once the file is gone, since the first may have loaded it.
  `sweep_drop_ins`, called by `__main__.main` once it holds the
  single-instance claim, removes any drop-in a crash left (LWSM-1593).
- **`src/lwsm/compose.py`** — core (LWSM-1628; contract in
  [`docs/specs/LWSM-1628-compose-and-plain-php.md`](../specs/LWSM-1628-compose-and-plain-php.md)).
  Everything that knows Docker Compose: `compose_files`, the one statement of
  which files count, for the scanner and the gate; `web_project`, a line reader
  that answers "unclear" where it cannot follow the YAML; `web_host_ports`, the
  same reader for the port of another kind of project beside a Compose file,
  which also says when the file may give a port it cannot follow; `command`, the argv
  that is run (`Supervisor.compose_up` runs the one its gate hashed); `read`,
  `read_own`, `own`, `start_checks` and `stop`, which take an injected
  `Run`. **The only commands here that change anything are `up` and `docker
  stop` on ids from a fresh reading, matched by folder and never by name.**
  `docker compose config`'s output and errors are never shown or logged: they
  can quote `.env`. The real `Run` is `supervisor.run_docker`, over `capture`,
  which caps the time and the output and ends the whole process group: the
  Compose plugin outlives a kill of `docker` alone.
- **`src/lwsm/composewatch.py`** — core, no Qt. `ComposeWatch`: when Docker is
  asked, and what it last said. Readings are numbered, so one sent before a
  command ended cannot settle the row. The controller applies an answer
  together with a snapshot taken after it (`_compose_ready`), never before. A
  Start whose `up` has ended waits in `_compose_ending` until such a reading
  says what came of it (`_judge_compose_starts`). A reading that shows a start came
  to nothing is doubted for a few seconds first (`_once_settled`, `settling`). **A start script that runs
  `docker compose up` is watched here too** (LWSM-1633): `_may_hold_by_compose`,
  on the snapshot's thread, decides whether to ask, `_claimed` says which containers
  count (`_script_containers`), and `_script_stop` asks again, ends the script and
  then stops those. `_is_compose` is False for it.
- **`src/lwsm/boundedpath.py`** — core (LWSM-1589). `ask` runs one
  question about a path on its own thread with a time limit, so a path on a
  dead network mount cannot hang the poll, a scan or the window; `ask_all`
  asks several, a few at a time so one caller cannot use up `MAX_STUCK`, and `resolve` is `os.path.realpath` asked
  so, `resolve_all` for several, `resolve_folder` for a project that cannot start
  without it, and `ask_files` for a look at the files a command runs, which is one
  question with a longer limit (LWSM-1695): `Supervisor.check_launcher`, a custom
  command's fingerprint and the *Start command…* window ask so. A question whose last asking is still stuck is not asked again. Used by
  `foreign.looks_like`, `TrustStore`, `ports` for a socket path,
  `service.unit_belongs_to`, `profile.folders_on_disk`, `supervisor` and
  `openlink` for the project's folder, `compose.read_own`, and `scanner` for a
  path a project's own files name (LWSM-1638) and the folder its systemd unit
  names, and `__main__` for the first run's folders. The rescan and import worker
  has its own give-up, `mainwindow.MERGE_GIVE_UP_MS`.
- **`src/lwsm/foreign.py`** — ADR-0004's foreign stop, for a server in no
  systemd unit (LWSM-1301): the holder and its descendants, identified by
  PID and start time, and signalled as exactly that set through
  `psutil.Process` handles. The window shows the set, re-enumerates
  it after the user's yes, and asks again if it changed. After a second
  change a yes stops the set as shown (LWSM-1498). It also holds `holder_identity`,
  the same PID-and-start-time identity for the one holder a disclosure
  names (LWSM-1444, moved here from `service.py` by LWSM-1493). A set holding
  this manager, PID 1 or a process in `service.SESSION_UNIT`'s cgroups is
  refused (LWSM-1610). `looks_like`
  resolves the project and the holder's arguments through `boundedpath`; the
  holder's `exe` and `cwd` arrive already resolved from the kernel. Its stop
  polls through `supervisor.wait_until_gone`, the managed stop's loop.

Added for LWSM-1015, the live log panel. **No spec** — build-first, per
§ Review cadence; `docs/design.md` § Components carries the fold-back:

- **`src/lwsm/maincollect.py`** — core, `QtCore` only. `MainThreadCollector`
  turns Python's automatic cycle collector off and runs it from a timer on the
  GUI thread (LWSM-1580): a QObject collected on a pool thread can deadlock
  against a Qt call on the GUI thread, inside PySide6. `main()` creates it
  before the first pool thread exists. `tests/conftest.py` does the same,
  collecting at each test's teardown.
- **`src/lwsm/logbuffer.py`** — core, `QtCore` only. `LogBuffer` (the ring
  of the last 2000 lines, cleaned of terminal escapes and cut at the 4096
  per-line cap), `LogSource`, `journal_argv`, the followers (a file's, and the journal's and
  Docker Compose's, which are both `CommandFollower`) and `LogFeed`.
  **Each follower is a plain daemon thread handing BYTES to a callback**;
  `LogFeed` turns them into a signal connected QUEUED, so the ring is touched
  on the GUI thread alone and needs no lock (`§ O2`). Bytes, because a read can
  end inside a multi-byte character and the ring's incremental decoder joins
  it. `FileFollower` opens through `applog.open_private_regular` (no symlink,
  hard link, FIFO or foreign owner) and treats a size below its offset, or
  changed bytes just before it, as `rotate_if_needed`'s in-place truncate.
  An open error that is not one of those refusals is retried (LWSM-1591). `JournalFollower` runs
  `journalctl --user --unit=<unit>` in its own session and stops it on
  `stop()`. **`--unit=` glued, not `-u -- <unit>`**: `-u` takes `--` as its
  value and the unit becomes a journal match, which journalctl refuses
  (measured, systemd 261). **`stop()` ends the command's group, and the leader
  is reaped only under the follower's lock**: `docker compose` runs as a second
  process, and a reaped leader's number may name a stranger's group. Once a stop
  is asked for, only `stop()` reaps. **Closing the panel calls
  `LogFeed.stop_soon`**, which signals the reader and waits for it on a thread;
  the panel keeps the feed until `stopped`, and its `shutdown` waits for every
  one (LWSM-1697). A fragment
  with no newline is flushed after two
  quiet ticks, so a server's last words show even when it died mid-line, and
  every two ticks while it keeps growing, as a progress line does (LWSM-1697). It
  stays the last line: more of it replaces it, through `last_line_replaced`,
  so a slow progress line is one line (LWSM-1608). Lines inside an escape string
  an earlier line left open are held as its payload, and shown after all when
  the source goes quiet or `MAX_HELD_LINES` are held (LWSM-1638). **A truncate or replace of
  the file ends the held fragment** (the follower's
  `on_restart`, carried to the GUI thread on `LogFeed._relay`, a parentless
  `_FeedRelay` a reader outliving its feed can still emit on), so the old
  text's tail is not joined to the new text. A follower that cannot start
  reports through the relay's `error` with a reason the panel words: `bad-unit` for a unit
  name `journal_argv` refuses, `journal-failed` for a journal reader thread that
  raised, and `unreadable` for a file one.
  `ErrorMatcher` (LWSM-1036) decides which lines are errors: a configured
  marker as a literal substring, or a non-zero exit line matched by one
  fixed, linear pattern. The default markers live in `settings.py`, which
  owns every default.
- **`src/lwsm/logpanel.py`** — UI layer. `LogPanel`: a heading, a status
  line, a read-only `QPlainTextEdit` and Close. **It owns no reading**; the
  window hands it a `LogSource` from `ProjectController.log_source`, which
  picks the file for a child of ours, the journal for a project run by its
  own unit, and flags a `running (foreign)` server's output as unavailable.
  The open panel moves between those two as the running server does, and keeps
  the last output of one that has gone (`follows`, LWSM-1637). It moves only
  while the holder is known, or a start through the unit is under way: after a
  failed port reading `log_source` guesses.
  **Follows unless scrolled up**, or unless a found line is selected: one near
  the end leaves the bar at the bottom (LWSM-1669). A scroll counts only when
  the reader made it. Qt also moves the bar when it lays the text out, on a
  resize and again while drawing, which `_OutputView.laying_out` marks, and
  `_moving_view` marks the panel's own moves; a followed view then goes on to
  the new end (LWSM-1697). **Escape is filtered on the view**, because the window's own Escape
  clears the filter box. `MainWindow.show_output` opens it under the list,
  grows the window to fit once per opening, moves focus into the output, and
  re-places the panel in the tab order after the last row: rows join Qt's
  focus chain when parented, which is after the panel was built.
  **Jump to last error and Errors only** (LWSM-1036) search the view's own
  blocks, so a filtered view is searched as shown; turning the filter off
  redraws from the feed's ring. A last line that grows is replaced alone in
  both views, so the reader's place and selection stay (LWSM-1637). `_announce` is the seam the tests replace
  to hear what a screen reader is told.
  **Find and Copy last error** (LWSM-1557) search the view as shown too. A
  search with nothing selected starts at the top (Find previous: the
  bottom), because the cursor of followed output sits at the end; one going
  on from a match wraps and says so. The view and the find box share one
  event filter, for Escape and F3. **`tab_stops()`** lists the panel's
  controls in visual order, and `MainWindow` chains whatever it returns.

Added for LWSM-1548, the AppImage's self-update, contract in
[`docs/specs/LWSM-1548-appimage-self-update.md`](../specs/LWSM-1548-appimage-self-update.md):

- **`src/lwsm/update.py`** — core, no Qt. The install kind, the version
  grammar, reading GitHub's release list, which release to offer, the
  signature check (`verify`, the trust boundary), the atomic write over the
  running file (`install`), and the relaunch's waiter in its own systemd
  scope (`relaunch`), to which `MainWindow._on_update_installed` listens before
  it quits. `Relaunch.outlives_app` is false where the waiter got no scope
  inside a systemd service, and `waits()` once its 60 s are over. It imports `service` and `supervisor` inside
  `relaunch` only: `supervisor` imports `settings`, which imports this module.
- **`src/lwsm/update_key.py`** — core, no Qt. The committed public key.
  Empty until the user runs `scripts/sign-release.py generate`, and while
  empty nothing is offered.
- **`src/lwsm/update_fetch.py`** — core, `QtCore` and `QtNetwork`. The only
  module that reaches the internet. `Download` holds one capped GET in
  memory; its `receive` and `complete` are split from the Qt slots so the
  tests drive them with injected replies. `UpdateCheck` reads the release
  list, and `UpdateInstaller` runs download, verify, install.
- **`src/lwsm/updatedialog.py`** — UI layer. `UpdateDialog`, non-modal, and
  `ReleaseNotes`, which renders the notes as Markdown with raw HTML off and
  loads and opens nothing. It sizes itself before it is shown, from the
  remembered size or a share of the main window's, because the centring on
  the main window (Qt's, or KWin's on Wayland) uses the size at the moment of
  showing (LWSM-1582). The banner and the "Check for updates" entry are
  `MainWindow`'s, built only when `build_window` is given an AppImage path.
- **`src/lwsm/tray.py`** — UI layer. `Tray`, the icon with Show window, Hide
  window, Stop all servers and Quit, and a tooltip counting the running
  projects (LWSM-1017). Stop all is `MainWindow.stop_all` (LWSM-1035).
  `install_tray` builds it only where the desktop has a tray; `main` then
  makes a close hide the window (`MainWindow.set_hides_to_tray`), ends the
  app on `MainWindow.quit_requested`, and shows `Tray.say_still_running` on
  `MainWindow.first_hidden_to_tray`, the first such hide ever. Without a tray,
  a close still quits, and `main` keeps asking for one for `TRAY_WAIT_MS`,
  since at login the tray can register after the app starts (LWSM-1595). Hide
  window and a click on the icon call the window's `close()`, never `hide()`,
  so every hide saves the geometry and marks the window hidden in the tray.
  Some desktops read markup in a notification's body and others show it as it
  is, so `_body` swaps the characters that start markup for look-alikes.
- **`src/lwsm/autostart.py`** — core. Start when I log in
  (LWSM-1585): the XDG autostart entry, whose presence IS the setting, so
  nothing is kept in `settings.json`. Preferences offers the switch to an
  AppImage only and writes the entry only when the switch changed. `is_enabled`
  means "carries our `X-LWSM-Login-Entry` marker and is not switched off", so a
  same-named file of the user's is not ours and `disable` leaves it alone;
  `refresh` runs at AppImage start-up and rewrites our enabled entry when its
  `Exec` names another path, so moving the AppImage keeps login start working
  (LWSM-1596). `enable` and `disable` log to app.log. The entry
  runs the AppImage with `--hidden`; `main` then calls
  `MainWindow.start_in_tray` instead of showing the window, unless this is a
  first run or the project list could not be read, and the restore question brings it forward. With no tray yet the
  window is shown once `TRAY_WAIT_MS` passes without one. It also calls
  `ProjectController.request_login_starts`: the first poll starts, unattended,
  each `start_at_login` project it reads stopped, or that has no port to read,
  or whose unit's port no named stranger holds (`_systemd_decides`),
  and leaves those out of the restore question (LWSM-1027). An unattended start refuses an unconfirmed
  launcher on its row instead of asking; ADR-0003's question is asked when the
  box is ticked (`MainWindow.set_project_start_at_login`, through
  `Supervisor.check_launcher`), which also offers to write this entry where it
  is off, through `LoginSwitch` (LWSM-1676), once the tick itself is saved. `login_start_missed` names what did not start,
  in the banner and in `Tray.say_login_missed`. `stopped_on_its_own` names
  each project whose held child the poll reaped and read `failed`, in the
  banner and in `Tray.say_stopped`, which skips it while the window is
  active (LWSM-1555). A `--hidden` launch
  that finds a copy running sends `QUIET_REQUEST`, which leaves that copy's
  window where it is (LWSM-1595).
- **`src/lwsm/usage.py`** — core, no Qt. `UsageSampler` sums CPU (100 % is
  one core) and resident memory over a holder and its descendants
  (LWSM-1556), keeping each `psutil.Process` between samples and measuring
  each process once per call. A holder seen for the first time has memory
  and no CPU rate.
- **`src/lwsm/openlink.py`** — core, `QtCore` only (for `QUrl`). The Open
  link file (LWSM-1587; contract in ADR-0006 § The Open link file). The
  supervisor calls `prepare` before a start and `discard` when the server has
  exited, and at adoption for a server that is gone. For a unit start the
  controller's `_ServiceTask` calls `prepare` and hands the path to
  `service.set_drop_in`; it calls `discard` after a stop systemd finished or
  a start that started nothing, as `_on_unit_state` does for a unit that did
  not stay up (LWSM-1619). Open calls `read_link` only for a row that is
  `managed` or `own_unit`, and it accepts only a loopback URL on the row's
  port. It reads nothing from a directory `prepare` failed to
  clear, until a later `prepare` or `discard` clears it. The directory key
  is the project's resolved path, so nothing is recorded. Never log the
  link: it holds a secret.

Tests: `ls tests/` is the list, and it is deliberately not copied here — a
copy fell behind and read as complete (LWSM-1303). Most files are
`test_<module>.py` for the module of that name. The ones a name does not
explain: `test_layering.py` (the source invariants — `§ O1`'s layering, the
colour allowlist, no `str.format` on translated text, no `undo()` of a
test's `monkeypatch`), `test_docs.py` (prose
invariants, fired by the shape of a past defect), `test_translatable.py` (every
translated string is one `lupdate` can see), `test_translated.py` (the app in
the made-up language `pseudo_translation.py` builds, for a sentence no
translator can reach and a control too small for a longer one),
`test_right_to_left.py` (the app in Hebrew and Arabic letters),
`test_translations_script.py` (`scripts/translations.sh`),
`test_local_release.py`,
`test_desktop_entry.py` and `test_derive_state_tokens.py` (the scripts of those
names), `theme_samples.py` (theme files for the LWSM-1630 tests, named so
pytest imports rather than collects it),
`test_ci_contract.py` (the gate's own contract — that `ci.yml` adds no
check of its own, that both sides install the versions
`scripts/ci-tools.env` pins, and that the `pre-push` hook is present,
executable and does not exempt the gate's own inputs) (+ `scanner_fixtures.py`,
the detection regression corpus every future mis-detection is
added to), plus `conftest.py` (sets
`QT_QPA_PLATFORM=offscreen` when unset, so a bare `pytest` cannot
open a real window, and **pins `XDG_CONFIG_HOME` to a fresh directory
per test** — since LWSM-1031 `build_window` reads `settings.json`, and
three `build_window` tests pin only `projects_path`, so without this they
pass or fail depending on which palette the author last chose in the real
app; and since LWSM-1033 **pins `XDG_SESSION_TYPE` to `x11`**, because
`placement.py` branches on it — this machine runs Wayland and the CI runner
has it unset, so an unpinned test asserting either branch passes on one
and fails on the other; and **names a session bus that is not there**, since a
window that follows the system's theme asks the desktop over it, and **offers `main()` English alone** where
translations are built beside the sources (LWSM-1710);
and **pins the umask to 022**, since under 002 the
trust gate refuses a fixture's folder as group-writable (LWSM-1703); its
`scratch_machine`, which a file that runs git or a project script asks for,
keeps them off the user's git settings, home folder and network (LWSM-1709;
`test_scratch_machine.py`)). **Markers go on tests, not files** — marking
a whole file by its heaviest test makes `--fast` silently skip
every light test beside it.
- **`src/lwsm/actions.py`** — core, `QtCore` only (for `QUrl` and
  `QMimeDatabase`). A project's custom actions (LWSM-1029): `parse` turns the
  record's opaque `actions` strings into `OpenFile`, `OpenUrl`, `RunCommand`
  or `Broken`, and never raises; `store` writes an unedited entry back as it was
  read, so a save erases nothing. `resolve_file` and `build_url` check an entry
  when it is used, and `command_fingerprint` is what confirming a command binds
  to: the argv, the project files it names, and those that decide what
  its program runs without being named (`trust.deciding_files`); the `python` of
  an environment in the project is the one link out of it that is accepted
  (`trust.environment_python`). Its desktop-entry check reads the file's first line as well as asking
  `QMimeDatabase`, which reads as plain text where shared-mime-info is hidden.
- **`src/lwsm/actionsdialog.py`** — UI layer. `ActionsDialog`, the *Custom
  actions…* window, and `ActionForm`, its add and edit form, which accepts only
  what `actions.parse` accepts, and otherwise says why and focuses the field.
  `MainWindow.edit_custom_actions` saves the result and confirms the commands
  whose argv is new. A command runs through
  `Supervisor.run_action`, kept apart from the servers in `processes`.
- **`src/lwsm/startcommanddialog.py`** — UI layer (LWSM-1314).
  `StartCommandDialog`, the *Start command…* window: the detected launcher,
  the user's own command, and a button back to the detected one. OK accepts
  only what `registry.parse_start_command` accepts and a Start would not refuse
  outright (`trust.checked_launcher`), a missing `package.json` script included.
  `MainWindow.change_start_command` saves it as `launcher_override`, and
  every start reads `ProjectRecord.effective_argv`, so the trust gate asks
  about the new argv as about any changed launcher. For a project that starts at
  login it asks as soon as the command is saved; the mark stays whatever the
  answer, and without a yes the login start refuses (LWSM-1641).
