<!-- ants-spec-format: 1 -->
# LWSM-1023 — Recognise seven more kinds of web project

**Status:** accepted (2026-12-07).
**Kind:** feature.
**Source:** ROADMAP LWSM-1023 (user-2026-08-03; built from public sample projects, user decision 2026-12-07).
**Pairs with:** LWSM-1006 — this item amends its § 4.4, § 4.6 and INV-6 (§ 11).
**Blocked by:** LWSM-1558, for build order only: both edit `registry.export_profile`.

Layman: a scan now also finds Laravel, Rails, Django, Hugo, Jekyll, Go and ASP.NET
Core projects, and Astro sites get Astro's port, so the app is useful on
machines other than its author's.

## 1. Goal

After this ships, a scan lists a project of each of these kinds with a
launcher the trust gate can check, and a port: the one the project declares
where a rule can read it, else the framework's documented default, labelled
as a default. A Start command the user types for one of these servers in
a § 4.6 shape is accepted by the trust gate too. Every project 0.7.0
already detects keeps its detected kind, command and port unless it
carries one of the new markers (§ 4.2) or Astro evidence (§ 4.3), and
0.7.0 still reads every file 0.8.0 writes (§ 13).

## 2. Problem

1. **Detection reaches five shapes.** `scanner._detect` tries a systemd
   unit, `start.sh`/`run.sh`, `package.json`, `serve.py`/`server.py`/`app.py`
   and `serve.mjs`/`serve.js`. A Django, Laravel, Rails, Hugo, Jekyll, Go or
   ASP.NET Core project matches none of them and is not listed, or matches
   the wrong one: the Laravel skeleton ships a `package.json` whose `dev`
   script starts Vite, so `scanner._match_node_package` offers `npm run dev`,
   which serves the page assets and not the site.
2. **The trust gate refuses these servers even when typed by hand.**
   `trust.launcher_path` names a file for an `argv[0]` holding a `/`
   (`./start.sh`) and for a two-element `<interpreter> <file>`, and nothing
   else, and `Supervisor.check_launcher`
   refuses every other shape except `npm run <script>` (LWSM-1228). So
   `python3 manage.py runserver`, entered as the project's Start command,
   is refused as "a launcher shape this manager cannot check".
3. **Three framework defaults.** `scanner.FRAMEWORK_DEFAULTS` holds Vite,
   Django and Flask. An Astro site is detected through `npm run dev` and
   comes back *unknown* or as Vite's 5173 while it serves on 4321.

## 3. Scope decisions (agreed with the user)

- **This item builds Laravel, Rails, Django, Hugo, Jekyll, ASP.NET Core and
  Go detection, and Astro's default port** (user, 2026-12-07).
- **Rules are built from public sample projects** (user, 2026-12-07), since
  no project on the author's machine needs them. § 4.9 names each sample.
- **The app serves general users** (user, 2026-12-07). The spec and its
  fixtures use generic names only.
- **Docker Compose and the plain PHP built-in server are split out to
  LWSM-1628** (user, 2026-12-07). Reasons in § 8.
- **Framework rules match before `package.json`** (user, 2026-12-07). A framework's own entry file is stronger evidence of the server
  than a `dev` script, which in a mixed project usually runs the asset
  watcher.
- **Passing the port on the command line is not this item's** (user,
  2026-12-07). Laravel, Django, Hugo, Jekyll, ASP.NET Core and Astro ignore
  `PORT`; LWSM-1629 passes each a port override as its own argument, by
  ADR-0002's amendment.
- **Commands are run from the `PATH`**, as launcher rule 3 runs `python3`
  today (drafting): no project virtualenv or version manager is chosen.
- **New `LauncherKind` values, no new `PortRule` member, no schema bump**
  (drafting; § 4.8, § 13).
- **The sample projects are read, never run** (user, 2026-12-07): the defaults cite each framework's documentation.

## 4. Design

### 4.1 The new launcher rules

Launcher rule numbers are ids, as port rule and invariant numbers are:
rules 0 to 4 keep theirs, the new ones take 5 to 11, and § 4.2 states the
order they are tried in. Every path is at the project root unless shown
with a directory. A *regular file* is one that is not a symlink. A root file is judged by
`scanner._is_plain_file`; a path holding a directory (`bin/rails`,
`config/application.rb`) is read through `scanner._read_project_file`,
whose `scanner._open_source` refuses a symlink in any component (LWSM-1332),
because `_is_plain_file`'s `lstat` follows a symlinked directory.

| # | Matches | `kind` | `argv` | Trust file (§ 4.6) |
|---|---|---|---|---|
| 5 | regular file `artisan` | `PHP` | `("php", "artisan", "serve")` | `artisan` |
| 6 | executable regular `bin/rails` and regular `config/application.rb` | `RUBY` | `("./bin/rails", "server")` | `bin/rails` |
| 7 | regular file `manage.py` | `PYTHON` | `("python3", "manage.py", "runserver")` | `manage.py` |
| 8 | the file `trust.hugo_config` names (§ 4.6), when it is a regular file | `HUGO` | `("hugo", "server")` | that file |
| 9 | regular `_config.yml`, and a regular `Gemfile` with a `gem` line naming `jekyll` or `github-pages` | `RUBY` | `("bundle", "exec", "jekyll", "serve")` | `Gemfile` |
| 10 | exactly one regular `*.csproj`, and its text holds the SDK name `Microsoft.NET.Sdk.Web` as a whole token | `DOTNET` | `("dotnet", "run", "--project", "<name>.csproj")` | that `.csproj` |
| 11 | regular `go.mod`, and at least one root `*.go` file (not `*_test.go`, nor one named `_*` or `.*`, which the go tool ignores) whose first `package` clause is `package main` | `GO` | `("go", "run", ".")` | `go.mod` |

