<!-- ants-spec-format: 1 -->
# LWSM-1628 — Run Docker Compose projects and plain PHP servers

**Status:** accepted (2026-12-22).
**Kind:** feature.
**Source:** ROADMAP LWSM-1628 (user-decision-2026-12-07, split out of LWSM-1023).
**Pairs with:** LWSM-1023 (launcher rules and gate shapes), LWSM-1629 (a port as an argument).

Layman: a scan also finds projects that run in Docker containers, and PHP
projects that name their own test server; the app starts, stops and watches both.

## 1. Goal

After this ships, a scan lists a folder whose Compose file runs a web server,
and a folder whose `composer.json` names a `php -S` server. Start, Stop, Restart,
status, Open and the log panel work for both; for Compose, also when the
containers were started elsewhere or the app was closed since. A project 0.7.0
detects changes only if it also carries rule 12's marker (§ 4.1) or both
`docker-compose` file names (§ 4.2).

## 2. Problem

1. **A signal does not stop containers.** `Supervisor.stop` sends `SIGKILL` after
   `GRACE_SECONDS` (5 s); a container gets 10 s by default. The kill lands on the
   `docker compose` command and the containers stay up.
2. **The socket table cannot say whose container holds a port.** Docker's root
   process holds it, with no owner the user can see (measured 2026-12-22, Docker
   29.9.2), so `ProjectController._classify` answers `port blocked`.
3. **Many Compose files run only a database**, so having one proves nothing.
4. **`php -S` has no marker file, no default port, and ignores `PORT`**, and
   `trust.launcher_path` names no file for it, so the gate refuses it when typed.

## 3. Scope decisions (agreed with the user)

The user said to go with the drafter's recommendations. Each line is such a
**recommendation deferred to (2026-12-22)**, not the user's own words.

- **Both halves ship in 0.8.0, as two builds that share no code: PHP (§ 4.1),
  then Compose (§§ 4.2 to 4.9).** Compose is most of the work. If 0.8.0 must go
  out sooner, Compose moves to a later release and PHP does not wait.
- **PHP is detected by a Composer script, never by `index.php`** (§ 4.1).
- **Compose is driven like a systemd unit, not a child process**: one command
  starts it, one stops it, and Docker says what runs.
- **The smallest useful Compose version is `docker compose`**, the default file
  names, and the whole project at once (§§ 8, 9).
- **Stop stops containers and removes nothing.**
- **Stop, Restart and Open on a running Compose row ask nothing first**, whoever
  started it: Docker's labels tie each container to this folder, which is more
  than ADR-0004's disclosure could show.

## 4. Design

### 4.1 Plain PHP

**Launcher rule 12:** a regular `composer.json` whose `scripts` hold, under `start`,
`serve` or `dev` (tried in that order), one command of the form

```text
php -S HOST:PORT [-t DIR] [ROUTER]
```

- The value is a string, or a list of that command and
  `Composer\Config::disableProcessTimeout` only. A leading `@php` reads as `php`.
- It is at most `scanner.MAX_SOURCE_LINE_CHARS` long, since resolving a long path
  costs the square of its length. It must match `trust._PLAIN_SCRIPT`, and is split
  on spaces. HOST is `localhost`,
  `127.0.0.1` or `0.0.0.0`. Any other word means no match.
- `argv` is that command, `kind` is `PHP`, and the port is PORT, recorded `EXPLICIT`
  from `composer.json`. The gate's file (below) must exist, else no match, with a
  reason.
- It is tried **after rule 11 and before rule 2**, for LWSM-1023 § 4.2's reason: a
  `package.json` beside it usually builds page assets. An existing project that
  gains this command is asked about again by the gate.

**Why this marker:** it is the author naming this server and its port.
Slim-Skeleton (`start`: `php -S localhost:8080 -t public`), mezzio-skeleton and
laminas-mvc-skeleton (`serve`, the list form) all carry it (read on GitHub
2026-12-22). An `index.php` alone also marks every site meant for Apache or nginx
and gives neither port nor document root. Such a folder is not listed; a
`start.sh` holding `exec php -S "localhost:${PORT:-8000}"` makes it a rule 1 project.

**The gate:** `trust._SHAPES` gains the same form, so it is accepted typed too. The
file it names is ROUTER, else `index.php` in DIR (default: the project folder);
`validate_launcher` refuses one outside the project, and DIR must resolve inside it
too, router or not. Neither name may begin with `-` or hold a `:`: PHP reads
`phar://x` as a stream, not as that file. One file is watched, not the
pages it serves, as with `python3 serve.py`.

