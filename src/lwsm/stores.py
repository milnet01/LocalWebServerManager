"""The two small files the supervisor keeps: `trust.json` and `started.json`.

Core module: `QtCore` only marks its sentences for translation
(`docs/standards/coding-overrides.md § O1`).
`TrustStore` remembers which launchers the user confirmed (LWSM-1046);
`StartedStore` remembers which servers this manager started, so a relaunch can
adopt them back (LWSM-1428). Moved out of `supervisor.py` by LWSM-1492, which
also gave the two one reader and one writer: the read, the duplicate-key and
`schema_version` refusals, and the whole-file save were the same steps twice.

**Their failure handling stays different on purpose.** Both err safe — an
unreadable file trusts nothing, or adopts nothing — but `TrustStore` keeps each
reason in `reasons` for the window to show, while `StartedStore` only logs.
"""

from __future__ import annotations

import json
import math
import os
import re
import threading
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeGuard

from PySide6.QtCore import QT_TRANSLATE_NOOP

from lwsm import boundedpath
from lwsm.applog import default_state_dir, get_logger
from lwsm.configfile import (
    BoundedReasons,
    ConfigFileError,
    ConfigFileNotDurable,
    JsonFileRefused,
    load_json_object,
    quoted,
    write_atomically,
)
from lwsm.message import Message, counted, why
from lwsm.settings import MAX_REASONS, default_settings_path

log = get_logger(__name__)


def _read_document(
    path: Path, schema_version: int, refusing: str
) -> tuple[dict[str, Any] | None, str | None]:
    """The file's top-level object, or why it was refused.

    `(document, None)` when usable; `(None, None)` when there is no file, which
    is a first run and nothing wrong; `(None, reason)` otherwise. `refusing`
    ends the reasons that refuse a file that did parse: what the store does
    instead ("trusting nothing in it").
    """
    # The shared reader (LWSM-1357), which also refuses `NaN` and `Infinity`.
    where = quoted(str(path))
    try:
        loaded = load_json_object(path)
    except FileNotFoundError:
        return None, None
    except JsonFileRefused as exc:
        cause = exc.cause
        if exc.stage == "unreadable" and isinstance(cause, OSError):
            return None, Message(
                QT_TRANSLATE_NOOP("Core", "%1: cannot be read (%2)"),
                where,
                cause.strerror or cause,
            )
        if exc.stage == "not_object":
            return None, Message(
                QT_TRANSLATE_NOOP("Core", "%1: not a JSON object"), where
            )
        return None, Message(
            QT_TRANSLATE_NOOP("Core", "%1: not valid JSON (%2)"),
            where,
            type(cause).__name__,
        )
    if loaded.duplicate_keys:
        # Which of two values was meant is unknowable, and last-wins would let
        # a hand edit choose (LWSM-1436). Nothing in the file is used.
        return None, (
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: repeats the key %2; %3"),
                where,
                quoted(loaded.duplicate_keys[0]),
                refusing,
            )
        )
    document = loaded.data
    version = document.get("schema_version")
    if type(version) is not int or version != schema_version:
        return None, (
            Message(
                QT_TRANSLATE_NOOP("Core", "%1: schema_version %2 is not %3; %4"),
                where,
                quoted(version),
                schema_version,
                refusing,
            )
        )
    return document, None


def _write_document(path: Path, payload: dict[str, Any], *, prefix: str) -> str | None:
    """Write the whole file. Returns why nothing was written, or None.

    Written but not made durable is a success that is logged: the file lasts,
    and only a crash could lose it (LWSM-1415).
    """
    try:
        # allow_nan=False, as `settings.save` and `registry._encoded` have: a
        # bare `Infinity` is not JSON, and the shared reader refuses it, so the
        # next launch would drop the whole file.
        text = json.dumps(payload, indent=2, allow_nan=False) + "\n"
    except ValueError as exc:
        return Message(QT_TRANSLATE_NOOP("Core", "cannot be serialised (%1)"), exc)
    data = text.encode("utf-8", "surrogateescape")
    try:
        write_atomically(path, data, prefix=prefix)
    except ConfigFileNotDurable as exc:
        log.warning("%s: %s", path.name, exc)
    except (ConfigFileError, OSError) as exc:
        return why(exc)
    return None