`HUGO_CONFIG_FILES` is `hugo.toml`, `hugo.yaml`, `hugo.yml`, `hugo.json`,
then the names Hugo read before 0.110, `config.toml`, `config.yaml`,
`config.yml`, `config.json`: Hugo's own order, so the gate names the file
Hugo reads.
A `config.*` name counts only beside an `archetypes` directory, because a
bare `config.toml` is common to many tools.
Source: https://gohugo.io/configuration/introduction/ and
`ValidConfigFileExtensions` in
https://github.com/gohugoio/hugo/blob/master/config/configLoader.go

Rule 9's `gem` test reads a line whose first word is `gem`, after
`scanner.strip_comment`, and needs the quoted gem name to be exactly
`jekyll` or `github-pages`: `gem "jekyll-feed"` alone is not evidence.

Rule 10 counts `.csproj` files in one listing of the project directory
(§ 4.5). Two or more is not a match, with the reason "holds N project
files; set a Start command". Nor is a name with an unprintable character: it
is the one part of a detected `argv` taken from the project, and a lone
surrogate in it could not be saved. A listed name that holds one is escaped
in a skip reason, as a candidate's name is.

A marker of rules 5, 7, 8 or 11 that is there but is not a regular file is not
a match, with a reason, as a symlinked `start.sh` is.

Rule 11 checks at most `MAX_GO_FILES = 32` root `.go` files, in name order
with `main.go` first, and stops, with a reason, after the file that brings
the characters read to `MAX_GO_CHARS = 512 * 1024`: 32 files at the per-file
cap could spend most of the scan's budget. It takes `go.mod`, not a `.go`
file, as the trust file: `go run .` builds every file of the package, and
`go.mod` is a fixed name whose change can alter what runs (its `toolchain`
and `replace` lines). It is not the only such name: a `go.work` can redirect
rule 11's command, and a `.bundle/config` rule 9's, and the gate watches
neither.

### 4.2 Match order

`scanner._detect` tries, first match wins:

```
0 systemd, 1 start.sh/run.sh,
5 Laravel, 6 Rails, 7 Django, 8 Hugo, 9 Jekyll, 10 ASP.NET Core, 11 Go,
12 plain PHP (LWSM-1628 § 4.1),
2 package.json, 3 serve.py/server.py/app.py, 4 serve.mjs/serve.js,
13 Docker Compose (LWSM-1628 § 4.3)
```

- Rules 0 and 1 stay first: a unit systemd already runs, and the author's
  own script, outrank any inference.
- Among 5 to 11 the order matters only for a directory holding two
  frameworks' markers. Laravel and Rails come first because their markers
  (`artisan`, `bin/rails`) are the least likely to appear by accident;
  Hugo before Jekyll because a Hugo site may carry a `Gemfile` for tooling.
- **What changes for an existing user:** a project 0.7.0 detected through
  rule 2, 3 or 4 that also carries a marker of rules 5 to 11 is detected by
  the new rule after the 0.8.0 rescan. Its `argv` changes, so the trust gate
  asks again before its next Start (ADR-0003's re-arm), showing the new
  command. A project with none of the markers is unaffected (INV-6).
  A stray `manage.py` is such a marker: beside `serve.py` or `serve.mjs` it
  now gives `python3 manage.py runserver` on 8000 (§ 7, § 11).

### 4.3 Where each kind's port comes from

The new launcher's own port (`_Launcher.port`) first, then
`scanner._settle_port`'s other sources.

**For rules 5 to 10 such a source outranks the framework's default only where
the detected command would serve on it** (`_Launcher.outranks_default`):

- **A compose file never does.** It describes containers, not what
  `manage.py runserver` binds. A Django project whose compose file runs only
  its database would get 5432, and the app would take the running database
  for the project.
- **`PORT` in `.env` or `.env.local` does for Rails alone**, which reads
  `PORT` and is started with it set. The other five frameworks ignore it.
- The README ranks below every default already.

A source the command would not serve on is not a conflict either, whether the
port in use is the default or one the project declares: it does not disagree
about where this command listens (LWSM-1631). The README's number is one when it
differs. Rules 0 to 4 and rule 11, which has no default, rank these sources and
report their conflicts as before. For them too a compose file offers only a web
service's port, never a database's (LWSM-1628 § 4.3).

| # | Port-bearing content | Rule recorded | Default (port rule 3) |
|---|---|---|---|
| 5 | `.env`, a line `SERVER_PORT=N` | `ASSIGNMENT`, source `.env` | Laravel 8000 |
| 6 | none | | Rails 3000 |
| 7 | none | | Django 8000 |
| 8 | none | | Hugo 1313 |
| 9 | `_config.yml`, a top-level `port: N` | `ASSIGNMENT`, source `_config.yml` | Jekyll 4000 |
| 10 | `Properties/launchSettings.json`, below | `EXPLICIT`, source that path | ASP.NET Core 5000 |
| 11 | the root main-package `.go` files, a line that listens first, then file-major in rule 11's order | `EXPLICIT` or `ASSIGNMENT` | none |
| 2 | unchanged, plus Astro evidence (below) | unchanged | Astro 4321, else Vite 5173 |

Rules 5 and 9 use narrow patterns, not port rules 1 and 2, because the
general rules misread those files:

```python
# Laravel's .env also holds DB_PORT=3306, REDIS_PORT=6379 and MAIL_PORT, each of
# which port rule 2 accepts. Only the variable `artisan serve` reads counts.
_LARAVEL_PORT = re.compile(
    r"""^\s*(?:export\s+)?SERVER_PORT\s*=\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$"""
)
# Jekyll's _config.yml may hold livereload_port, which port rule 2 accepts.
# Only the top-level key `port`, at column 0.
_JEKYLL_PORT = re.compile(r"""^port\s*:\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$""")
# Go's net/http takes an address string: ":8080", "localhost:8080".
_GO_ADDRESS = re.compile(
    r"""["`](?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])?:(\d{1,5})["`]"""
)
```

- **A byte order mark** at the start of a file is dropped by the shared reader,
  `scanner._read_lines`, so it hides the first line from no rule (LWSM-1631).
- **Rule 11** takes the first port on a line that starts a server, in any
  main-package file, over every other line, because the first address in a Go
  file is often a database's or a cache's (LWSM-1631). Such a line calls
  `ListenAndServe`, `Listen`, `Run` or `Start`, or one of them with `TLS`
  after it, with the address as a literal, or sets `Addr` inside an
  `http.Server` literal; `Addr` elsewhere may be a cache client's. Where no
  such line names a port, it offers each line to port rule 1, then port rule 2,
  then `_GO_ADDRESS` (recorded `EXPLICIT`), through `scanner._scan_source`. Port
  rule 2 already reads Go's `port := "8080"` through its `:` separator.
- **Rule 10** parses `launchSettings.json` through `scanner._read_bytes` and
  `json.loads`, catching what `_match_node_package` catches and
  type-checking each container. It takes the first entry of `profiles`, in
  document order, whose `commandName` is `"Project"` (the one `dotnet run`
  uses), splits its `applicationUrl` on `;`, and takes the port of the first
  `http://` URL, else of the first `https://` one, matched once at its start; a
  URL over `MAX_SOURCE_LINE_CHARS` gives none. Source:
  https://learn.microsoft.com/en-us/aspnet/core/fundamentals/environments
  - Comments and a trailing comma are dropped first (`scanner._plain_json`), for
    this file only, because `dotnet run` allows both: `JsonCommentHandling.Skip`
    and `AllowTrailingCommas` in
    https://github.com/dotnet/sdk/blob/e7832726a841272552133f44e268b693743316ad/src/Microsoft.DotNet.ProjectTools/LaunchSettings/LaunchSettings.cs
    (read 2026-12-22; the 8.0.4xx, 9.0.3xx and 10.0.1xx branches say the same).
  - **An https port is reported like an http one**: it is the port the server
    holds, so the row's state and Start's port check are right before the first
    run. Open and the health check ask the running server which of the two it
    speaks (LWSM-1632).
