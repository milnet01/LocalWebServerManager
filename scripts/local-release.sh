#!/usr/bin/env bash
# The RELEASE preflight. Run this before cutting a version; it answers
# "would a release stop, and where?" It changes nothing git tracks; step 0i
# builds into dist/ and tags a local container image.
#
# HOW THIS DIFFERS FROM scripts/local-ci.sh. That script IS the CI — the
# GitHub workflow calls it, so running it locally runs the same checks the
# same way. The release workflow (.github/workflows/release.yml) attaches the
# AppImage once a release is published, so anything it finds is found after
# the tag is public; run by hand, it builds and smoke-tests without uploading.
# That makes this script the only gate that runs before a release, rather than
# a local copy of a remote one.
#
# WHAT IT IS. `cut-release`'s Phase 0 made runnable. That skill is the release
# procedure and this is not a replacement for it: it performs no bump, no
# commit, no tag and no publish, and knows nothing about Phases 1-7. What it
# gives you is Phase 0's verdict in a terminal, before you have decided to
# start, and a real test of the recipe — which is where two defects came from
# the day the recipe was written (LWSM-1067): a pattern that matched twice
# because the roadmap quoted its own version line, and a bind address
# (0.0.0.0) that a grep-built file list would have bumped as a version.
#
# Usage:
#   ./scripts/local-release.sh              # everything that needs no target
#   ./scripts/local-release.sh 0.1.0        # the full preflight for 0.1.0
#   ./scripts/local-release.sh 0.1.0 --dry-bump
#                                           # also apply the bump and run
#                                           # post_check in a scratch worktree
set -Eeuo pipefail

cd "$(dirname "$0")/.."

RECIPE=.claude/bump.json

# Every check below reads the recipe with it, so a missing interpreter was
# reported as a malformed recipe (LWSM-1284).
command -v python3 >/dev/null 2>&1 || {
    printf 'local-release: python3 is not on PATH, and every check needs it\n' >&2
    exit 2
}

usage() {
    printf 'usage: %s [X.Y.Z] [--dry-bump]\n' "$0"
    printf '  X.Y.Z       the version you intend to cut; omitted, the checks\n'
    printf '              that need one are reported as SKIPPED\n'
    printf '  --dry-bump  apply the recipe and run post_check in a scratch\n'
    printf '              worktree at HEAD. Refuses on a dirty tree, whose\n'
    printf '              changes HEAD would not hold\n'
}

