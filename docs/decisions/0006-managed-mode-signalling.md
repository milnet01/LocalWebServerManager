# ADR-0006: Managed-mode signalling — `LWSM_MANAGED`

- **Status:** Accepted
- **Date:** 2026-08-03
- **Deciders:** Project lead
- **Related:** [ADR-0002](0002-port-contract.md),
  [ADR-0003](0003-launch-via-project-scripts.md),
  `docs/private/port-contract-prompt.md` (author-private)

## Context

Two sibling projects ship their own system-tray applet whose job
is to start their server at login and offer start / stop / open.
Once this manager does that centrally, those applets are
redundant — two tray icons for what is now one row in one window.

The user asked for the siblings to **detect this manager and
suppress their own tray**. "Detect" admits two very different
readings, and picking the wrong one produces a bad failure:

1. **Is the manager installed on this machine?** — the literal
   reading. But a user who starts `project-c` by hand from a
   terminal, with the manager closed, then has no tray *and* no
   manager: the app becomes harder to reach than before. The
   condition is also awkward to test without coupling every
   sibling to this project's install paths.
2. **Did the manager launch this instance?** — narrower, and
   exactly the condition under which a tray is redundant. It is
   also trivially testable and creates no coupling at all.

Reading 2 is strictly better: it suppresses the tray in every
case the user cares about, and keeps it in the one case where
losing it would hurt.

A third option — the manager writes a marker file that siblings
look for — was rejected. It inverts the dependency (siblings
would read this project's config directory), and it cannot
distinguish "installed" from "running" from "launched this
instance" without more machinery than the problem deserves.

## Decision

**The manager sets `LWSM_MANAGED=1` in the environment of every
process it spawns. A sibling that sees it suppresses its own tray
icon and runs headless.**

The contract, for the sibling side:

1. If `LWSM_MANAGED` is set to `1`, do not create a tray icon.
   Run the server exactly as normal, logging to stdout.
2. If it is absent or set to anything else, behave exactly as
   today — tray and all. Absence must be the unchanged path, the
   same rule as ADR-0002 case 3.
3. Condition only these on it: no tray icon, no browser tab
   opened by the app itself at start (the manager's Open does that
   job; LWSM-1030), and the link file below. It is not a licence
   to change ports, paths, or logging; the manager reads stdout
   and probes ports, and both must work identically either way.

**`LWSM_MANAGED` is a presentation hint with no security value.
Never use it to grant, skip, or relax anything.** It is
unauthenticated, trivially forged (`LWSM_MANAGED=1 ./start.sh`),
inherited by every descendant, and readable from
`/proc/<pid>/environ` by any local process. Stated here in the
normative voice, and repeated in the adoption prompt, because this
text is pasted into seven separate codebases where the natural next
thought is *"if we're managed, we can skip the confirmation"* or
*"…enable the debug endpoint"*. That sentence costs nothing today
and is impossible to retrofit across seven repositories later
(security review, 2026-08-03).

It travels with `PORT` in the same environment, is delivered by
the same adoption prompt, and is one `os.environ.get` on the
sibling side.

**Quitting the tray must not become quitting the server.** One
sibling tray's Quit stops its server, and another's is labelled
"Quit (stops the server)". A suppressed
tray means neither runs — which is correct — but any sibling
retaining a headless quit path must not stop a server the manager
believes it owns.

### The Open link file (LWSM-1587)

Some apps admit a browser only through a one-use secret link, so
the manager's Open, which goes to `http://localhost:<port>/`, is
refused. The app hands the manager a fresh link through a file,
never through stdout, which the manager keeps as a log.

1. With `LWSM_MANAGED=1`, for a server it starts, the manager also
   sets `LWSM_OPEN_URL_FILE` to an absolute path inside a
   per-project directory it creates, mode 0700, under
   `$XDG_RUNTIME_DIR/lwsm/`. The path is derived from the project,
   so a relaunched manager finds the file of a server it adopted.
   With no usable `XDG_RUNTIME_DIR` the variable is not set.
   A systemd user service gets the variable in the manager's
   drop-in, beside `PORT` and `LWSM_MANAGED` (ADR-0003 § Service-managed
   projects), quoted for systemd. A path holding a character systemd
   cannot read back, such as a newline, is not written there.
2. The app writes one URL line there, atomically (a temporary file
   in the same directory, then a rename), mode 0600. It rewrites
   the file when the link is spent, and may remove it on stop.
3. Open reads the file, for a server the manager started or one
   running in the project's own systemd unit, and opens that URL
   in the browser Open already uses. No file, or one that cannot
   be read, falls back to the plain URL.
4. The manager removes the directory once the server has exited.
   For a service that is after a stop systemd finished, a start
   that started nothing, or a start after which the unit reads
   `failed` or `inactive`.
5. Variable unset: the app behaves as it does today.

An app should write only when `LWSM_MANAGED` is `1`, the path is
absolute, and the directory exists, belongs to the user and has
mode 0700. The secret's protection is those modes, never the
variable, and `LWSM_MANAGED` still grants nothing. The manager
never logs the file's contents. Open passes the URL on the
browser's command line, which another local user can read through
`/proc` while the browser starts; accepted, because a browser
takes a URL no other way that works for every install, and the
link is spent on first use.

## Consequences

**Positive:**

- The two per-project tray applets can be deleted from
  `~/.config/autostart/` once the manager's own start-at-login
  lands (LWSM-1027), which is what makes the consolidation a real
  simplification rather than a trade.
- No coupling: a sibling never learns this project's name, paths
  or config format. It reads one environment variable.
- A hand-launched server keeps its tray, so nothing is lost in
  the case where the manager is not involved.
- Costs the sibling one line, and adoption is independent per
  project.

**Negative:**

- Does not satisfy the literal request. A user who launches a
  sibling by hand *while the manager is open* still gets a tray
  icon alongside the manager's row. Judged the right trade: a
  spurious tray is a cosmetic annoyance, a missing one is a
  usability loss.
- One more thing for each sibling to implement, though it rides
  along with the port contract they are already adopting.

**Neutral:**

- Nothing enforces it. A sibling that ignores `LWSM_MANAGED`
  shows a redundant tray and is otherwise fine — the same
  gradual-adoption posture as the port contract.