- **Astro** is evidence for rule 2's default when `astro` is an exact key of
  `dependencies` or `devDependencies`, or a whole word in the chosen script:
  the two tests Vite's evidence uses. Astro is checked before Vite: an Astro
  site may list `vite` too, and serves on Astro's port.

`scanner._one_port`'s two-ports-means-none rule does not apply to these:
like the launcher's own lines today, the first match wins.

### 4.4 Framework defaults

`FRAMEWORK_DEFAULTS` gains six entries. Each `source` is the name shown in
the row's provenance (port 3000, "a framework default", `Rails`).

| Name | Port | Evidence | Source |
|---|---|---|---|
| `Astro` | 4321 | § 4.3 | https://docs.astro.build/en/reference/cli-reference/ |
| `Laravel` | 8000 | rule 5 matched | https://artisan.page/11.x/serve |
| `Rails` | 3000 | rule 6 matched | the `config/puma.rb` that `rails new` writes: `port ENV.fetch("PORT", 3000)` |
| `Hugo` | 1313 | rule 8 matched | https://gohugo.io/commands/hugo_server/ |
| `Jekyll` | 4000 | rule 9 matched | https://jekyllrb.com/docs/configuration/options/ |
| `ASP.NET Core` | 5000 | rule 10 matched | Kestrel's default with no URL configured |