# --------------------------------------------------------------------------
# trust.json — the launchers the user confirmed (LWSM-1046)
# --------------------------------------------------------------------------

TRUST_SCHEMA_VERSION = 1

# A `launcher_fingerprint` is a SHA-256 hex digest, so anything else in the file
# was not written by this module and names nothing a confirmation can match.
_FINGERPRINT = re.compile(r"\A[0-9a-f]{64}\Z")

# Confirmed custom commands kept per project (LWSM-1029 § 4.7). Each edit of a
# command adds one, so the list is capped, oldest dropped first.
MAX_COMMANDS_PER_PROJECT = 64


def default_trust_path() -> Path:
    """`trust.json` beside `settings.json`, for that function's reason: one XDG
    rule, so the config files cannot drift into different directories."""
    return default_settings_path().with_name("trust.json")


class TrustNotWithdrawn(Exception):
    """A withdrawal may have missed something: the project's folder did not
    answer, and a yes is kept under its real path."""


class TrustStore:
    """Which launchers the user has confirmed, keyed by resolved project path.

    ADR-0003's gate is "one-time per-project", so with a `path` a confirmation
    is written to `trust.json` and read back on the next launch (LWSM-1046).
    Asking every session trained the user to click through the one dialog that
    exists to make them read what will run. With no `path` the store is memory
    only, which is what every test's `Supervisor` gets.

    **Every failure here errs towards asking again.** An unreadable file, a
    repeated key, a malformed entry or a newer schema trusts nothing it cannot
    read, and a save
    that fails keeps the confirmation for this session only. Each says why in
    `reasons` and the log. Nothing is gated on a refused read, unlike
    `projects.json`: rewriting over a refused file loses confirmations, and a
    lost confirmation is one more question, never a launcher run unasked. The
    same holds across two running instances, where the last writer wins.

    The fingerprint already covers the argv and the launcher's bytes, so a
    stored entry re-arms on its own when either changes. Entries for projects
    that have since gone are kept, not pruned: they match nothing.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._confirmed: dict[Path, str] = {}
        # Custom commands the user confirmed (LWSM-1029), oldest first.
        self._commands: dict[Path, list[str]] = {}
        # Projects whose yes to a launcher no save has reached.
        self._unsaved: set[Path] = set()
        self._lock = threading.Lock()
        self._path = path
        self._bounded = BoundedReasons(
            MAX_REASONS,
            counted("Core", "and %1 more problem(s), not shown", None, 0),
        )
        self.reasons: list[str] = self._bounded.reasons
        self._save_failure_noted = False
        if path is not None:
            self._load(path)
            self.reasons = self._bounded.close()

    def _refuse(self, reason: str) -> None:
        # Held to `MAX_REASONS`, and logged only while held: a hand-edited file
        # with 10^5 bad entries must not flood the window or the log.
        before = len(self._bounded.reasons)
        self._bounded.note(reason)
        if len(self._bounded.reasons) > before:
            log.warning("trust store: %s", reason)

    def _load(self, path: Path) -> None:
        document, refused = _read_document(
            path,
            TRUST_SCHEMA_VERSION,
            Message(QT_TRANSLATE_NOOP("Core", "trusting nothing in it")),
        )
        if refused is not None:
            self._refuse(refused)
        if document is None:
            return
        confirmed = document.get("confirmed")
        if not isinstance(confirmed, dict):
            self._refuse(
                Message(
                    QT_TRANSLATE_NOOP("Core", '%1: no "confirmed" object'),
                    quoted(str(path)),
                )
            )
            return
        for key, fingerprint in confirmed.items():
            project = Path(key)
            if not project.is_absolute():
                self._refuse(
                    Message(
                        QT_TRANSLATE_NOOP("Core", "%1: not an absolute path; dropped"),
                        quoted(key),
                    )
                )
            elif not isinstance(fingerprint, str) or not _FINGERPRINT.match(
                fingerprint
            ):
                self._refuse(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "%1: not a launcher fingerprint; dropped"
                        ),
                        quoted(key),
                    )
                )
            else:
                self._confirmed[project] = fingerprint
        self._load_commands(path, document)

    def _load_commands(self, path: Path, document: dict[str, Any]) -> None:
        """The `commands` key, with `_load`'s refusals: a bad entry is dropped
        with a reason and confirms nothing. Absent is an older build's file."""
        if "commands" not in document:
            return
        commands = document["commands"]
        if not isinstance(commands, dict):
            self._refuse(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", '%1: "commands" is not an object; dropped'
                    ),
                    quoted(str(path)),
                )
            )
            return
        for key, fingerprints in commands.items():
            project = Path(key)
            if not project.is_absolute():
                self._refuse(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "%1: not an absolute path; commands dropped"
                        ),
                        quoted(key),
                    )
                )
                continue
            if not isinstance(fingerprints, list):
                self._refuse(
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core", "%1: commands are not a list; dropped"
                        ),
                        quoted(key),
                    )
                )
                continue
            kept = []
            for fingerprint in fingerprints:
                if isinstance(fingerprint, str) and _FINGERPRINT.match(fingerprint):
                    kept.append(fingerprint)
                else:
                    self._refuse(
                        Message(
                            QT_TRANSLATE_NOOP(
                                "Core", "%1: not a command fingerprint; dropped"
                            ),
                            quoted(key),
                        )
                    )
            if kept:
                self._commands[project] = kept[-MAX_COMMANDS_PER_PROJECT:]

    def _save(self) -> str | None:
        """Write the whole set. Called with `_lock` held, so writes keep order.

        Returns the failure when nothing was written, so `revoke` can say so;
        None when the file was written, or when this store keeps no file.
        """
        if self._path is None:
            return None
        payload = {
            "schema_version": TRUST_SCHEMA_VERSION,
            "confirmed": {
                str(project): fingerprint
                for project, fingerprint in sorted(self._confirmed.items())
            },
        }
        if self._commands:
            payload["commands"] = {
                str(project): list(fingerprints)
                for project, fingerprints in sorted(self._commands.items())
            }
        failed = _write_document(self._path, payload, prefix=".trust-")
        if failed is None:
            self._unsaved.clear()
            self._save_failure_noted = False
        elif not self._save_failure_noted:
            # Once per run of failures, so a read-only directory does not grow
            # the list with every confirmation.
            self._save_failure_noted = True
            self.reasons.append(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "not saved, so this lasts until the app closes: %1"
                    ),
                    failed,
                )
            )
            log.warning("trust store: not saved: %s", failed)
        return failed

    @staticmethod
    def _key(project: Path) -> Path | None:
        """The project's resolved path, or None when its mount did not answer.

        Resolved before the lock is taken and with a time limit, so a project
        on a dead network mount neither freezes the window that withdraws
        trust nor holds every other caller at the lock (LWSM-1589).
        """
        resolved = boundedpath.resolve(Path(project).absolute())
        return None if resolved is None else Path(resolved)

    def confirm(self, project: Path, fingerprint: str) -> str | None:
        """Remember the user's yes. Returns why it was not saved, or None:
        unsaved, it holds until the app closes (LWSM-1605)."""
        key = self._key(project) or Path(project).absolute()
        with self._lock:
            self._confirmed[key] = fingerprint
            self._unsaved.add(key)
            return self._save()

    def save_again(self, project: Path) -> str | None:
        """Save this project's yes where an earlier save failed. Returns what
        `confirm` does; nothing is written where it was saved already."""
        key = self._key(project) or Path(project).absolute()
        with self._lock:
            return self._save() if key in self._unsaved else None

    def is_confirmed(self, project: Path, fingerprint: str) -> bool:
        # Unresolved is unconfirmed: the user is asked rather than trusted.
        key = self._key(project)
        with self._lock:
            return key is not None and self._confirmed.get(key) == fingerprint

    def was_confirmed(self, project: Path) -> bool:
        """Whether some launcher of this project has a yes that still stands.
        For the wording of the question only: it says nothing about which."""
        key = self._key(project)
        with self._lock:
            return key in self._confirmed

    def confirm_command(self, project: Path, fingerprint: str) -> str | None:
        """Remember a custom command the user confirmed (LWSM-1029 § 4.7).
        Returns what `confirm` does."""
        key = self._key(project) or Path(project).absolute()
        with self._lock:
            kept = self._commands.setdefault(key, [])
            if fingerprint in kept:
                kept.remove(fingerprint)
            kept.append(fingerprint)
            del kept[:-MAX_COMMANDS_PER_PROJECT]
            return self._save()

    def is_command_confirmed(self, project: Path, fingerprint: str) -> bool:
        key = self._key(project)
        with self._lock:
            return key is not None and fingerprint in self._commands.get(key, ())

    def revoke(self, project: Path) -> str | None:
        """Forget that this project's launcher, and its custom commands, were
        confirmed.

        Called from the row's "Ask before starting again" (LWSM-1319), through
        `ProjectController.forget_trust`.

        Not `start()`'s path. A launcher whose CONTENT changes is re-refused on
        its own, because `launcher_fingerprint` hashes it and the stored
        confirmation names the old digest. This is the other question — the
        user withdrawing trust from a project whose launcher has not changed —
        and nothing but a person can answer it, which is why its only caller is
        a menu entry.

        Idempotent: revoking a project that was never confirmed is not an
        error, so a UI need not ask first.

        Returns why the withdrawal was not saved, or None. Unsaved, it holds
        until the app closes and the old confirmation in the file comes back
        at the next launch, so the window must not promise more (LWSM-1474).

        Raises `TrustNotWithdrawn` where the project's path does not resolve,
        after withdrawing what is kept under it as given: a yes is kept under
        the real path, and whether the two are the same is not known then.
        """
        resolved = self._key(project)
        key = resolved or Path(project).absolute()
        with self._lock:
            self._confirmed.pop(key, None)
            self._commands.pop(key, None)
            problem = self._save()
        if resolved is None:
            raise TrustNotWithdrawn
        return problem


