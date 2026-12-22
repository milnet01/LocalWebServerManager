#!/usr/bin/env bash
# LWSM-1554 — refresh the translation sources, and build what the app loads.
#
# Usage:
#   scripts/translations.sh update [<code>...]
#       Bring the sentences in src/lwsm/translations/ up to date with the
#       source: lwsm.ts, the template, and every lwsm_<code>.ts. A <code> with no
#       file yet, such as de or pt_BR, gets one.
#   scripts/translations.sh build [<folder>]
#       Make a .qm of every lwsm_<code>.ts, in <folder> or beside the sources.
#       They are not committed; the AppImage build makes its own.
#
# The tools are PySide6's: the project's own from .venv, or else from PATH.
set -Eeuo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
SOURCES="$ROOT/src/lwsm"
TRANSLATIONS="$SOURCES/translations"
# .venv first, because another version can lose the plural forms without a word.
# An activated environment is a choice already made; the AppImage build has one.
if [ -z "${VIRTUAL_ENV:-}" ]; then
    PATH="$ROOT/.venv/bin:$PATH"
fi

usage() {
    echo "usage: translations.sh update [<code>...] | build [<folder>]" >&2
    exit 2
}

# `counted` marks a core sentence whose wording follows a number
# (src/lwsm/message.py). No line numbers: they change with every edit.
refresh() {
    pyside6-lupdate -silent -locations none -source-language en \
        -tr-function-alias translate+=counted "$@"
}

update() {
    local code file
    mkdir -p "$TRANSLATIONS"
    for code in "$@"; do
        # The shape `language.LANGUAGE_CODE` takes; any other is never loaded.
        if [[ ! $code =~ ^[a-z]{2,3}(_[A-Z][a-z]{3})?(_[A-Z]{2})?$ || $code == en ]]; then
            echo "translations.sh: '$code' is not a language to translate into; give a code such as de or pt_BR" >&2
            exit 2
        fi
        file="$TRANSLATIONS/lwsm_$code.ts"
        [ -f "$file" ] || refresh "$SOURCES"/*.py -target-language "$code" -ts "$file"
    done
    refresh -no-obsolete "$SOURCES"/*.py -ts "$TRANSLATIONS/lwsm.ts"
    # A sentence the source has dropped stays in a language's own file, marked
    # as gone, so that a reworded one can be matched to its old translation.
    for file in "$TRANSLATIONS"/lwsm_*.ts; do
        [ -f "$file" ] || continue
        refresh "$SOURCES"/*.py -ts "$file"
    done
}

build() {
    local folder="${1:-$TRANSLATIONS}" file name
    mkdir -p "$folder"
    for file in "$TRANSLATIONS"/lwsm_*.ts; do
        [ -f "$file" ] || continue
        name="$(basename "$file" .ts)"
        pyside6-lrelease -silent "$file" -qm "$folder/$name.qm"
    done
}

[ $# -ge 1 ] || usage
command="$1"
shift
case "$command" in
    update) update "$@" ;;
    build) [ $# -le 1 ] || usage; build "$@" ;;
    *) usage ;;
esac