TARGET=""
DRY_BUMP=0
for arg in "$@"; do
    case $arg in
        --dry-bump) DRY_BUMP=1 ;;
        -h | --help)
            usage
            exit 0
            ;;
        *)
            # A version, validated whole: the old `[0-9]*.[0-9]*.[0-9]*` glob
            # admitted `1.2.3'+...`, which then reached Python source and
            # grep patterns (LWSM-1284).
            if [[ $arg =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
                TARGET=$arg
                continue
            fi
            # `-rc.N` is what `cut-release --pre` cuts, but the version recipe
            # and check-version-drift.sh read X.Y.Z only, so a candidate could
            # never pass the post-check. Refused until one is wanted (LWSM-1355,
            # user decision 2026-10-01).
            if [[ $arg =~ ^[0-9]+\.[0-9]+\.[0-9]+-rc\.[0-9]+$ ]]; then
                printf 'release candidates are not supported yet: %s\n' "$arg" >&2
                printf '  the version recipe (.claude/bump.json) and\n' >&2
                printf '  scripts/check-version-drift.sh read X.Y.Z only\n' >&2
                exit 2
            fi
            printf 'unknown argument: %s\n' "$arg" >&2
            usage >&2
            exit 2
            ;;
    esac
done

# Colours, `step`, `fail` and the ERR trap that names the step that broke.
# shellcheck source=scripts/lib.sh
. scripts/lib.sh

# A release STOP, and a check that could not run, are different answers and
# are tracked separately — the same split scripts/local-ci.sh draws between a
# failure and a SKIP, and for the same reason: "no blockers found" and "the
# blocker check did not run" must not print the same way.
BLOCKERS=()
SKIPPED=()
# Worth knowing before a release, and not a reason to stop one (LWSM-1347).
WARNINGS=()
block() { BLOCKERS+=("$1"); printf '%s  BLOCKED: %s%s\n' "$RED" "$1" "$RESET"; }
skip() { SKIPPED+=("$1"); printf '%s  SKIPPED: %s%s\n' "$YELLOW" "$1" "$RESET"; }
warn() { WARNINGS+=("$1"); printf '%s  WARNING: %s%s\n' "$YELLOW" "$1" "$RESET"; }
ok() { printf '  %s\n' "$1"; }

# Runs the Python on stdin with the recipe already parsed as `recipe` (and
# `json` and `sys` imported). The recipe's path is argv[1] and any further
# arguments follow it, so the caller's body reads argv[2:] as before. One
# reader, so no check restates how the recipe is loaded.
recipe_py() {
    { printf 'import json, sys\nrecipe = json.loads(open(sys.argv[1]).read())\n'; cat; } |
        python3 - "$@"
}

# The dry bump is the one step that is not always run.
give_total "$(($(steps_in scripts/local-release.sh) + DRY_BUMP))"

# --- 0a: the recipe exists and is in the dialect cut-release reads -----------

step "0a  Release recipe"
[[ -f $RECIPE ]] || fail "$RECIPE is missing — cut-release stops at Phase 0a"

# `pattern` is a LITERAL in files[] and a REGEX in version_pattern. A recipe
# written on the wrong side of that fails in the worst available way: the edit
# searches for the regex source text, finds nothing, and leaves the file at the
# old version. bump-recipe.md § Validating names three tells; all three are
# checked here rather than trusted.
recipe_py "$RECIPE" <<'PY' || fail "recipe is not in the dialect cut-release reads"
import re

problems = []
for key in ("version_source", "version_pattern", "files"):
    if key not in recipe:
        problems.append(f"missing required key {key!r}")
for entry in recipe.get("files", []):
    path = entry.get("path", "<no path>")
    if "format" in entry:
        problems.append(f"{path}: has 'format' where 'replace' belongs")
    if "replace" not in entry:
        problems.append(f"{path}: no 'replace'")
    pattern = entry.get("pattern", "")
    if "(?P<" in pattern:
        problems.append(f"{path}: named capture group — pattern is a LITERAL here")
    if pattern.startswith("^") or pattern.endswith("$"):
        problems.append(f"{path}: regex anchors — pattern is a LITERAL here")
    if "{OLD}" not in pattern:
        problems.append(f"{path}: pattern does not contain {{OLD}}")
if "post_bump" in recipe:
    problems.append("'post_bump' object in place of tag/post_check")
try:
    re.compile(recipe.get("version_pattern", ""))
except re.error as exc:
    problems.append(f"version_pattern is not a valid regex: {exc}")
for problem in problems:
    print(f"  {problem}", file=sys.stderr)
sys.exit(1 if problems else 0)
PY
ok "$RECIPE is well-formed"

# --- 0b: OLD is extractable --------------------------------------------------

step "0b  Current version"
OLD=$(recipe_py "$RECIPE" <<'PY'
import re

text = open(recipe["version_source"]).read()
match = re.search(recipe["version_pattern"], text, re.M)
print(match.group(1) if match else "")
PY
)
[[ -n $OLD ]] || fail "version_pattern matched nothing in the version_source"
ok "current version $OLD"
[[ -n $TARGET ]] && ok "target version  $TARGET"

step "0b  Version lockstep"
# Same script the recipe uses as post_check and the gate runs every push, so
# all three answers come from one implementation.
bash scripts/check-version-drift.sh

# --- the recipe actually applies ---------------------------------------------

step "0b  Recipe patterns resolve"
# Read-only: counts occurrences, writes nothing. This is the check that caught
# the roadmap quoting its own version line — the pattern matched twice, and a
# real bump would have stopped mid-release with the tree half-edited.
recipe_py "$RECIPE" "$OLD" <<'PY' || fail "a recipe pattern does not match exactly once"
old = sys.argv[2]
bad = False
for entry in recipe["files"]:
    pattern = entry["pattern"].replace("{OLD}", old)
    count = open(entry["path"]).read().count(pattern)
    verdict = "1 match" if count == 1 else f"{count} MATCHES"
    print(f"  {entry['path']:26} {verdict}")
    bad |= count != 1
sys.exit(1 if bad else 0)
PY

# --- 0c: tree state ----------------------------------------------------------

# A failed `git status` prints nothing, which reads as a clean tree (L10-L3).
# TREE_CLEAN=1 is what lets --dry-bump try the bump on HEAD as the tree you
# have, so an unanswered query must leave it 0.
tree_state() {
    local status
    if ! status=$(git status --porcelain); then
        skip "tree state (git status failed)"
        TREE_CLEAN=0
    elif [[ -n $status ]]; then
        block "uncommitted changes — cut-release Phase 0c stops, or asks to stash"
        git status --short | sed 's/^/    /'
        TREE_CLEAN=0
    else
        ok "clean"
        TREE_CLEAN=1
    fi
}

step "0c  Tree state"
tree_state

# --- 0d: what is already published -------------------------------------------

# What is already published under this tag: `block` on a real collision, `skip`
# where a question could not be answered, `ok` only when all three were.
#
# A FAILED query is not an absent tag (LWSM-1265). `git ls-remote` against an
# unreachable remote, and `gh` without credentials, both print nothing and exit
# non-zero — which reads exactly like "no such tag" when only the output is
# examined. The verdict could then say the version was free, the one thing the
# split at the top of this file forbids: a check that did not run must not print
# like one that came back clean.
tag_status() {
    local tag=$1 local_tag remote_tag clear=1

    if local_tag=$(git tag -l "$tag"); then
        if [[ -n $local_tag ]]; then
            block "local tag $tag already exists"
            clear=0
        fi
    else
        skip "local tag existence (git tag failed)"
        clear=0
    fi

    # No origin at all is an ANSWER, not a failed query — there is no remote tag
    # and no published release to collide with. releases.md § 4 treats a
    # remote-less repository as a legitimate state whose local tag is the end of
    # the release, so neither git nor gh is asked about a remote (LWSM-1490).
    local has_origin=0
    git remote get-url origin >/dev/null 2>&1 && has_origin=1
    if ((has_origin)); then
        if remote_tag=$(git ls-remote --tags origin "$tag" 2>/dev/null); then
            if [[ -n $remote_tag ]]; then
                block "tag $tag is already on the remote — people may have fetched it"
                clear=0
            fi
        else
            skip "remote tag existence (origin could not be reached)"
            clear=0
        fi
    fi

    if ((!has_origin)); then
        :
    elif ! command -v gh >/dev/null 2>&1; then
        skip "release existence (gh is not installed)"
        clear=0
    elif gh release view "$tag" >/dev/null 2>&1; then
        block "release $tag is already published"
        clear=0
    elif ! gh release list --limit 1 >/dev/null 2>&1; then
        # `release view` exits non-zero for an absent release and for a gh that
        # cannot reach the repository alike; this second query is what separates
        # them, and it is only reached when the first has already said no.
        skip "release existence (gh could not reach the repository)"
        clear=0
    fi

    if ((clear)); then
        ok "$tag is free — no local tag, no remote tag, no release"
    fi
    return 0
}

step "0d  Already published"
if [[ -z $TARGET ]]; then
    skip "tag and release existence (needs a target version)"
else
    TAG=$(recipe_py "$RECIPE" "$TARGET" <<'PY'
print(recipe.get("tag", "").replace("{NEW}", sys.argv[2]))
PY
)
    if [[ -z $TAG ]]; then
        ok "recipe has no tag template — nothing to check"
    else
        tag_status "$TAG"
    fi
fi

# --- 0e: the changelog section -----------------------------------------------

# The ERE for a dated `## [X.Y.Z] — YYYY-MM-DD` heading, for grep -E and awk
# alike, so the section check and the citation reader cannot disagree about
# what a release heading is. Match either dash: changelog-format.md § 4.3
# spells the heading with an em dash, and `changelog_log op:release` closes one
# with an ASCII hyphen. The DATE is what decides, not the dash — an undated
# `## [X.Y.Z]` is an RC-flow placeholder and publishing from it puts
# "unreleased" in the notes.
#
# Alternation, never `[—-]`: the em dash is three bytes, and inside a bracket
# expression it matches as one character only under a UTF-8 locale and a
# multibyte-aware awk — not under LC_ALL=C or mawk (L7-L2). The date is spelt
# out rather than `{4}`, which mawk does not read. `[[]` and `[]]` rather than
# a backslash, which awk's `-v` would treat as an escape.
changelog_heading_re() {
    printf '^## [[]%s[]] (—|-) [0-9][0-9][0-9][0-9]-[0-9][0-9]-[0-9][0-9]' "$1"
}

# How many lines a version's dated section has, blank lines and headings aside:
# `### Added` over nothing is an empty section (LWSM-1639).
changelog_content_lines() {
    awk -v re="$(changelog_heading_re "$1")" '
        $0 ~ re {f=1; next}
        /^## \[/ {f=0}
        f && NF && !/^#+ /' CHANGELOG.md | wc -l
}

step "0e  Changelog section"
if [[ -z $TARGET ]]; then
    skip "dated changelog section (needs a target version)"
    SECTION_FOUND=0
else
    HEADING_RE=$(changelog_heading_re "$TARGET")
    if grep -qE "$HEADING_RE" CHANGELOG.md; then
        content_lines=$(changelog_content_lines "$TARGET")
        if ((content_lines == 0)); then
            block "the [$TARGET] section is dated but empty"
            SECTION_FOUND=0
        else
            ok "dated section present, $content_lines lines of content"
            SECTION_FOUND=1
        fi
    else
        block "no dated '## [$TARGET] — YYYY-MM-DD' section; move [Unreleased] into one"
        SECTION_FOUND=0
    fi
fi

# --- 0f: does the roadmap agree the cited work shipped? ----------------------

# The roadmap IDs a version's changelog section cites, one per line.
#
# Only an ID on a bullet's OWN line is a claim that it shipped. One in
# continuation prose is a cross-reference, and firing on those turns one real
# finding into a list nobody reads.
#
# And only an ID in a prefix this roadmap issues, as a whole word (`-w`, which
# takes no separator into the match, so the ID after it still has its own). Any
# ID-shaped token used to count, so `GHSA-4gg8…` gave `GHSA-4` and `UTF-8`
# gave itself, each a "cited as shipped but in no roadmap" BLOCKER (L7-M5).
cited_ids() {
    local target=$1 prefixes
    # From item lines only (`- <status> [ID] ...`): prose links `[ADR-0003](..)`
    # too, which made ADR a prefix (LWSM-1535).
    prefixes=$(grep -ohE '^- [^[]*\[[A-Z][A-Z0-9]*-[0-9]+\]' ROADMAP.md docs/roadmap/*.md 2>/dev/null |
        sed -E 's/^.*\[([A-Z][A-Z0-9]*)-[0-9]+\]$/\1/' | sort -u | paste -sd '|' || true)
    [[ -n $prefixes ]] || return 0
    awk -v re="$(changelog_heading_re "$target")" '
        $0 ~ re {f=1; next}
        /^## \[/ {f=0}
        f && /^- /' CHANGELOG.md |
        grep -owE "($prefixes)-[0-9]+" | sort -u || true
}

# The item line for an ID, not the first line that names it: another item's
# prose may cite `[ID]` before the item's own line (LWSM-1535).
item_line() {
    grep -hm1 -E "^- [^[]*\[$1\]" ROADMAP.md docs/roadmap/*.md 2>/dev/null || true
}

# Whether an item line's own mark is ✅; its headline may hold one too.
is_shipped() {
    [[ $1 == "- ✅ "* ]]
}

step "0f  Roadmap agrees with the changelog"
if ((SECTION_FOUND == 0)); then
    skip "roadmap cross-check (needs the changelog section)"
else
    ids=$(cited_ids "$TARGET")
    if [[ -z $ids ]]; then
        ok "the section cites no roadmap IDs — an observation, not a stop"
    else
        unshipped=0
        for id in $ids; do
            # The archives too: a release routinely cites work closed in an
            # earlier minor, which roadmap-format.md § 3.9 rotated out of
            # ROADMAP.md. Looking only at the current file cannot tell an
            # archived ID from one that never existed.
            line=$(item_line "$id")
            if [[ -z $line ]]; then
                block "$id is cited as shipped but appears in no roadmap"
                unshipped=$((unshipped + 1))
            elif ! is_shipped "$line"; then
                block "$id is cited as shipped but is not ✅"
                unshipped=$((unshipped + 1))
            fi
        done
        ((unshipped == 0)) && ok "all $(echo "$ids" | wc -l) cited IDs are ✅"
        # Stated limit, so the report is not read as exhaustive: a claim made
        # in continuation prose — "(also closes X)" — sits in a position
        # nothing can distinguish from a cross-reference, and is missed.
        printf '  note: a shipping claim written in continuation prose is not detected\n'
    fi
fi

# --- 0g: what a release would cost -------------------------------------------

# Which release-relevant triggers the workflows in `$1` DECLARE, comma-joined,
# empty for none.
#
# The `on:` block only. Grepping whole files counts a JOB named `release` as a
# release trigger, and a job may legitimately be called that (LWSM-1268).
#
# No count is emitted. The old line printed a tally of trigger keys and then a
# fixed sentence saying there was no tag or release trigger — so adding one
# moved the number and left the words denying it. What the caller needs is which
# triggers exist, and the sentence is now derived from that.
release_triggers() {
    local dir=$1 file on_block push_block found="" branches=0 tags=0 release=0
    local has_branches has_tags

    # Each workflow is read on its own: a `branches:` in one file filters nothing
    # on another file's `push:` (LWSM-1639).
    for file in "$dir"/*.yml "$dir"/*.yaml; do
        [[ -f $file ]] || continue

        # A one-line `on:` (`on: push` or `on: [push, release]`) is rewritten as
        # the block form, one indented `<event>:` per event, so one reader
        # answers both. It used to be skipped outright (L7-L3).
        on_block=$(awk '
            /^on:[[:space:]]*[^[:space:]#]/ {
                line = $0
                sub(/^on:[[:space:]]*/, "", line)
                gsub(/[][,]/, " ", line)
                n = split(line, events, " ")
                for (i = 1; i <= n; i++) print "  " events[i] ":"
                next
            }
            /^on:/ { inside = 1; next }
            /^[^[:space:]]/ { inside = 0 }
            inside
        ' "$file")

        # The `push:` event's own lines, so a `branches:` under `pull_request:`
        # is not read as a filter on push.
        push_block=$(awk '
            /^[[:space:]]+push:/ { match($0, /^[[:space:]]*/); ind = RLENGTH; inside = 1; print; next }
            inside { match($0, /^[[:space:]]*/); if (RLENGTH <= ind) inside = 0; else print }
        ' <<<"$on_block")

        if [[ -n $push_block ]]; then
            has_branches=0
            has_tags=0
            grep -qE '^[[:space:]]+(branches|branches-ignore):' <<<"$push_block" && has_branches=1
            grep -qE '^[[:space:]]+(tags|tags-ignore):' <<<"$push_block" && has_tags=1
            # Neither filter: GitHub runs it for every branch AND every tag (L7-L3).
            if ((has_branches == 0 && has_tags == 0)); then
                has_branches=1
                has_tags=1
            fi
            ((has_branches)) && branches=1
            ((has_tags)) && tags=1
        fi
        grep -qE '^[[:space:]]+release:' <<<"$on_block" && release=1
    done

    ((branches)) && found="branch push"
    ((tags)) && found="${found:+$found, }tag push"
    ((release)) && found="${found:+$found, }release published"

    printf '%s' "$found"
    return 0
}

step "0g  Visibility and CI cost"
VISIBILITY=$(gh repo view --json visibility -q .visibility 2>/dev/null || true)
if [[ -z $VISIBILITY ]]; then
    skip "visibility (no gh, no remote, or not authenticated)"
else
    ok "$VISIBILITY"
    triggers=$(release_triggers .github/workflows)
    ok "release-relevant triggers declared: ${triggers:-none}"
    if [[ $triggers == *"tag push"* || $triggers == *"release published"* ]]; then
        ok "the tag push or the published release fires a run of its own, on top"
        ok "of the release commit's push"
    else
        ok "no tag trigger and no release trigger, so the release commit's push"
        ok "is the only run"
    fi
fi

# --- 0h: the CI tool pins against their latest releases --------------------

# Where each pin in scripts/ci-tools.env is released. dependabot reads none of
# these pins, so this release-time check is the only thing that notices one
# falling behind (LWSM-1347; the user chose a release check over a scheduled
# workflow, 2026-10-02).
TOOL_REPOS=(
    "SHELLCHECK_VERSION koalaman/shellcheck"
    "ACTIONLINT_VERSION rhysd/actionlint"
    "UV_VERSION astral-sh/uv"
)

# One pin against its repository's latest release. Behind is a WARNING, not a
# blocker: a tool bump can turn the gate red, and is its own piece of work
# (scripts/ci-tools.env says how). A lookup that fails is a skip, never "up to
# date" — the split this whole script draws. A failed `gh api` prints the error
# body on stdout, so its output is dropped with it.
pin_status() {
    local key=$1 repo=$2 pinned latest
    pinned=$(sed -n "s/^${key}=//p" scripts/ci-tools.env)
    if [[ -z $pinned ]]; then
        skip "$key is not in scripts/ci-tools.env"
        return 0
    fi
    latest=$(gh api "repos/$repo/releases/latest" --jq .tag_name 2>/dev/null) || latest=""
    latest=${latest#v}
    if [[ -z $latest ]]; then
        skip "$key: could not read $repo's latest release"
    elif [[ $pinned == "$latest" ]]; then
        ok "$key $pinned is the latest release"
    else
        warn "$key is pinned at $pinned; $repo's latest release is $latest"
    fi
    return 0
}

# .python-version against the newest patch of its minor that uv can install
# (LWSM-1414). uv installs the interpreter, so what it can download is the
# latest that matters, and uv carries that list itself: no network needed.
python_pin_status() {
    local pinned minor latest
    pinned=$(tr -d '[:space:]' <.python-version 2>/dev/null || true)
    if [[ ! $pinned =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
        skip ".python-version does not hold an X.Y.Z version"
        return 0
    fi
    minor=${pinned%.*}
    latest=$(uv python list "$minor" --only-downloads --output-format json \
        2>/dev/null | python3 -c '
import json, re, sys
found = [p["version"] for p in json.load(sys.stdin)
         if p["implementation"] == "cpython"
         and re.fullmatch(r"\d+\.\d+\.\d+", p["version"])]
print(max(found, key=lambda v: tuple(map(int, v.split(".")))) if found else "")
' 2>/dev/null || true)
    if [[ -z $latest ]]; then
        skip ".python-version: uv could not list Python $minor downloads"
    elif [[ $pinned == "$latest" ]]; then
        ok ".python-version $pinned is the newest Python $minor uv can install"
    else
        warn ".python-version is $pinned; the newest Python $minor uv can install is $latest"
    fi
    return 0
}

step "0h  CI tool pins against their latest releases"
for entry in "${TOOL_REPOS[@]}"; do
    # shellcheck disable=SC2086  # two words, split on purpose
    pin_status $entry
done
python_pin_status

# --- 0i: the AppImage builds and starts --------------------------------------

# The release workflow builds the AppImage only once the release is published,
# so a packaging bug found there is found after the tag is public (LWSM-1052).
# This runs the same script here first. It builds the tree as it stands, at the
# current version; the release builds the bumped tag, which differs only in the
# version, and 0c already blocks on uncommitted changes.
appimage_status() {
    # The runner is the one build-appimage.sh picks (podman first). A tool that
    # is missing, or a daemon that is not running, means the build could not
    # run: a SKIP, kept apart from a build that ran and failed (LWSM-1547).
    local runner
    if command -v podman >/dev/null 2>&1; then
        runner=podman
    elif command -v docker >/dev/null 2>&1; then
        runner=docker
    else
        skip "AppImage build (neither podman nor docker is installed)"
        return 0
    fi
    # build-appimage.sh also needs flock and a python3 with tomllib (3.11+); it
    # dies before building without them (LWSM-1574).
    if ! command -v uv >/dev/null 2>&1; then
        skip "AppImage build (uv is not installed)"
    elif ! command -v flock >/dev/null 2>&1; then
        skip "AppImage build (flock is not installed)"
    elif ! python3 -c 'import tomllib' >/dev/null 2>&1; then
        skip "AppImage build (python3 is older than 3.11, which has no tomllib)"
    elif ! "$runner" info >/dev/null 2>&1; then
        skip "AppImage build ($runner is installed but cannot run)"
    elif bash scripts/build-appimage.sh; then
        ok "the AppImage builds and starts"
    else
        block "the AppImage did not build or did not start (output above)"
    fi
    return 0
}

step "0i  AppImage builds and starts"
appimage_status

# --- 0j: the release signing key is here and matches -------------------------

# LWSM-1548. A release is signed on this PC after it is published
# (`scripts/sign-release.py publish`), and an unsigned one is offered to no
# AppImage. So a missing or wrong key stops the release before the tag exists.
# `check-key` prints only its answer, never key material.
#
# Only check-key's own answer is a BLOCK: exit 1 and its mismatch line. `uv`
# failing to resolve or sync, or a Python error, also exits non-zero and says
# nothing of the key, so the check could not run: a SKIP (LWSM-1574). `--locked`
# because plain `uv run` rewrites a stale uv.lock, which git tracks.
signing_key_status() {
    local out rc=0
    if ! command -v uv >/dev/null 2>&1; then
        skip "release signing key (uv is not installed)"
        return 0
    fi
    out="$(uv run --locked --quiet scripts/sign-release.py check-key 2>&1)" || rc=$?
    if ((rc == 0)); then
        ok "the release signing key matches the committed public key"
    elif ((rc == 1)) && [[ $out == *"the signing key is missing or does not match"* ]]; then
        block "the release signing key is missing or does not match; see docs/claude/release.md"
    else
        skip "release signing key (the check could not run; uv exited $rc)"
        printf '%s\n' "$out" >&2
    fi
    return 0
}

step "0j  Release signing key"
if [[ -z $TARGET ]]; then
    skip "release signing key (needs a target version)"
else
    signing_key_status
fi

# --- optional: prove the bump applies and post_check passes ------------------

# Apply the recipe's bump and run its post_check in a detached worktree at HEAD,
# never in the user's tree (LWSM-1510). The bump used to write the user's tree
# and `git checkout --` the recipe paths afterwards. ROADMAP.md is one of them,
# any roadmap_log write re-renders it, and several sessions share this
# repository, so a render landing between the clean-tree check and the revert
# was discarded. That checkout also reverted nothing at all when one recipe path
# had moved, since one unknown path fails the whole command.
#
# The worktree sits beside the git directory, on the repository's own disk, as
# the pre-push hook's does: `$TMPDIR` is RAM on the author's machine.
#
# Its removal is armed on EXIT before the first write (LWSM-1264). The write
# loop runs under the ERR trap, so a failure part way through leaves through
# `fail` and never reaches cleanup placed after it. A Ctrl-C unwinds the same
# way.
#
# DRY_BUMP_ROOT and DRY_BUMP_WORKTREE are global rather than `local`: measured
# 2026-09-07, bash still sees a function's locals in an EXIT trap that fires
# from inside it, but not once the function has been left, where `set -u` turns
# the expansion into an error inside a trap — which nothing reports.
dry_bump() {
    local old=$1 new=$2 recipe=$3 post_check bump_failed=0

    DRY_BUMP_ROOT=$(git rev-parse --show-toplevel)
    DRY_BUMP_WORKTREE=$(mktemp -d "$(git rev-parse --path-format=absolute --git-common-dir)/lwsm-dry-bump.XXXXXX")
    # rmdir too: a failed `worktree add` leaves the empty mktemp folder, which
    # `worktree remove` refuses as not a worktree (LWSM-1614).
    trap 'git -C "$DRY_BUMP_ROOT" worktree remove --force "$DRY_BUMP_WORKTREE" 2>/dev/null || true; rmdir "$DRY_BUMP_WORKTREE" 2>/dev/null || true' EXIT
    git worktree add --detach --quiet "$DRY_BUMP_WORKTREE" HEAD
    cd "$DRY_BUMP_WORKTREE"

    recipe_py "$recipe" "$old" "$new" <<'PY'
old, new = sys.argv[2], sys.argv[3]
for entry in recipe["files"]:
    path = entry["path"]
    text = open(path).read()
    pattern = entry["pattern"].replace("{OLD}", old)
    replace = entry["replace"].replace("{OLD}", old).replace("{NEW}", new)
    open(path, "w").write(text.replace(pattern, replace, 1))
    print(f"  bumped {path}")
PY

    post_check=$(recipe_py "$recipe" <<'PY'
print(recipe.get("post_check", ""))
PY
)
    if [[ -n $post_check ]]; then
        # Not under the ERR trap: cleanup MUST run even when this fails.
        if eval "$post_check"; then
            ok "post_check passed on the bumped tree"
        else
            bump_failed=1
        fi
    else
        skip "post_check (the recipe defines none)"
    fi

    cd "$DRY_BUMP_ROOT"
    git worktree remove --force "$DRY_BUMP_WORKTREE"
    trap - EXIT
    ok "bumped a scratch worktree to $new; your tree was not written"

    if ((bump_failed)); then
        block "post_check failed on the bumped tree"
    fi
    return 0
}

if ((DRY_BUMP)); then
    step "Dry bump (in a scratch worktree)"
    if ((TREE_CLEAN == 0)); then
        fail "--dry-bump refuses on a tree not known to be clean: it tries the bump on HEAD, which would not hold your uncommitted changes"
    fi
    [[ -n $TARGET ]] || fail "--dry-bump needs a target version"
    dry_bump "$OLD" "$TARGET" "$RECIPE"
fi

steps_done

# --- verdict -----------------------------------------------------------------

printf '\n'
if ((${#WARNINGS[@]})); then
    printf '%s%d warning(s), none of them a blocker:%s\n' \
        "$YELLOW" "${#WARNINGS[@]}" "$RESET"
    for item in "${WARNINGS[@]}"; do printf '  - %s\n' "$item"; done
fi
if ((${#BLOCKERS[@]})); then
    printf '%sNOT READY — %d blocker(s):%s\n' "$RED" "${#BLOCKERS[@]}" "$RESET"
    for item in "${BLOCKERS[@]}"; do printf '  - %s\n' "$item"; done
    ((${#SKIPPED[@]})) && printf '%s%d check(s) skipped.%s\n' \
        "$YELLOW" "${#SKIPPED[@]}" "$RESET"
    exit 1
fi
if ((${#SKIPPED[@]})); then
    # Deliberately NOT "ready". A skipped check has no answer, and the one
    # thing this script must never do is let "not checked" read as "clear".
    printf '%sNo blockers found, but %d check(s) did not run:%s\n' \
        "$YELLOW" "${#SKIPPED[@]}" "$RESET"
    for item in "${SKIPPED[@]}"; do printf '  - %s\n' "$item"; done
    [[ -z $TARGET ]] && printf 'Pass a target version to run all of them.\n'
    exit 0
fi
printf '%sREADY to cut %s. Run the release with: cut-release %s%s\n' \
    "$GREEN" "$TARGET" "$TARGET" "$RESET"
