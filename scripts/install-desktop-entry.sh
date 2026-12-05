#!/usr/bin/env bash
# Install the desktop entry and icon into the CURRENT USER's home, so the app
# can be launched and pinned like any other application (LWSM-1142).
#
# Nothing here touches system directories and nothing needs root: everything
# lands under $XDG_DATA_HOME (default ~/.local/share), which is the per-user
# half of the same search path /usr/share provides.
#
# Why the Exec line is rewritten rather than shipped ready to use:
# `packaging/*.desktop` carries `Exec=lwsm`, which is correct once the package
# is installed and the console script is on PATH. A development checkout keeps
# that script inside .venv/, which is deliberately NOT on PATH — so an entry
# copied verbatim would appear in the launcher and fail to start. This resolves
# the interpreter that actually exists and writes an absolute path.
#
# Usage:
#   ./scripts/install-desktop-entry.sh              # resolve automatically
#   ./scripts/install-desktop-entry.sh /path/to/lwsm
set -Eeuo pipefail

# A path given on the command line is made absolute BEFORE the cd below, so it
# means what it meant where the user typed it, and the Exec line a launcher
# runs from no particular directory is absolute (L7-L4).
given=""
if [ $# -ge 1 ]; then
    case $1 in
        /*) given=$1 ;;
        *) given="$PWD/$1" ;;
    esac
fi

# `lwsm` on PATH is looked up here too, before the cd: `command -v` answers with
# a relative path for a relative PATH entry, which means a directory of the
# user's shell, not of the checkout (LWSM-1535).
on_path="$(command -v lwsm 2>/dev/null || true)"
case $on_path in
    /* | "") ;;
    *) on_path="$PWD/$on_path" ;;
esac

cd "$(dirname "$0")/.."

app_id="io.github.milnet01.LocalWebServerManager"
# A relative XDG_DATA_HOME is invalid and ignored, per the spec; read after the
# cd it would name a folder inside the checkout (LWSM-1535).
case ${XDG_DATA_HOME:-} in
    /*) data_home="$XDG_DATA_HOME" ;;
    *) data_home="$HOME/.local/share" ;;
esac
apps_dir="$data_home/applications"
icon_dir="$data_home/icons/hicolor/scalable/apps"

# The executable, in order of preference: one named on the command line, this
# checkout's venv, then whatever is on PATH.
if [ -n "$given" ]; then
    exec_path="$given"
elif [ -x ".venv/bin/lwsm" ]; then
    exec_path="$PWD/.venv/bin/lwsm"
elif [ -n "$on_path" ]; then
    exec_path="$on_path"
else
    echo "error: no 'lwsm' executable found." >&2
    echo "       run 'uv sync --extra dev' first, or pass the path as an argument." >&2
    exit 1
fi

# -f as well as -x: a searchable directory is "executable" to -x, and was
# published as a launcher entry that cannot start (L10-L2).
if [ ! -f "$exec_path" ] || [ ! -x "$exec_path" ]; then
    echo "error: '$exec_path' is not an executable file." >&2
    exit 1
fi

# A newline ends the Exec and TryExec lines early and writes the rest of the
# path into the entry as a line of its own. No escape keeps such a path whole
# through the Exec quoting, so it is refused (L10-L1). Every other control
# character too: the Desktop Entry spec allows none in a string, and without
# desktop-file-validate nothing else would catch one (LWSM-1614).
case $exec_path in
    *[[:cntrl:]]*)
        echo "error: the path to the executable contains a control character." >&2
        exit 1
        ;;
esac

mkdir -p "$apps_dir" "$icon_dir"
install -m 0644 "packaging/$app_id.svg" "$icon_dir/$app_id.svg"

# Both keys, because they answer different questions: Exec is what runs,
# TryExec is what the launcher checks before offering the entry at all. Leaving
# TryExec as the bare name would hide a perfectly working entry.
#
# They are quoted DIFFERENTLY, and that is the spec rather than an oversight.
# Exec is a command line, so it is parsed and must be quoted; TryExec is a
# path, compared against the filesystem, and quoting it would make the launcher
# look for a file whose name begins with a quote.
#
# Both are still string values, so both take the string-value layer: a
# backslash is written as two. Raw, `back\slash` reads back as `back lash`,
# because `\s` is the escape for a space — measured with GLib's KeyFile and
# kreadconfig6, which hid the entry (L10-L1).
#
# TWO escaping layers, applied in this order, because the spec has two: the
# quoting rule reserves `"`, backtick, `$` and backslash inside a quoted
# argument, and the string-value rule then escapes the backslashes that
# produced. So a literal backslash ends up as FOUR, which the spec states
# outright and `desktop-file-validate` enforces — a single pass writes
# `Exec="...back\\slash..."` and the validator rejects it as an unclosed
# quote.
#
# The path is the INPUT to this sed, never its replacement, which is the whole
# point (LWSM-1209).
#
# And `%` is doubled first: the spec reserves it for field codes in Exec, so a
# checkout under `.../50%u/` would have had `%u` replaced by a URL (L7-L5).
exec_quoted=$(printf '%s' "$exec_path" | sed -e 's/%/%%/g' -e 's/[\\"`$]/\\&/g' -e 's/\\/\\\\/g')
tryexec_escaped=$(printf '%s' "$exec_path" | sed -e 's/\\/\\\\/g')

# awk via ENVIRON, not `sed s|...|$exec_path|` and not `awk -v`. A path is data
# and both of those treat it as syntax: in a sed replacement `&` expands to the
# whole match and `|` closes the s-command, so a checkout under `a&b` wrote
# `Exec=/home/u/aExec=lwsmb/lwsm` and one under `pipe|x` failed outright; `awk
# -v` would process backslash escapes in the value. ENVIRON does neither.
# Written here, published only once it has validated. The trap covers the awk,
# the chmod and the validation alike — any of them can leave through `set -e`.
# The name must still END in `.desktop`: desktop-file-validate refuses any other
# extension outright, so a plain mktemp template fails the check it exists to
# run. Measured 2026-09-07.
#
# In a private folder BESIDE applications/, never inside it (LWSM-1488): a
# `.desktop` file there is one a launcher rescan can list mid-validation, and a
# killed run would leave it there. The sibling is on the same filesystem, so
# the publish below is still a rename.
stage_dir=$(mktemp -d "$data_home/.lwsm-install.XXXXXX")
entry_tmp="$stage_dir/$app_id.desktop"
trap 'rm -rf "$stage_dir"' EXIT

LWSM_EXEC_LINE="Exec=\"$exec_quoted\"" \
LWSM_TRYEXEC_LINE="TryExec=$tryexec_escaped" \
    awk '
        # Only the main group: a later [Desktop Action ...] group has its own
        # Exec= and must keep it.
        /^\[/        { main = ($0 == "[Desktop Entry]") }
        main && /^Exec=/     { print ENVIRON["LWSM_EXEC_LINE"];    next }
        main && /^TryExec=/  { print ENVIRON["LWSM_TRYEXEC_LINE"]; next }
                     { print }
    ' "packaging/$app_id.desktop" > "$entry_tmp"
chmod 0644 "$entry_tmp"

# Validate what was actually written, never the template — the rewrite above is
# the step that can produce an invalid file.
#
# And validate it BEFORE it is published (LWSM-1267). Checking the live file
# means a malformed entry has already appeared in the launcher, and `set -e`
# then exits leaving it there for the user to find. The temporary file sits on
# the destination's filesystem so the publish below is a rename — atomic, so
# nothing sees a half-written entry either. Same discipline as
# configfile.write_atomically on the Python side.
if command -v desktop-file-validate >/dev/null 2>&1; then
    desktop-file-validate "$entry_tmp"
else
    echo "note: desktop-file-validate not installed; entry written unchecked." >&2
fi

# Publish. `mv` within one filesystem is a rename, so the entry appears whole or
# not at all, and replacing an existing one is not a window in which the
# launcher can read a truncated file.
#
# An entry already there that differs may hold edits the user made in KDE's Menu
# Editor, which saves into this very file: keep a copy and say so (LWSM-1535).
live="$apps_dir/$app_id.desktop"
if [ -f "$live" ] && ! cmp -s "$live" "$entry_tmp"; then
    # A second differing install must not overwrite the first copy: that one may
    # hold an earlier Menu Editor edit, now the only record of it.
    backup="$live.bak"
    if [ -e "$backup" ]; then
        backup="$live.bak.$(date +%Y%m%dT%H%M%S)"
    fi
    cp -p "$live" "$backup"
    echo "note: replaced an existing entry that differed; the old one is at $backup" >&2
fi
mv "$entry_tmp" "$live"
rmdir "$stage_dir"
trap - EXIT

# Cache refreshes. Each is best-effort: a missing tool means the desktop
# environment picks the entry up on its own schedule instead, which is slower
# but not broken, and is not a reason to fail an install that succeeded.
#
# `gtk-update-icon-cache` is deliberately NOT run here, and this is the one
# comment in this file worth reading before "improving" it.
#
# $data_home/icons/hicolor is SHARED: every application that installs a
# per-user icon writes into it. It normally has no `index.theme` and no
# `icon-theme.cache`, and icon lookup then reads the directory directly, which
# works for everyone. Generating a cache there does not merely speed that up —
# it CHANGES the lookup, because once a cache exists it is treated as
# authoritative for that directory and anything the cache does not list stops
# resolving. So a cache built by this installer silently governs every OTHER
# application's icons too.
#
# Measured on 2026-08-18, not theorised: running it once here produced a 1,932
# byte cache over a tree holding 90 icons, and about seventeen of the user's
# pinned launchers went blank until the cache was deleted and plasmashell
# restarted. Installing one application's icon must not be able to do that.
#
# Nothing is lost by omitting it: with no cache present the icon resolves from
# the file, which is verified by the entry working.
#
# Written as `if` blocks rather than `A && B || C`: shellcheck 0.9 (which is
# what the CI runner's apt ships) reports SC2015 on that form and 0.11 does
# not, so the two refreshes here then were green locally and red on GitHub for
# every push on 2026-08-18. The tool versions are pinned now (scripts/ci-tools.env),
# but the explicit form is clearer anyway and cannot re-open the argument.
#
# `update-desktop-database` is not run either (LWSM-1487). All it rebuilds is
# `mimeinfo.cache`, in the applications folder every per-user app shares, and
# this entry declares no `MimeType=`, so it gains nothing — while creating that
# cache is the same "a cache makes a shared directory authoritative" hazard as
# above. The launcher's listing is KDE's sycoca, refreshed below.
#
# Best-effort, but said aloud (LWSM-1284): "Installed:" below was printed
# whether or not the launcher's caches knew about the entry.
if command -v kbuildsycoca6 >/dev/null 2>&1; then
    kbuildsycoca6 --noincremental >/dev/null 2>&1 ||
        echo "note: kbuildsycoca6 failed; KDE may not list the entry until next login" >&2
fi

# This installer never builds an icon cache (above), but another app may have.
# Such a cache may not list this icon, which then shows blank: say so rather
# than report a plain success, and still never regenerate it (LWSM-1489).
if [[ -e $data_home/icons/hicolor/icon-theme.cache ]]; then
    echo "note: $data_home/icons/hicolor/icon-theme.cache exists (another app built it);" >&2
    echo "      if the icon shows blank, that cache may not list it." >&2
fi

echo "Installed:"
echo "  $apps_dir/$app_id.desktop"
echo "  $icon_dir/$app_id.svg"
echo "  Exec=$exec_path"
