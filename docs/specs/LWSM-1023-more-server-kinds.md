<!-- ants-spec-format: 1 -->
# LWSM-1023 — Recognise seven more kinds of web project

**Status:** spec draft (2026-12-07).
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
as a default. A Start command the user types for one of these servers is
accepted by the trust gate too. Every project 0.7.0 already detects keeps
its detected kind, command and port unless it carries one of the new
markers (§ 4.2), and 0.7.0 still reads every file 0.8.0 writes (§ 13).

## 2. Problem

1. **Detection reaches five shapes.** `scanner._detect` tries a systemd
   unit, `start.sh`/`run.sh`, `package.json`, `serve.py`/`server.py`/`app.py`
   and `serve.mjs`/`serve.js`. A Django, Laravel, Rails, Hugo, Jekyll, Go or
   ASP.NET Core project matches none of them and is not listed, or matches
   the wrong one: the Laravel skeleton ships a `package.json` whose `dev`
   script is `vite`, so `scanner._match_node_package` offers `npm run dev`,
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

- **Rules are built from public sample projects** (user, 2026-12-07), since
  no project on the author's machine needs them. § 4.9 names each sample.
- **The app serves general users** (user, 2026-12-07). The spec and its
  fixtures use generic names only.
- **Docker Compose and the plain PHP built-in server are deferred**
  (drafting; user's call, § 15). Reasons in § 8.
- **Framework rules match before `package.json`** (drafting; user's call,
  § 15). A framework's own entry file is stronger evidence of the server
  than a `dev` script, which in a mixed project usually runs the asset
  watcher.
- **No port is passed on the command line** (drafting; user's call, § 15).
  The app keeps delivering the port through `PORT` alone (ADR-0002). Six of
  the new kinds ignore `PORT`, so a port override on one shows *running
  (wrong port)*, ADR-0002's existing honest state; a typed Start command
  carrying the port is the way to move one (§ 6).
- **Commands are run from the `PATH`**, as launcher rule 3 runs `python3`
  today (drafting): no project virtualenv or version manager is chosen.
- **New `LauncherKind` values, no new `PortRule` member, no schema bump**
  (drafting; § 4.8, § 13).
- **The sample projects are read, never run** (drafting; user's call,
  § 15): the defaults cite each framework's documentation.

## 4. Design

### 4.1 The new launcher rules

Launcher rule numbers are ids, as port rule and invariant numbers are:
rules 0 to 4 keep theirs, the new ones take 5 to 11, and § 4.2 states the
order they are tried in. Every path is at the project root unless shown
with a directory. A *regular file* is one that is not a symlink, judged by
`scanner._is_plain_file` or read through `scanner._read_project_file`,
whose `scanner._open_source` refuses a symlink in any component (LWSM-1332).

| # | Matches | `kind` | `argv` | Trust file (§ 4.6) |
|---|---|---|---|---|
| 5 | regular file `artisan` | `PHP` | `("php", "artisan", "serve")` | `artisan` |
| 6 | executable regular `bin/rails` and regular `config/application.rb` | `RUBY` | `("./bin/rails", "server")` | `bin/rails` |
| 7 | regular file `manage.py` | `PYTHON` | `("python3", "manage.py", "runserver")` | `manage.py` |
| 8 | the first regular file of `HUGO_CONFIG_FILES` (below) | `HUGO` | `("hugo", "server")` | that file |
| 9 | regular `_config.yml`, and a regular `Gemfile` with a `gem` line naming `jekyll` or `github-pages` | `RUBY` | `("bundle", "exec", "jekyll", "serve")` | `Gemfile` |
| 10 | exactly one regular `*.csproj` whose text holds the SDK name `Microsoft.NET.Sdk.Web` as a whole token | `DOTNET` | `("dotnet", "run", "--project", "<name>.csproj")` | that `.csproj` |
| 11 | regular `go.mod`, and at least one root `*.go` file (not `*_test.go`) whose first `package` clause is `package main` | `GO` | `("go", "run", ".")` | `go.mod` |

`HUGO_CONFIG_FILES` is `hugo.toml`, `hugo.yaml`, `hugo.json`, then the
names Hugo read before 0.110, `config.toml`, `config.yaml`, `config.json`.
A `config.*` name counts only beside an `archetypes` directory, because a
bare `config.toml` is common to many tools.
Source: https://gohugo.io/configuration/introduction/

Rule 9's `gem` test reads a line whose first word is `gem`, after
`scanner.strip_comment`, and needs the quoted gem name to be exactly
`jekyll` or `github-pages`: `gem "jekyll-feed"` alone is not evidence.

Rule 10 counts `.csproj` files in one listing of the project directory
(§ 4.5). Two or more is not a match, with the reason "holds N project
files; set a Start command".

Rule 11 checks at most `MAX_GO_FILES = 32` root `.go` files, in name order
with `main.go` first. It takes `go.mod`, not a `.go` file, as the trust
file: `go run .` builds every file of the package, and `go.mod` is the one
fixed name whose change alters what runs (its `toolchain` and `replace`
lines).

### 4.2 Match order

`scanner._detect` tries, first match wins:

```
0 systemd, 1 start.sh/run.sh,
5 Laravel, 6 Rails, 7 Django, 8 Hugo, 9 Jekyll, 10 ASP.NET Core, 11 Go,
2 package.json, 3 serve.py/server.py/app.py, 4 serve.mjs/serve.js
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

### 4.3 Where each kind's port comes from

The new launcher's own port (`_Launcher.port`) first, then
`scanner._settle_port`'s other sources as today.

| # | Port-bearing content | Rule recorded | Default (port rule 3) |
|---|---|---|---|
| 5 | `.env`, a line `SERVER_PORT=N` | `ASSIGNMENT`, source `.env` | Laravel 8000 |
| 6 | none | | Rails 3000 |
| 7 | none | | Django 8000 |
| 8 | none | | Hugo 1313 |
| 9 | `_config.yml`, a top-level `port: N` | `ASSIGNMENT`, source `_config.yml` | Jekyll 4000 |
| 10 | `Properties/launchSettings.json`, below | `EXPLICIT`, source that path | ASP.NET Core 5000 |
| 11 | the root main-package `.go` files, file-major in rule 11's order | `EXPLICIT` or `ASSIGNMENT` | none |
| 2 | unchanged, plus Astro evidence (below) | unchanged | Astro 4321, else Vite 5173 |

Rules 5 and 9 use narrow patterns, not port rules 1 and 2, because the
general rules misread those files:

```python
# Laravel's .env also holds DB_PORT=3306, REDIS_PORT=6379 and MAIL_PORT, each of
# which port rule 2 accepts. Only the variable `artisan serve` reads counts.
_LARAVEL_PORT = re.compile(r"""^\s*SERVER_PORT\s*=\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$""")
# Jekyll's _config.yml may hold livereload_port, which port rule 2 accepts.
# Only the top-level key `port`, at column 0.
_JEKYLL_PORT = re.compile(r"""^port\s*:\s*(["']?)(\d{1,5})\1\s*(?:\#.*)?$""")
# Go's net/http takes an address string: ":8080", "localhost:8080".
_GO_ADDRESS = re.compile(r"""["`](?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1\])?:(\d{1,5})["`]""")
```

- **Rule 11** offers each line to port rule 1, then port rule 2, then
  `_GO_ADDRESS` (recorded `EXPLICIT`), through `scanner._scan_source`. Port
  rule 2 already reads Go's `port := "8080"` through its `:` separator.
- **Rule 10** parses `launchSettings.json` through `scanner._read_bytes` and
  `json.loads`, catching what `_match_node_package` catches and
  type-checking each container. It takes the first entry of `profiles`, in
  document order, whose `commandName` is `"Project"` (the one `dotnet run`
  uses), splits its `applicationUrl` on `;`, and takes the port of the first
  `http://` URL. Source:
  https://learn.microsoft.com/en-us/aspnet/core/fundamentals/environments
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
    "hugo.toml", "hugo.yaml", "hugo.json", "config.toml", "config.yaml", "config.json",
)

# A known command prefix, and where its file is: argv[i], a fixed name, or the
# first present of several. Further arguments may follow the prefix; they are
# part of the fingerprinted argv like every other argument.
_SHAPES: tuple[tuple[tuple[str, ...], int | str | tuple[str, ...]], ...] = (
    (("python3", "manage.py", "runserver"), 1),
    (("php", "artisan", "serve"), 1),
    (("bundle", "exec", "jekyll", "serve"), "Gemfile"),
    (("go", "run", "."), "go.mod"),
    (("dotnet", "run", "--project"), 3),  # needs argv[3]
    (("hugo", "server"), HUGO_CONFIG_FILES),
)
```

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
- The trust dialog shows the named file as the resolved path, as it does
  for `serve.py` today. For rule 8 that is the config file, and for rules
  9 and 11 a manifest; the dialog's wording is unchanged.
- `scanner.py` imports `HUGO_CONFIG_FILES` from `trust.py`, so detection
  and the gate cannot disagree about which file a Hugo site runs from.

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

No new kind needs a stop command of its own. Docker Compose would (§ 8),
which is one reason it is deferred.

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
| Hugo | https://github.com/gohugoio/hugoBasicExample |
| Jekyll | the site `jekyll new` generates |
| ASP.NET Core | the project `dotnet new web` generates |
| Go | the final program of https://go.dev/doc/articles/wiki/ in a `go mod init` module |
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
  fixture, which carries a `package.json` with `"dev": "vite"`, comes back
  `NODE`.

- **INV-2** — Every `argv` a launcher rule other than rule 0 emits names a
  file to `trust.launcher_path` or is `npm run <script>`.
  *Test:* `tests/test_scanner.py::test_every_detected_launcher_is_a_shape_the_trust_gate_checks`,
  over the whole corpus.
  *Breaks when:* rule 11 emits `go run .` and `_SHAPES` has no `go run .`
  entry, so `check_launcher` refuses every Go project at Start.

- **INV-3** — The shapes 0.7.0 accepts fingerprint as they did:
  `launcher_fingerprint` of `./start.sh`, `python3 serve.py`,
  `node serve.mjs` and `npm run dev` over fixed file bytes equals a digest
  recorded from the 0.7.0 code.
  *Test:* `tests/test_trust.py::test_existing_shapes_keep_their_fingerprints`,
  four recorded digests.
  *Breaks when:* `_SHAPES` changes which file the two-element form names,
  or a marker changes, and every confirmed project is asked again.

- **INV-4** — A shape matches only on its whole fixed prefix: an argv that
  differs from every prefix in a fixed position names no file.
  *Test:* `tests/test_trust.py::test_a_near_shape_is_still_refused`,
  with `python3 manage.py migrate`, `php artisan tinker` and `dotnet run`
  (no `--project`), each refused by `check_launcher`.
  *Breaks when:* matching compares `argv[:2]` only, so `python3 manage.py
  migrate` is fingerprinted as though it were the server.

- **INV-5** — A new shape's file meets `validate_launcher`'s refusals.
  *Test:* `tests/test_supervisor.py::test_a_new_shape_with_a_file_outside_the_project_is_refused`,
  with `manage.py`, `Gemfile` and `go.mod` each a symlink to a file
  outside the project.
  *Breaks when:* a fixed-name entry resolves the name before
  `validate_launcher` sees it, so the target is checked as if it were
  inside.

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
  `hugo-basic`, `jekyll-new`, `dotnet-web`, `go-wiki`, `astro-basics`).
  *Breaks when:* a fixture takes its default from the wrong row, as Vite's
  5173 for the Astro sample that also lists `vite`.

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
  `Project` profile.
  *Test:* corpus fixture `dotnet-profiles`: an `IIS Express` profile first,
  then a `Project` profile whose `applicationUrl` is
  `https://localhost:7001;http://localhost:5001`, detected on 5001.
  *Breaks when:* profiles are taken without the `commandName` test (the IIS
  Express port), or the first URL is taken (7001).

- **INV-11** — No file a new rule reads is opened through a symlink, and
  the listing counts no symlink.
  *Test:* corpus fixtures `rails-bin-link` (`bin` a symlink to a directory
  outside the project) and `dotnet-linked-csproj` (the only `.csproj` a
  symlink), each not detected by its rule, each with a reason in `skipped`.
  *Breaks when:* rule 6 opens `bin/rails` with `open()`, or `_root_files`
  calls `is_file()` with its default `follow_symlinks=True`.

- **INV-12** — An exported profile holds only `kind` values 0.7.0 accepts.
  *Test:* `tests/test_registry.py::test_an_exported_profile_holds_only_kinds_0_7_reads`:
  export a record of every `LauncherKind`, then load the file with
  `registry._kind_or_reason` restricted to the four 0.7.0 values; no
  reasons.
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
  Core, Astro): an override shows *running (wrong port)*. The user types a
  Start command carrying the port, such as `python3 manage.py runserver
  8001`, which INV-4's prefix rule accepts.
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
- **A layout the rules do not reach**: a Go `main` package under `cmd/`, two
  `.csproj` files, a Hugo site with a bare `config.toml` and no
  `archetypes`, a Jekyll site with no `Gemfile`. Not detected by the new
  rule; the user sets a Start command.