**The port:** PHP takes its address only from the command
(https://www.php.net/manual/en/features.commandline.webserver.php, 2026-12-22).
So a port override from 1024 to 65535 **replaces** PORT in HOST:PORT, after the gate,
in a detected or typed command. This is an exception to ADR-0002's amendment, by
which a command that names a port keeps it. The rest is the ordinary process path.

**The question still shows the command the confirmation is bound to.** Where the
user's port makes another command run (`trust.command_on_port`), one sentence under
it says so: *It will use the port you chose, 8123.* That covers LWSM-1629's
frameworks too, and Start, Restart and ticking start-at-login alike.

### 4.2 Which Compose files count

In a new core module `src/lwsm/compose.py`, used by the scanner and the
gate so the two cannot name different files:

```python
# In Compose's own order; the first that exists in each tuple is used. Source,
# 2026-12-22: https://github.com/compose-spec/compose-go/blob/main/cli/options.go
COMPOSE_FILES = (
    "compose.yaml",
    "compose.yml",
    "docker-compose.yml",
    "docker-compose.yaml",
)
OVERRIDE_FILES = (
    "compose.override.yml",
    "compose.override.yaml",
    "docker-compose.override.yml",
    "docker-compose.override.yaml",
)


# () when there is no main file, else (main,) or (main, override).
def compose_files(project: Path) -> tuple[str, ...]: ...
```

A symlink counts as existing, so the gate can refuse it. `COMPOSE_FILES` replaces
`scanner._COMPOSE_FILES`, which has the last two names the wrong way round
(measured 2026-12-22 with `docker compose config`, Compose 5.8.1).

### 4.3 Launcher rule 13: is it a web project?

Rule 13 is tried **last**, after rule 4, so a project any other rule matches is
never a Compose project. The scanner reads § 4.2's files as text, through
`scanner._read_project_file`. A service's image, build and ports are the union
over both files. It is a **web service** when:

1. it publishes a TCP container port, in short or long syntax, as list items or a
   one-line `[...]` list;
2. it has no `profiles` key, since a plain `up` does not start one that has; and
3. `compose.is_backing(image: str | None, container_port: int) -> bool` is false.

`is_backing` is true when the image's last path part, without tag or digest, is in
`BACKING_IMAGES` (databases, caches, queues, search engines, storage and cloud
stand-ins, log collectors, mail catchers and database admin pages: `postgres`, `mysql`, `mariadb`, `mongo`, `redis`, `rabbitmq`,
`elasticsearch`, `mailpit`, `adminer` and their like), **or** the container port is in
`BACKING_PORTS` (their standard ports: 5432, 3306, 27017, 6379 and their like).
The builder completes both lists.

**One web service or more is a match**: `kind` is a new `LauncherKind.COMPOSE =
"compose"`, `argv` is `("docker", "compose", "up", "--detach")`. **In doubt:**

- **Text the reader cannot follow** (`extends`, `<<`, a one-line `{...}` map, an
  alias or a tag as a service's image or ports, a top-level `include`) makes no web
  service. With none, the folder is not listed, and the reason says why. It does so
  too where the only web service has `profiles`, or publishes nothing because it is
  on the computer's own network (`network_mode: host`).
- **An unknown image on an unknown port counts as web.** A rare database can slip
  through; its row can be hidden, and nothing runs until the user confirms it.
  The other choice would hide real projects.

**The port** is the first published host port of the web services, in file order,
recorded `PortRule.COMPOSE`; the user can set another. A range, a random port or a
variable gives none, and the first observed run teaches it as `confirmed_port`.
`scanner._settle_port` reads no other source for rule 13.

**Another rule's project beside a Compose file** takes that file's port only from
a web service, read by the same reader (`compose.web_host_ports`), and only when
one port is left (LWSM-1638). A service with `extends` or `<<` counts there, by
the ports it writes out. One with `profiles` counts where no web service is
without: the project's own script may name the profile.

Where that finds no port and the file may give one the reader does not follow
(`extends`, `include`, an alias or a one-line map as ports, `ports` under an
`x-` key, or no `services` key), no port is used, not even one from a source ranked
below, and `skipped` says why. The reading is then not clean, so a rescan keeps the
stored and the confirmed port. A database's service raises no such doubt.

### 4.4 The command and the trust gate

A record is **a Compose project** when no unit starts it (a bound or adopted one
does, unless the user chose the start command; LWSM-1641) and its
`effective_argv`, detected or typed, is `docker compose up` followed only by `-d`,
`--detach` or `--build`. `compose.command(project, argv)` rewrites it, before the
gate, to what is run:

```text
docker compose --file compose.yaml [--file compose.override.yaml] up --detach --remove-orphans=false [--build]
```

Naming the files matters: without `--file`, a `COMPOSE_FILE` line in `.env` makes
Compose read files the gate never saw, and a missing file makes it search the
parent folders (both measured 2026-12-22, as above).

`--remove-orphans=false` matters too: a `COMPOSE_REMOVE_ORPHANS=true` line in `.env`
would make `up` remove the containers of another Compose file in the folder, and the
option wins over the line. No other `COMPOSE_*` variable makes `up` remove or replace
more; `COMPOSE_PROJECT_NAME` renames the project, which § 4.7's step 2 sees
(https://github.com/docker/compose/blob/v5.8.1/cmd/compose/compose.go, 2026-12-22).

- **The file named** by `trust.launcher_path` is the main file.
- **Refused:** a folder with no main file, so Compose never searches its parents;
  and a main file, override file or `.env` that `validate_launcher` refuses or that
  cannot be read.
- **Fingerprint:** the rewritten argv, a new marker `\0compose\0`, then main,
  override and `.env` in that order, each length-framed or marked absent as
  `trust._npm_material` does. A folder called `.env` counts as absent, as it does
  for Compose. Adding, removing or changing one asks again. The gate
  gives back the command it hashed, and that one is run.
- **The dialog** shows the resolved main file, the rewritten argv, the names of the
  other files checked (never the contents of `.env`, which may hold passwords), and:

> Docker will do what these files say. That can include downloading programs,
> building the project's Dockerfile, and giving containers access to your files.
> The app asks again if one of the files listed here changes. It does not check
> the Dockerfile, the downloaded images, or other files these ones point to.

  After a yes, an edit to any of these files makes the question open with *What this
  project runs has changed since you last said yes.*

### 4.5 Asking Docker what runs

`compose.read(run)` makes one command for all projects:

```text
docker ps --all --no-trunc --filter label=com.docker.compose.project --format <template>
```

The template prints as JSON values `.ID`, `.State`, `.Image`, `.Ports` and the labels
`com.docker.compose.project`, `com.docker.compose.project.working_dir` and
`com.docker.compose.oneoff`. A container is **the project's own** when its
`working_dir`, resolved, is the record's path and `oneoff` is not `True`. Compose sets
these labels whoever runs it. It is **up** when its state is `running`, `restarting` or
`paused`.

**When.** Never at a scan. Otherwise a reading is *due* only while, for some
Compose project (§ 4.10 has a start script's):

- its effective or declared port is held in the poll's snapshot; or
- the last reading showed one of its containers up; or
- a Start or Stop of ours has ended since the last reading.

A due reading runs at once when a held port changed or our command ended, else
every `COMPOSE_READ_SECONDS = 5`; about every second while a start is not settled
(§ 4.6). While every Compose project is stopped and its
port free, no docker command runs. That is not only cost: where systemd starts
Docker on demand, asking would start it. One reading took 40 ms, 27 ms of it
processor time (`time`, 2026-12-22). It has its own one-thread pool, is skipped
rather than queued, and is given up after `COMPOSE_READ_TIMEOUT = 5` seconds.
The projects' folders are resolved first, a few at a time (`boundedpath.ask_all`).
Resolving the containers' other folders then has one more limit for them all,
`boundedpath.RESOLVE_SECONDS`. One on a dead network share is taken as written.

**A failed reading.** A timeout proves nothing: the last reading stands, what waited
for this one still waits, and Docker is asked again after `COMPOSE_READ_SECONDS`. Any other
failure means no containers are known, so a row whose port is free reads `stopped`
and one whose port is held reads `port blocked`, as for any unnamed holder. The
cause is logged once per change, and told to the user at Start or Stop (§ 4.8), also
where Start is refused for the held port: the cause comes first, then the port.

### 4.6 The state of a Compose row

ADR-0004's table applies, the project's own containers being the "own child".
*Published* is the host ports its up containers publish, without those `is_backing`
is true for; *ours* is those of them the snapshot's `answers_localhost` is true for.

| First match | State |
|---|---|
| the effective port is in *ours* | `running` |
| *published* is not empty: other ports, one `localhost` does not reach, or no port is known | `running (wrong port)` |
| an own container whose image is not in `BACKING_IMAGES` is `restarting`; or one is `exited` or `dead` while another own container is up, and the app's last action on the project since it opened was a Start | `failed`, for as long as that is so |
| an own container is up, and the app's last action on the project was a Start | `unknown`: whether a server answers cannot be told |
| otherwise | the existing rows, as with no child |

- **A start that looks as if it came to nothing is asked about again** before the row
  says so. A container that exits at once was read as up with its port let go already
  (seen 2026-12-22), and a port may be held before Docker calls its container up. So a
  row that reads `starting` stays `starting` while a reading would
  make it `failed`, or `running (wrong port)` with no published port held by anyone:
  for `COMPOSE_SETTLE_SECONDS = 4` from the first such reading, then it is believed.
  Any other reading is believed at once.
- **While our `up` runs**, a row that would be in neither running state reads
  `starting`, so Stop stays offered and a second Start is refused.
- **On an `unknown` row Stop is offered**, and Start is not, while an own container
  is up.
- `_port_seen_by_our_group` is given *ours*, so `confirmed_port` is learned as today:
  a server on one other port, with no override set, reads `running` there. None is
  learned while a Stop is at work or a reading waited for is not back: a port still
  held then is not the project's for being the last to go.
- **Containers that end after a Start here** and without a Stop here, down to the last
  one up, are named once, as a process of ours that exits is (`stopped_on_its_own`).
  A reading that failed ends nothing.
- **While a reading waited for is not back**, and one of its ports is held or the last
  reading showed a container up, the row keeps its previous state, or `unknown` if it
  has none. A container that just took its port would otherwise show `port blocked`,
  and one that just let go of it `running (wrong port)`.
- **A reading counts for a Start or Stop only if it was sent after the command ended**,
  and is applied together with a socket table read after it. One sent before may
  arrive later.
- `RowView.managed` is true when the row is `running` or `running (wrong port)` by its
  containers; `RowView.supervised` is true
  while an own container is up or our `up` runs. The buttons and Stop all then treat it as
  a server of ours, with no disclosure. Neither acts on a row that reads `stopped`: with
  only a database left up, say, it offers no Stop, and Stop all leaves it.
- A project given a unix socket path follows LWSM-1020's rules, and reads `running`
  when the socket is held and an own container is up whose image is not in
  `BACKING_IMAGES`. Docker does not say which container serves on a socket.

### 4.7 Start, Stop, Restart, logs

**Start**, after `_claim_refusal`, the port pre-flight and the gate, on a worker:

1. § 4.8's first two checks, then `docker compose --file … config --format json`,
   whose `name` is the Compose project name. It has 30 seconds, and needs no Docker
   running (measured 2026-12-22). If it fails, the user is told so without Compose's
   own words, which can quote `.env`.
2. A fresh reading, last because step 1 may take so long. **If a container of that
   name has another `working_dir`, Start is refused**, naming that folder: two folders
   called `site` share a name, and `up` would replace the other one's containers.
3. § 4.4's command, as one child of ours in the project folder, its output in the
   project's log file, with `Supervisor._spawn`'s session and scope. It has no time
   limit, since a first run may download for minutes, and is in neither
   `_Registry.processes` nor `started.json`.

The row shows `starting` until it reads `running` or `running (wrong port)`, or until a
reading taken after the command ended is applied. If the command failed, no own
container is up by then, or the row reads `failed`, the user is told the project did
not stay up and to read its log. If the command worked and that reading failed, the
user is told what kept Docker from answering instead. These starts teach no usual start time (LWSM-1403).

**Environment:** `build_child_env`'s allowlist plus `DOCKER_HOST`, `DOCKER_CONTEXT` and
`DOCKER_CONFIG` where set, the same for every docker command, so all ask the same
Docker. `DOCKER_CONFIG` only as an absolute path: Docker runs plugins from that folder,
and would look for a relative one in the project's. **`PORT` is passed only for a port override.** It reaches a file that uses
`${PORT}`, where it beats `.env` (measured 2026-12-22), so passing a merely detected
port could change what the user gets by hand. A file with a fixed port ignores it
and reads `running (wrong port)`.

**Stop**, on a worker:

1. If our `up` still runs, end its process group as `_stop_action_group` does. It is
   our child, held by handle. No other process is ever signalled, Docker's own
   included.
   A Start still at its checks begins no `up` after this.
2. Take a fresh reading, then run `docker stop <id>…` on the project's own running,
   restarting or paused containers, if any, for up to `COMPOSE_STOP_TIMEOUT = 60`
   seconds. A timeout is reported as "still stopping".

**Left behind:** the stopped containers, their volumes (the database's data),
networks and images; the next Start reuses them. `down`, `rm` and `kill` are never run.
Sources, 2026-12-22: https://docs.docker.com/reference/cli/docker/container/stop/
and https://docs.docker.com/reference/cli/docker/compose/down/.

**Restart** is Stop then Start, so an edited Compose file takes effect.

**Logs:** the project's log file while our `up` runs, after it failed, or when the
project has no containers. Otherwise a new `LogSource` field follows
`docker compose --project-name <label> logs --follow --tail <MAX_LINES>`, run from `/`
so that no project file is read (it needs none: measured 2026-12-22). Folders sharing a name share this output.
An open log panel moves from one source to the other by itself. It connects again
when the row next begins to run: after its containers' output has ended, or after a
failed start that was put right elsewhere. Closing it ends the reader's whole process
group, since Compose is a second process that a kill of `docker` alone leaves behind.

### 4.8 What the user is told when Docker is not ready

In this order at Start; the last three also at Stop:

| Found by | Message |
|---|---|
| no `docker` on the child's `PATH` | *NAME runs in Docker, and Docker is not installed. Install Docker and its Compose plugin, then press Start again.* With `podman` present, add: *This version cannot use Podman instead.* |
| `docker compose version` fails | *Docker is installed, but its Compose plugin is not. Install the plugin; most systems call it docker-compose-plugin, docker-compose-v2 or docker-compose.* |
| a line of docker's error holds "permission denied" and "connect" | *Your account may not use Docker. An administrator can add it to the "docker" group; log out and in afterwards. Anyone in that group has full control of this computer.* |
| a line holds "failed to connect" or "cannot connect" | *Docker is not running. Start it, then try again.* |
| any other failure, or a timeout | *Docker did not answer*, and its first error line through `display_text`, or the seconds waited |

A line that begins "Error response from daemon" names neither: Docker was reached,
and it refused one container, not the account (LWSM-1638).

The first two error texts were measured 2026-12-22 on Docker 29.9.2, where
`docker compose version` succeeds without a daemon. The group warning is Docker's:
https://docs.docker.com/engine/install/linux-postinstall/ (2026-12-22). The
plugin's package names are unchecked.

### 4.9 Quit, login, crash and relaunch

Plain PHP behaves as every process-managed project. For Compose:

| Event | Result |
|---|---|
| Quit, or the app crashes | containers keep running; an unfinished `up` carries on in its own scope |
| Relaunch | the first due reading finds the containers by label: the row reads `running` and Stop works; § 6 has the exception. Nothing is adopted or remembered |
| Reboot, or Docker restarts | the file's restart policy decides: `always` comes back even after a Stop, `unless-stopped` only if it was not stopped, no policy stays stopped |
| Start at login | works, since a free port reads `stopped` with no reading. Where a port is held, the start waits up to `LOGIN_HOLD_SECONDS = 30` for Docker to say by whom, and is then a missed one. If Docker is not up yet, § 4.8's message shows and the row counts as a missed login start |
| Restore offer (LWSM-1035) | not made, as it reads `started.json`; a Restart that a quit cut off is offered (LWSM-1428 § 4.5) |

Policies: https://docs.docker.com/engine/containers/start-containers-automatically/
(2026-12-22).

### 4.10 A start script that runs Docker Compose

A project whose `start.sh` runs `docker compose up` is a script project (launcher
rule 1): the app runs the script as its child, and § 2's first two faults reach it.
Its containers are its own by § 4.5's test, and the app asks and stops them as it
does a Compose project's (LWSM-1633).

**When Docker is asked.** Only while all of these hold, checked in this order:

1. the start command runs a file whose name ends in `.sh`, no bound unit starts the
   project, and no socket path is set;
2. its effective port, or else its declared one, answers `localhost`, and no process
   can be named as the holder; and
3. its folder holds one of `COMPOSE_FILES`.

Then § 4.5's pace applies while the app's script runs, a container that counts is up
or a Stop of ours works. For a script that does not run, a reading is due only when
one of its ports becomes held or its script ends, and once more after that, since a
port may be taken just before Docker calls its container up. A stranger may keep the
port for days. A script that serves by itself is a holder that can be
named, so it is never asked about.

**Which containers count.** Once an own container that is up and is not a backing
service publishes the effective or the declared port, all the own containers of its
Compose project count, until none of them is up or a Stop completes. So a database
left up by its web server is still the script's. Until then none of them do: a
database alone may be one the user started, or stand beside a server of the script's
own, and the row and its Stop are as if Docker had not been asked.

**The state.** While a container that counts is up, § 4.6's table, with their having
been seen to serve standing for the Start: a database left up by a web container that
ended reads `failed`. Otherwise ADR-0004's table, as for any script. § 4.6's wait
for a start to settle holds where Docker has any container of the folder: until the
new one is up, the port is held by nobody who can be named beside a live script.
Until a reading waited for is back the row keeps its state, or has ADR-0004's where
that was `unknown` or none. The script's own end is remembered: a script that ends
with `up --detach` never reads `failed` for it. `managed` and `supervised` are
§ 4.6's.

**No answer.** Where none of a script's containers has counted, a reading that times
out or fails means it has none, and its row, Stop, Restart and messages are any other
script's. It waits for one reading at most. Where some have counted, § 4.5's failure
rules hold.

**Stop**, on a worker, while they count or a reading is waited for:

1. Read once more which containers count, before the script is told to end, which may
   end them. If none do, or Docker does not answer and none did before, this is the
   ordinary Stop: five seconds, then the port check.
2. End the script's process group, with `COMPOSE_STOP_TIMEOUT` and not five seconds
   before `SIGKILL`: a `docker compose up` in the foreground stops its containers
   when it is told to end.
3. `docker stop` on the containers that count and are still up, as in § 4.7's Stop.
   Where it fails and step 2 left a warning, one message says both.

**Quitting during a Stop** cuts step 2 to the ordinary five seconds, and the app waits
for the script's end, `SIGKILL` included, as for any server. Step 3 may be left undone
(§ 6).

**Restart** is Stop then Start. **The log** stays the project's log file, which holds
the script's output.

**Not claimed**, so such a row reads as it did before:

- containers of a Compose file in a subfolder. Their label names that subfolder
  (https://docs.docker.com/reference/cli/docker/compose/, 2026-12-22), and nothing
  sure ties it to the script. A file of another name in the project's folder does
  carry the folder, and is claimed where condition 3 holds too;
- containers a script starts with `docker run`, which carry no such label;
- a server published on neither port, or on an address `localhost` does not reach.

## 5. Invariants

`compose.py` takes an injected `run`, as `service.py` does, so no test needs Docker. The
trust boundary is the project's files (data until confirmed, ADR-0003) and Docker's
labels; anyone who can forge a label already controls Docker.

- **INV-1** — Every other launcher rule outranks rule 13.
  *Test:* corpus `django-postgres-compose` (still Django) and new
  `node-with-web-compose` (`NODE`). *Breaks when:* rule 13 is tried before rule 2.
- **INV-2** — A Compose file with only backing services is not a project.
  *Test:* corpus `compose-backing-image` (`postgres`, `"6000:6000"`) and
  `compose-backing-port` (`acme/store`, `"5432:5432"`), neither listed.
  *Breaks when:* either half of `is_backing` is dropped.
- **INV-3** — A web project's port is never its database's.
  *Test:* corpus `compose-web-random-port`: `web` on `"80"`, `postgres` on `"5432:5432"`;
  listed with no port. *Breaks when:* a service that `is_backing` is read for a port.
- **INV-4** — A scan runs no docker command.
  *Test:* `tests/test_scanner.py::test_a_scan_never_runs_docker`: a `docker` on the `PATH`
  that leaves a file when run; none after scanning a web Compose project.
  *Breaks when:* detection asks `docker compose config`.
- **INV-5** — The gate's files are the files Compose reads.
  *Test:* `tests/test_compose.py::test_the_command_names_its_files`: with
  `COMPOSE_FILE=other.yaml` in `.env`, the argv run holds `--file compose.yaml`; with
  no main file, a typed `docker compose up` is refused.
  *Breaks when:* the typed argv is run as written.
- **INV-6** — A change to the main file, the override file or `.env` asks again.
  *Test:* `tests/test_trust.py::test_each_compose_file_rearms_the_gate`: editing each,
  and adding and removing the last two, changes the fingerprint.
  *Breaks when:* only the main file is hashed.
- **INV-7** — Stop reaches only the project's own containers and removes nothing.
  *Test:* `tests/test_compose.py::test_stop_names_only_its_own_containers`: given an own
  container, a one-off of the same folder, and another folder's under the same
  project name, the one changing command is `docker stop` with the first id.
  *Breaks when:* containers are chosen by project name.
- **INV-8** — Start never replaces another folder's containers.
  *Test:* `tests/test_compose.py::test_a_shared_project_name_refuses_start`: a stopped
  `site` container of another folder. No `up` runs then:
  `tests/test_controller.py::test_another_folder_s_containers_of_the_same_name_begin_no_up`.
  *Breaks when:* the reading leaves out stopped containers.
- **INV-9** — No docker command runs while no reading is due.
  *Test:* `tests/test_controller.py::test_idle_compose_projects_ask_docker_nothing`:
  none with no Compose project or with its port free, one with its port held.
  *Breaks when:* every poll reads.
- **INV-10** — The state follows § 4.6's table and § 4.5's failure rules.
  *Test:* `tests/test_controller.py::test_compose_states`: one case per row; several
  published ports and none known (`running (wrong port)`); the database up beside an
  `exited` web container, with a Start last (`failed`) and without (`stopped`); a timeout and a refused reading with the port
  held. *Breaks when:* *ours* counts backing ports, or a timeout clears the reading.
- **INV-11** — A reading not yet back never shows as `port blocked`.
  *Test:* `tests/test_controller.py::test_a_due_reading_keeps_the_state`: the port is
  held before the reading lands; the row stays `starting`.
  *Breaks when:* the overlay settles on that poll.
- **INV-12** — Each cause in § 4.8 gives its own message.
  *Test:* `tests/test_compose.py::test_each_docker_problem_has_its_message`.
  *Breaks when:* the permission text is read as "not running".
- **INV-13** — Our `up` is not recorded, and closing the app leaves it running.
  *Test:* `tests/test_supervisor.py::test_compose_up_outlives_the_app`, with a stand-in
  command. *Breaks when:* `run_action` runs it, which stops its command on close.
- **INV-14** — Of `php -S` commands only § 4.1's form passes, naming the file it serves.
  *Test:* `tests/test_trust.py::test_php_server_shapes`: accepts § 4.1's samples and a
  router; refuses `-d auto_prepend_file=x`, a missing port, and `-t ..` with and
  without a router. `::test_an_option_is_never_taken_for_the_file`: `php -d` beside
  a file called `-d`.
  *Breaks when:* unknown words are ignored.
- **INV-15** — Rule 12 needs the Composer script.
  *Test:* corpus `php-composer-start` and `php-composer-serve-list` (8080), and
  `php-index-only` (not listed). *Breaks when:* `index.php` is a marker.
- **INV-16** — A port override replaces PHP's port, after the gate.
  *Test:* `tests/test_supervisor.py::test_php_port_is_replaced`: override 8123 runs
  `php -S localhost:8123 -t public` under the confirmation given for 8080.
  *Breaks when:* the port is appended, or replaced before the gate.

- **INV-17** — No docker command runs for a script project unless § 4.10's three
  conditions hold, nor for any other kind that is not a Compose project.
  *Test:* `tests/test_controller.py::test_an_ordinary_project_asks_docker_nothing`,
  with Docker installed and not, and
  `::test_a_script_run_by_systemd_or_on_a_socket_asks_docker_nothing`.
  A script that does not run is asked about twice for a port a stranger holds:
  `::test_docker_is_not_asked_for_ever_about_a_stranger_s_port`.
  *Breaks when:* any one of the conditions is dropped, or a held port is enough.
- **INV-18** — A start script's containers are its server only from when one publishes
  its port, and then until none is up. *Test:*
  `tests/test_controller.py::test_a_script_s_database_left_up_is_still_its_own`,
  `::test_a_start_script_s_containers_are_its_server`
  and `::test_a_held_port_that_is_not_the_script_s_reads_as_before`; with real
  processes, `tests/test_compose_scripts.py::test_a_script_that_runs_compose_is_followed_and_stopped`.
  *Breaks when:* any own container that is up counts, or each reading decides afresh.
- **INV-19** — Stop on such a script leaves none of the containers that count up, and
  touches no other. *Test:*
  `tests/test_controller.py::test_stopping_a_script_stops_its_own_containers`,
  `::test_a_database_that_is_not_the_script_s_outlives_its_stop`,
  `::test_a_script_that_ends_its_web_container_leaves_no_database` and INV-18's last
  test; for the longer grace,
  `tests/test_compose_scripts.py::test_a_script_gets_longer_than_the_usual_grace_to_stop_its_container`.
  *Breaks when:* only the process group is stopped, or every own container is.
- **INV-20** — Quitting during a Stop on such a script still ends the script. *Test:*
  `tests/test_compose_scripts.py::test_quitting_while_a_script_is_stopped_still_ends_it`.
  *Breaks when:* the longer grace is not cut short by the quit.
- **INV-21** — Without an answer from Docker, a script none of whose containers has
  counted is any other script. *Test:*
  `tests/test_controller.py::test_a_script_that_crashes_while_docker_never_answers`,
  `::test_stopping_a_script_while_docker_never_answers` and
  `::test_a_script_starts_at_login_while_docker_never_answers`.
  *Breaks when:* a timeout leaves such a project waiting.
- **INV-22** — A start is not said to have come to nothing by a passing reading, and is
  within a few seconds where it has. *Test:*
  `tests/test_controller.py::test_a_web_container_that_exits_at_once_never_reads_running`,
  `::test_a_script_whose_containers_are_not_up_yet_is_not_failed`,
  `::test_a_start_that_does_not_settle_is_told_after_a_few_seconds` and
  `::test_a_server_on_another_port_it_holds_is_believed_at_once`; for the pace,
  `tests/test_composewatch.py::test_a_start_that_has_not_settled_is_asked_about_sooner_for_a_while`.
  *Breaks when:* the first reading is believed, or the wait has no end.

## 6. Failure modes

- **A second published port is taken:** `up` fails and the log names it. The
  pre-flight covers the effective port only.
- **The web server inside is slow:** Docker holds the port once the container
  starts, so the row reads `running` before the page answers. The health check
  (LWSM-1034) tells the two apart.
- **Only the database was started, by hand:** the row reads `stopped`, unless a Start
  here was the last action (§ 4.6); Start, or Restart then, brings up the rest.
- **Started elsewhere, or before a relaunch, with no known port or only on other
  ports:** no reading is due, so the row reads `unknown` or `stopped` until a Start
  here.
- **Quitting while a Stop works:** the app waits two seconds, then leaves it. The
  desktop may end it there, and a container not yet stopped keeps running. A start
  script itself is always ended first (§ 4.10).
- **A deployment folder that is a link moved from one release to the next:** the
  containers carry the folder the link led to at their start, so after the move they
  read as another folder's: Stop does not reach them, and a port they hold reads
  `port blocked`.
- **Volumes left by another folder's project of the same name:** Start uses them, as
  `docker compose up` typed there does. The check of § 4.7 sees containers only.
- **A service with `profiles` that a `COMPOSE_PROFILES` line in `.env` enables:** `up`
  starts it, but the scan does not read `.env` for that, so a project with no other
  web service is not listed. The reason names `profiles`; the command can be typed.
- **A web service with `network_mode: host`:** Docker names no port for it. The scan
  does not list a project with no other, and says so; typed, its row never reads
  `running`, only `unknown` after a Start here.
- **A start script whose containers are held by a process that can be named**, as
  rootless Docker's or Docker Desktop's may be: Docker is not asked, and the row reads
  `port blocked` or `failed`. Not measured.
- **A Stop on a start script before its containers hold the port:** nothing shows
  Docker is in use, so the script gets the usual five seconds. If containers stay up,
  the row then reads `running` and a second Stop reaches them.
- **A start script's web container ended before the app ever saw it serve:** nothing
  ties the database it leaves up to the script, so Stop does not reach it.
- **Docker on another computer, or a Compose file run from another folder:** the
  row never reads `running`; a held port reads `port blocked`. Not supported.

## 7. Tests

§ 5 names each test: INV-1 to INV-4 and INV-15 in `tests/test_scanner.py` and
`tests/scanner_fixtures.py`'s `CORPUS`, holding no downloaded file; INV-5, INV-7, INV-8
and INV-12 in a new `tests/test_compose.py`; INV-6 and INV-14 in `tests/test_trust.py`;
INV-13 and INV-16 in `tests/test_supervisor.py`; INV-9 to INV-11, INV-17 to INV-19, INV-21, INV-22
and INV-8's second test in `tests/test_controller.py`; INV-20 and the tests with real
processes in `tests/test_compose_scripts.py`. A test that passes before the build is seen red
under its *Breaks when* instead.

**By hand, once, before release**, with Docker and a sample web server and
database: start, stop, restart, quit and reopen; start it from a terminal; check
the database's data survives a Stop and a Start.

## 8. Alternatives considered (and rejected)

- **`docker compose up` attached, as a child process.** § 2's first two faults stay.
- **`docker compose stop`.** Equally safe for data, and it stops services in
  dependency order. But it chooses by project name, so it would also stop another
  folder's containers of that name, and it reads files edited or deleted since.
- **`docker compose down`.** Also removes containers and networks, and anything
  written inside a container.
- **`docker compose ps` per project.** A command each, and it reads their files.
- **A YAML library.** A new dependency for three questions about a file.
- **The separate `docker-compose` command.** The plugin replaces it, and one spelling
  keeps one gate shape.

## 9. Out of scope

- **Podman** — deferred; not yet queued. `podman compose` hands over to
  `docker-compose` or `podman-compose`
  (https://docs.podman.io/en/latest/markdown/podman-compose.1.html, 2026-12-22), so
  its labels, ports and errors need measuring with containers running, which this
  draft did not do. `podman ps` accepts § 4.5's template (measured 2026-12-22, Podman
  6.2.1, with no containers).
- **Other Compose file names, profiles and single services** — deferred; not yet
  queued.
- **For a `start.sh` that runs `docker compose up`** (§ 4.10): its containers' own
  output in the log panel, and naming them when they end by themselves — deferred; not
  yet queued.

## 10. What checks this

| Rule | What catches a breach |
|------|----------------------|
| INV-1 to INV-21 | the test or corpus fixture each names in § 5 |
| § 4.4 the dialog says what is not checked | `tests/test_mainwindow.py`: the text shows for a Compose project and no other |
| § 4.5 Docker's labels and columns; § 4.7 a Stop keeps the data | **nothing** automatic — § 7's hand check |
| § 4.3 the lists cover the common backing services | **nothing** — judgement; a gap is one added name |

## 11. Cross-doc impact

- ADR-0003: a *Compose-managed* column in its verb table, and § 4.4 in § Trust.
  ADR-0004: § 4.6. ADR-0002's amendment: PHP's replaced port, `PORT` for Compose.
- `docs/design.md` § Detection rules and § Data flow.
- `docs/specs/LWSM-1023-more-server-kinds.md` §§ 4.2, 4.6, 4.7 and 9;
  `docs/specs/LWSM-1006-scanner-detection.md` § 4.4.
- `docs/claude/module-map.md`, `README.md` (the kinds found; Docker needed), the Start
  command window's help, and a `CHANGELOG.md` entry per half.

## 12. Cold-eyes loop log

Rows live in `../reviews/LWSM-1628-compose-and-plain-php-loop-log.md`.

## 13. Migration / compatibility

No file gains a key or a `schema_version`. 0.7.0 reads a 0.8.0 `projects.json` as
LWSM-1023 § 13 describes: `compose` is an unknown `kind`, loaded empty with a reason;
`PortRule.COMPOSE` is known; its gate refuses both new commands. `export_profile` writes
the kind as null, since `KINDS_BEFORE_0_8` does not hold it. `trust.json` keeps its
format, and `started.json` gains only ordinary PHP entries.
