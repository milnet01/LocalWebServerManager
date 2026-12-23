"""The Open link file: how a token-guarded app hands Open a fresh link (LWSM-1587).

Core module — `QtCore` only, for `QUrl` (`docs/standards/coding-overrides.md § O1`).

ADR-0006 § The Open link file is the contract. Each started project gets a
private directory, `$XDG_RUNTIME_DIR/lwsm/open/<key>/`, and the path of a file
in it as `LWSM_OPEN_URL_FILE`. The app writes one URL line there; Open reads
it. The key is derived from the project's path, so a relaunched manager finds
the file of a server it adopted without recording anything.

The link holds a secret, so this module never logs a file's contents, and
its protection is the directory's mode, never `LWSM_MANAGED`.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import shutil
import stat
from pathlib import Path

from PySide6.QtCore import QUrl

from lwsm import boundedpath
from lwsm.applog import get_logger

log = get_logger(__name__)

VARIABLE = "LWSM_OPEN_URL_FILE"
"""The variable that names the link file to a launched project."""

FILE_NAME = "url"

MAX_LINK_BYTES = 4096
"""A link is one short line; anything longer is refused unread."""

LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Directories `prepare` could not clear: what is in them may be an earlier
# server's spent link, so `read_link` does not read them until a later
# `prepare` or `discard` clears them (LWSM-1621). A directory left from an
# earlier session and never prepared since is read as before: an adopted
# server wrote it.
_uncleared: set[Path] = set()


def _runtime_root() -> Path | None:
    """`$XDG_RUNTIME_DIR`, or `None` when it is unset, relative or not a directory."""
    value = os.environ.get("XDG_RUNTIME_DIR", "")
    if not value or not os.path.isabs(value):
        return None
    root = Path(value)
    return root if root.is_dir() else None


def link_dir(project: Path) -> Path | None:
    """The project's private directory, or `None` with no usable runtime directory.

    Nothing is created or checked. The path is resolved first, so the
    supervisor's resolved key and a row's path name the same directory.
    """
    root = _runtime_root()
    if root is None:
        return None
    # Within a time limit: Open asks on the window's own thread. A path that does not
    # answer names no directory a server was given.
    name = boundedpath.resolve(project) or str(project)
    key = hashlib.sha256(name.encode("utf-8", "surrogateescape")).hexdigest()
    return root / "lwsm" / "open" / key[:32]


def _private_dir(path: Path) -> None:
    """Create `path` mode 0700, or accept it as it stands only if it is ours alone.

    Raises `OSError` for a symlink, a non-directory, another owner, or a mode
    letting anyone else in.
    """
    with contextlib.suppress(FileExistsError):
        os.mkdir(path, 0o700)
    info = os.lstat(path)
    if not stat.S_ISDIR(info.st_mode):
        raise OSError(errno.ENOTDIR, "not a directory", str(path))
    if info.st_uid != os.geteuid():
        raise OSError(errno.EPERM, "owned by another user", str(path))
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise OSError(errno.EPERM, "open to other users", str(path))


def prepare(project: Path) -> Path | None:
    """A fresh, empty directory for `project`; returns the link file's path.

    A directory left from an earlier run is emptied first, so Open never reads
    a link a previous server wrote. `None`, logged, when no private directory
    can be had: the project then starts without the variable, as before.
    """
    directory = link_dir(project)
    if directory is None:
        return None
    try:
        # The parents are checked before anything under them is removed.
        for path in (directory.parent.parent, directory.parent):
            _private_dir(path)
        discard(project)
        # `discard` logs its own failure; what it left may hold a stale link.
        if os.path.lexists(directory):
            raise OSError(
                errno.EEXIST, "an earlier link was not removed", str(directory)
            )
        _private_dir(directory)
    except OSError as exc:
        log.warning("no Open link file for %s: %s", project, exc)
        _uncleared.add(directory)
        return None
    _uncleared.discard(directory)
    return directory / FILE_NAME


def discard(project: Path) -> None:
    """Remove the project's directory and whatever the app left in it.

    A symlink at the directory's name is removed, never followed.
    """
    directory = link_dir(project)
    if directory is None:
        return
    try:
        info = os.lstat(directory)
    except FileNotFoundError:
        _uncleared.discard(directory)
        return
    except OSError as exc:
        log.warning("could not check the Open link directory for %s: %s", project, exc)
        return
    try:
        if stat.S_ISDIR(info.st_mode):
            shutil.rmtree(directory)
        else:
            os.unlink(directory)
    except OSError as exc:
        log.warning("could not remove the Open link directory for %s: %s", project, exc)
        return
    _uncleared.discard(directory)


def read_link(project: Path, port: int) -> str | None:
    """The link the app wrote, or `None` to open the plain URL instead.

    Accepted only as `http` or `https` to a loopback host on `port`, the port
    the row shows open, with no user name or password: anything else would let
    a file planted here send Open somewhere the row does not say
    (ADR-0004's localhost-phishing case). A refusal is logged without the
    link, which may hold a secret.
    """
    directory = link_dir(project)
    if directory is None or directory in _uncleared:
        return None
    path = directory / FILE_NAME
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    except OSError as exc:
        log.warning("could not open the Open link file for %s: %s", project, exc)
        return None
    try:
        info = os.fstat(fd)
        if (
            not stat.S_ISREG(info.st_mode)
            or info.st_uid != os.geteuid()
            or info.st_size > MAX_LINK_BYTES
        ):
            log.warning(
                "ignoring the Open link file for %s: not a small file of ours", project
            )
            return None
        data = os.read(fd, MAX_LINK_BYTES + 1)
    except OSError as exc:
        log.warning("could not read the Open link file for %s: %s", project, exc)
        return None
    finally:
        os.close(fd)
    lines = data.decode("utf-8", "replace").splitlines()
    link = lines[0].strip() if lines else ""
    if not _acceptable(link, port):
        log.warning(
            "ignoring the Open link file for %s: not a local link on port %d",
            project,
            port,
        )
        return None
    return link


def _acceptable(link: str, port: int) -> bool:
    if not link or any(ord(c) < 0x20 or ord(c) == 0x7F or c.isspace() for c in link):
        return False
    url = QUrl(link, QUrl.ParsingMode.StrictMode)
    return (
        url.isValid()
        and url.scheme() in ("http", "https")
        and url.host() in LOOPBACK_HOSTS
        and url.port(443 if url.scheme() == "https" else 80) == port
        and not url.userName()
        and not url.password()
    )