# --------------------------------------------------------------------------
# started.json — the servers a relaunch adopts back (LWSM-1428)
# --------------------------------------------------------------------------

STARTED_SCHEMA_VERSION = 1


def default_started_path() -> Path:
    """`started.json` in the state directory: a record of what happened, not
    a setting (`coding-overrides.md` § O3; LWSM-1428 § 4.1)."""
    return default_state_dir() / "started.json"


@dataclass(frozen=True)
class StartedEntry:
    """One server this manager started: enough to know it again (LWSM-1428).

    ADR-0004's identity for a managed server — the launcher's PID plus its
    `create_time`. `name` only rebuilds the log path; no path is read back.
    `since_boot` and `boot_id` carry the same identity off the wall clock
    (LWSM-1448); an entry written before them has neither. `socket` is the
    unix socket path of a server started with one, whose `port` is None
    (LWSM-1020).
    """

    project: Path
    name: str
    pid: int
    create_time: float
    port: int | None
    since_boot: float | None = None
    boot_id: str | None = None
    socket: str | None = None


class StartedStore:
    """The servers this manager started, kept across a relaunch (LWSM-1428).

    Every failure errs safe, as `TrustStore`'s does: a file that cannot be read
    adopts nothing, so those servers read `running (foreign)`, which is what
    every session showed before this record existed. Unlike `TrustStore` it
    keeps no reasons; a failure is logged only. With no `path` it is memory
    only, which is what every test's `Supervisor` gets.

    A file with a newer `schema_version` is refused, as `TrustStore` refuses
    one, and the next save overwrites it. Here the cost is that servers a newer
    copy recorded then read as foreign.
    """

    def __init__(self, path: Path | None = None) -> None:
        self._entries: dict[Path, StartedEntry] = {}
        self._lock = threading.Lock()
        self._path = path
        self._frozen = False
        if path is not None:
            self._load(path)

    def freeze(
        self, *, forget: Iterable[Path] = (), offer: Iterable[StartedEntry] = ()
    ) -> None:
        """Stop writing the file; entries still change in memory (LWSM-1447).

        A quitting copy releases the single-instance socket before its queued
        stops run, so a relaunch may write this file meanwhile. `_save` writes
        this store's whole view, which never saw the relaunch's entries, so a
        save from here would wipe them.

        `forget` names the projects whose stop is queued: their entries go in
        one last save before the freeze, or a relaunch adopts a server this
        copy is about to kill (LWSM-1508).

        `offer` holds entries to leave behind in that save, whatever `forget`
        says of their projects: those a Restart was still stopping (LWSM-1642).
        """
        with self._lock:
            gone = [p for p in forget if self._entries.pop(p, None) is not None]
            left = {entry.project: entry for entry in offer}
            self._entries.update(left)
            if gone or left:
                self._save()
            self._frozen = True

    def _load(self, path: Path) -> None:
        # A repeated key, or a repeated project, leaves which of two PIDs, or
        # two projects, is the server's unknowable, so it adopts nothing
        # (LWSM-1436).
        document, refused = _read_document(
            path, STARTED_SCHEMA_VERSION, "adopting nothing"
        )
        if refused is not None:
            log.warning("started record: %s", refused)
        if document is None:
            return
        started = document.get("started")
        if not isinstance(started, list):
            log.warning('started record: no "started" list; adopting nothing')
            return
        entries: dict[Path, StartedEntry] = {}
        for raw in started:
            entry = _started_entry(raw)
            if entry is None:
                log.warning("started record: dropped a malformed entry")
            elif entry.project in entries:
                # The same ambiguity as a repeated key (LWSM-1524): which of
                # two PIDs is the project's server cannot be known.
                log.warning(
                    "started record: repeats the project %s; adopting nothing",
                    quoted(str(entry.project)),
                )
                return
            else:
                entries[entry.project] = entry
        self._entries = entries

    def _save(self) -> None:
        """Write the whole set. Called with `_lock` held, so writes keep order."""
        if self._path is None or self._frozen:
            return
        payload = {
            "schema_version": STARTED_SCHEMA_VERSION,
            "started": [
                {
                    "project": str(entry.project),
                    "name": entry.name,
                    "pid": entry.pid,
                    "create_time": entry.create_time,
                    "port": entry.port,
                    "socket": entry.socket,
                    **(
                        {"since_boot": entry.since_boot, "boot_id": entry.boot_id}
                        if entry.since_boot is not None
                        else {}
                    ),
                }
                for _project, entry in sorted(self._entries.items())
            ],
        }
        failed = _write_document(self._path, payload, prefix=".started-")
        if failed is not None:
            # The session runs as before; a stale entry left on disk is refused
            # by `adopt` once its process is gone (LWSM-1428 § 6).
            log.warning("started record not saved: %s", failed)

    def entries(self) -> list[StartedEntry]:
        with self._lock:
            return list(self._entries.values())

    def add(self, entry: StartedEntry) -> None:
        with self._lock:
            self._entries[entry.project] = entry
            self._save()

    def remove(self, *projects: Path) -> None:
        with self._lock:
            gone = [p for p in projects if self._entries.pop(p, None) is not None]
            if gone:
                self._save()


