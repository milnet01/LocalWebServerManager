#!/usr/bin/env bash
# Screenshots for the project page, taken from MADE-UP data only.
#
#   ./scripts/take-screenshots.sh [folder]     docs/screenshots by default
#
# The app reads its project list from $XDG_CONFIG_HOME, so pointing that at a
# demo directory is enough to keep the real list out of frame. `demoreel` runs
# the app on a private virtual display, so nothing from the desktop is in
# frame either. Two of the sample servers are started by the app's own
# supervisor, which records them as a user's Start would, so each window takes
# them back and shows them as running (LWSM-1647). Both are stopped on exit.
#
# Everything else is written under build/demo/ (ignored by git). Nothing goes to
# /tmp, which is RAM on the author's machine.
set -euo pipefail
mkdir -p "${1:-$(dirname "$0")/../docs/screenshots}"
out="$(cd "${1:-$(dirname "$0")/../docs/screenshots}" && pwd)"
cd "$(dirname "$0")/.."

work="$PWD/build/demo"
config="$work/config/localwebservermanager"

if ! command -v demoreel >/dev/null 2>&1; then
    printf 'take-screenshots: demoreel is not installed; nothing was changed\n' >&2
    exit 1
fi

# One run at a time: a second would delete the first's demo config out from
# under its app (L10-L4). The lock goes with the process, however it ends.
mkdir -p build
exec 9>build/demo.lock
if ! flock -n 9; then
    printf 'take-screenshots: another run is in progress; nothing was changed\n' >&2
    exit 1
fi

# In front of a command of the project's environment: gives it the demo's own
# folders. The app claims its single-instance socket in the runtime directory:
# with the real one a running copy of the app is woken instead and the
# screenshot shows an empty display (L7-M4). Set inside `uv run`, which keeps its
# cache in one.
private=(
    uv run --quiet env -u WAYLAND_DISPLAY QT_QPA_PLATFORM=xcb XDG_SESSION_TYPE=x11
    XDG_CONFIG_HOME="$work/config" XDG_STATE_HOME="$work/state"
    XDG_DATA_HOME="$work/data" XDG_CACHE_HOME="$work/cache"
    XDG_RUNTIME_DIR="$work/run"
)

# Stops what the supervisor's record in $work names, each by its PID and only
# while that PID is still the process that was started.
stop_servers() {
    [ -e "$work/state/localwebservermanager/started.json" ] || return 0
    "${private[@]}" python - <<'EOF'
import sys

from lwsm.ports import PortProbe
from lwsm.stores import StartedStore, default_started_path
from lwsm.supervisor import Supervisor

supervisor = Supervisor(probe=PortProbe(), started=StartedStore(default_started_path()))
outcomes = [supervisor.stop(project) for project in supervisor.adopt()]
supervisor.close()
sys.exit("\n".join(outcome.warning for outcome in outcomes if outcome.warning) or 0)
EOF
}

cleanup() {
    # Its record is all that says which servers are left, so it is kept if one is.
    if stop_servers; then
        rm -rf "$work"
    else
        printf 'take-screenshots: a sample server was not stopped; see %s\n' "$work" >&2
    fi
}
trap cleanup EXIT
# Exit rather than return: a returning INT trap let the script carry on into
# the next shot against a deleted $work (L7-L8). EXIT then cleans up once.
trap 'exit 130' INT TERM

# What a run that was killed left behind.
stop_servers
rm -rf "$work"
mkdir -p "$config" "$work/state" "$work/data" "$work/cache" "$work/projects" \
    "$work/shots"
mkdir -m 700 "$work/run"

# Five sample projects, each a real directory with a real launcher written in
# the language its argv runs it with (L10-L5), on ports the system hands out.
"${private[@]}" python - "$work/projects" "$config/projects.json" <<'EOF'
import json
import socket
import sys
import time
from pathlib import Path

