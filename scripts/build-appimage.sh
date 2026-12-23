#!/usr/bin/env bash
# LWSM-1021 — build the AppImage, then prove it starts on a machine with no
# Python and no Qt.
#
# Usage: scripts/build-appimage.sh
# Writes dist/LocalWebServerManager-<version>-x86_64.AppImage.
#
# Two containers, so the result depends on neither this machine's libraries nor
# its Python:
#   1. Build: python:<.python-version>-slim-bookworm freezes the app with
#      PyInstaller and wraps it with appimagetool (_appimage-build.sh). Debian
#      12's glibc 2.36 is the oldest a user's system may have.
#   2. Smoke: debian:13-slim and debian:12-slim, each with no Python and
#      offline, launch it (_appimage-smoke.sh). An AppImage nobody ran is not a release.
#
# Needs podman or docker, uv, flock and python3 3.11 or newer (for tomllib).
# The build and the smoke images' preparation reach the network; the smoke
# run itself is offline.
# The release workflow calls this script; it is the one recipe.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
DIST="$ROOT/dist"
WORK="$DIST/.appimage-build"

# Pinned by digest; the tag is in the comment because podman refuses both.
# python:3.13.18-slim-bookworm — keep the version equal to .python-version.
BUILD_IMAGE="docker.io/library/python@sha256:f0fa218d5b06f9b9235024fa061cde2cb141f726de52134471053d2d9b5324a3"
# debian:13-slim
SMOKE_BASE_13="docker.io/library/debian@sha256:a72b4433de1cf7d6bae0c4cee74d0547f58601a643b3375f070c51600d63b6b2"
# debian:12-slim — the README's oldest system (glibc 2.36)
SMOKE_BASE_12="docker.io/library/debian@sha256:734a72b3d6142a71993b4bc580ca01d8ca687f77a2c422d96a961d3376b179bc"

VERSION="$(python3 -c 'import sys, tomllib; print(tomllib.load(open(sys.argv[1], "rb"))["project"]["version"])' "$ROOT/pyproject.toml")"
APPIMAGE="LocalWebServerManager-$VERSION-x86_64.AppImage"

if command -v podman >/dev/null 2>&1; then
    RUNNER=podman
elif command -v docker >/dev/null 2>&1; then
    RUNNER=docker
else
    echo "build-appimage: neither podman nor docker is installed" >&2
    exit 1
fi
command -v uv >/dev/null 2>&1 || { echo "build-appimage: uv is not installed" >&2; exit 1; }

# LWSM-1545. A run by hand, local-release.sh's step 0i and another session all
# share dist/.appimage-build, the smoke image tag and the output file, so a
# second run waits for the first. The lock is released when this process ends.
take_build_lock() {
    exec 9>"$1"
    if ! flock -n 9; then
        echo "build-appimage: another build is running; waiting for it" >&2
        flock 9
    fi
}

# How far the build is, for `quiet-machine queue` (LWSM-1674): the build itself
# and one smoke test per Debian release. Nothing where it is not installed.
report_tasks() {
    if command -v quiet-machine >/dev/null 2>&1; then
        quiet-machine tasks "$1" >/dev/null 2>&1 || true
    fi
}

mkdir -p "$WORK/cache" "$WORK/empty"
take_build_lock "$DIST/.appimage-build.lock"
report_tasks 3
echo "== build-appimage: $APPIMAGE (runner: $RUNNER) =="
rm -f "$DIST/$APPIMAGE" "$DIST/$APPIMAGE.part"

# The exact runtime closure and PyInstaller, with hashes, from uv.lock. The
# container installs these and nothing else, so the bundle holds what the lock
# says. --locked refuses a lock that no longer matches pyproject.toml, where
# --frozen would export its stale pins.
uv export --locked --no-dev --no-emit-project --extra package \
    --format requirements-txt --output-file "$WORK/requirements.txt" >/dev/null

# label=disable: on an SELinux host a bind mount is unreadable inside the
# container without it. Docker ignores it.
"$RUNNER" run --rm \
    --security-opt label=disable \
    -v "$ROOT":/src:ro \
    -v "$WORK":/work \
    -v "$DIST":/out \
    -e "VERSION=$VERSION" \
    -e "APPIMAGE=$APPIMAGE" \
    "$BUILD_IMAGE" bash /src/scripts/_appimage-build.sh

[ -f "$DIST/$APPIMAGE" ] || { echo "build-appimage: no AppImage was produced" >&2; exit 1; }
report_tasks +1

# The smoke machine: Debian plus only the libraries every desktop has, which
# the bundle leaves out — GL, tied to the graphics driver; libxkbcommon, which
# must match the host's keyboard data; and one package per library that
# packaging/appimage-excludelist removed from this build. libxkbcommon-x11-0
# and libwayland-cursor0 are left to the host by design; the smoke image has
# them so the xcb and wayland platform plugins can be checked.
SMOKE_PACKAGES="libgl1 libegl1 libxkbcommon0 libfontconfig1 libfreetype6"
SMOKE_PACKAGES+=" libharfbuzz0b libstdc++6 libgcc-s1 libx11-6 libx11-xcb1"
SMOKE_PACKAGES+=" libcom-err2 libexpat1 libgpg-error0 zlib1g"
SMOKE_PACKAGES+=" libxkbcommon-x11-0 libwayland-cursor0"

# The smoke Dockerfile copies nothing, so its build context is an empty
# directory, not the tools and caches in $WORK (LWSM-1574).
# Builds the smoke machine for one Debian release and runs the smoke in it.
# Each release has its own image tag, so two images never clash.
smoke_on() {
    local release=$1 base=$2 image="localhost/lwsm-appimage-smoke:$1" smoke_build_out
    echo "== build-appimage: preparing the Debian $release smoke machine =="
    if ! smoke_build_out="$(printf 'FROM %s\nRUN apt-get update && apt-get install -y --no-install-recommends %s && rm -rf /var/lib/apt/lists/*\n' \
            "$base" "$SMOKE_PACKAGES" | "$RUNNER" build -t "$image" -f - "$WORK/empty" 2>&1)"; then
        printf '%s\n' "$smoke_build_out" >&2
        echo "build-appimage: building the Debian $release smoke image failed (output above)" >&2
        exit 1
    fi

    echo "== build-appimage: smoke test on Debian $release (offline, no Python) =="
    "$RUNNER" run --rm --network=none \
        --security-opt label=disable \
        -v "$DIST":/artifact:ro \
        -v "$ROOT/scripts":/scripts:ro \
        "$image" bash /scripts/_appimage-smoke.sh "/artifact/$APPIMAGE" "$VERSION"
}

smoke_on 13 "$SMOKE_BASE_13"
report_tasks +1
smoke_on 12 "$SMOKE_BASE_12"
report_tasks +1

echo "== build-appimage: PASS — dist/$APPIMAGE =="