## 7. Tests

INV-1 to INV-12 each name their test on the invariant, and § 10 lists
them: INV-1, INV-2 and INV-6 to INV-11 in `tests/test_scanner.py`, INV-3
and INV-4 in `tests/test_trust.py`, INV-5 in `tests/test_supervisor.py`,
INV-12 in `tests/test_registry.py`. New fixtures go in
`tests/scanner_fixtures.py`'s `CORPUS`, derived from § 4.9's samples and
holding no downloaded file. `tests/test_trust.py` is created if no trust
test file exists when the build starts. Each new test is seen red against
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
- **Passing the port as an argument to kinds that ignore `PORT`.** Makes
  overrides work for six kinds, but the fingerprinted argv would change
  with the port, re-arming the gate on each override; its own item (§ 9).
- **New `PortRule` members per framework.** 0.7.0 refuses an unknown rule
  name in `port_from` (`registry._finding_or_reason`), losing the
  provenance on every downgrade, for a distinction `source` already carries.
- **Bumping `schema_version`.** 0.7.0 would refuse the whole registry
  (`RegistryNewer`) instead of one field per record.
- **Hashing every file a shape runs.** `python3 serve.py` hashes the entry
  file and not its imports; one file per shape keeps
  `launcher_confirmation`'s format and that rule.

