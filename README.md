# LocalWebServerManager

> See which of your local websites are running, and start or stop
> them, from one window.

LocalWebServerManager is a free Linux desktop app for people who build
websites or web apps on their own computer. It finds the projects that
run a web server, shows which ones are running, and gives each one
Start, Stop and Open buttons.

![The main window: five sample projects, two of them running, each with its port and its Start, Stop, Restart and Open buttons](docs/screenshots/main-window.png)

**[Download the latest version](https://github.com/milnet01/LocalWebServerManager/releases/latest)**:
one file, nothing to install first. The steps are under
[Install](#install).

[![License](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

Current version: **0.9.0**. It works today, and it is still early:
until 1.0, a new release may change how something works.
<!-- scripts/check-version-drift.sh matches the version line above, and
cut-release rewrites it: never edit it by hand. -->

## What it's for

If you keep several web projects in one folder, each starts a
different way, on a different port (the number at the end of an
address such as `localhost:3000`), and nothing tells you which are
running. When this project was scoped, two of the author's
seven local servers were quietly running and nothing on screen
said so.

This app scans your projects folder, works out how each project
starts and which port it wants, and gives you one window with a
row per project: a status light, a Start/Stop button, its live
output, and a link to open it in your browser. It runs each
project's own start script and never edits your projects.

## Install

### Download (nothing to install first)

1. From the [latest release](https://github.com/milnet01/LocalWebServerManager/releases/latest),
   download `LocalWebServerManager-<version>-x86_64.AppImage`.
2. Make it executable: right-click it, **Properties > Permissions >
   Is executable**, or run `chmod +x LocalWebServerManager-*.AppImage`.
3. Double-click it. The window opens.

It runs on 64-bit Linux at least as new as Debian 12 (glibc 2.36),
with no Python or Qt installed. It does not add itself to your
application launcher.

**It updates itself**, from the first release after 0.5.1. At each
start it asks GitHub whether a newer version exists, and a notice
at the foot of the window offers it. Nothing downloads until you click
**Update now**. The app then checks that the download was signed by
the author, replaces its own file and reopens. Your servers keep
running. Turn the check off in **Settings > Preferences**, or ask by
hand with **Settings > Check for updates**. Copies of 0.5.1 and
earlier have no updater: download the newer version by hand once.

### First steps

1. **Start the app.** It looks in the `projects` folder in your home
   folder. If you have no such folder, it asks where your projects are.

2. **Check what it found.** The app lists the projects and saves
   nothing until you confirm. To add more folders later, open
   **Settings > Preferences**, then press **Rescan**.

3. **Press Start on a row.** The first time you start a given
   project, the app shows you exactly what it is about to run and
   asks you to confirm — it will not run a script on your behalf
   that you have not seen. Approve it once and it remembers, and
   it asks again if that script later changes.

4. **Press Open** to open the running site in your browser, and
   **Stop** when you are done. Quitting the app leaves your
   servers running, on purpose.

5. **Press Rescan** after you add a new project, to pick it up
   without restarting.

The folders to search are kept in
`~/.config/localwebservermanager/scan-roots`, one per line. Your
project list is in `~/.config/localwebservermanager/projects.json`,
and each project's log is in
`~/.local/state/localwebservermanager/logs/`.

## What it does

- **It finds your projects for you.** Point it at the folder your
  projects live in and it works out which ones run a web server,
  how each one starts, and which port each one wants. It knows a
  start script of your own, a `package.json` (Vite and Astro
  included), plain Python and Node servers, Laravel, Rails,
  Django, Hugo, Jekyll, ASP.NET Core and Go projects, a PHP
  project whose `composer.json` starts PHP's own test server, and a
  project that runs in Docker, by its Compose file. The last kind
  needs Docker and its Compose plugin installed; stopping it stops
  its containers and removes nothing.
- **One window, one row per project.** A coloured light and the
  word for what the server is doing, such as `running`, `starting`,
  `stopped` or `failed`. The word is always there, so the colour is
  never the only thing telling you. A running project also shows how
  much processor time and memory it uses.
- **Start, Stop and Restart buttons**, on every row. It runs your
  project's own start script and never changes a single file in
  your project.
- **An Open button** that opens the running site in your browser.
  It is offered whenever the site is running. For a server this
  app did not start, it first shows you what is holding the port
  and asks before opening it. The box in each row picks which
  browser that project opens in.
- **A Rescan button** that goes and looks again, folding in new
  projects without losing anything you changed by hand.
- **Stop all**, beside Rescan and in the tray icon's menu, stops
  every server this app runs itself in one go. It asks first and
  lists each one. A server something else runs, such as systemd,
  keeps running; the question names it, and its own Stop button
  still works.
- **It waits in the tray.** Where your desktop has a tray, closing
  the window hides it there instead of ending the app, and the
  first time a note says so. Click the icon to bring the window
  back. Its menu offers **Show window** or **Hide window**, **Stop
  all servers...** and **Quit**. Hovering over it says how many
  projects are running.
- **It offers to pick up where you left off.** If servers it was
  running when it last closed are stopped when it starts again,
  after a reboot say, it lists them and asks **Start them
  again?** It lists a project with no port number too, and says it
  cannot tell whether that one is still running. A start script you
  have not approved still asks first.
- **Start when I log in.** In the downloaded app, **Settings >
  Preferences** has **Start when I log in, waiting in the tray**.
  Tick it and the app starts with your desktop session, its window
  hidden in the tray.
- **Start a project when you log in.** Right-click a project and
  tick **Start when I log in**. The app has to start at login too;
  if that is off, the downloaded app offers to turn it on. When it
  starts at login, it starts each ticked project that is not already
  running. If its start script still needs your OK, you are asked when
  you tick the box, never at login. A script that changes later is
  skipped at login, and a tray note names the projects that did not
  start.
- **A note when a server stops on its own.** If a server the app
  started stops without you pressing Stop, a tray notification
  names it, and the window's banner says it too.
- **Your own menu entries for each project.** Right-click a
  project and choose **Custom actions…** to add entries that open a
  file in the project, open a web page, or run a command in the
  project's folder. A command's output goes to the project's log,
  it is stopped after 60 seconds, and one you did not add in that
  window asks before it runs.
- **Eight colour themes**, including two high-contrast ones, and
  it starts dark. Your choice is remembered. You can also save a
  theme to a file, change its colours, and import it, or one a friend
  made. The app warns you when a theme is hard to read, and
  **Ctrl+Shift+T** always brings the default theme back.
  [How to make a theme](docs/making-a-theme.md) explains every
  colour.
- **Built to be readable.** Text scales with your system setting,
  and **Settings > Text size** takes it further — 100 % to 200 %,
  on top of whatever your desktop already asked for, and
  remembered. The keyboard focus outline is visible, colours are
  checked against a contrast standard, and screen readers are told
  when a project changes state — once, not once a second. When
  something fails, the message appears under the project it is
  about rather than in the corner of the window.
- **Drive it from the keyboard.** `/` jumps to a filter box and
  narrows the list as you type, Escape clears it, the number keys
  jump to a project, and Enter starts or stops the one you are on.
  If you use speech input, Preferences can turn off `/` and the
  number keys, so a spoken word does not move you.
- **View > What's using a port?** tells you what is listening
  on a port you type in, and names the project when it is one of
  yours.
- **A log per project**, written to a private file and capped in
  size so a chatty server cannot fill your disk.
- **Read a server's output in the app.** Press Ctrl+L on a
  project, or choose **View output** from its menu, and its output
  opens under the list, following new lines unless you scroll back
  to read. A project that failed shows a **View output** button
  right under it, so you can see why without opening a terminal.
  Escape takes you back to the project. A project run by its own
  system service shows that service's journal instead.
- **Find the error without scrolling.** In the output panel,
  **Jump to last error** (Alt+E) moves straight to the last line
  that looks like an error, highlights it and reads it out.
  **Errors only** (Alt+O) hides every other line. A line counts as
  an error when it contains `Traceback`, `ERROR`, `CRITICAL` or
  `Exception`, or reports a non-zero exit. Preferences lets you
  change those words to the ones your servers print. **Copy last
  error** (Alt+C) puts that line on the clipboard, to paste into a
  message or a search.
- **Find a word in the output.** Type it in the panel's **Find**
  box (Alt+I) and press Enter: the first match is highlighted,
  brought into view and given the focus, so a screen magnifier
  follows it. F3 finds the next match and Shift+F3 the one before;
  the buttons beside the box do the same.
- **Adjust a project from its right-click menu.** Change its port or
  its start command, have the app check that the site really answers,
  or hide the project from the list. A project that uses a unix socket,
  a special file, instead of a port can be tracked too: choose **Unix
  socket…** and give the file's path.
- **Move your setup to another computer.** The **File** menu saves your
  project list and preferences to one file, a profile, and loads it
  again.

**Still to be proven**

- **Starting a project when you log in is new and little tried.**
  Right-click it and tick "Start when I log in". It has not yet been
  through a real log-out and log-in, so check it before you rely on it.

## Requirements

- **64-bit Linux.** It is made for KDE Plasma and should work on other
  Linux desktops. One feature needs KDE: putting the window back
  where it was. Elsewhere it opens at the size it had, wherever
  the desktop puts it.
- **To run from the source: Python 3.13 or newer**, and
  [uv](https://docs.astral.sh/uv/). The download needs neither.

There is no Windows or macOS version. The roadmap looks at both
(LWSM-1024 and LWSM-1025) and promises neither.

## For developers

### From the source

This needs Python and uv (see **Requirements**), and gives you the
launcher entry.

```bash
git clone https://github.com/milnet01/LocalWebServerManager.git
cd LocalWebServerManager
uv sync                 # installs everything it needs, exact versions
uv run lwsm             # open the window
```

To put it in your application launcher, so you can start it like
any other app and pin it to your panel:

```bash
./scripts/install-desktop-entry.sh
```

That writes only inside your own home folder and needs no
password.

### Contributing

```bash
uv sync --extra dev                   # dev tools too
git config core.hooksPath .githooks   # run the gate before every push
./scripts/local-ci.sh                 # lint, format, tests — the full gate
```

`scripts/local-ci.sh` is the single source of truth for CI: the
GitHub Actions workflow prepares a machine and then calls it, so a
check cannot exist in CI that you are unable to run first.

The tools it runs are pinned in `scripts/ci-tools.env`, which the
workflow reads too — so both sides run the same shellcheck,
actionlint and uv. yamllint is pinned in `uv.lock`, like the other
Python tools. If yours differ the gate says so and tells you the
run no longer predicts GitHub. Bump a version there and the workflow
follows; `tests/test_ci_contract.py` fails if the two ever part.

The `core.hooksPath` line above installs a `pre-push` hook that runs
the gate for you and scans the pushed commits for secrets. A docs-only
push runs only the documentation checks (`./scripts/local-ci.sh --docs`).

Before cutting a release, `./scripts/local-release.sh` reports
whether one is safe to cut. It changes nothing git tracks.

Start with [CONTRIBUTING.md](CONTRIBUTING.md) and [ROADMAP.md](ROADMAP.md),
where everything planned has a stable ID.

### Documentation

- [ROADMAP](ROADMAP.md) — what's planned, with stable IDs.
- [CHANGELOG](CHANGELOG.md) — what's shipped, Keep-a-Changelog
  format with an `[Unreleased]` block at the top.
- [docs/discovery.md](docs/discovery.md) — the
  problem, users, success criteria, tech stack, out of scope.
- [docs/decisions/0002-port-contract.md](docs/decisions/0002-port-contract.md)
  — the change each managed project needs so its port can be set
  from outside.
- [docs/design.md](docs/design.md) — architecture
  diagram, components, data flow.
- [docs/design-look-and-feel.md](docs/design-look-and-feel.md) — the
  theme layer, the palettes, and the token contract every widget
  colours through. Split out of the design document in 2026-08.
- [docs/design-accessibility.md](docs/design-accessibility.md) — who
  the app is built for, what magnifier use demands of the layout, and
  the check table every accessibility item is accepted against. Split
  out of the design document in 2026-08.
- [docs/decisions/](docs/decisions/) — Architecture Decision
  Records. Why we chose X over Y.
- [docs/glossary.md](docs/glossary.md) — domain terms used in
  code and docs.
- [docs/known-issues.md](docs/known-issues.md) — findings
  deferred because they're blocked by an unbuilt feature.
- [docs/audit-allowlist.md](docs/audit-allowlist.md) —
  project-specific false-positive memory for the static-analysis
  and code-review passes.
- [docs/ideas.md](docs/ideas.md) — mid-flight ideas pending a
  decision on where they belong.
- [docs/standards/](docs/standards/) — coding, documentation,
  testing, commits, dependencies.

## License

[MIT](LICENSE).