def _finite(value: object) -> float | None:
    """`value` as a finite float, or None. JSON's integers have no size limit,
    and `float` raises `OverflowError` on one past its range."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        number = float(value)
    except OverflowError:
        return None
    return number if math.isfinite(number) else None


def _is_path(value: object) -> TypeGuard[str]:
    """An absolute path the system can be asked about: a NUL makes it raise."""
    return isinstance(value, str) and os.path.isabs(value) and "\0" not in value


def _started_entry(raw: object) -> StartedEntry | None:
    """One stored entry, or None if any field is not what `_save` writes.

    `bool` is refused where an int is meant: it is an `int` subclass, and
    `"pid": true` would otherwise name PID 1.
    """
    if not isinstance(raw, dict):
        return None
    project, name = raw.get("project"), raw.get("name")
    pid, created, port = raw.get("pid"), raw.get("create_time"), raw.get("port")
    if not _is_path(project):
        return None
    if not isinstance(name, str) or type(pid) is not int or pid <= 1:
        return None
    created = _finite(created)
    if created is None:
        return None
    if port is not None and (type(port) is not int or not 1 <= port <= 65535):
        return None
    socket = raw.get("socket")
    if socket is not None and not _is_path(socket):
        return None
    # Both or neither (LWSM-1448). Neither is a file from before them, and
    # adoption then falls back to `create_time`.
    since_boot, boot_id = raw.get("since_boot"), raw.get("boot_id")
    if since_boot is None and boot_id is None:
        return StartedEntry(Path(project), name, pid, created, port, socket=socket)
    since_boot = _finite(since_boot)
    if since_boot is None:
        return None
    if not isinstance(boot_id, str) or not boot_id:
        return None
    return StartedEntry(
        Path(project),
        name,
        pid,
        created,
        port,
        since_boot,
        boot_id,
        socket,
    )