## 9. Out of scope

- Docker Compose services — deferred; not yet queued.
- The plain PHP built-in server — deferred; not yet queued.
- Passing the port as an argument to servers that ignore `PORT` — deferred;
  not yet queued.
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
| INV-4 | `tests/test_trust.py::test_a_near_shape_is_still_refused` |
| INV-5 | `tests/test_supervisor.py::test_a_new_shape_with_a_file_outside_the_project_is_refused` |
| INV-6 | `tests/test_scanner.py` corpus test (pre-existing fixtures) |
| INV-7 | `tests/test_scanner.py` corpus test (one fixture per kind) |
| INV-8 | `tests/test_scanner.py` corpus test (`laravel-db-port`) |
| INV-9 | `tests/test_scanner.py` corpus test (`jekyll-livereload`) |
| INV-10 | `tests/test_scanner.py` corpus test (`dotnet-profiles`) |
| INV-11 | `tests/test_scanner.py` corpus test (`rails-bin-link`, `dotnet-linked-csproj`) |
| INV-12 | `tests/test_registry.py::test_an_exported_profile_holds_only_kinds_0_7_reads` |
| § 4.4 defaults match each framework | **nothing** — the samples are read, not run |
| § 4.9 fixtures match their samples | **nothing** — checked once, at build time |
| § 13 0.7.0 runs `./bin/rails server` under its own gate | **nothing** — no 0.7.0 build in the test suite |