Rule 7 reuses Django's 8000
(https://docs.djangoproject.com/en/stable/ref/django-admin/#runserver).
A default applies only to the rule that matched: rule 3's Django evidence
(`scanner._python_framework`) is unchanged.

### 4.5 Listing the project directory

Rules 10 and 11 need names the rules do not know in advance. A new
`scanner._root_files(candidate, suffix, deadline, note)` makes one
`os.scandir` of the candidate, keeps entries whose name ends in `suffix`
and whose `is_file(follow_symlinks=False)` is true, checks the deadline per
entry, stops at `MAX_ROOT_ENTRIES` entries with a reason, and returns the
names sorted. It lists one directory and recurses into nothing, so
`design.md` § Detection rules' "nothing recurses into a candidate" holds.
Each file it names is then read through `_read_project_file`.

### 4.6 The trust gate learns the new shapes

`trust.py` gains one table, consulted by `launcher_path` before its
existing two-element interpreter form:

```python
HUGO_CONFIG_FILES: tuple[str, ...] = (
    "hugo.toml",
    "hugo.yaml",
    "hugo.yml",
    "hugo.json",
    "config.toml",
    "config.yaml",
    "config.yml",
    "config.json",
)

# A known command prefix, and where its file is: argv[i], a fixed name, or a
# function of the project and the command. Further arguments may follow the
# prefix, except where that function refuses them; they are part of the
# fingerprinted argv like every other argument.
_SHAPES: tuple[
    tuple[
        tuple[str, ...],
        int | str | Callable[[Path, tuple[str, ...]], str | None],
    ],
    ...,
] = (
    (("python3", "manage.py", "runserver"), 1),
    (("php", "artisan", "serve"), 1),
    (("bundle", "exec", "jekyll", "serve"), "Gemfile"),
    (("go", "run", "."), "go.mod"),
    (("dotnet", "run", "--project"), 3),  # needs argv[3]
    (("hugo", "server"), lambda project, _: hugo_config(project)),
    (("php", "-S"), _php_file),  # LWSM-1628 § 4.1: one exact form only
    (("docker", "compose", "up"), _compose_file),  # LWSM-1628 § 4.4
    (("make",), _makefile),  # below
)
```

Each entry in the code holds a third value, how the command takes a port
(LWSM-1629, ADR-0002's amendment).

`trust.hugo_config(project)` returns the first name of `HUGO_CONFIG_FILES`
present at the project root (`os.path.lexists`, so a symlink counts),
under § 4.1's `archetypes` condition, else `None`. Rule 8 calls it too, so
detection and the gate cannot name different files; `validate_launcher`
refuses a named symlink that leaves the project.

- `launcher_path` returns the named file through `_as_written`, unresolved,
  exactly as for the existing shapes. Rule 6's `./bin/rails` already takes
  the existing `/` branch and needs no entry.
- `Supervisor.check_launcher` is unchanged: a named file goes through
  `validate_launcher` and the unreadable check, and the fingerprint is the
  argv plus that file's bytes under the existing `content` marker
  (`trust.launcher_confirmation`). No new marker, so `trust.json` keeps its
  format.
- A prefix with a different argument in a fixed position matches no shape:
  `python3 manage.py migrate` is still refused, as `bash -x start.sh` is.
- The two-element form names no file when the second word begins with `-`:
  that is an option, whatever file bears its name (LWSM-1628).
- **The two-element form is for programs known to run their first word as a
  file** (`trust._INTERPRETER`: `python3`, `node`, `sh` and their like, with or
  without a version). For any other program a bare word may be a command, a
  target or a script's name: `yarn dev`, `flask run` and `cargo run` would each
  be bound to a project file called `dev` or `run`, which is not what runs. Such
  a command names no file and is refused.
  A few more are known to run a word as a file (`trust._RUNS_BY_ENDING`), some only
  by its ending: `dotnet` for `.dll`, in any case, `java` for `.java`, and `bun` and
  `deno` for a JavaScript or TypeScript file, `bun` also for `.html`. `nodemon`,
  `json-server` and `rackup` take any file. A word with a `:` in it, which may be an
  address to fetch, names none for these.
  **Every other program is refused**, and the refusal offers `./start.sh`: a list of
  the programs that take something else there is never complete.
- **`node app`** is bound to `app`, else `app.js`, `app.json` or `app.node`, as
  Node looks for them (https://nodejs.org/api/modules.html, "File modules"); a last
  `/` changes nothing. A folder is refused for every program.
- **A `..` after a link** is refused for the programs that take `x/..` out of the
  text of a path (`trust._GOES_UP_BY_TEXT`), where that names another file than the
  one the system opens: `node x/../app.js` runs `app.js` wherever `x` leads.
- **A refusal says what to do**: which forms take no options, and `./start.sh`
  for the rest; for a file or folder another account may change, the `chmod`
  that mends it.
- **`<tool> run <script>`** (`trust.is_script_run`) is accepted for `npm`, `pnpm`,
  `yarn` and `bun`, with no further argument. The fingerprint and the question
  cover the script, its `pre` and `post` scripts, and every line of the settings
  files beside it that the tool reads by a fixed name (`trust._FIXED_FILES`); for
  a tool other than `npm` also `package.json`'s `packageManager` and
  `devEngines`. An `.env` file and the `.pnp` files Yarn writes are bound and
  named, and what they hold is not shown. `.pnp.cjs` may be larger than other
  files (`trust.MAX_PNP_BYTES`), since it lists every package. A settings file that
  is a link to an `.env` file is not shown either. Every line of the others is shown,
  and one with more than `trust.MAX_SETTINGS_LINES` is refused, since a yes would
  cover lines nobody was shown.
  A start command typed as `npm start`, `npm stop`, `npm restart` or `npm test`,
  with no further argument, is read as `npm run <that>`
  (`registry.parse_start_command`, LWSM-1641), so it is checked, shown and run as
  one. Where `package.json` lacks that script it is refused: npm would run
  `server.js` for `start`, and the stop and start scripts for `restart`.
  `bun app.ts` is bound to Bun's settings files too, but not to `package.json`,
  which does not choose what it runs. `nodemon` is bound to `nodemon.json` and
  `package.json`, and `json-server` to `json-server.json`: each can name a program or
  a script to run. Each file
  meets `validate_launcher`'s refusals. The short `yarn dev` is refused,
  because a command of Yarn's own called `dev` would run instead of the script.
- **A program written with a path** (`./node_modules/.bin/tsx server.ts`,
  LWSM-1664) is bound to its own file, and to each file of the project that its
  arguments name (`trust.named_files`), up to `trust.MAX_NAMED_BYTES`: source code
  (`trust._SOURCE_ENDINGS`), and what a program known to run its words is given
  without an ending or as its first word. A database or a log is not, or it would
  ask again on every run. A word that is no file is also tried with those endings
  and as a module (`main:app`, `-m app.main`), which may be a package's
  `__init__.py`, and, for a program known to run files, as a folder with an `index`
  or `__main__.py`. The files of `trust._FIXED_FILES` are looked up by the program's
  last name part: a program among them, such as the `app.py` that
  `./venv/bin/flask run` finds by itself, is bound as a named file is, and the rest
  as settings files (LWSM-1692). A script runner's include the whole
  `package.json`. Outside: an option with the file attached (`--config=x.js`), and
  what a folder's own `package.json` names.
- **`make`** is bound to the first of `GNUmakefile`, `makefile` and `Makefile`
  present, the order GNU make uses
  (https://www.gnu.org/software/make/manual/html_node/Makefile-Names.html).
  With an option (`-f`, `-C`) it names no file, since the option may choose
  another.
- **What a yes does not cover.** The app binds what it can name for certain, and
  the question says that it cannot know every file a program reads. Outside:
  - what a bound file runs, includes or names: any program a `start.sh` or a
    makefile starts, an `include`, a `yarnPath`, a `preload` in `bunfig.toml`;
  - a file whose name a setting or the environment chooses, and one in a parent
    folder;
  - a tool's own search beyond the files named here: `.pnpmfile.cjs`,
    `Makefile.sh`;
  - fields of `package.json` other than those above;
  - installed packages. `pnpm run` installs first when they are out of date,
    unless `verifyDepsBeforeRun` says otherwise
    (https://pnpm.io/settings/build#verifydepsbeforerun), and an install may run
    code.
- The Start command window's help and refusal name these commands beside
  `./serve.sh` and `npm run`, since it accepts what `launcher_path` names.
- The trust dialog shows the named file as the resolved path, as it does
  for `serve.py` today. For rule 8 that is the config file, and for rules
  9 and 11 a manifest; the dialog's wording is unchanged.

The table is what a launcher rule may emit: INV-2 holds every rule's argv
to it.

### 4.7 Stopping

Every new kind is stopped as today: `SIGTERM` to the process group, a
grace period, `SIGKILL` (ADR-0003). That is enough for each, because each
runs its server as a descendant in the launcher's group:

- `go run` does not forward signals to the program it builds; the group
  signal reaches both.
- `artisan serve` runs PHP's built-in server as a child, `dotnet run` runs
  the built app as a child, and Django's reloader runs a child Python.
- Rails writes `tmp/pids/server.pid` and removes it on `SIGTERM`. A server
  killed by the `SIGKILL` fallback leaves it (§ 6).

No kind of this item needs a stop command of its own. Docker Compose does,
and has one (LWSM-1628 § 4.7), as has a start script that runs it
(LWSM-1628 § 4.10).

### 4.8 `LauncherKind`, `PortRule` and the profile

`registry.LauncherKind` gains `PHP = "php"`, `RUBY = "ruby"`, `GO = "go"`,
`DOTNET = "dotnet"` and `HUGO = "hugo"`. Django keeps `PYTHON` and Astro
`NODE`: the kind names what runs the server, and nothing in the app
branches on it beyond `SYSTEMD` (`scanner.scan`).

`registry.PortRule` gains nothing: every new reading is an explicit
setting, an assignment or a framework default, and the framework's name
goes in `source`, which 0.7.0 reads as free text.

`registry.export_profile` writes `kind` only when its value is one 0.7.0
knows, `KINDS_BEFORE_0_8 = frozenset({"systemd", "shell", "node",
"python"})`, and `null` otherwise. No import applies `kind`
(`registry.user_half_applied`, `registry._detected_half_cleared`), so
nothing is lost, and 0.7.0's `MainWindow._import_profile`, which refuses a
whole profile on any field reason, accepts it (§ 13).

### 4.9 Building against public samples

Per kind, the build reads one public project and records its shape as a
corpus fixture. The tests use no network.

| Kind | Sample |
|---|---|
| Laravel | https://github.com/laravel/laravel |
| Rails | the app `rails new` generates |
| Django | the project `django-admin startproject` generates |
| Hugo | the site `hugo new site` generates |
| Jekyll | the site `jekyll new` generates |
| ASP.NET Core | the project `dotnet new web` generates |
| Go | the final program of https://go.dev/doc/articles/wiki/ in a `go mod init` module, without its `//go:build ignore` line |
| Astro | https://github.com/withastro/astro/tree/main/examples/basics |

Each download goes into its own empty directory under the project's
scratch folder and is never executed. The scanner is run over it from
outside that directory, with `python -I`. A generator's output comes from
the template in the framework's own repository rather than from running
the generator. A fixture holds only the file names and the lines the rules
read, and its `why` names the sample.

## 5. Invariants

- **INV-1** — Launcher rules are tried in § 4.2's order: a project carrying
  the markers of every rule after its own is detected by its own.
  *Test:* `tests/test_scanner.py::test_launcher_precedence`, its
  parametrisation extended to rules 5 to 11 and `EVERY_MARKER` gaining
  each new marker.
  *Breaks when:* rule 2 is still tried before rule 5, and the Laravel
  fixture, which carries a `package.json` with a `dev` script, comes back
  `NODE`.

- **INV-2** — Every `argv` a launcher rule other than rule 0 emits names a
  file to `trust.launcher_path` or is `npm run <script>`.
  *Test:* `tests/test_scanner.py::test_every_detected_launcher_is_a_shape_the_trust_gate_checks`,
  over the whole corpus.
  *Breaks when:* rule 11 emits `go run .` and `_SHAPES` has no `go run .`
  entry, so `check_launcher` refuses every Go project at Start.

- **INV-3** — The shapes 0.7.0 accepts fingerprint as they did:
  `launcher_fingerprint` of `./start.sh`, `python3 serve.py`,
  `node serve.mjs`, `npm run dev` and `dotnet out/App.dll` over fixed file
  bytes equals a digest recorded from the 0.7.0 code.
  *Test:* `tests/test_trust.py::test_existing_shapes_keep_their_fingerprints`,
  one recorded digest for each.
  *Breaks when:* `_SHAPES` changes which file the two-element form names,
  or a marker changes, and every confirmed project is asked again.

- **INV-4** — A shape matches only on its whole fixed prefix: an argv that
  differs from every prefix in a fixed position names no file.
  *Test:* `tests/test_trust.py::test_a_near_shape_is_still_refused`,
  with `python3 manage.py migrate`, `php artisan tinker` and `dotnet run`
  (no `--project`), in a project holding a regular file named `run`, each
  refused by `check_launcher`; and `::test_a_word_that_is_no_file_is_never_taken_for_one`,
  with `yarn dev`, `flask run` and others beside a file of each name.
  *Breaks when:* matching compares `argv[:2]` only, so `python3 manage.py
  migrate` is fingerprinted as though it were the server.

- **INV-5** — A new shape's file meets `validate_launcher`'s refusals.
  *Test:* `tests/test_supervisor.py::test_a_new_shape_with_a_file_outside_the_project_is_refused`,
  with `manage.py`, `Gemfile`, `go.mod` and `hugo.toml` each a symlink to
  a file outside the project, each refused with `validate_launcher`'s
  "outside the project directory" reason.
  *Breaks when:* a shape returns `None` for a symlinked file, so the
  refusal is the unrecognised-shape one and containment is never checked.

- **INV-6** — Every corpus fixture that existed before this item keeps its
  kind, argv, port, rule and source.
  *Test:* the existing corpus test in `tests/test_scanner.py`, with those
  fixtures' expectations unchanged.
  *Breaks when:* a new rule's marker test is a substring match, and a
  fixture's `app.py` or `serve.mjs` matches rule 7 or 11.

- **INV-7** — Each new kind's fixture is detected with § 4.1's kind and argv
  and § 4.3's port, rule and source.
  *Test:* the corpus test in `tests/test_scanner.py`, one fixture per kind
  from § 4.9 (`laravel-skeleton`, `rails-new`, `django-startproject`,
  `hugo-basic`, `jekyll-new`, `dotnet-web`, `go-wiki`, `astro-basics`),
  plus `astro-with-vite`: `astro` and `vite` both dependencies, detected on
  4321 with source `Astro`.
  *Breaks when:* Vite is checked before Astro, and `astro-with-vite` comes
  back on 5173.

- **INV-8** — Laravel's `.env` gives a port only through `SERVER_PORT`.
  *Test:* corpus fixture `laravel-db-port`: an `.env` holding
  `DB_PORT=3306` and `REDIS_PORT=6379` and no `SERVER_PORT`, detected on
  8000 as `FRAMEWORK_DEFAULT`.
  *Breaks when:* port rules 1 and 2 are run over `.env`, and the project is
  detected on 3306.

- **INV-9** — Jekyll's `_config.yml` gives a port only through a
  top-level `port` key.
  *Test:* corpus fixture `jekyll-livereload`: `livereload_port: 35729`, and
  `port: 4100` indented under another key, detected on 4000.
  *Breaks when:* port rule 2 reads the file, or `_JEKYLL_PORT` admits
  leading space.

- **INV-10** — ASP.NET Core's port is the first `http://` URL of the first
  `Project` profile, or its first `https://` URL when it has no `http://` one.
  *Test:* corpus fixture `dotnet-profiles`: an `IIS Express` profile first,
  then a `Project` profile whose `applicationUrl` is
  `https://localhost:7001;http://localhost:5001`, detected on 5001; and
  `dotnet-https-only`, detected on 7001.
  *Breaks when:* profiles are taken without the `commandName` test (the IIS
  Express port), or the first URL is taken (7001).

- **INV-11** — No file a new rule reads is opened through a symlink, and
  the listing counts no symlink.
  *Test:* `tests/test_scanner.py::test_a_new_rule_follows_no_symlink`: a
  project whose `bin` is a symlink to a directory outside it holding
  `rails`, beside a regular `config/application.rb`, is not detected as
  `RUBY` and has a reason naming `bin/rails` in `skipped`; a project with
  one regular web `.csproj` and one symlinked `.csproj` is detected by
  rule 10 on the regular one.
  *Breaks when:* rule 6 opens `bin/rails` with `open()`, or `_root_files`
  calls `is_file()` with its default `follow_symlinks=True`.

- **INV-12** — An exported profile holds only `kind` values 0.7.0 accepts.
  *Test:* `tests/test_registry.py::test_an_exported_profile_holds_only_kinds_0_7_reads`:
  export a record of every `LauncherKind`; the four 0.7.0 kinds are stored
  as themselves and every other as `null`.
  *Breaks when:* `export_profile` writes `"kind": "php"`, and 0.7.0's import
  refuses the whole profile.

The trust boundary is unchanged in kind: a detected command is data until
the user confirms it (ADR-0003). INV-2, INV-4 and INV-5 state the defences
this item must keep at its new shapes; INV-11 states `_open_source`'s.

## 6. Failure modes

- **The command is not installed** (`php`, `bundle`, `go`, `dotnet`,
  `hugo` not on the `PATH`): the spawn raises `OSError` and the row
  reports it, as for a missing `node` today.
- **The server needs a variable ADR-0003's environment allowlist drops**,
  such as a version manager's `GEM_HOME`, a custom `GOPATH` or
  `DOTNET_ROOT`: the server fails to start and its log says why (§ 9).
- **The server ignores `PORT`** (Laravel, Django, Hugo, Jekyll, ASP.NET
  Core, Astro): a port override is passed as an argument too (ADR-0002's
  amendment). Where that adds nothing, because the command holds an
  argument the table does not know or the npm script is not one plain
  command, an override shows *running (wrong port)*. The user types a
  Start command carrying the port, such as `python3 manage.py runserver
  8001`, which INV-4's prefix rule accepts. An npm script is the exception:
  the gate accepts `npm run <script>` with no further argument
  (`trust.is_script_run`), so a typed command cannot carry its port.
- **The framework moves to the next free port when its own is busy**
  (Laravel's `--tries`, Astro): the pre-flight refuses Start while the
  effective port is held, so this happens only in a race, and the
  post-flight reports the port actually bound.
- **A detection the 0.8.0 rescan changed keeps its old `confirmed_port`**
  (§ 4.2's mixed projects): the first Start asks for the old port, the
  server binds its own, and the post-flight records the new one.
- **Rails left `tmp/pids/server.pid`** after a `SIGKILL`: the next start
  fails, and the log names the file.
- **The first run builds or downloads** (`go run`, `dotnet run`, `bundle
  exec`): the start is slow, which ADR-0004 treats as starting, not failed.
- **A profile with only an `https://` address** (rule 10): Open uses
  `https://`, and the health check asks over it (LWSM-1632). The browser may
  still warn about the development certificate, which is for the user to accept.
- **A Go server whose address is not a literal on the line that listens**, such
  as a constant, a flag or `":" + port`: the first port any line names is
  shown, which may be a database's. A second listener above the main one, such
  as a profiler's, wins too. The first observed run records the port.
- **A Go project whose only `package main` file is excluded by a build
  constraint** (`//go:build ignore`, common for a generator script) is
  detected, and `go run .` fails with Go's own message in the log.
- **A Lumen project** ships an `artisan` file and matches rule 5, but
  `laravel/lumen-framework` registers no `serve` command, so Start fails with
  artisan's own message in the log. The user writes a `start.sh` (rule 1).
- **A layout the rules do not reach**: a Go `main` package under `cmd/`, two
  `.csproj` files, a Hugo site with a bare `config.toml` and no
  `archetypes`, a Jekyll site with no `Gemfile`. Not detected by the new
  rule. A typed Start command passes the gate only in a § 4.6 shape, which
  covers two `.csproj` files (`dotnet run --project <name>.csproj`); for
  the others the user writes a `start.sh` (rule 1).

## 7. Tests

INV-1 to INV-12 each name their test on the invariant, and § 10 lists
them: INV-1, INV-2 and INV-6 to INV-11 in `tests/test_scanner.py`, INV-3
and INV-4 in `tests/test_trust.py`, INV-5 in `tests/test_supervisor.py`,
INV-12 in `tests/test_registry.py`. New fixtures go in
`tests/scanner_fixtures.py`'s `CORPUS`, derived from § 4.9's samples and
holding no downloaded file. `tests/test_trust.py` is created if no trust
test file exists when the build starts.
`tests/test_scanner.py::test_a_framework_default_needs_evidence_the_launcher_can_reach`'s
`node-with-manage` case now expects 8000, by rule 7. Each new test is seen red against
the pre-change tree before the code that passes it lands. INV-3 and INV-6
are conformance tests the pre-change tree already passes, and their
docstrings say so.

## 8. Alternatives considered (and rejected)

- **Docker Compose in this item.** `docker compose up` stops its containers
  on `SIGTERM`, but a container's stop timeout (10 s by default) outlasts
  the 5 s grace, and the `SIGKILL` that follows leaves the containers
  running. Their ports are held by Docker's proxy, outside the process
  group, so the post-flight and ADR-0004's managed state cannot see them.
  Compose needs its own stop verb and liveness reading, as systemd has, and
  many compose files run only a database. Source:
  https://docs.docker.com/reference/cli/docker/compose/up/
- **The plain PHP built-in server.** `php -S` has no file that marks a
  project, no default port and no environment variable: the address is an
  argument, so the app would have to write a port into the command. A
  Start command covers it today.
- **Renumbering the launcher rules into match order.** Rules 2, 3 and 4 are
  cited by number in `design.md`, LWSM-1006 and code comments; ids stay.
- **New rules after `package.json`.** Keeps every 0.7.0 detection, but
  detects every Laravel skeleton as `npm run dev`, which serves no page.
- **Putting the port into the detected argv** for kinds that ignore
  `PORT`. The fingerprinted argv would change with the port, re-arming the
  gate on each override. LWSM-1629 adds it after the gate instead (§ 9).
- **New `PortRule` members per framework.** 0.7.0 refuses an unknown rule
  name in `port_from` (`registry._finding_or_reason`), losing the
  provenance on every downgrade, for a distinction `source` already carries.
- **Bumping `schema_version`.** 0.7.0 would refuse the whole registry
  (`RegistryNewer`) instead of one field per record.
- **Hashing every file a shape runs.** `python3 serve.py` hashes the entry
  file and not its imports; one file per shape keeps
  `launcher_confirmation`'s format and that rule.

## 9. Out of scope

- Docker Compose services — LWSM-1628, as launcher rule 13.
- The plain PHP built-in server — LWSM-1628, as launcher rule 12.
- Passing the port as an argument to servers that ignore `PORT` —
  LWSM-1629, whose contract is ADR-0002's amendment.
- Choosing a project's virtualenv or version manager, and the environment
  variables those need — deferred; not yet queued.
- Reading Astro's `astro.config.mjs` `server.port` and Rails'
  `config/puma.rb` port; until then the first observed run records the
  port (`confirmed_port`) — deferred; not yet queued.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1 | `tests/test_scanner.py::test_launcher_precedence` |
| INV-2 | `tests/test_scanner.py::test_every_detected_launcher_is_a_shape_the_trust_gate_checks` |
| INV-3 | `tests/test_trust.py::test_existing_shapes_keep_their_fingerprints` |
| INV-4 | `tests/test_trust.py::test_a_near_shape_is_still_refused`, `::test_a_word_that_is_no_file_is_never_taken_for_one` |
| § 4.6 `run <script>` of each tool | `tests/test_trust.py::test_a_package_script_is_shown_and_bound_whichever_tool_runs_it`, `::test_the_tool_a_package_json_names_is_part_of_the_yes` |
| § 4.6 a program known to run its first word, and any other | `tests/test_trust.py::test_a_program_known_to_run_its_first_word_is_bound_to_that_file`, `::test_a_program_not_known_to_run_its_word_is_refused` |
| § 4.6 `node app` | `tests/test_trust.py::test_node_is_bound_to_the_file_whose_ending_it_adds` |
| § 4.6 files a tool loads first | `tests/test_trust.py::test_a_file_the_tool_loads_first_is_part_of_the_yes`, `::test_yarn_s_package_list_may_be_large_and_a_folder_is_no_env_file` |
| § 4.6 a `..` after a link | `tests/test_trust.py::test_a_path_that_programs_read_in_two_ways_is_refused` |
| § 4.6 what the question leaves out | `tests/test_trust.py::test_a_settings_file_that_leads_to_an_env_file_is_not_shown`, `::test_a_long_settings_file_is_cut_and_the_question_says_so` |
| § 4.6 a refusal says what to do | `tests/test_trust.py::test_a_refused_command_is_told_what_to_do`, `::test_a_writable_file_s_refusal_says_the_command_that_mends_it` |
| § 4.6 a program written with a path | `tests/test_trust.py::test_a_program_written_with_a_path_binds_the_files_its_command_names`, `::test_a_file_the_server_only_writes_to_does_not_ask_again`, `::test_a_large_built_file_in_a_command_is_no_reason_to_refuse_it`, `::test_a_yes_to_a_command_that_names_no_other_file_still_holds` |
| § 4.6 `make` | `tests/test_trust.py::test_make_is_bound_to_the_makefile_it_reads` |
| INV-5 | `tests/test_supervisor.py::test_a_new_shape_with_a_file_outside_the_project_is_refused` |
| INV-6 | `tests/test_scanner.py` corpus test (pre-existing fixtures) |
| INV-7 | `tests/test_scanner.py` corpus test (one fixture per kind, and `astro-with-vite`) |
| INV-8 | `tests/test_scanner.py` corpus test (`laravel-db-port`) |
| INV-9 | `tests/test_scanner.py` corpus test (`jekyll-livereload`) |
| INV-10 | `tests/test_scanner.py` corpus test (`dotnet-profiles`, `dotnet-https-only`) |
| INV-11 | `tests/test_scanner.py::test_a_new_rule_follows_no_symlink` |
| INV-12 | `tests/test_registry.py::test_an_exported_profile_holds_only_kinds_0_7_reads` |
| § 4.3 a byte order mark hides no setting | `tests/test_scanner.py::test_an_export_or_a_byte_order_mark_hides_no_setting`, and the corpus (`env-byte-order-mark`) |
| § 4.3 launch settings are read as `dotnet run` reads them | `tests/test_scanner.py::test_launch_settings_are_read_as_dotnet_run_reads_them`, `::test_launch_settings_that_name_no_port_leave_the_default` |
| § 4.3 a Go line that listens comes first | `tests/test_scanner.py::test_a_go_line_that_listens_outranks_every_other_address`, and the corpus (`go-database-first`) |
| § 4.3 a source the command ignores is neither used nor a conflict | `tests/test_scanner.py::test_a_source_the_command_ignores_never_outranks_its_default`, and the corpus (`django-postgres-compose`, `laravel-env-port`) |
| § 4.4 defaults match each framework | **nothing** — the samples are read, not run |
| § 4.9 fixtures match their samples | **nothing** — checked once, at build time |
| § 13 0.7.0 runs `./bin/rails server` under its own gate | **nothing** — no 0.7.0 build in the test suite |

## 11. Cross-doc impact

- `docs/specs/LWSM-1006-scanner-detection.md`: § 4.4's table and order gain
  rules 5 to 11, pointing here; § 4.6's per-kind evidence table gains the
  new defaults; INV-6 is annotated "amended by LWSM-1023" for the order.
- `docs/design.md` § Detection rules: the launcher list, port rule 3's
  framework list, its stray-`manage.py` sentence, its "Every launcher rule
  below matches at the project root" sentence (rules 6 and 10 read below
  it) and the *Runtime kind* sentence.
- `docs/claude/module-map.md`: the `scanner.py` and `trust.py` entries
  (the shape table).
- `README.md`: the kinds of project the app finds.
- `src/lwsm/startcommanddialog.py`: the window's help and refusal texts.
- `CHANGELOG.md` `[Unreleased]`: one entry, naming the detection change for
  mixed projects (§ 4.2) and Astro's port (§ 4.3).

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1023-more-server-kinds-loop-log.md`.

## 13. Migration / compatibility

No file gains a key or a `schema_version`.

| File | 0.8.0 reads a 0.7.0 file | 0.7.0 reads a 0.8.0 file |
|---|---|---|
| `projects.json` | unchanged; the next rescan may change a mixed project's `kind` and `argv` (§ 4.2) | see below |
| exported profile | unchanged | imports: `kind` is `null` for the new kinds (§ 4.8); `argv`, `port_from` and the rule names are values 0.7.0 accepts |
| `trust.json` | unchanged; INV-3 keeps every stored fingerprint valid | unchanged format; a fingerprint stored for a new shape matches nothing 0.7.0 computes, so 0.7.0 asks again |
| `started.json` | unchanged | unchanged: it holds no kind or argv, and a server 0.8.0 started is adopted and stopped by its process group |

**0.7.0 reading a 0.8.0 `projects.json`.** A new `kind` value is refused as
a field (`registry._kind_or_reason`): the record loads with `kind` empty,
startup shows one reason per such record, and 0.7.0's next save writes
`null`. At Start, `./bin/rails server` passes 0.7.0's
gate; every other new argv is refused, by LWSM-1228's refusal or, for
`hugo server`, because 0.7.0 takes `server` as a file that is not there.
Back on 0.8.0, a rescan restores `kind`.

## 14. Resource cost

Rules 10 and 11 add one directory listing per candidate that reaches them,
bounded by `MAX_ROOT_ENTRIES`, and rule 11 reads at most `MAX_GO_FILES`
files and stops once it has read `MAX_GO_CHARS` characters. Every other new read is one named file, under the existing per-file
and per-line caps and the scan budget. No new dependency.

## 15. Open questions

None. § 3 records the user's decisions.