from lwsm.ports import PortProbe
from lwsm.stores import (
    StartedStore,
    TrustStore,
    default_started_path,
    default_trust_path,
)
from lwsm.supervisor import Supervisor
from lwsm.trust import launcher_confirmation

root, target = Path(sys.argv[1]), Path(sys.argv[2])
samples = [
    ("recipe-box", "Recipe Box", True, "shell", ["./start.sh"]),
    ("photo-gallery", "Photo Gallery", True, "python", ["python3", "serve.py"]),
    ("budget-planner", "Budget Planner", True, "node", ["node", "serve.mjs"]),
    ("book-club", "Book Club", True, "shell", ["./start.sh"]),
    ("weather-dashboard", "Weather Dashboard", False, "shell", ["./start.sh"]),
]
started = {"photo-gallery", "book-club"}
launchers = {
    "shell": "#!/bin/sh\nexec python3 -m http.server PORT --bind 127.0.0.1\n",
    "python": (
        "import os\n"
        'os.execvp("python3", ["python3", "-m", "http.server", "PORT",'
        ' "--bind", "127.0.0.1"])\n'
    ),
    "node": (
        'import { spawn } from "node:child_process";\n'
        'spawn("python3", ["-m", "http.server", "PORT"], { stdio: "inherit" });\n'
    ),
}
# All held at once, so that no two are the same.
held = [socket.create_server(("127.0.0.1", 0)) for _ in samples]
ports = sorted(sock.getsockname()[1] for sock in held)
for sock in held:
    sock.close()

records = []
for (folder, name, known, kind, argv), port in zip(samples, ports, strict=True):
    base = root / folder
    base.mkdir()
    launcher = base / argv[-1].removeprefix("./")
    launcher.write_text(launchers[kind].replace("PORT", str(port)))
    launcher.chmod(0o755)
    records.append({
        "path": str(base), "name": name, "port": port if known else None,
        "kind": kind, "argv": argv, "added": "2026-09-25T12:00:00Z",
    })
target.write_text(json.dumps({"schema_version": 1, "projects": records}, indent=2))

trust = TrustStore(default_trust_path())
supervisor = Supervisor(
    probe=PortProbe(), trust=trust, started=StartedStore(default_started_path())
)
for record in records:
    base = Path(record["path"])
    if base.name not in started:
        continue
    argv = tuple(record["argv"])
    trust.confirm(base, launcher_confirmation(base, argv)[0])
    supervisor.start(base, record["name"], argv, record["port"])
    for _ in range(100):
        try:
            socket.create_connection(("127.0.0.1", record["port"]), 1).close()
            break
        except OSError:
            time.sleep(0.1)
    else:
        sys.exit(f"take-screenshots: {record['name']} did not start")
supervisor.close()
EOF

shoot() {  # shoot <theme> <output name> [demoreel -a steps...]
    local theme="$1" name="$2"
    shift 2
    # The window is sized to the display, or it opens at its default size in
    # one corner and the rest of the picture is black.
    printf '{"schema_version": 1, "theme": "%s", "x": 0, "y": 0, "width": 1280, "height": 800}\n' \
        "$theme" >"$config/settings.json"
    # Into $work/shots, never straight into $out: a failure on shot 3 would
    # leave the folder holding a mix of new and old images.
    demoreel shot -o "$work/shots/$name.png" -s 1280x800 -a 'wait 4' "$@" -- \
        "${private[@]}" lwsm ||
        {
            printf 'take-screenshots: demoreel failed on "%s"; %s is unchanged\n' \
                "$name" "$out" >&2
            exit 1
        }
}

shoot midnight main-window
shoot ledger light-theme
shoot highcontrast-dark high-contrast
# By a click: the box may hold the focus already, and a slash is then typed.
shoot midnight filtered -a 'click 70 49' -a 'type book' -a 'wait 1'

# All four came out: only now do they replace the published ones.
mv -f "$work"/shots/*.png "$out"/
