# shellcheck shell=bash
# Shared by scripts/local-ci.sh and scripts/local-release.sh. Sourced, never
# run: `source scripts/lib.sh` once the caller has set `set -Eeuo pipefail` and
# changed into the repository root. It defines the colour variables, `step`,
# `fail`, the step count, and the ERR trap that names the step that broke.
#
# Each script keeps its own SKIPPED list and `skip`, because the two print a
# skip differently. Nothing here is a check.

# The callers use the colours; linted alone, this file does not.
# shellcheck disable=SC2034
# Colour only when stdout is a terminal, and never when NO_COLOR is set
# (no-color.org). Escape codes in a CI log or a pipe are noise.
if [[ -t 1 && -z ${NO_COLOR:-} ]]; then
    BOLD=$'\033[1m'; RED=$'\033[31m'; GREEN=$'\033[32m'; YELLOW=$'\033[33m'
    RESET=$'\033[0m'
else
    BOLD=''; RED=''; GREEN=''; YELLOW=''; RESET=''
fi

# How far a run is, for `quiet-machine queue` (LWSM-1674). A script gives its
# total once; each `step` then finishes the one before it, and `steps_done` the
# last. With no total given nothing is reported: a script a test starts inside a
# gate run would otherwise add its steps to that gate's count.
STEPS_COUNTED=0
STEP_OPEN=0
report_tasks() {
    if command -v quiet-machine >/dev/null 2>&1; then
        quiet-machine tasks "$1" >/dev/null 2>&1 || true
    fi
}
give_total() { STEPS_COUNTED=1; report_tasks "$1"; }
steps_done() {
    if ((STEPS_COUNTED && STEP_OPEN)); then report_tasks +1; fi
    STEP_OPEN=0
}
# The unindented `step` lines of script $1, up to the line $2 where one is given.
steps_in() {
    local line count=0
    while IFS= read -r line; do
        [[ -n ${2:-} && $line == "$2" ]] && break
        [[ $line == 'step "'* ]] && count=$((count + 1))
    done <"$1"
    printf '%s' "$count"
}

step() {
    steps_done
    STEP_OPEN=1
    CURRENT_STEP="$1"
    printf '\n%s==> %s%s\n' "$BOLD" "$1" "$RESET"
}
fail() { printf '\n%sFAILED: %s%s\n' "$RED" "$1" "$RESET" >&2; exit 1; }

# `set -E` in the caller is inert without an ERR trap, which left `fail` with a
# single caller: a ruff or pytest failure exited non-zero with no banner naming
# the step that broke. CURRENT_STEP is what makes the trap able to say.
CURRENT_STEP="startup"
trap 'fail "$CURRENT_STEP"' ERR
