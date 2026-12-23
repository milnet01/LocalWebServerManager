# LocalWebServerManager — Design (Phase B)

> **Status:** Approved by the user on 2026-08-03, and **amended
> after that approval** — the sections on custom actions, look and
> feel and accessibility, and ADR-0006/0007, were added in later
> phases, which is why passages here cite findings from Phase D.
> Rule-14 cold-eyes gate: see the loop log at the foot of this
> document for every loop run and what each found.
> **Phase:** B — Design.
> **Output:** architecture diagram, components, data flow,
> ADRs in `docs/decisions/`.
> **Gate:** user explicitly approves this document and the
> ADRs before Phase C starts.
> **Source of truth for:** *what is*. ADRs are *why we chose
> this*; specs are *contract for one item*.

Inputs: `docs/discovery.md` (approved 2026-08-03) and the four
Phase B decisions taken with the user on the same date — port
contract via `PORT` with a pre-flight availability check
(ADR-0002), launch each project's own script as a supervised
process group (ADR-0003), runtime truth from probing rather
than memory (ADR-0004), and a persisted registry that survives
rescans (ADR-0005).

**Contents:** [Architecture](#architecture) ·
[Components](#components) · [Detection rules](#detection-rules) ·
[Custom project actions](#custom-project-actions) ·
[Look and feel](#look-and-feel) ·
[Accessibility](#accessibility) · [Data flow](#data-flow) ·
[Cross-cutting concerns](#cross-cutting-concerns) ·
[ADRs](#architecture-decision-records) · [Sign-off](#sign-off)

**Two sections now live in their own documents** — the theme and
token contract in [`design-look-and-feel.md`](design-look-and-feel.md)
and the accessibility contract in
[`design-accessibility.md`](design-accessibility.md), split out on
2026-08-20 (LWSM-1157) because this document had reached 1223 lines
and its rule-14 gate was capping without converging. The two headings
below are kept as pointers, so an older citation still lands.

**Naming.** Sibling *server* projects are anonymised `project-a` …
`project-g` throughout, because naming them alongside their ports
publishes a target list of the author's local services (LWSM-1045).
Desktop applications borrowed from for technique — `finbreak`,
`OneUp` — are named where their own repository is public
(`documentation-overrides.md` § DOC3), since they run no server and
the citation is useless without the name.


## Architecture

```mermaid
flowchart TB
    subgraph ui["UI layer (Qt widgets)"]
        MW[MainWindow<br/>project list + detail]
        LP[LogPanel]
        TR[TrayIcon]
        SD[SettingsDialog<br/>app settings]
        THM[ThemeManager<br/>palette to QPalette<br/>+ style sheet]
    end

    subgraph core["Core (no Qt widgets)"]
        CTL[ProjectController<br/>orchestrates everything]
        SUP[Supervisor<br/>spawn / signal / reap]
        PRB[PortProbe<br/>free? who holds it?<br/>what do we hold?]
        SCN[Scanner<br/>detect projects]
        REG[Registry<br/>merge + persist]
        LOG[LogBuffer<br/>ring buffer per project]
    end

    subgraph outside["Outside this app"]
        FS[(Sibling project<br/>directories)]
        CFG[("$XDG_CONFIG_HOME/…<br/>projects.json<br/>settings.json<br/>trust.json")]
        LOGF[("$XDG_STATE_HOME/…<br/>per-project<br/>log files")]
        PROC([Server processes])
        NET([Listening TCP sockets])
    end

    MW --> CTL
    TR --> CTL
    SD --> CTL
    THM --> MW
    THM --> LP
    THM --> TR
    THM --> SD
    CTL --> LP
    CTL --> MW

    CTL --> SUP
    CTL --> PRB
    CTL --> SCN
    CTL --> REG
    LOG --> LP

    SCN -.reads.-> FS
    REG <-.reads/writes.-> CFG
    SUP -.spawns/signals.-> PROC
    SUP -.redirects output to.-> LOGF
    PROC -.stdout+stderr.-> LOGF
    LOGF -.tailed by.-> LOG
    PRB -.probes.-> NET
    PROC -.binds.-> NET
```

Two rules the diagram encodes:

- **Core never imports `QtWidgets`.** It may use `QtCore`
  (signals, timers) so the UI can bind to it, but every core
  component is testable headless. `pytest-qt` drives signals
  without a visible window.
- **Arrows into `outside` are the only side effects.** Anything
  that touches the filesystem, spawns a process, or opens a
  socket lives behind one of the four core components that own
  those boundaries — which is what makes them fakeable in tests.

## Components

- **MainWindow** — the project list (**state word first**, then
  name, port, uptime — `design-accessibility.md` § Accessibility owns that order and a
  coloured dot never leads) and the
  **Open in browser** action, which opens
  `http://localhost:<bound port>`, or `https://` where the server
  says it speaks only that (LWSM-1632), in the browser chosen for that
  project (a desktop entry, through `browsers.py`, LWSM-1187), else
  the desktop default via `QDesktopServices` — the
  port actually bound, never the requested one, since the two
  differ exactly in the `running (wrong port)` case where opening
  the wrong one would be useless. The action is enabled in all
  three running states — `running (managed)`,
  `running (wrong port)` and `running (foreign)` — since a
  foreign server is just as openable as one we started. Main responsibility: presenting
  controller state and turning clicks into controller calls. It
  holds no state of its own beyond widget state. **Uptime** comes
  from `psutil.Process(pid).create_time()` of the port holder, so
  it is available for foreign servers too; it is blank when the
  PID cannot be resolved.
- **LogPanel** — a read-only view of one project's recent output,
  following the tail unless the user has scrolled up. Main
  responsibility: rendering a `LogBuffer` without owning it.
  **`QPlainTextEdit`, never `QTextEdit`**, and every widget
  carrying a project name, process name or error string sets
  `Qt.PlainText` explicitly. Qt's default `AutoText` sniffs for
  rich text, so a hostile server printing
  `<img src="file:///home/…/.ssh/id_rsa">` gets Qt to load a local
  resource, and deeply nested tags wedge the UI thread in layout.
  Terminal escapes and C0 controls other than tab are stripped;
  C1 controls, the line separators and the direction controls show
  as U+FFFD (LWSM-1515). Over-long lines are elided at the per-line
  cap defined in § Detection rules.
  **It sits in the main window, under the list, not in a window of
  its own** (LWSM-1015): under Wayland the app cannot place a window
  it opens, so a separate one lands wherever the compositor puts it
  and a magnifier user has to hunt for it. It shows one project at a
  time, opened from that row's **View output** action (its context
  menu, or Ctrl+L) or from the **View output** button a `failed` row
  carries; opening moves focus into the output and Escape returns it
  to the row. A project run by its own systemd unit reads
  `journalctl --user --unit=<unit> --follow`: the unit is glued to
  its option because `-u -- <unit>` makes journalctl read the unit as
  a match and refuse it.
  **It finds the error for the user** (LWSM-1036). **Jump to last
  error** selects the last error line, centres it, moves focus into
  the output so a magnifier follows, and announces the line; **Errors
  only** hides every other line, including new ones as they arrive.
  A line is an error when it contains one of the configured markers
  or reports a non-zero exit (`exit code 1`, `exited with code 3`,
  systemd's `code=exited, status=1/FAILURE`). **Markers are literal
  substrings, case-sensitive, never patterns**: they are user input,
  and a regex from a hand-edited file can freeze the UI thread by
  catastrophic backtracking. The exit rule is built in, because
  "non-zero" is a number test no substring can express; it matches
  an *exit* status only, since an access log prints `status 500` on
  every line. The two controls sit on their own row under the
  heading, and Tab reaches them between Close and the output.
- **TrayIcon** (`tray.py`) — an icon whose menu offers Show window,
  Hide window, Stop all servers and Quit, and whose tooltip says how
  many projects are running. It has no per-project menu (user, 2026-08-03). Main
  responsibility: bringing the window back. Where the desktop has
  a tray, closing the window hides it, and only Quit — the tray's
  or File › Quit — ends the app. Without a tray, closing quits.
  Servers survive Quit either way (ADR-0003).
- **SettingsDialog** — the Preferences dialog. It edits app-wide
  settings: scan roots, poll interval, the log size cap, the
  single-key shortcuts switch and the log panel's error markers, one
  per line (Tab leaves the box rather than typing a tab). Ok refuses
  a marker list `settings.json` would refuse, and says why beside it. Theme and text size are entries on
  the Settings menu, not in the dialog. Main responsibility:
  capturing configuration edits and returning them; `__main__`
  applies them and writes `settings.json` and `scan-roots`, keeping
  folders added to or taken off `scan-roots` by hand meanwhile.
  **Per-project** configuration — launcher, port
  override, custom actions — is edited on the project's own row
  instead, never in here.
- **ThemeManager** — turns the selected palette into a `QPalette`
  and a generated style sheet, and reapplies both when the choice
  changes. Main responsibility: being the only place a colour
  value the app ships exists (`docs/standards/coding-overrides.md § O7`).
  The user's own themes come from checked files through `ThemeStore`
  (LWSM-1630).
- **ProjectController** — the single object the UI talks to. Main
  responsibility: sequencing the operations that span components
  (start = pre-flight port check → spawn → watch), and emitting
  one `projects_changed` signal the UI renders from.
- **Supervisor** — spawns launchers in their own session, streams
  their merged output, signals them on stop, and reaps them. Main
  responsibility: owning the lifetime of processes this app
  started (ADR-0003).
- **PortProbe** — takes one socket-table snapshot per poll and
  answers three questions from it: *is this port free?*, *what
  holds it?* (port → PID, with the holder's executable path and
  working directory for the plausibility test in ADR-0004), and
  *which ports does this process group hold?* (PID/PGID → ports).
  The third is the reverse lookup, and it is what makes ADR-0002's
  post-flight check implementable — without it, a project that
  bound another port than the one it was given is indistinguishable
  from one that bound nothing. Main responsibility: being the only component that
  knows how ports are inspected.
- **Scanner** — walks the scan roots and returns candidate
  projects with a detected launcher and declared port, per
  [Detection rules](#detection-rules). Main responsibility: turning a
  directory tree into `DetectedProject` records. It is strictly
  read-only — it never writes to a sibling project or to config.
- **Registry** — the persisted project list plus the merge rules
  that reconcile a fresh scan against the user's edits. Main
  responsibility: being the source of truth for *what projects
  exist and how the user wants them configured* (ADR-0005).
- **LogBuffer** — a bounded in-memory ring of recent output lines
  per project. Main responsibility: keeping the last N lines
  available for the panel and for post-mortem after a crash,
  without unbounded growth. Only the project the panel shows has
  one live (LWSM-1015): the log file and the journal both outlive
  the server, so the post-mortem is read back from them when the
  panel opens rather than held in memory for every project.

## Detection rules

[Discovery](discovery.md) success criterion 1 is graded on this
section: a first
run with no config must find all seven known projects with the
right launcher and port. Detection is therefore specified here
rather than left to the implementer, and it is **advisory** —
every value it produces is correctable in the UI (ADR-0005).

**The default scan root is `~/projects`, and the first run asks.**
It is deliberately not baked to any real machine's layout: a shipped
default pointing at its author's directory tree both fails for
everyone else and publishes where that author keeps their work
(LWSM-1045). If `~/projects` does not exist, the first-run flow asks
for a folder instead of scanning nothing and reporting an empty list.
The picked folder is added to those `scan-roots` already names, and
replaces only the built-in default (LWSM-1696).
A folder that gives no answer in time counts as there (LWSM-1695).

**Where it looks.** Each scan root's **immediate
subdirectories** are candidate projects, **excluding this
application's own directory** — once P01 lands a `pyproject.toml`
and a run script, the manager would otherwise list and offer to
launch itself — and **excluding any candidate that is itself a
symlink**, which is refused rather than resolved. That refusal is
its own rule because `os.walk(followlinks=False)` does not cover
it: measured 2026-08-08, that flag declines to *descend* into a
symlinked subdirectory but still lists it, and walking one as the
top follows it.

**Nothing recurses into a candidate.** Every launcher rule below
matches at the project root, or on a file at a fixed path below it
(`bin/rails`), and a port-bearing file below the root is at a fixed
path (`Properties/launchSettings.json`) or *named by the launcher*,
and opened directly rather than found by searching — so a walk would feed no reader, and on a
scan root whose subdirectories hold `node_modules` it would be the
dominant term in the budget. The **3-level depth bound** and the
`node_modules`, `.git`, `.venv`, `venv`, `__pycache__`, `dist`,
`build`, `.cache` exclusion list are **not** dropped: they
constrain the one-hop target instead, which is the only place they
can still do work. Settled with the user 2026-08-08; the
implementation and its invariants are
[`docs/specs/LWSM-1006-scanner-detection.md`](specs/LWSM-1006-scanner-detection.md)
§ 4.5, and INV-20 is what keeps "`node_modules` is never
descended" from being a claim with no mechanism behind it.

The whole scan carries a **20-second budget**; on expiry it
returns what it has and says so, rather than hanging a first run.

**Launcher rules, first match wins.** A candidate with no match is
not a server project and is not listed. These are *launcher rules*
throughout; the numbered list further down is the separate set of
*port rules*, and the two are always named in full because their
numbers overlap. A launcher rule's number is an id: the rules are
tried in the order 0, 1, 5 to 12, 2, 3, 4, 13.

0. **A systemd user unit for this project**, found in **two**
   steps, because a name match alone is not a binding. First
   *propose* by matching `systemctl --user list-unit-files
   --type=service --output=json` against the project's directory
   name (after undoing systemd's `\xNN` escaping). Then **bind by
   location**: the unit's `FragmentPath` or `WorkingDirectory`
   must resolve *inside* that directory, or it is not this
   project's unit. Without the second step `mkdir <scan
   root>/project-a` — an empty directory with no code in it — is
   enough to put somebody else's service behind a Start button,
   which is why ADR-0003's security review rejected binding by
   name. This outranks everything below it: if systemd
   already owns the server, running its script directly would
   create a second instance fighting the first for the port.
   `project-a` is the known case
   (`project-a.service`). Verbs for these projects go through
   `systemctl` — see [ADR-0003](decisions/0003-launch-via-project-scripts.md)
   § Service-managed projects.
1. An executable `start.sh` or `run.sh` at the project root.
2. `package.json` at the project root with a `scripts.dev` or
   `scripts.start` entry → `npm run <that script>`.
3. A root-level `serve.py`, `server.py` or `app.py` →
   `python3 <file>`.
4. A root-level `serve.mjs` / `serve.js` → `node <file>`.
5. Laravel, by `artisan` → `php artisan serve`.
6. Rails, by an executable `bin/rails` → `./bin/rails server`.
7. Django, by `manage.py` → `python3 manage.py runserver`.
8. Hugo, by its configuration file → `hugo server`.
9. Jekyll, by `_config.yml` and a `Gemfile` naming it →
   `bundle exec jekyll serve`.
10. ASP.NET Core, by its one web `.csproj` →
    `dotnet run --project <file>`.
11. Go, by `go.mod` and a root `package main` → `go run .`.
12. Plain PHP, by a `composer.json` script `start`, `serve` or
    `dev` that is one `php -S HOST:PORT` command → that command.
    An `index.php` alone is no match.
13. Docker Compose, by a Compose file with a web service →
    `docker compose up`. One with only a database, or other services
    for programs, is no match.

Rules 5 to 11 come before `package.json` because a framework's own
entry file is stronger evidence of the server than a `dev` script,
which in a mixed project usually runs the asset watcher. Their exact
markers and port sources are
[`docs/specs/LWSM-1023-more-server-kinds.md`](specs/LWSM-1023-more-server-kinds.md)
§§ 4.1 to 4.4. Rule 12 comes before it too, because a `package.json`
beside such a project usually builds its page assets; its contract is
[`docs/specs/LWSM-1628-compose-and-plain-php.md`](specs/LWSM-1628-compose-and-plain-php.md)
§ 4.1. Rule 13 comes last, because a project with its own way to start
often has a Compose file too; its contract is §§ 4.2 and 4.3 there.

**Port-bearing file.** Because launcher rule 1 wins for three of
the seven known projects, most ports live one hop away from the launcher.
So before extracting a port, the Scanner resolves **which file
the launcher runs**: it scans the shell script for the last
`exec`, `python3`/`python`, or `node` invocation naming a
file inside the project, follows it, and then follows **one
import** from that file (LWSM-1184). That reaches `project-e`'s
port (`run.sh` → `launcher.py` → `config.py`). It goes no
further: chasing imports is a static-analysis problem this app has
no business solving. A project whose port is one import further
still comes back *port unknown* and is given a port by hand — an
honest limit, not a bug.

**Port rules, first match wins**, searched **file-major**: rules 1
then 2 within the launcher, then rules 1 then 2 within the one-hop
file (the one the invocation names), then within the file it
imports, then rule 3. "Searched in the launcher and then
in the one-hop file" alone admits a rule-major reading, and the
two disagree whenever the launcher's match comes from a
lower-numbered rule than the hop file's — with `SERVER_PORT =
3000` in the launcher and `--port 8080` in the hop file,
rule-major returns 8080 and file-major returns 3000. The launcher
is the file that actually runs, and rule 3's own scope ("only when
neither port rule found anything") is coherent only under
file-major. **Within one source the scan is line-major**: each
line is offered to rule 1 then rule 2 before the next line is
read, because a declaration near the top is the one a human reads
as authoritative.

**A commented-out line is not a declaration.** A line whose first
non-whitespace characters are `#` or `//` is skipped, and a
trailing comment is cut at the first such marker — measured
2026-08-08, without this `# PORT=9999 (old)` reads as port 9999,
and the previous port commented out above the current one is the
commonest shape in a real launcher. `;` is deliberately **not** a
marker: in every language these rules read it is a statement
separator, and treating it as one lost the port on `cd /app ; exec
node serve.mjs --port 8080`.

No match leaves the port empty and the
row flagged *port unknown*, for the user to supply one. Start
still works. Guessing would be worse than asking.

1. `PORT=N`, `PORT=${PORT:-N}`, `--port N`, `--port=N`, or
   `localhost:N` / `127.0.0.1:N` anywhere in the file. The
   `${PORT:-N}` form matters: it is how a sibling that has adopted
   the contract still declares its default — a `start.sh` line
   `PORT=${PORT:-8080}` declares 8080.
2. An assignment whose left-hand side **is** `port` — either
   exactly, or preceded by a **non-alphanumeric character** —
   case-insensitive, with an integer literal on the right — past
   the last fallback operator (`||`, `??`, `or`, `else`) when there
   is one, and never inside `[...]` or as a number base
   — `PORT = 8765`, `DEFAULT_PORT = 4322`, `'server_port': 5000`,
   `"port": 5173`, and
   `const PORT = Number(process.env.PROJECT_A_PORT) || 4321`. The
   match is **not anchored to the start of the line**, which is
   what lets it reach `DEFAULT_PORT` and the `|| 4321` fallback.

   **Not merely "ends in `port`", which is what this rule said
   until 2026-08-08.** Measured, the literal form accepts `const
   viewport = 1280` → 1280, `transport = 4` → 4, `report: 7` → 7
   and `export = 5` → 5; a viewport is ordinary in exactly the
   kind of project this app scans. Requiring a separating
   character keeps every example above and rejects all four.
3. A framework default, only when the launcher identifies a
   framework **and** neither port rule 1 nor port rule 2 found
   anything:
   Astro `4321`, Vite `5173`, Django `8000`, Flask `5000` — **in
   that order**, because a project can satisfy two rows and nothing
   else breaks the tie — and for launcher rules 5 to 10 the
   framework that matched: Laravel `8000`, Rails `3000`, Django
   `8000`, Hugo `1313`, Jekyll `4000`, ASP.NET Core `5000`. Launcher
   rule 13 uses none of these three: its port is the one its web
   service publishes, never a database's. **Which evidence each launcher kind can reach is part
   of the rule**, not an implementation detail: a `serve.mjs` or a
   systemd unit identifies no framework, so it takes no default. A
   `manage.py` beside a `serve.mjs` is launcher rule 7's Django
   project, started as one. The
   per-kind table is
   [`docs/specs/LWSM-1006-scanner-detection.md`](specs/LWSM-1006-scanner-detection.md)
   § 4.6. Every evidence test is **exact or whole-word, never a
   substring** — `vitest` and `@vitejs/plugin-react` both contain
   `vite`, and `import flask_login` contains `import flask`. None
   of the seven known projects needs this rule; it is built rather
   than deleted because it is a handful of lines already in the
   contract, and the fixture tree carries a project that exercises
   it (user, 2026-08-08).

**Runtime kind** — `systemd`, `shell`, `python`, `node`, `php`,
`ruby`, `go`, `dotnet`, `hugo` or `compose` — follows from the launcher
match and names what runs the server. `systemd` decides which verbs are
used (ADR-0003); nothing branches on the others. Compose's verbs follow
from the command, detected or typed.

### The effective port

Four fields can supply a port, so **one precedence chain governs
every launch, probe and stop**, and "effective port" means the
first of these that has a value:

1. **Port override** — what the user typed for this project.
2. **`confirmed_port`** — what the project was last observed to
   bind.
3. **Declared port** — what the detection rules read.
4. **Framework default** — port rule 3, when the launcher
   identifies a framework.

A project with a `socket_path` has no effective port: its socket
decides its state, and the fields above are kept but not used
([ADR-0004](decisions/0004-runtime-truth-from-probing.md), LWSM-1020).

**The user outranks observation, and that is the deliberate
choice.** Reversing it would mean a project seen once on 5005 could
never be moved to 5006: the user types the new port, the app
prefers the old observation, and the override silently does
nothing — a wrong value the user cannot correct, which is exactly
what ADR-0005's "a user-set value is never overwritten" exists to
prevent. Observation still wins over *guessing*, which is the
comparison the `confirmed_port` measure was making.

The two lower entries are advisory (ADR-0005), so a project with
no override and no confirmation reads as *detected*; one with
nothing at all is *unknown* until the user supplies a port, and
can still be started. **A successful launch on an overridden port
updates `confirmed_port` to what was actually bound** — the
override says what to ask for, the confirmation records what
happened, and they answer different questions. Clearing or changing
the override forgets that confirmation, and a server still running
on the old one does not teach it again: the port was this app's
request, not the project's own (LWSM-1629).

### Detection accuracy is a test suite, not an opinion

**The regression corpus grows with every mistake.** The acceptance
test for LWSM-1006 runs the rules over a fixture tree mirroring the
seven real projects and asserts launcher and port for each —
including those expected to come back *unknown*. Every future
project that detection gets wrong is **added to that fixture tree
as a case**, so the rules improve monotonically instead of
oscillating.

### Robustness — detection is a hypothesis, observation is proof

Static rules read other people's code, and other people's code
will not co-operate: Phase D found three of seven inventory rows
wrong when they were built from pattern-matching alone. Making
detection "as robust as possible" (user, 2026-08-03) therefore
means **not relying on reading alone**. Four measures, in
descending order of how much they actually buy:

1. **Confirm by observation, and remember it.** The instant a
   project is seen running — started by us, or found already
   listening with a holder whose working directory is inside the
   project — the app records **the port it actually bound** as a
   `confirmed_port`, and prefers that over anything a rule
   guessed. This is the single most valuable measure, because it
   converts every project into a measured fact after its first
   run and makes the static rules matter only once. It is also
   the only mechanism that reaches a port the rules **cannot**
   read, such as one two imports from the launched file: the
   first time that project runs, it stops being a problem forever.

2. **Read more sources, and say where the answer came from.**
   Beyond the launcher and its one-hop file: a `.env` /
   `.env.local` `PORT=`, a systemd unit's `Environment=` and
   `ExecStart` arguments, a `docker-compose.yml` `ports:`
   mapping of a web service, and — lowest confidence — a `localhost:NNNN` in the
   project's `README.md`. For launcher rules 5 to 10 one of these
   outranks the framework's default only where the detected command
   would serve on it (LWSM-1023 § 4.3): a compose file that runs a
   project's database does not say where `manage.py runserver`
   listens. Each detected value carries **where it
   came from**, shown in the UI, so a wrong guess is diagnosable
   ("port 5000 — from a framework default") rather than
   mysterious.

   **Confidence, honestly labelled.** Each project shows one of
   *confirmed* (observed running on this port), *detected* (a rule
   matched, and which), or *unknown* (nothing matched, so the user
   may supply it).

3. **Disagreement is reported, never silently resolved.** When
   two sources give different ports, the higher-confidence one
   wins *and the conflict is shown*. First-match-wins that hides
   a contradiction is how a wrong value survives unnoticed. For
   launcher rules 5 to 10 a source measure 2 holds below the
   framework's default is left out of this: a database's compose
   port does not disagree about where `manage.py runserver`
   listens (LWSM-1023 § 4.3).

4. **A wrong guess is trivial to fix, and fixing it is
   permanent.** Editing a project's launcher or port is a
   first-class action on the row itself — not buried in a
   settings dialog — because with heuristics over other people's
   code, correction is a normal operation rather than an error
   path. A user-set value is never overwritten by a later scan
   (ADR-0005).

### Everything the Scanner reads is hostile until proven otherwise

The Scanner reads files inside directories this app does not
control, so every read is bounded and every result is inert data
(security review, 2026-08-03):

- **Per-file cap of 256 KB**, read **line by line** with a
  **4096-character per-line cap**. This is the canonical per-line
  limit: the LogPanel elides at it and `run_command` output is
  capped by it, so one number governs every untrusted string the
  app reads or displays. Measure 2 widens the file set to `README.md` and
  `docker-compose.yml`, and nothing stops one of those being 2 GB.
- **The 20-second budget is checked per line, not per scan.** A
  wall-clock check between files cannot interrupt work already
  under way. Port rule 2 is implemented as a non-backtracking
  two-step — split on `=`, then match `\d+` — rather than as one
  clever pattern.

  **This paragraph used to call the unanchored "ends in `port`"
  pattern "the classic catastrophic-backtracking shape", and that
  is false.** Measured 2026-08-08: CPython 3.13.14 still backtracks
  catastrophically *in general* — `(a+)+$` against 24 characters
  takes 1.10 s and doubles per character added — but that
  *specific* pattern is linear, at 0.0006 s over a
  40,001-character line. The two-step stays, on simplicity and
  immunity rather than on a hazard that was not reproduced.
- **Non-regular files are skipped, and every open is
  `O_NOFOLLOW`.** A FIFO planted at a launcher path blocks
  `open()` for ever, which `O_NONBLOCK` plus an `fstat` on the raw
  descriptor is what stops. `O_NOFOLLOW` is a *second* guard for a
  different attack: measured 2026-08-08, a `start.sh` symlinked
  outside the project opens cleanly, `S_ISREG` returns true — it
  describes the target — and `os.access(X_OK)` does too, so the
  outside file is read. Nothing but `O_NOFOLLOW` refuses it.
- **The one-hop launcher target is `commonpath`-checked against the
  project root after resolution.** Otherwise `exec python3
  ../../../.ssh/config` is read, and its contents surface in the UI
  as a detected value.

Detection results are **data, never instructions**: a detected
command is displayed and stored, and only ever executed after the
trust confirmation in ADR-0003.

## Custom project actions

The per-project tray applets this manager replaces carry actions
beyond start / stop / open, and they are not the same actions:
one tray offers two *open this file in my editor* actions;
another offers a *refresh my data now* command. Hard-coding either
would be absurd, and dropping them would make the manager a
downgrade from the trays it replaces.

So the registry stores an optional **`actions`** list per
project, shown as entries in the project's right-click menu (the
user, 2026-12-04; the tray keeps no per-project menu). Each action
is a label plus one of three kinds; the stored shape is
[LWSM-1029 § 4.1](specs/LWSM-1029-custom-actions.md#41-the-stored-shape--projectsjson):

| Kind | Meaning | Covers |
|---|---|---|
| `open_file` | open a path in the desktop's default handler | “open this project's notes file” |
| `open_url` | open a URL, with the project's port set on it when `with_port` is ticked | project-specific pages beyond the root |
| `run_command` | run an argument vector in the project directory, its output in the project's log | “refresh this project's data now” |

Rules that keep this from becoming a security hole or a support
burden:

- Actions are **user-authored**, never invented by the Scanner.
  Detection never writes an `actions` entry — a manager that
  discovers commands in a project and offers to run them is a
  different, much riskier product. This is enforced by **type**,
  not by convention: a scan produces a *detected-only* record that
  structurally has no `actions` field, so no future merge can
  promote scanned content into an executable one by forgetting.
- **`open_url` is parsed, not concatenated.** `QUrl`, scheme
  restricted to `http`/`https`, no user name or password, and the
  port set via `QUrl.setPort()`. Substituting a port into a string
  before parsing turns a bad value into
  `http://localhost:0@evil.example/`. A `with_port` page on a server
  the app did not start asks Open's disclosure question first.
- **`open_file` stays inside the project** — canonicalised and
  `commonpath`-checked — and refuses desktop entries and anything
  with the execute bit. `QDesktopServices.openUrl` *launches* those
  rather than displaying them, and a `.desktop` file is exactly
  what a hostile repo ships.
- **`run_command` uses an argument vector**, never a shell
  string, per `docs/standards/coding-overrides.md § O4`.
- **A command not confirmed in this app asks once** before it
  runs, naming the project and the exact command. Saving it in the
  *Custom actions…* window confirms it; a command that arrived any
  other way, or whose script changed since, asks. Which files count as its
  script is in LWSM-1029 § 4.7. The confirmations
  live in `trust.json` (§ Persistence).
- **`run_command` has a lifetime, not just a launch.** It runs in
  its own session and is stopped as a group after a fixed
  **60 seconds**; a second command of the same project is refused
  while one runs; it gets the same environment a launcher gets,
  `PORT` and `LWSM_MANAGED` included; and it is stopped on app
  quit — unlike a server, which deliberately survives (ADR-0003). A
  command is a task the user asked for now, not a service, so it
  takes no systemd scope.
- An action is disabled while the project is not running only if
  it is marked as requiring the server; the default is that it
  always works, because opening a notes file has nothing to do with
  a running server. **A `with_port` page is implicitly
  server-requiring**: there is no port to set otherwise.
- **Output has a home even when no server is running.** A
  command writes to the project's on-disk log, between two marker
  lines, exactly as a launcher would. A running command is not a
  project state and never changes the row's state word.
- **Authoring happens in a small per-project window**, *Custom
  actions…*, opened from the same menu. It lists what each action
  does, since a menu entry has no hover text here, and names an
  action the file holds that cannot be used, with its reason. That
  action is kept on save, never erased.

## Look and feel

**Moved to [`docs/design-look-and-feel.md`](design-look-and-feel.md)**
(LWSM-1157, 2026-08-20) — the theme layer, the palettes, and the
token contract every widget colours through.

## Accessibility

**Moved to [`docs/design-accessibility.md`](design-accessibility.md)**
(LWSM-1157, 2026-08-20) — who the app is built for, what magnifier
use demands of the layout, the non-negotiables, and the check table
that is the acceptance surface for every accessibility item.

**Both headings stay** so that a citation reading `design.md §
Accessibility` — and there are many, most of them in dated ROADMAP
records that describe what was true when they were written — still
lands somewhere that says where the section went. A citation written
from today on should name the file.

## Data flow

**Startup.** `ProjectController` asks the `Registry` to load
`projects.json`. If the file is absent (first run) it triggers a
scan and presents the result as a confirmation list, each project ticked
(none ticked when systemd could not be asked, since no unit was looked for). An
unticked project is stored as hidden, so a Rescan does not bring it back. It then
starts the **1-second status poll** (default, settings-backed)
and renders.

**The status poll — the dominant loop.** Every tick the
controller takes **one** socket-table
snapshot from `PortProbe` and classifies every known project
against it — one snapshot per tick, never one per project — by
composing two independent sources:

1. What the `Supervisor` knows — do we have a live child for
   this project, and did it exit?
2. What that snapshot shows — is anything listening on the
   project's effective port, which PID owns it, and which ports
   does our own child hold?

A Docker Compose project adds a third, `docker ps`, asked on a worker and
only while there is something to ask about (LWSM-1628 § 4.5). So does a
project whose start script runs Docker Compose, while the holder of its
port cannot be named (§ 4.10 there).

The composition rules, the seven resulting states, and why
probing outranks memory are in **ADR-0004**, which is canonical
for all three; this section does not restate them. Success
criterion 2 requires transitions to appear within 2 seconds, and
worst-case latency is one interval plus probe time — which is why
the interval is 1 second rather than 2. **The snapshot carries its
own budget: ≤ 250 ms for up to 20 projects**, which is what keeps
the 2-second criterion bounded in the one term that grows with the
project count. It is one socket-table read per tick regardless of
how many projects are listed, so the budget is about table size,
not list length; exceeding it is a performance regression, not a
correctness one, and the poll skips a tick rather than queueing.

**Starting a project.** Click Start →

1. **Pre-flight.** `PortProbe` checks the project's effective
   port. If something holds it, the launch is refused with a
   message naming the holder (or saying plainly that the holder
   cannot be inspected — see *Error handling*). The user can pick
   another port and retry.
2. **Spawn.** `Supervisor` runs the project's own launcher, or the
   command the user chose with **Start command…** (LWSM-1314), from
   the project directory, in a new session, with `PORT` set to
   the effective port and `LWSM_MANAGED=1` so the sibling
   suppresses its own tray (ADR-0002, ADR-0003, ADR-0006). Where
   the project has a browser chosen, `BROWSER` names it, so a page
   the project opens itself opens there (LWSM-1586). Where the app
   could make the project's private link folder, `LWSM_OPEN_URL_FILE`
   names the file Open reads a fresh login link from (LWSM-1587,
   ADR-0006). These are the
   whole of what this app adds to the environment — ADR-0003's
   allowlist governs the rest. A `systemd` project gets no
   `BROWSER`. Where the user set the port and the command is a
   framework's that ignores `PORT`, the port is also added to the
   command as that framework's own argument (ADR-0002's amendment,
   LWSM-1629). In a `php -S` command it replaces the port there
   (LWSM-1628).
   A chosen command is split as a shell splits a line and run
   without a shell. A new one is asked about once, as a changed
   launcher is (ADR-0003), and one that cannot be split refuses the
   start rather than running the detected launcher.
   **A `systemd` project with no chosen command takes a different
   path** after a pre-flight that refuses less (ADR-0003 § Service-managed projects):
   the launcher is
   `systemctl --user start <unit>`, and because systemd starts the
   unit in its own environment rather than the caller's, **both
   variables travel in the drop-in** — `Environment=PORT=…` and
   `Environment=LWSM_MANAGED=1`, with the Open link file's
   `LWSM_OPEN_URL_FILE` where there is one (ADR-0006) — not in a
   spawn environment there isn't one of. The manager supervises no
   child of its own, so steps 3 and 4 read the unit's journal and the socket table
   instead (ADR-0003 § Service-managed projects; LWSM-1028).
   **So does a Docker Compose project** (LWSM-1628): a worker checks
   that Docker answers and that no other folder's containers would be
   replaced, then runs `docker compose … up --detach`. The row reads
   `starting` until Docker shows the server, or shows none once that
   command has ended.
3. **Stream.** Merged stdout/stderr is redirected to a
   per-project log file and tailed into that project's
   `LogBuffer`, which the `LogPanel` renders live (a file rather
   than a pipe, for the reason in ADR-0003).
4. **Confirm.** The project reads `starting` until it binds
   something — **with no deadline**, since bind time is the
   project's own business and two measured projects take ~40 and
   ~45 seconds (ADR-0004 § Slowness is not failure). Binding the
   requested port makes it `running (managed)`; binding a
   *different* port makes it `running (wrong port)` — the project
   ignored the port it was given, and the UI says so rather than
   pretending. So does binding only an address `localhost` does not
   reach (LWSM-1500).
   **Exiting without ever binding makes it `failed`**, with the
   tail of its log as the explanation — a launcher that exits 0
   having bound nothing is failed, because silence is not success.
   Taking a long time is not failure and never becomes it; past the
   soft threshold (**30 s**, or half again the project's learned usual
   time when that is later, LWSM-1403) the row reads `starting` and,
   after the port, `slow — 42s`.

**Stopping.** `SIGTERM` to the **process group**, then `SIGKILL`
after the grace period if anything in the group is still alive. A
port still bound after that is a reason to warn, never to signal
(ADR-0003, which is canonical). Stopping a `running (foreign)` server is allowed but
asks for confirmation naming every process that will be
signalled, because the app did not create it (user decision,
2026-08-03; mechanics in ADR-0004). A `systemd` project stops with
`systemctl --user stop <unit>`, and a Docker Compose one with
`docker stop` on its own containers, which removes nothing. A start
script that ran Docker Compose gets both: the signal, then `docker stop`
on what is still up (LWSM-1628 § 4.10).

**Restarting.** Stop, then Start — the same two flows in
sequence, so a restart has no state of its own and no new failure
mode. Where another project claims the port (ADR-0005), or the launcher
is one the Start would refuse, nothing is stopped; where the launcher
needs the user's yes, that is asked first. A `systemd` project uses `systemctl --user restart <unit>`
instead, because delegating the sequencing to systemd avoids
racing its own restart policy. ADR-0003's verb table is canonical
for both.

**Rescan.** The user presses Rescan → `Scanner` re-walks the
roots → `Registry` merges the result against the stored list and
reports what is new, missing, or changed. User edits are never
silently overwritten (ADR-0005).

## Cross-cutting concerns

### Error handling

Every failure has a visible home: a project-scoped failure shows
on that project's row and in its log panel; an app-scoped failure
(config unreadable, scan root missing) shows in the notice strip
at the foot of the window (LWSM-1345, LWSM-1579). Nothing is swallowed, and nothing is reported as success
that was not verified — the two shapes this app must get right
are:

- **A port reassignment a project ignored.** The manager sets
  `PORT`, and a port argument where a framework needs one, but a
  launcher that hard-codes its port will bind the old one anyway. The
  poll detects the mismatch and the project enters `running (wrong port)` — ADR-0004's state name, used
  everywhere; "not honouring the port contract" is what the UI
  explains it as, never a second state. The row carries the port
  it actually bound, and is never shown as running on the
  requested port (ADR-0002).
- **A port holder that cannot be named.** `psutil` resolves the
  owning PID only for processes this user can see — verified on
  this machine 2026-08-03, where 5 of 11 listening sockets were
  attributable and 6 were not. When the PID is unavailable the
  message says the port is held by a process this user cannot
  inspect, rather than inventing an owner or asserting who owns
  it.

Failures during spawn (missing launcher, non-executable script,
launcher exits immediately) all land in the same `failed` state
carrying the log tail, so the UI has one story to tell.

### Observability

Three layers. **Per-project, on disk:** each launched server's
merged output goes to
`$XDG_STATE_HOME/localwebservermanager/logs/<project>.log`
(falling back to `~/.local/state` when that variable is unset or not
absolute)
(ADR-0003), capped at the `log_max_mib` setting, 5 MiB unless changed, with
one rotation. **Per-project, in
memory:** the `LogBuffer` ring holds the last 2000 lines (`logbuffer.MAX_LINES`; no setting) tailed from that file, live in the panel and retained after
exit so a crash can be read after the fact. **A log file belongs to
the project, not to one launch.** A server this manager never
launched — `running (foreign)` — contributes no *server* output, so
the panel says the server's output is unavailable rather than
showing an empty view; the file still exists and still receives
that project's `run_command` output (§ Custom project actions). **App-level:** the
manager's own log at
`$XDG_STATE_HOME/localwebservermanager/app.log`, INFO by default,
rotating at 1 MB with 5 kept — every spawn, signal,
`systemctl` verb, `docker stop`, port-probe
failure and config write, so "why did it say that?" is answerable
later.

No metrics, no telemetry, nothing leaves the machine.

### State management

One `ProjectController` owns runtime state; the UI is a pure
function of it, refreshed via a single Qt signal. There is no
second store and no UI-held copy that could disagree.

The one exception is the **optimistic overlay**, and it is
bounded so it cannot become that second store: when the user
presses Start or Stop, the controller marks that project
`starting` or `stopping` **immediately**, before the next poll,
so the button feels responsive. The overlay lives on the
controller (not in a widget), holds one label per project the
user acted on, and each is
**discarded when a poll reports the state the action was heading
for** — `running` for a start, `stopped` for a stop. Not on any
derived state: a server that has not finished binding reads as
`stopped`, so discarding on that would drop a `starting` overlay
on the very next tick and the button would flicker back.

There is no timeout on it: a slow start keeps the overlay until a
poll reports it running, because nothing here may time out into a
wrong state (ADR-0004 § Slowness is not failure).

**A poll is evidence only about what was done before it was sent.** One
already out when the user clicks shows the project as it was, so it ends
nothing. The rule has three uses:

- A systemd Restart is one command that stops the old server first, so a
  poll counts only from when that command has ended. So for a systemd Stop:
  the port of a server that never came up is free before it has begun.
- A stop that has reported is over. The next poll ends `stopping`
  whatever it shows: something else may have taken the port already.
- A command that ends after a later click on the same project changes
  nothing on the row. If it failed, the log says so.

Other things end it, and each is an observation rather than a
timer: a stop that is over while the port table cannot be read; the
project leaving the list, which a rescan can do; a
project with no port, which has nothing to wait for but a systemd
command at work, and whose
honest answer `unknown` is already available; and, for a start
only, the supervisor reporting that the child exited, or a
systemd unit reporting `failed` or `inactive` after systemd
accepted the start — each is ADR-0004's `failed`. A reap the poll
found is evidence only about the child that was there when that
poll's process work began, so it does not end a Start clicked
after that. One found while a poll was out is judged by the next poll,
since that one may still show the child's port. So is one whose poll
could say nothing of the row. A port or socket set
while a poll was out reads `unknown` until the next.

Runtime state is **derived, never remembered across restarts.**
Closing and reopening the app re-derives every status from the
live socket table, which is what makes success criterion 3
(truthful status across app restarts) achievable. The one
exception is `started.json` (LWSM-1428): it records the servers
this app started, so that a relaunch knows a server still running
as its own. What else is kept is listed under § Persistence.

Threading: probing and process I/O do not block the UI. Output
reading happens on a reader thread per running project and
crosses into the UI via queued signals; the socket-table probe
runs on a worker so a slow `psutil` call cannot freeze the
window. One exception: a start asks on the window's thread whether
`systemd-run` works, for up to 2 s where it hangs (ADR-0003).

### Persistence

These files live under XDG paths, and `scan-roots` is
deliberately not JSON:

- `~/.config/localwebservermanager/projects.json` — the registry:
  one record per project (path, display name, launcher, the
  user's start command (`launcher_override`), declared
  port, port override, `confirmed_port`, runtime kind, hidden
  flag, notes, `actions`, `browser` (a desktop-entry id),
  `socket_path` (the unix socket it serves on, LWSM-1020),
  `start_at_login` (LWSM-1027), `added` timestamp), plus a
  `schema_version`. The `added` timestamp is what breaks a
  duplicate-port tie (ADR-0005).
- `projects.json.bak` beside it — the registry as it was when the
  app started, written by the first save of each run (LWSM-1039).
  When the registry cannot be read and this exists, startup asks
  whether to restore it; yes copies the unreadable file to
  `projects.json.damaged-<time>` and restores the backup in its
  place, and no leaves both untouched.
- `projects.json.edited-<time>` beside it — the registry as it was
  changed outside the app while the app ran, kept by the save that
  then replaced it; the message banner names it (LWSM-1434).
- `~/.config/localwebservermanager/settings.json` — poll
  interval, log cap, theme choice, text-size percentage, and the
  window geometry keys `width` / `height` / `x` / `y` /
  `maximized` (ADR-0007), `single_key_shortcuts`, whether `/`
  and the number keys act (LWSM-1475), and `error_markers`, the
  strings that make an output line an error (LWSM-1036; default
  `Traceback`, `ERROR`, `CRITICAL`, `Exception`; an empty list leaves
  only the exit rule), `update_check` and `update_skip` (LWSM-1548),
  `update_window_width` / `update_window_height`, the Update
  window's size once the user resizes it (LWSM-1582),
  `tray_notice_shown`, whether the one-time "still running in the
  tray" notice has been shown (LWSM-1017), and `language`, a code
  such as `de` or `pt_BR`, or `null` to follow the system
  (LWSM-1554). A file without
  the key gets the default.
  It carries its own
  `schema_version` on the same terms.
- `~/.config/localwebservermanager/themes/` — the themes the user
  imported, one checked file each, named by an id made from the
  theme's name. A file that cannot be used is named in a notice at
  start and the app opens in Midnight if it was the chosen one
  (LWSM-1630).
- `~/.config/localwebservermanager/trust.json` — which launchers
  the user confirmed at ADR-0003's trust gate: the resolved project
  path and the launcher fingerprint confirmed for it, the custom
  commands confirmed for it under `commands` (LWSM-1029), plus a
  `schema_version`. Written 0600 (LWSM-1046). **Anything it cannot
  read is trusted nothing**, so losing or corrupting it only means
  being asked again — which is why a newer schema is refused rather
  than migrated.
- `started.json`, in the state directory
  (`$XDG_STATE_HOME/localwebservermanager/`) — the servers this app
  started and has not seen end, so a relaunch adopts them back
  ([LWSM-1428](specs/LWSM-1428-remember-started-servers.md)). A file
  that cannot be read adopts nothing.
- `~/.config/localwebservermanager/scan-roots` — where to look
  for projects. One absolute directory per line, `#` comments,
  `~` expanded, order preserved because it is the walk order. A
  relative line is skipped and never saved (LWSM-1465). **No
  `schema_version`, and that is the point**: it exists to be
  hand-edited before there is a window to edit it in, and it is
  the setting that decides whether the app finds anything at all.
  An empty file means "use the default" — the format has no way
  to say "scan nowhere" (LWSM-1213).
- A **profile**, written by *File > Export profile…* to a file the
  user names — a `projects.json` (`schema_version` 1) with three
  optional top-level keys (LWSM-1558): `preferences`, the portable
  `settings.json` keys `theme`, `text_scale`, `poll_interval_ms`,
  `log_max_mib`, `single_key_shortcuts`, `error_markers`,
  `update_check` and, once one is chosen, `language` (never the geometry, `update_skip`, the Update
  window's size or `tray_notice_shown`); `scan_roots`, a capped
  list of absolute folders (`profile.MAX_PROFILE_SCAN_ROOTS`); and
  `imported_theme`, the theme in use when the user imported it
  (LWSM-1630). *Import profile…* merges the projects, adds
  each new folder that exists here after the current ones, up to that
  cap, and
  asks one yes/no question before applying the preferences. An
  older build reads the three keys as unknown and imports the projects
  only.

**The scan roots stay in their own file now that the Settings
dialog exists** (LWSM-1018, settled with the user 2026-08-21).
The dialog edits it in place through `save_scan_roots` rather
than copying the roots into `settings.json`, so there is one
owner and no migration to write.

There is no slow-start threshold to persist. ADR-0004 § Slowness
is not failure deleted the 15-second `starting` deadline on
measured evidence, so a setting for it would re-introduce the
defect that ADR reversed.

**`confirmed_port` is an observed fact, not runtime state**, and
that is why it is persisted while a project's status is not
(§ State management). It records what a project was *seen* to
bind, so the static rules matter only until a project's first
successful run; discarding it at exit would make every restart
re-guess a port the app already measured.

**`actions` is executable content in a hand-editable file.**
It is user-authored by definition — the Scanner cannot produce it
(§ Custom project actions) — but **user-owned is not the same as
trusted**, and ADR-0007 is the precedent: it treats the equally
hand-editable `settings.json` as input to be type-parsed before
use, because a hand-editable file is also an attacker-editable
one. So `actions` is validated before use (`actions.parse`) —
argv must be a non-empty list of strings, `open_url` must parse as
`http`/`https`, `open_file` must resolve inside the project — and
an action failing any of those is left out of the menu and named
in the *Custom actions…* window, never run. It is kept as written,
so a save cannot erase what the user wrote. What the file's user-authored status buys is
narrower than trust: it is why the Scanner may never write an
`actions` entry, not a reason to skip validating one.

Both are written atomically and version-checked on load;
**ADR-0005 is canonical for the mechanics** and this section does
not restate them. No database — at this scale the merge is a
dictionary walk, and a human-readable file that can be hand-fixed
is worth more than query capability.

Nothing is ever written **into** a sibling project directory —
that constraint is in `docs/discovery.md § Out of scope` and is
enforced by the Scanner being read-only.

## Architecture Decision Records

ADRs for non-obvious choices live in
[docs/decisions/](decisions/) — one file per decision, sequential
numbering, and **never silently rewritten after acceptance**. A
decision that new evidence changes gets a dated amendment section
inside its own file, keeping the original reasoning readable
beside what replaced it; ADR-0004's *Slowness is not failure* is
the worked example. Superseding an ADR outright means a new
number, not an edit to the old one. Nothing here is edited to
make past reasoning look better than it was.

- [ADR-0001](decisions/0001-record-architecture-decisions.md) —
  Record architecture decisions.
- [ADR-0002](decisions/0002-port-contract.md) — The `PORT`
  contract, its pre-flight availability check, and honest
  degradation when a project does not honour it.
- [ADR-0003](decisions/0003-launch-via-project-scripts.md) —
  Launch each sibling's own script via `subprocess` in a new
  session, not `QProcess`.
- [ADR-0004](decisions/0004-runtime-truth-from-probing.md) —
  Derive running state by probing the socket table; adopt and
  guard foreign servers.
- [ADR-0005](decisions/0005-registry-and-rescan.md) — A persisted
  registry whose merge rules never discard user edits.
- [ADR-0006](decisions/0006-managed-mode-signalling.md) —
  `LWSM_MANAGED`, so a sibling suppresses its own tray icon when
  this manager launched it.
- [ADR-0007](decisions/0007-window-geometry-and-centering.md) —
  Window geometry, and why restoring a position under Wayland
  goes through KWin rather than `move()`.
- [ADR-0008](decisions/0008-updates-reach-users.md) — The
  AppImage updates itself from signed GitHub releases, rather
  than through OneUp.

## Sign-off

- [x] Architecture diagram drafted (mermaid renders cleanly).
- [x] Component list captures every box in the diagram, with
  main responsibility per box — re-checked after the theme layer
  and custom actions were added.
- [x] Data flow described.
- [x] Cross-cutting concerns each have a one-paragraph
  treatment.
- [x] At least one ADR per non-obvious choice written.
- [x] **User has approved this document and the ADRs.**
  Date: 2026-08-03 — covering the document as it stood then.
  §§ Custom project actions, Look and feel and Accessibility and
  ADR-0006/0007 were added afterwards and gated by the 2026-08-06
  cold-eyes loop rather than by that approval.

Once approved, proceed to Phase C — write the five
`docs/standards/*.md` files (`coding`, `commits`, `dependencies`,
`documentation`, `testing`), populate `ROADMAP.md`, and write
specs for the first 1–3 roadmap items.

## Cold-eyes loop log

Rows live in `reviews/design-loop-log.md`. That file is not published.