## 11. Cross-doc impact

- `docs/specs/LWSM-1006-scanner-detection.md`: § 4.4's table and order gain
  rules 5 to 11, pointing here; § 4.6's per-kind evidence table gains the
  new defaults; INV-6 is annotated "amended by LWSM-1023" for the order.
- `docs/design.md` § Detection rules: the launcher list, port rule 3's
  framework list and the *Runtime kind* sentence.
- `docs/claude/module-map.md`: the `scanner.py` and `trust.py` entries
  (the shape table).
- `README.md`: the kinds of project the app finds.
- `CHANGELOG.md` `[Unreleased]`: one entry, naming the detection change for
  mixed projects (§ 4.2).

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
`null`. 0.7.0's rescan finds no rule for the project and flags it
*missing*, never deleting it. At Start, `./bin/rails server` passes 0.7.0's
gate; every other new argv is refused, by LWSM-1228's refusal or, for
`hugo server`, because 0.7.0 takes `server` as a file that is not there.
Back on 0.8.0, a rescan restores `kind`.

## 14. Resource cost

Rules 10 and 11 add one directory listing per candidate that reaches them,
bounded by `MAX_ROOT_ENTRIES`, and rule 11 reads at most `MAX_GO_FILES`
files. Every other new read is one named file, under the existing per-file
and per-line caps and the scan budget. No new dependency.

## 15. Open questions

Each is the user's call; the recommendation is the spec as drafted.

1. **Defer Docker Compose and the plain PHP server?** Recommended: yes (§ 8).
2. **Framework rules before `package.json`?** Recommended: yes. It changes
   detection for a project 0.7.0 found through `package.json` that also
   holds `artisan`, `bin/rails`, `manage.py`, a Hugo or Jekyll config, a
   web `.csproj` or a Go main package, and the user confirms the new
   command before it runs.
3. **Leave the port on `PORT` only?** Recommended: yes, with a separate
   item for passing it as an argument.
4. **Read the samples without running them?** Recommended: yes; running
   them means installing six toolchains and executing downloaded code.
