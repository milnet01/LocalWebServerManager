"""The rescan and the import, run on a pool thread.

Core layer. Each hands its result to the window through `MergeSignals`; the
window alone writes the project list and says what happened.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import NamedTuple

from PySide6.QtCore import (
    QObject,
    QRunnable,
    Signal,
)

from lwsm import (
    applog,
    profile,
    registry,
    scanner,
)
from lwsm.configfile import (
    quoted,
)
from lwsm.registry import (
    MergeResult,
    ProjectRecord,
)

log = applog.get_logger(__name__)


def utc_stamp() -> str:
    """`added` in the one spelling LWSM-1131 § 4.3 pins.

    Not `datetime.now().isoformat()`: that is **naive**, the loader drops any
    `added` whose parsed `tzinfo` is `None`, and every record this app created
    would lose its timestamp on the next load — leaving the duplicate-port
    tie-break with nothing to compare on exactly the records the app made
    itself.
    """
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


@dataclass(frozen=True)
class RescanContext:
    """Everything a Rescan needs that the window does not already hold.

    Where the registry is written is NOT here: that is `registry.ProjectsFile`,
    which every other writer shares (LWSM-1358).

    `roots` is passed in rather than read from a settings file: settings
    persistence is LWSM-1018, and a window that read the real config could not
    satisfy `testing-overrides.md § T1`. `scan` and `now` are injected for the same
    reason — the tests supply fakes rather than walking a real tree.
    """

    roots: tuple[Path, ...]
    # Late-bound (LWSM-1280): a default of `scanner.scan` itself is captured
    # when the class is DEFINED, so a `monkeypatch.setattr(scanner, "scan", ...)`
    # never reaches it — CLAUDE.md's default-argument trap in a second costume.
    scan: Callable[[Sequence[Path]], scanner.ScanResult] = field(
        default=lambda roots, **kwargs: scanner.scan(roots, **kwargs)
    )
    now: Callable[[], str] = field(default=lambda: utc_stamp())


class MergeSignals(QObject):
    done = Signal(object)
    failed = Signal(str)


class _MergeTask(QRunnable):
    """A merge on a pool thread; the write and the UI happen in the slot.

    Both merges resolve every stored and every incoming project path, and
    `Path.resolve()` on a project on a hard-mounted share whose server is down
    blocks in `lstat` for as long as the server stays down. Run inline, that
    froze the window (LWSM-1517). A rescan also scans first, which is slow by
    design.

    The signaller belongs to the **window**, not to this task, for the reason
    `controller._SnapshotTask` records: owning one per task forces
    `setAutoDelete(False)` and nothing on the Python side can then free it.
    """

    # Names the merge in the log.
    what = "merge"

    def __init__(self, signals: MergeSignals) -> None:
        super().__init__()
        self.signals = signals

    def _merge(self) -> MergeResult | Imported:
        raise NotImplementedError

    def run(self) -> None:
        # Two layers, exactly as `_SnapshotTask` has: PySide6 **swallows** an
        # exception escaping run() — verified against the pinned 6.11.1 — the
        # process survives at exit 0 and *no signal is emitted*, so the in-flight
        # flag would stay set and Rescan would never re-enable. The outer layer
        # covers the case where the signaller itself is already gone.
        try:
            try:
                merged = self._merge()
            except BaseException as exc:
                log.exception("the %s failed", self.what)
                # `quoted`, never an f-string (LWSM-1255). This lands in
                # `showMessage`, which neither escapes nor clips, and `exc`
                # interpolates a path or launcher name from somebody else's
                # tree — so a newline in one forged a second line of output and
                # a huge name produced a huge status string. `repr` already
                # names the exception type, so the old prefix was redundant as
                # well as unsafe. LWSM-1131 INV-10 is the same rule one surface
                # over, and LWSM-1078, 1102 and 1114 closed this class one call
                # site at a time; the twin below is fixed with it.
                self.signals.failed.emit(quoted(exc))
            else:
                self.signals.done.emit(merged)
        except RuntimeError:
            # The expected case: `shutdown()` abandons a pool whose task then
            # emits into a destroyed signaller. Nobody is left to report to, and
            # a warning class that fires on a normal quit is one people read
            # past — so this one stays below the shipped level.
            log.debug("%s ended with no live signaller", self.what, exc_info=True)
        except BaseException:
            # Anything else is the residual failure both layers exist to
            # prevent: the in-flight flag stays set and Rescan never re-enables
            # (LWSM-1131 § 6). `design.md` sets the app log to INFO, so at DEBUG
            # the one outcome nothing else can catch had no record (LWSM-1251).
            log.warning("the %s ended without reporting", self.what, exc_info=True)


class RescanTask(_MergeTask):
    """Scan the roots, then merge what was found into the stored records."""

    what = "rescan"

    def __init__(
        self,
        context: RescanContext,
        stored: list[ProjectRecord],
        signals: MergeSignals,
    ) -> None:
        super().__init__(signals)
        self._context = context
        self._stored = stored

    def _merge(self) -> MergeResult:
        result = self._context.scan(self._context.roots)
        # What the scanner looked at and refused. It bounds and quotes these
        # for an operator, and nothing read them (review-code 2026-10-01
        # L4-H1). The log only: one stray folder in a scan root is a skip, so a
        # banner message would fire on every rescan of every populated machine.
        for reason in result.skipped:
            log.info("rescan: skipped %s", reason)
        merged = registry.merge(
            self._stored, result, self._context.roots, self._context.now
        )
        return replace(merged, skipped=tuple(result.skipped))


class Imported(NamedTuple):
    """What an import's worker hands the window."""

    merged: MergeResult
    # `profile.folders_on_disk`, of the current folders and the profile's.
    folders: Mapping[str, tuple[str, bool]]


class ImportTask(_MergeTask):
    """Fold a loaded profile into the stored records (LWSM-1517), and look at
    its scan folders, which a sleeping disk can hold up as long."""

    what = "import"

    def __init__(
        self,
        stored: list[ProjectRecord],
        imported: list[ProjectRecord],
        folders: tuple[Path, ...],
        signals: MergeSignals,
    ) -> None:
        super().__init__(signals)
        self._stored = stored
        self._imported = imported
        self._folders = folders

    def _merge(self) -> Imported:
        merged = registry.merge_imported(self._stored, self._imported)
        return Imported(merged, profile.folders_on_disk(self._folders))
