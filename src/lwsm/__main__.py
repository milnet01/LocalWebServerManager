"""Entry point for the `lwsm` console script and `python -m lwsm`.

Both name `run()`, not `main()`. See `run()` for why the two are separate.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from functools import partial
from pathlib import Path
from types import TracebackType
from typing import TYPE_CHECKING

from lwsm import __version__, applog

if TYPE_CHECKING:
    # Type-checking only: the runtime imports stay inside build_window so
    # `--version` and `--help` need no Qt widgets and so no display (INV-14).
    from PySide6.QtNetwork import QLocalServer, QLocalSocket
    from PySide6.QtWidgets import QApplication

    from lwsm.controller import ProjectController
    from lwsm.language import Translations
    from lwsm.mainwindow import MainWindow
    from lwsm.placement import Rect
    from lwsm.themefile import ThemeStore

# How often a language that waits for a dialog to close looks again.
LANGUAGE_WAIT_MS = 200


def build_window(
    projects_path: Path | None = None,
    *,
    ask_restore: Callable[[datetime], bool] | None = None,
    appimage: str | None = None,
    translations: Translations | None = None,
) -> tuple[MainWindow, ProjectController]:
    """Load, construct and connect; ends before the application's event loop.

    What it does besides constructing: reads the project list and settings
    (and, when the list cannot be read and a backup exists, asks through
    `ask_restore` and may restore the backup, which writes the list file);
    takes back the servers an earlier session started (`supervisor.adopt()`);
    applies the stored poll interval and log cap; and starts the poll timer,
    which ticks once an event loop runs. It also defines the Preferences
    callback (`open_settings`) the window calls later; that dialog is not run
    here.

    Split out of `main` so LWSM-1005 INV-15 can observe the RegistryError
    catch: `main` ends in a blocking `app.exec()`, so a test that called it
    would never return, and a test that built the window itself would be
    testing the window rather than the catch.

    `projects_path` defaults to `None` — meaning "resolve it here" — because
    **resolving it can raise**, and until 2026-08-07 `main` called
    `build_window(default_projects_path())`, which evaluates the argument
    *before* entering the function and therefore outside the only catch written
    for it. On a machine with no home directory the guard `default_projects_path`
    has carried since LWSM-1026 produced a `RegistryError` that nothing caught,
    so the app died with a traceback and no window — the guard was there and
    unreachable (LWSM-1116). Tests still pass a path explicitly.

    `ask_restore` is asked, with the backup's save time, when the list could
    not be read and a backup exists (LWSM-1039). Injected for the same reason
    as the window's dialogs: a test that reached the real one would block.

    `appimage` is the running AppImage's path, and `None` for a checkout
    (LWSM-1548): only an AppImage is offered updates. `main` decides it, from
    `APPIMAGE` and `APPDIR` read before the scrub, through `update.install_kind`.

    `translations` is what a language is loaded through (LWSM-1554). It changes
    the whole process, so `main` gives one and a test that does not stays in
    English.
    """
    from PySide6.QtCore import QT_TRANSLATE_NOOP, QCoreApplication, QLocale, QTimer
    from PySide6.QtWidgets import QApplication

    from lwsm import autostart, scanroots
    from lwsm.configfile import ConfigFileError, ConfigFileNotDurable, quoted
    from lwsm.controller import ProjectController
    from lwsm.language import ENGLISH
    from lwsm.mainwindow import (
        LoginSwitch,
        MainWindow,
        UpdateContext,
        _filled,
        _list_join,
    )
    from lwsm.mergetask import RescanContext
    from lwsm.message import Message, Worded, joined, together, why
    from lwsm.message import isolated as _isolated
    from lwsm.message import shown as _shown
    from lwsm.placement import pair_or_none
    from lwsm.ports import PortProbe
    from lwsm.profile import (
        MAX_PROFILE_SCAN_ROOTS,
        ProfileExtras,
        extras_payload,
        merged_scan_roots,
    )
    from lwsm.registry import (
        LoadResult,
        ProjectsFile,
        RegistryError,
        RegistryMissing,
        RegistryNewer,
        backup_saved_at,
        default_projects_path,
        load_projects,
        restore_backup,
    )
    from lwsm.scanroots import (
        default_scan_roots,
        scan_root_fallback,
        with_changes_since,
        with_hand_edit,
    )
    from lwsm.settings import LoadResult as SettingsRead
    from lwsm.settings import (
        Settings,
        SettingsError,
        SettingsNotDurable,
        default_settings_path,
    )
    from lwsm.settings import load as load_settings
    from lwsm.settings import save as save_settings
    from lwsm.stores import (
        StartedStore,
        TrustStore,
        default_started_path,
        default_trust_path,
    )
    from lwsm.supervisor import Supervisor
    from lwsm.theme import imported_themes as themes_from_files
    from lwsm.theme import theme_for_id
    from lwsm.themefile import ThemeStore, default_themes_path
    from lwsm.update import parse_version

    log = applog.get_logger(__name__)
    # The settings come first, for the language: the restore question below is
    # already in it.
    #
    # READING them needs no handler: `settings.load` returns a usable `Settings`
    # on every path — missing, unreadable, hostile — precisely so a preference
    # cannot cost the user a window. RESOLVING THE PATH does, and that is what
    # the try below is for: it derives from `default_projects_path`, which
    # raises on a machine with no home directory. LWSM-1116 is the record of
    # what happens when such a guard sits outside its own catch — it is there
    # and unreachable, and the app dies with a traceback and no window.
    # Caught here, the app opens with the default theme and no persistence,
    # which is the same answer it already gives for the log and the project
    # list on that machine.
    settings_path: Path | None = None
    read_settings = SettingsRead(Settings(), [])
    try:
        settings_path = default_settings_path()
    except RegistryError as exc:
        log.warning("no settings file: %s", exc)
    else:
        read_settings = load_settings(settings_path)
    stored = read_settings.settings
    # The choice as this session holds it, for Preferences and an export.
    language = stored.language
    if translations is not None:
        _speak(translations, language)

    notices: list[str] = []
    error: str | None = None
    load: LoadResult | RegistryError
    try:
        if projects_path is None:
            projects_path = default_projects_path()
        loaded = load_projects(projects_path)
        load = loaded
        # `list(...)`, not the list itself (LWSM-1271). `notices` is appended
        # to below with the SETTINGS reasons, and aliasing meant those were
        # pushed into the registry `LoadResult`'s own record. Harmless today —
        # both write gates key on `rows_refused` and `document_refused`, not on
        # `reasons` — and harmless is not a reason to keep a mutation of
        # somebody else's value.
        records, notices = loaded.records, list(loaded.reasons)
    except RegistryError as exc:
        # Not fatal: a missing projects.json is a first run, not a crash, for
        # the same reason an unwritable log does not stop startup. No other
        # exception is caught here — a bug must not be disguised as a first run.
        records, error, load = [], why(exc), exc
        log.warning("no project list: %s", exc)
        # A list that could not be read, with a backup beside it: ask first
        # (user, 2026-10-02). A missing file is a first run, not damage, and a
        # path that never resolved has no backup to offer.
        saved_at = (
            None
            if projects_path is None
            or isinstance(exc, (RegistryMissing, RegistryNewer))
            else backup_saved_at(projects_path)
        )
        ask = _ask_restore_dialog if ask_restore is None else ask_restore
        if projects_path is not None and saved_at is not None and ask(saved_at):
            try:
                restored = restore_backup(projects_path)
            except RegistryError as restore_exc:
                error = why(restore_exc)
                log.warning("the backup could not be restored: %s", restore_exc)
            else:
                records, error, load = restored.records, None, restored
                notices = [
                    Message(
                        QT_TRANSLATE_NOOP(
                            "Core",
                            "the project list could not be read, so its backup was "
                            "restored; the file that could not be read was kept "
                            "beside it",
                        )
                    ),
                    *restored.reasons,
                ]
                log.warning("project list restored from its backup")
    for notice in notices:
        # The message banner gets a summary; the log gets the record.
        log.warning("project list: %s", notice)

    for reason in read_settings.reasons:
        log.warning("settings: %s", reason)
        notices.append(reason)
    for note in read_settings.notes:
        log.info("settings: %s", note)
        notices.append(note)

    # The user's own themes (LWSM-1630), before the window, which is built with
    # the one in use.
    # With no home directory there is nowhere to keep any, so none is offered.
    theme_store: ThemeStore | None = None
    try:
        theme_store = ThemeStore(default_themes_path())
    except RegistryError as exc:
        log.warning("no themes folder: %s", exc)
    own_themes = themes_from_files(theme_store.themes if theme_store else {})
    for notice in _theme_notices(theme_store, stored.theme):
        log.warning("themes: %s", notice)
        notices.append(notice)

    def save_field(**changes: object) -> None:
        """Write ONE setting without dropping the others.

        Read-modify-write rather than `Settings(theme=...)`, which was correct
        while there was one field and became a data-loss bug the moment
        LWSM-1032 added a second: saving a theme built a fresh `Settings`, so
        every other field went back to its default on the way past. That is the
        same shape as the merge writing `None` over a stored port, which is the
        one defect the LWSM-1007 spec gate caught that implementation would
        not have.

        Re-reading rather than holding the loaded value, so a file edited by
        hand while the app is open loses only the field being written.

        Raises rather than returning quietly when there is nowhere to write:
        the window reports the failure in its message banner, and a change that
        silently will not be remembered is worse than one that says so.

        **And it raises when the re-read refused the whole document**
        (LWSM-1163). `load()` never raises, so a trailing comma comes back as
        `Settings()` plus a reason — and writing that out is not a partial
        loss but a total one: every stored value replaced by a default, and
        the malformed text the user could have fixed gone with it.
        `registry.save_projects` refuses for the same reason in almost the
        same words, and `save_geometry` fires on every window close, so this
        is the ordinary path rather than a corner.
        """
        if settings_path is None:
            raise SettingsError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core", "there is no writable configuration directory"
                    )
                )
            )
        current = load_settings(settings_path)
        # ANY reason at all, not just a whole-document refusal (LWSM-1271).
        # `document_refused` catches a file nobody can parse. A file that parses
        # with one bad FIELD comes back with that field defaulted and a reason,
        # and writing it out destroyed the user's text — a hand-typed
        # `"text_scale": "150"` became `100` on the next window close, which is
        # this docstring's own argument at a smaller scale: "the malformed text
        # the user could have fixed gone with it".
        #
        # The cost is real and accepted: with one bad field, every write refuses
        # until the file is corrected, and `save_geometry` fires on every close.
        # LWSM-1163 already took that trade for the document case. Refusing is
        # recoverable and overwriting is not.
        #
        # LWSM-1289 is the fuller answer — preserving values this build cannot
        # use instead of defaulting them — and is filed separately.
        # `document_refused` is named although `reasons` is never empty with
        # it set: it is the flag `settings.LoadResult` documents as the
        # writer's gate, and a gate nothing reads is not one (L5-L2).
        if current.document_refused or current.reasons:
            raise SettingsError(
                Message(
                    QT_TRANSLATE_NOOP(
                        "Core",
                        "refusing to overwrite the settings file with defaults: %1",
                    ),
                    joined(current.reasons),
                )
            )
        save_settings(settings_path, replace(current.settings, **changes))

    def save_theme(chosen_id: str) -> None:
        save_field(theme=chosen_id)

    def save_text_scale(percent: int) -> None:
        save_field(text_scale=percent)

    def save_geometry(rect: Rect | None, maximized: bool, position_known: bool) -> None:
        """Remember where the window was (LWSM-1033, ADR-0007).

        The values go through `save_field` like every other setting, so a
        geometry write cannot drop the theme the same way a theme write once
        dropped everything else — and this is the most frequent writer in the
        app, since it fires on every close.

        `rect is None` means the window had no valid normal geometry to store
        — it was never shown. The stored values are left alone rather than
        cleared: a run that opened no window has learnt nothing about where the
        user wants it.

        `position_known` is false under Wayland, where the client is never told
        where it is. There the size and the maximised flag are written and the
        stored coordinates are **left untouched** — which is why this is a
        read-modify-write and not a whole-document rewrite. A position
        recorded under X11, or typed into the file by hand, therefore survives
        a Wayland session and is still restored by it.
        """
        if rect is None:
            save_field(maximized=maximized)
            return
        changes: dict[str, object] = {
            "width": rect.width,
            "height": rect.height,
            "maximized": maximized,
        }
        if position_known:
            changes |= {"x": rect.x, "y": rect.y}
        save_field(**changes)

    # The start-up check's switch as this session holds it, so Preferences
    # opens on what is running rather than on a re-read (see below).
    update_check = stored.update_check

    # LWSM-1585: offered to an AppImage only. Its own path is the one launcher
    # a login entry can name; a checkout's is a development tree.
    login_entry: Path | None = None
    if appimage is not None:
        try:
            login_entry = autostart.default_entry_path(DESKTOP_FILE_NAME)
        except RegistryError as exc:
            log.warning("no start-at-login entry: %s", exc)
        else:
            # The AppImage may have moved since the user ticked the box: keep
            # the entry working rather than letting login start fail silently
            # (LWSM-1596).
            try:
                autostart.refresh(
                    login_entry, appimage, "Local Web Server Manager", DESKTOP_FILE_NAME
                )
            except (ConfigFileError, OSError) as exc:
                log.warning("could not refresh the start-at-login entry: %s", exc)

    def open_settings() -> None:
        """Preferences (LWSM-1018), applied without a restart.

        Built here rather than in `MainWindow` because this is the only scope
        where BOTH config files and BOTH live objects are in reach: the window
        holds neither the controller's timer nor the supervisor's log cap, and
        scan roots are not in `settings.json` at all. That is what the
        `open_settings` seam was left for (LWSM-1146).

        `window` is read before it is assigned below, which is deliberate and
        safe: this runs on a menu trigger, long after `build_window` returned.
        """
        from lwsm.settingsdialog import SettingsDialog

        nonlocal update_check

        languages = (ENGLISH,) if translations is None else translations.available()
        opened_with = window.scan_roots()
        # Read from the desktop's own file each time, so a switch-off made in the
        # desktop's autostart settings shows here.
        login_shown = None if login_entry is None else autostart.is_enabled(login_entry)
        # Seeded from what is running, not from a re-read of the file. A save
        # refused by one bad field leaves the applied values only in memory,
        # and a re-read offered the file's (or the defaults) instead: pressing
        # OK to change the roots alone then reset the live interval and cap.
        # `shown` is what the dialog opens with, by `settings.json`'s key.
        shown: dict[str, object] = {
            "poll_interval_ms": controller.poll_interval_ms,
            "log_max_mib": supervisor.max_log_bytes // (1024 * 1024),
            "single_key_shortcuts": window.single_key_shortcuts(),
            "error_markers": window.error_markers(),
            "language": language,
            "update_check": update_check,
        }
        dialog = SettingsDialog(
            roots=opened_with,
            poll_interval_ms=controller.poll_interval_ms,
            log_max_mib=supervisor.max_log_bytes // (1024 * 1024),
            single_key_shortcuts=window.single_key_shortcuts(),
            error_markers=window.error_markers(),
            # Offered to an AppImage only (LWSM-1548).
            update_check=update_check if appimage is not None else None,
            start_at_login=login_shown,
            language=language,
            languages=languages,
            parent=window,
        )
        # `deleteLater`, on BOTH paths (LWSM-1276). The dialog is parented to
        # the window, so without this every Preferences open leaves a dialog and
        # its whole widget tree alive for the rest of the session — and this is
        # the one window a user opens repeatedly while trying a setting out.
        #
        # Not `WA_DeleteOnClose`, which is the usual answer and is wrong here:
        # `values()` is read AFTER `exec()` returns, and that attribute would
        # have destroyed the widgets holding those values first. `deleteLater`
        # is deferred to the event loop, so it is safe to schedule before the
        # read and is scheduled after it anyway.
        try:
            if dialog.exec() != SettingsDialog.DialogCode.Accepted:
                return
            roots, poll_ms, log_mib = dialog.values()
            shortcuts = dialog.single_key_shortcuts()
            markers = dialog.error_markers()
            chosen_update_check = dialog.update_check()
            chosen_login = None if login_entry is None else dialog.start_at_login()
            chosen_language = dialog.language() if len(languages) > 1 else language
        finally:
            dialog.deleteLater()

        chosen: dict[str, object] = {
            "poll_interval_ms": poll_ms,
            "log_max_mib": log_mib,
            "single_key_shortcuts": shortcuts,
            "error_markers": markers,
            "language": chosen_language,
        }
        # None where the switch was not offered.
        if chosen_update_check is not None:
            chosen["update_check"] = chosen_update_check
        # Only what the user changed: the file may have been edited by hand, or an
        # import may have landed, since the dialog's values were read (LWSM-1670).
        # What a save has failed to write is asked for again (LWSM-1637).
        values = {
            key: value
            for key, value in chosen.items()
            if value != shown[key] or key in settings_unsaved
        }
        changed = tuple(roots) != tuple(opened_with) or roots_unsaved
        roots = with_changes_since(roots, opened_with, window.scan_roots()).roots
        message = apply_preferences(
            values,
            roots if changed else None,
            # Nothing for a switch left as it was: the desktop may have changed
            # the entry meanwhile.
            also=(
                ()
                if chosen_login == login_shown
                else (lambda: change_login_entry(chosen_login),)
            ),
        )
        if message:
            window.set_status_message(message)

    # The settings in use that a save could not write, by key.
    settings_unsaved: set[str] = set()

    def write_settings(changes: Mapping[str, object]) -> None:
        settings_unsaved.update(changes)
        try:
            save_field(**changes)
        except SettingsNotDurable:
            # Written; only its survival of a crash is in doubt.
            settings_unsaved.difference_update(changes)
            raise
        settings_unsaved.difference_update(changes)

    # Whether the folders in use are ones a save could not write.
    roots_unsaved = False
    # The list the file held when this app last read or wrote it.
    roots_on_disk = default_scan_roots()

    def write_scan_roots(roots: Sequence[Path]) -> None:
        nonlocal roots_unsaved, roots_on_disk
        roots_unsaved = True
        try:
            scanroots.save_scan_roots(roots)
        except ConfigFileNotDurable:
            # Written; only its survival of a crash is in doubt.
            roots_unsaved = False
            roots_on_disk = tuple(roots) or scan_root_fallback()
            raise
        roots_unsaved = False
        roots_on_disk = tuple(roots) or scan_root_fallback()

    def speak_language() -> None:
        """Speak `language`, once no dialog is waiting for an answer.

        Preferences applies its own choice after it has closed. A profile's
        import can finish while another dialog is open, and one that waits for
        an answer is not worded again: it and the window behind it change
        together when it closes (LWSM-1652).
        """
        if translations is None:
            return
        if QApplication.activeModalWidget() is not None:
            QTimer.singleShot(LANGUAGE_WAIT_MS, window, speak_language)
            return
        _speak(translations, language)

    def folders(paths: Iterable[Path]) -> str:
        return _list_join([_isolated(quoted(str(path))) for path in paths])

    def apply_preferences(
        values: Mapping[str, object] | None,
        roots: Sequence[Path] | None,
        *,
        also: Sequence[Callable[[], None]] = (),
    ) -> str:
        """Apply, then save, with one message, or "" when every save worked.

        Preferences' OK and a profile's import both come here (LWSM-1558), so
        the two cannot apply or save differently. `values` holds only the
        settings to change, keyed as `settings.json` keys them, or None for
        none; `roots` is the whole new folder list, or None to leave it.
        `also` is a further write whose failure belongs in the same message:
        Preferences' start-at-login entry, which a profile never carries.
        """
        nonlocal roots_on_disk
        changes = dict(values or {})
        # Typed values, read as `Settings` holds them.
        chosen = replace(Settings(), **changes)

        def set_log_cap() -> None:
            supervisor.max_log_bytes = chosen.log_max_mib * 1024 * 1024

        def set_update_check() -> None:
            # Read at the next start; nothing to apply now.
            nonlocal update_check
            update_check = chosen.update_check

        def set_language() -> None:
            nonlocal language
            language = chosen.language
            speak_language()

        # One entry per setting, in the order they apply. The language first, so
        # that what the others say is in it. The theme and text
        # size save through the one `save_field` below, not on their own. A key
        # with no entry is refused, not saved unapplied, where it would take
        # effect only at the next start (review 2026-12-07 F9).
        appliers: dict[str, Callable[[], object]] = {
            "language": set_language,
            "theme": lambda: window.set_theme(chosen.theme, save=False),
            "text_scale": lambda: window.set_text_scale(
                chosen.text_scale, remember=False
            ),
            "poll_interval_ms": lambda: controller.set_poll_interval_ms(
                chosen.poll_interval_ms
            ),
            "log_max_mib": set_log_cap,
            "single_key_shortcuts": lambda: window.set_single_key_shortcuts(
                chosen.single_key_shortcuts
            ),
            "error_markers": lambda: window.set_error_markers(chosen.error_markers),
            "update_check": set_update_check,
        }
        unhandled = sorted(changes.keys() - appliers.keys())
        if unhandled:
            raise ValueError(f"no way to apply {', '.join(unhandled)}")
        # Applied BEFORE the save, and applied even if the save then fails. A
        # setting the user can watch working is worth more than one that only
        # reached a file they cannot see, and the failure is reported either
        # way. Both take effect on the next tick: the timer honours a new
        # interval while running, and `rotate_if_needed` re-reads the cap.
        for key, apply in appliers.items():
            if key in changes:
                apply()
        # Saved as applied, which is not always as asked: the window shows a
        # theme id it has no palette for as the default, and cannot scale text
        # on a desktop with no usable font size. Saving the asked-for value
        # there wrote a choice nobody could see (review 2026-12-07 F1, F2).
        notes: list[str] = []
        if "theme" in changes and window.theme_id() != chosen.theme:
            notes.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup",
                        "The theme %1 is not in this version, so the default is used.",
                    ).replace("%1", _isolated(quoted(chosen.theme)))
                )
            )
            changes["theme"] = window.theme_id()
        if "text_scale" in changes and window.text_scale() != chosen.text_scale:
            notes.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup", "The text size cannot be changed on this desktop."
                    )
                )
            )
            del changes["text_scale"]
        if roots is not None:
            # The file is hand-editable, and may have been edited since.
            merged = with_hand_edit(roots, roots_on_disk)
            roots = merged.roots
            if merged.on_disk is not None:
                roots_on_disk = merged.on_disk
            if merged.added:
                notes.append(
                    Worded(
                        lambda: QCoreApplication.translate(
                            "Startup",
                            "Kept in the folder list, where they were added by "
                            "hand: %1.",
                        ).replace("%1", folders(merged.added))
                    )
                )
            if merged.removed:
                notes.append(
                    Worded(
                        lambda: QCoreApplication.translate(
                            "Startup",
                            "Left out of the folder list, where they were removed by "
                            "hand: %1.",
                        ).replace("%1", folders(merged.removed))
                    )
                )
            # `or scan_root_fallback()`, because an empty list is not "scan
            # nowhere" anywhere else: `default_scan_roots` resolves an empty
            # file to the fallback, so applying `()` literally here made this
            # session disagree with the next one (LWSM-1213).
            window.set_scan_roots(roots or scan_root_fallback())

        # Two files, two attempts, ONE message. Sharing the `try` meant a
        # refusal of the first skipped the second entirely — and `save_field`
        # refuses routinely, since any malformed `settings.json` makes the
        # re-read report the document refused (LWSM-1163). The roots were then
        # applied in memory, never written, and gone next launch, while the
        # message spoke only of settings (LWSM-1212).
        #
        # The single message is kept deliberately: the user's question is the
        # same either way — was this remembered? — and which file refused is in
        # the text, since `ConfigFileError` carries the path.
        #
        # A file written but not made durable is not a failure: both writers
        # have a type for it, caught first, as `MainWindow._save_setting` does
        # (review-code 2026-10-08 L08-L3; L07-M1's mechanism).
        writes: list[Callable[[], None]] = []
        if changes:
            writes.append(lambda: write_settings(changes))
        if roots is not None:
            writes.append(lambda: write_scan_roots(roots))
        writes.extend(also)
        failures: list[str] = []
        not_durable: list[str] = []
        for write in writes:
            try:
                write()
            except (SettingsNotDurable, ConfigFileNotDurable) as exc:
                not_durable.append(why(exc))
            except (ConfigFileError, OSError, RuntimeError) as exc:
                failures.append(why(exc))
                applog.get_logger(__name__).warning(
                    "a preference was not saved: %s", why(exc)
                )
        parts = [*notes]
        if failures:
            parts.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup", "Settings could not be saved: %1"
                    ).replace("%1", _isolated(_shown(joined(failures))))
                )
            )
        if not_durable:
            parts.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup", "Settings saved, but may not survive a crash: %1"
                    ).replace("%1", _isolated(_shown(joined(not_durable))))
                )
            )
        return together(*parts)

    def apply_profile_extras(
        extras: ProfileExtras,
        use_preferences: bool,
        on_disk: Mapping[str, tuple[str, bool]],
    ) -> str:
        """What an import does with a profile's preferences and folders,
        once its projects are in (LWSM-1558 § 4.5); the text for the status
        line. The preferences only on a yes; new folders always, added after
        the current ones, by `on_disk`, what the import's worker found of them.
        Nothing is trusted, started or rescanned."""
        values = extras.preferences if use_preferences else None
        if values is not None and appimage is None:
            # Preferences offers the update switch to an AppImage only
            # (LWSM-1548), and an import applies what Preferences would.
            values = {
                key: value for key, value in values.items() if key != "update_check"
            }
        # The profile's own theme, before the preferences that name it: until
        # it is kept, its id names nothing (LWSM-1630 § 4.13).
        theme_note = ""
        if values is not None and extras.theme is not None:
            try:
                theme_note = window.add_theme(extras.theme)
            except ConfigFileError as exc:
                log.warning("the profile's theme could not be stored: %s", exc)
                reason = why(exc)
                theme_note = Worded(
                    lambda: QCoreApplication.translate(
                        "Startup",
                        "Its theme could not be stored, so yours was not changed: %1",
                    ).replace("%1", _isolated(_shown(reason)))
                )
                values = {key: value for key, value in values.items() if key != "theme"}
        merged = merged_scan_roots(
            window.scan_roots(), extras.scan_roots or (), on_disk
        )
        failed = apply_preferences(values, merged.roots if merged.added else None)
        parts: list[str] = []
        if extras.preferences is not None:
            parts.append(
                Worded(
                    lambda: (
                        QCoreApplication.translate("Startup", "Preferences loaded.")
                        if values is not None
                        else QCoreApplication.translate(
                            "Startup", "Preferences not changed."
                        )
                    )
                )
            )
        if theme_note:
            parts.append(theme_note)
        if merged.added:
            parts.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup", "Scan folders added: %1."
                    ).replace("%1", _isolated(QLocale().toString(len(merged.added))))
                )
            )
        if merged.skipped:
            parts.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup", "Not added, missing here or unusable: %1."
                    ).replace("%1", folders(merged.skipped))
                )
            )
        if merged.unanswered:
            parts.append(
                Worded(
                    lambda: QCoreApplication.translate(
                        "Startup", "Not added, did not answer in time: %1."
                    ).replace("%1", folders(merged.unanswered))
                )
            )
        if merged.over_limit:
            parts.append(
                Worded(
                    lambda: _filled(
                        QCoreApplication.translate(
                            "Startup",
                            "Not added, past the limit of %1 scan folders: %2.",
                            None,
                            MAX_PROFILE_SCAN_ROOTS,
                        ),
                        QLocale().toString(MAX_PROFILE_SCAN_ROOTS),
                        folders(merged.over_limit),
                    )
                )
            )
        return together(*parts, failed)

    def profile_extras() -> tuple[tuple[str, str], ...]:
        """The preferences and folders an export writes, from the live values
        Preferences is seeded from, not a re-read of `settings.json`: a save
        refused by one bad field leaves the applied values in memory only."""
        live = Settings(
            # The stored id, so `follow-system` stays itself.
            theme=window.theme_id(),
            text_scale=window.text_scale(),
            poll_interval_ms=controller.poll_interval_ms,
            log_max_mib=supervisor.max_log_bytes // (1024 * 1024),
            single_key_shortcuts=window.single_key_shortcuts(),
            error_markers=window.error_markers(),
            update_check=update_check,
            language=language,
        )
        return extras_payload(live, window.scan_roots(), window.own_theme())

    def change_login_entry(wanted: bool | None) -> None:
        """Write or remove the entry, only when the switch changed it."""
        if login_entry is None or appimage is None or wanted is None:
            return
        if wanted == autostart.is_enabled(login_entry):
            return
        if wanted:
            autostart.enable(
                login_entry, appimage, "Local Web Server Manager", DESKTOP_FILE_NAME
            )
        else:
            autostart.disable(login_entry)

    def starts_at_login() -> bool:
        return login_entry is not None and autostart.is_enabled(login_entry)

    probe = PortProbe()
    # Confirmations persist (LWSM-1046), so ADR-0003's gate asks once per
    # launcher rather than once a session. With no home directory there is no
    # file: memory only, which asks every session — the safe direction.
    try:
        trust = TrustStore(default_trust_path())
    except RegistryError as exc:
        log.warning("no trust file: %s", exc)
        trust = TrustStore()
    notices.extend(trust.reasons)
    # One probe for both jobs: the poll classifies from it, and the supervisor's
    # pre-flight check asks the same socket table rather than opening a second
    # view of it that could disagree.
    # Servers an earlier session started are taken back before the first poll,
    # so they read `running` rather than `running (foreign)` (LWSM-1428).
    try:
        started = StartedStore(default_started_path())
    except OSError as exc:
        log.warning("no started record: %s", exc)
        started = StartedStore()
    supervisor = Supervisor(probe=probe, trust=trust, started=started)
    supervisor.adopt()
    controller = ProjectController(records, probe, supervisor)
    # What the last session left running and is no longer: offered after the
    # first poll (LWSM-1035).
    controller.offer_restore(entry.project for entry in supervisor.not_adopted)
    window = MainWindow(
        controller,
        # `theme_for_id`, not `THEMES[...]`: settings.json is hand-editable and
        # a theme can be removed by an upgrade, so an id naming nothing must
        # fall back rather than raise. `settings.py` deliberately does not
        # check membership — a core module may not import the theme layer.
        theme_for_id(stored.theme, own_themes),
        notices,
        # The load is carried through so the writer's read-only gate can read
        # it: a session whose registry refused a row must not have that row
        # deleted by a rescan (LWSM-1007 § 4.3).
        load=load,
        # No path, no file and no rescan. `ProjectsFile.path` is typed `Path`
        # and the dataclass checks nothing, so the branch where
        # `default_projects_path()` raised would build one holding `None` —
        # and every writer the window offers ends at `save(path)` (LWSM-1210).
        # A control that cannot work is not offered, which is the same answer
        # this file already gives for the log and the theme.
        projects_file=(None if projects_path is None else ProjectsFile(projects_path)),
        rescan=(None if projects_path is None else RescanContext(roots=roots_on_disk)),
        save_theme=save_theme,
        # The stored id as well as the palette it names, because `follow-system`
        # names a rule instead and no palette expresses it (LWSM-1244). The
        # window resolves it — only it can, since Qt reports the desktop's
        # colour scheme after the `QApplication` is up.
        theme_id=stored.theme,
        theme_store=theme_store,
        text_scale=stored.text_scale,
        save_text_scale=save_text_scale,
        open_settings=open_settings,
        save_scan_roots=write_scan_roots,
        profile_extras=profile_extras,
        apply_profile_extras=apply_profile_extras,
        position=pair_or_none(stored.x, stored.y),
        size=pair_or_none(stored.width, stored.height),
        maximized=stored.maximized,
        save_geometry=save_geometry,
        single_key_shortcuts=stored.single_key_shortcuts,
        error_markers=stored.error_markers,
        tray_notice_shown=stored.tray_notice_shown,
        save_tray_notice_shown=lambda shown: save_field(tray_notice_shown=shown),
        login_switch=(
            None
            if login_entry is None
            else LoginSwitch(
                is_on=starts_at_login, turn_on=lambda: change_login_entry(True)
            )
        ),
        updates=(
            None
            if appimage is None
            else UpdateContext(
                appimage=appimage,
                installed=parse_version(__version__),
                check_on_start=stored.update_check,
                # `load` refused any skip that does not parse.
                skipped=(
                    parse_version(stored.update_skip) if stored.update_skip else None
                ),
                save_skip=lambda version: save_field(update_skip=version),
                window_size=pair_or_none(
                    stored.update_window_width, stored.update_window_height
                ),
                save_window_size=lambda size: save_field(
                    update_window_width=size[0], update_window_height=size[1]
                ),
            )
        ),
    )
    # The stored choices, applied once at startup. `Supervisor` and
    # `ProjectController` default to the same values `settings.py` does, so a
    # first run with no file is already correct and this only moves anything
    # when the user has chosen something.
    controller.set_poll_interval_ms(stored.poll_interval_ms)
    supervisor.max_log_bytes = stored.log_max_mib * 1024 * 1024
    # A first run is not an error: `start_first_run` says what is happening
    # instead (LWSM-1008). A missing file with nowhere to save still is one.
    if error is not None and not window.is_first_run():
        window.show_load_error(error)
    # Still polls with zero records: INV-5's zero-record case depends on it.
    controller.start_polling()
    return window, controller


def _theme_notices(store: ThemeStore | None, chosen_id: str) -> list[str]:
    """What to say at start about the user's own themes: the chosen one
    first, when it cannot be used, then every file that was not. Each is a
    `Message`, because the caller logs it as well as showing it."""
    from PySide6.QtCore import QT_TRANSLATE_NOOP

    from lwsm.configfile import display_text
    from lwsm.message import Message, counted
    from lwsm.theme import DEFAULT_THEME, FOLLOW_SYSTEM, THEMES
    from lwsm.themefile import IMPORTED_ID_PREFIX, MAX_STORED_THEMES

    found: list[str] = []
    refused = (
        {entry.file_name: entry.reason for entry in store.refused} if store else {}
    )
    known = chosen_id in THEMES or chosen_id == FOLLOW_SYSTEM
    if not known and not (store and chosen_id in store.themes):
        # Its own file's reason goes here rather than in a second notice.
        file_name = f"{chosen_id}.json"
        unread = (
            {entry.file_name: entry.reason for entry in store.not_read} if store else {}
        )
        reason = refused.pop(file_name, unread.get(file_name, ""))
        instead = Message(
            QT_TRANSLATE_NOOP(
                "Core", "The theme you chose could not be used, so %1 is shown."
            ),
            THEMES[DEFAULT_THEME].label,
        )
        # An id of the app's own is a theme an upgrade removed: no file to import.
        next_step = (
            Message(
                QT_TRANSLATE_NOOP(
                    "Core", "Choose another under Settings > Theme, or import it again."
                )
            )
            if chosen_id.startswith(IMPORTED_ID_PREFIX)
            else Message(
                QT_TRANSLATE_NOOP("Core", "Choose another under Settings > Theme.")
            )
        )
        found.append(
            Message(QT_TRANSLATE_NOOP("Core", "%1 %2 %3"), instead, reason, next_step)
            if reason
            else Message(QT_TRANSLATE_NOOP("Core", "%1 %2"), instead, next_step)
        )
    for file_name, reason in refused.items():
        found.append(
            Message(
                QT_TRANSLATE_NOOP("Core", "The theme file “%1” is not used: %2"),
                display_text(file_name),
                reason,
            )
        )
    if store and store.unread is not None:
        found.append(store.unread)
    if store and store.not_read:
        found.append(
            Message(
                counted(
                    "Core",
                    "There are %1 theme files, and the app reads only %2. Remove some "
                    "under Settings > Theme > Remove a theme, then start the app "
                    "again.",
                    None,
                    MAX_STORED_THEMES + len(store.not_read),
                ),
                MAX_STORED_THEMES + len(store.not_read),
                MAX_STORED_THEMES,
            )
        )
    return found


DESKTOP_FILE_NAME = "io.github.milnet01.LocalWebServerManager"
"""The installed `.desktop` entry, without the extension (LWSM-1142).

Not cosmetic. On Wayland the compositor matches a window to a launcher by
`app_id`, and Qt derives that from `argv[0]` unless it is told otherwise — so
without this the pinned entry and the running window are two different things
in the task manager, which is the one job a pin has.
"""


def start_first_run(
    window: MainWindow,
    choose_directory: Callable[[MainWindow], str | None] | None = None,
) -> None:
    """With no project list yet, scan straight away (LWSM-1008).

    The window then shows what was found and saves nothing until the user
    confirms. When none of the scan folders exists — `~/projects` on a machine
    that keeps its work elsewhere — the user is asked for one first, rather
    than shown an empty list (`design.md § Detection rules`); the folder is
    remembered in the scan-roots file, as Preferences would remember it. Folders
    that file already names are kept: they may be on a drive not mounted now.

    Called from the event loop, not from `build_window`: the window is on
    screen first, and a test building a window never reaches a real chooser.
    """
    from PySide6.QtCore import QCoreApplication

    from lwsm.configfile import ConfigFileError, ConfigFileNotDurable
    from lwsm.message import Worded, shown, together, why
    from lwsm.message import isolated as _isolated
    from lwsm.scanroots import named_scan_roots

    if not window.is_first_run():
        return
    looking = Worded(
        lambda: QCoreApplication.translate("Startup", "Looking for projects...")
    )
    note = ""
    if not any(_is_dir(root) for root in window.scan_roots()):
        choose = (
            _choose_first_scan_root if choose_directory is None else choose_directory
        )
        chosen = choose(window)
        if not chosen:
            window.set_status_message(
                lambda: QCoreApplication.translate(
                    "Startup",
                    "No folder chosen. Choose one in Preferences, then press Rescan.",
                )
            )
            return
        # The built-in folder is not one the user named, so the pick replaces it.
        kept = window.scan_roots() if named_scan_roots() else ()
        window.set_scan_roots(tuple(dict.fromkeys((*kept, Path(chosen)))))
        try:
            window.save_scan_roots()
        except ConfigFileNotDurable as exc:
            # Written; only a crash before the disk catches up could lose it
            # (L08-L3's mechanism, here in the log alone).
            applog.get_logger(__name__).warning(
                "the chosen folder was remembered but may not survive a crash: %s",
                exc,
            )
        except (ConfigFileError, OSError, RuntimeError) as exc:
            # Scanned anyway: the choice holds for this session. The banner
            # says why the next start will ask again, as Preferences does for
            # the same save (`design.md § Error handling`; review-code
            # 2026-11-04 L11-M3).
            applog.get_logger(__name__).warning(
                "the chosen folder could not be remembered: %s", exc
            )
            reason = why(exc)
            note = Worded(
                lambda: QCoreApplication.translate(
                    "Startup",
                    "The chosen folder could not be remembered, so the next start "
                    "will ask for it again: %1",
                ).replace("%1", _isolated(shown(reason)))
            )
    window.set_status_message(together(note, looking))
    window.start_rescan(note)


def _is_dir(root: Path) -> bool:
    from lwsm import boundedpath

    # `Path.is_dir` re-raises EACCES and ENAMETOOLONG on 3.13; an unusable
    # folder is simply not one to scan. No answer in time, from a dead mount, is
    # no reason to ask for another folder: the window gives up on the scan and says so.
    try:
        return boundedpath.ask(str(root), root.is_dir)
    except TimeoutError:
        return True
    except OSError:
        return False


def _choose_first_scan_root(window: MainWindow) -> str | None:
    """The real folder chooser, used whenever nothing was injected."""
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QFileDialog

    chosen = QFileDialog.getExistingDirectory(
        window,
        QCoreApplication.translate(
            "Startup", "Choose the folder that holds your projects"
        ),
        str(Path.home()),
    )
    return chosen or None


def _ask_restore_dialog(saved_at: datetime) -> bool:
    """Ask whether to restore the project list's backup (LWSM-1039).

    Shown before the window exists, so it has no parent. No is the default
    button: answering it changes nothing on disk.
    """
    from PySide6.QtCore import QCoreApplication
    from PySide6.QtWidgets import QMessageBox

    from lwsm.message import isolated as _isolated

    when = saved_at.astimezone().strftime("%Y-%m-%d %H:%M")
    answer = QMessageBox.question(
        None,
        QCoreApplication.translate("Startup", "Restore the project list?"),
        QCoreApplication.translate(
            "Startup",
            "Your project list could not be read. A backup saved on %1 is "
            "available. Restore it? The file that could not be read will be "
            "kept beside it.",
        ).replace("%1", _isolated(when)),
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        QMessageBox.StandardButton.No,
    )
    return answer == QMessageBox.StandardButton.Yes


def _speak(translations: Translations, choice: str | None) -> None:
    """Have every window speak `choice`, and lay it out the way it is read.

    The direction is set here because Qt takes it from its own translation, and
    it has none for some right-to-left languages.
    """
    from PySide6.QtCore import QLocale
    from PySide6.QtGui import QGuiApplication

    code = translations.apply(choice)
    QGuiApplication.setLayoutDirection(QLocale(code).textDirection())


def _identify(app: QApplication) -> None:
    """Name the application to the desktop, before any window exists.

    Separate from `build_window` because it is about the process rather than
    the window, and separate from module scope because it needs the
    `QApplication` that `main` may have found already built (a test session
    has one). Every call is idempotent.

    The icon is the installed theme's, by the name the `.desktop` entry uses.
    Where the theme lacks it, as for an AppImage nobody integrated, it is the
    copy of the same file the build put beside the app (`bundled_icon`): the
    tray shows this icon, and a tray icon with none is not there (LWSM-1017).
    """
    from PySide6.QtGui import QIcon

    from lwsm.controls import keep_marks_off_clipboard

    keep_marks_off_clipboard()
    app.setApplicationName("Local Web Server Manager")
    app.setApplicationVersion(__version__)
    app.setDesktopFileName(DESKTOP_FILE_NAME)
    fallback = bundled_icon(
        getattr(sys, "frozen", False), Path(sys.executable), Path(__file__)
    )
    app.setWindowIcon(
        QIcon.fromTheme(
            DESKTOP_FILE_NAME, QIcon(str(fallback)) if fallback else QIcon()
        )
    )


def bundled_icon(frozen: bool, executable: Path, module: Path) -> Path | None:
    """The app's own copy of its icon, or None where there is none.

    A frozen build runs from `usr/lib/lwsm/` inside the AppImage, whose build
    copies the icon to `usr/share/icons/hicolor/scalable/apps/`
    (`scripts/_appimage-build.sh`). A checkout has it in `packaging/`.
    """
    name = f"{DESKTOP_FILE_NAME}.svg"
    if frozen:
        candidate = (
            executable.resolve().parents[2] / "share/icons/hicolor/scalable/apps" / name
        )
    else:
        candidate = module.resolve().parents[2] / "packaging" / name
    return candidate if candidate.is_file() else None


# The socket the running copy listens on, in the per-user runtime directory
# ($XDG_RUNTIME_DIR): mode 0700, on tmpfs, and emptied at logout. A crash can
# still leave the file behind, which is why `claim_single_instance` treats a
# socket nobody answers on as stale rather than as a running copy.
INSTANCE_SOCKET_NAME = "localwebservermanager.sock"

# How long a second launch waits for the first to answer. A local socket either
# accepts at once or has no listener, so this bounds a wedged first copy rather
# than a slow one.
INSTANCE_CONNECT_MS = 1000

# The environment variable a launcher sets to an xdg-activation token, the
# compositor's permission for the launched app to take focus (LWSM-1521).
# KWin's launcher and `.desktop` activation set it; a terminal does not.
ACTIVATION_VARIABLE = "XDG_ACTIVATION_TOKEN"

# The most a second copy may send. Tokens are short, and anything this user
# runs can connect, so what is read is bounded before it is judged.
MAX_ACTIVATION_TOKEN_BYTES = 256

# What a `--hidden` second launch sends instead of a token: "a copy runs, so
# I exit; leave your window where it is" (LWSM-1595). Its NUL fails
# `activation_token`, so a copy older than this still wakes, as it always did.
QUIET_REQUEST = b"\x00quiet\n"

# How long a start with no tray keeps asking for one, and how often. At login
# the app can start before the desktop's tray has registered (LWSM-1595); a
# `--hidden` start keeps its window hidden for that long, then shows it.
TRAY_WAIT_MS = 10_000
TRAY_POLL_MS = 500


@dataclass(frozen=True)
class InstanceClaim:
    """What `claim_single_instance` found.

    `primary` False means another copy answered and was asked to come to the
    front, so this one should exit. `server` is the listening socket to keep
    alive and close at shutdown; it is None when this copy runs WITHOUT a guard,
    and `problem` then says why — the app still starts, because refusing to run
    over a socket we cannot create would trade a rare hazard for a certain one.
    """

    primary: bool
    server: QLocalServer | None = None
    problem: str | None = None


def instance_socket_path() -> str:
    """Where the running copy listens.

    `QStandardPaths`' runtime location is `$XDG_RUNTIME_DIR` when it is set
    and usable, and a private fallback directory Qt creates when it is not.
    """
    from PySide6.QtCore import QStandardPaths

    runtime = QStandardPaths.writableLocation(
        QStandardPaths.StandardLocation.RuntimeLocation
    )
    return str(Path(runtime) / INSTANCE_SOCKET_NAME)


@contextmanager
def _claim_lock(path: str) -> Iterator[None]:
    """Serialise stale-socket recovery between copies launched together.

    An advisory lock beside the socket, in the same private directory. It
    remembers nothing — it is held for the few milliseconds of a recovery and
    released with the file descriptor — so it is not ADR-0004's lock file. An
    unopenable lock file degrades to the unlocked recovery rather than refusing
    to start.
    """
    import fcntl

    try:
        handle = open(f"{path}.lock", "a", encoding="utf-8")
    except OSError:
        yield
        return
    with handle:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX)
        except OSError:
            # `ENOLCK` on a filesystem with no locks (NFS): the same
            # degradation as an unopenable lock file (LWSM-1533).
            pass
        yield


def activation_token(data: bytes) -> str | None:
    """The token a second copy sent, or None when it sent nothing usable.

    Printable ASCII with no space, and no more than the bound: what reaches
    `ACTIVATION_VARIABLE` must not carry a newline or a control
    character into this process's environment, which every server and
    browser it starts would inherit if the variable were left set.
    """
    text = data.rstrip(b"\n")
    if not text or len(text) > MAX_ACTIVATION_TOKEN_BYTES:
        return None
    if any(byte < 0x21 or byte > 0x7E for byte in text):
        return None
    return text.decode("ascii")


def _wake(probe: QLocalSocket, token: str | None, *, quiet: bool = False) -> None:
    """Ask the running copy to come forward, handing it our token if we have one.

    `quiet` asks it to stay where it is instead (`QUIET_REQUEST`).
    """
    if quiet:
        probe.write(QUIET_REQUEST)
        probe.waitForBytesWritten(INSTANCE_CONNECT_MS)
    elif token is not None:
        # Strict: "replace" turned a non-ASCII character into `?`, which
        # `activation_token` then accepted as a token nobody issued. No
        # token goes instead, and the running copy is still woken.
        try:
            data = token.encode("ascii")
        except UnicodeEncodeError:
            data = b""
        if activation_token(data) is not None:
            probe.write(data + b"\n")
            probe.waitForBytesWritten(INSTANCE_CONNECT_MS)
    probe.disconnectFromServer()


def _wake_whoever_answers(path: str, token: str | None, *, quiet: bool = False) -> bool:
    """Connect to `path`; if a copy answers, wake it (`_wake`) and return True.

    False means nobody is listening there, which is what a crashed copy's
    leftover socket file looks like.
    """
    from PySide6.QtNetwork import QLocalSocket

    probe = QLocalSocket()
    probe.connectToServer(path)
    if not probe.waitForConnected(INSTANCE_CONNECT_MS):
        return False
    _wake(probe, token, quiet=quiet)
    return True


def claim_single_instance(
    path: str,
    on_activated: Callable[[str | None], None],
    token: str | None = None,
    *,
    quiet: bool = False,
) -> InstanceClaim:
    """Become the one running copy, or wake the one that already is (LWSM-1065).

    The user's decision (2026-09-28): only one copy runs, and opening the app a
    second time brings the existing window to the front. That also settles the
    shared `app.log`, which `RotatingFileHandler` cannot rotate safely from two
    processes.

    **Listen first, connect second.** Connecting first and listening on a miss
    lets two copies launched together both miss and both listen. Listening
    first leaves exactly one winner; the loser gets `AddressInUseError`, and
    only then asks whether anyone is actually there. A socket file with no
    listener behind it was left by a copy that crashed, and is removed.

    Not the lock file ADR-0004 rules out: that decision is about remembering
    which SERVERS are running, and this remembers nothing — the listening
    socket is the running copy, and it cannot outlive the process it belongs
    to while anyone could mistake it for one.

    Any connection counts as a request to come to the front. What it sends
    before closing is the second copy's xdg-activation token (`token` here),
    which `on_activated` receives checked by `activation_token`, or None: under
    Wayland the compositor lets a window take focus only with one (LWSM-1521).
    The one exception is `QUIET_REQUEST`, which a `quiet` claim sends and
    which wakes nothing (LWSM-1595). The runtime directory is the user's own
    and 0700, so only this user can make one. **No socket options**: with any
    set, Qt binds in a scratch directory and RENAMES the socket into place,
    which silently replaces a live copy's socket instead of failing with
    `AddressInUseError` — measured 2026-09-28, where it let a second copy run.
    """
    from PySide6.QtCore import QTimer
    from PySide6.QtNetwork import QAbstractSocket, QLocalServer

    if not Path(path).is_absolute():
        # Qt answers "" for the runtime location when it cannot create its
        # private fallback, and a relative name makes `QLocalServer` listen in
        # the shared temporary directory, where another user could claim it
        # first and stop every launch (L6-L2). Run unguarded instead.
        return InstanceClaim(
            primary=True,
            problem="no private runtime directory, so a second copy is not prevented",
        )
    server = QLocalServer()
    if not server.listen(path):
        if server.serverError() != QAbstractSocket.SocketError.AddressInUseError:
            return InstanceClaim(primary=True, problem=server.errorString())
        if _wake_whoever_answers(path, token, quiet=quiet):
            return InstanceClaim(primary=False)
        # Nobody answered, so the file is a crashed copy's leftover. Removed
        # under a lock and only after asking again: two copies launched
        # together after a crash both miss above, and without this the second
        # removed the first one's fresh socket and both ran (L6-L3).
        with _claim_lock(path):
            if _wake_whoever_answers(path, token, quiet=quiet):
                return InstanceClaim(primary=False)
            QLocalServer.removeServer(path)
            if not server.listen(path):
                # A copy launched fresh between the removal and this listen
                # found no file, so it never reached the lock and took the path
                # (review-code 2026-10-08 L08-L1). Ask once more who is there.
                in_use = QAbstractSocket.SocketError.AddressInUseError
                if server.serverError() == in_use and _wake_whoever_answers(
                    path, token, quiet=quiet
                ):
                    return InstanceClaim(primary=False)
                return InstanceClaim(primary=True, problem=server.errorString())

    def answer() -> None:
        while server.hasPendingConnections():
            _hear(server.nextPendingConnection())

    def _hear(connection: QLocalSocket) -> None:
        """Read what the caller sends until it closes, then act on it once.

        Bounded in size, and in time: a caller that never closes is cut off
        after `INSTANCE_CONNECT_MS`, and the wake still happens, without a
        token, as it did before tokens were sent.
        """
        received = bytearray()
        answered: list[bool] = []

        def take() -> None:
            room = MAX_ACTIVATION_TOKEN_BYTES + 1 - len(received)
            if room > 0:
                received.extend(connection.read(room).data())
            connection.readAll()  # past the bound: dropped, not kept

        def done() -> None:
            if answered:
                return
            answered.append(True)
            take()
            # Its own `disconnected` comes back here, and is ignored above.
            connection.abort()
            connection.deleteLater()
            if bytes(received) != QUIET_REQUEST:
                on_activated(activation_token(bytes(received)))

        connection.readyRead.connect(take)
        connection.disconnected.connect(done)
        # Whichever comes first: the caller closing, or the time running out.
        QTimer.singleShot(INSTANCE_CONNECT_MS, connection, done)

    server.newConnection.connect(answer)
    return InstanceClaim(primary=True, server=server)


def _bring_to_front(window: MainWindow, token: str | None = None) -> None:
    """Show the running copy's window to a user who just tried to open another.

    Under Wayland a client may not take focus unasked: KWin turns an
    activation without an xdg-activation token into a taskbar attention hint.
    With the second copy's `token`, Qt's xdg-shell plugin (the pinned 6.12
    reads `XDG_ACTIVATION_TOKEN` when a window asks to be activated) hands it
    to the compositor. The variable is removed afterwards, so no server or
    browser this process starts inherits a spent token (LWSM-1521).

    Only the minimised bit is cleared. `showNormal()` cleared maximised with it,
    so a second launch un-maximised the window and the next close saved that
    (review-code 2026-10-08 L08-L2).

    A window hidden in the tray is shown first (LWSM-1017).
    """
    from PySide6.QtCore import Qt

    if not window.isVisible():
        window.show()
    if window.isMinimized():
        window.setWindowState(
            (window.windowState() & ~Qt.WindowState.WindowMinimized)
            | Qt.WindowState.WindowActive
        )
    window.raise_()
    if token is not None:
        os.environ[ACTIVATION_VARIABLE] = token
    try:
        window.activateWindow()
    finally:
        os.environ.pop(ACTIVATION_VARIABLE, None)


def main(argv: list[str] | None = None) -> int:
    """Configure logging, then open the window — unless a copy already runs."""
    parser = argparse.ArgumentParser(
        prog="lwsm",
        description=(
            "Find, start, stop and watch the local web servers your projects run."
        ),
    )
    parser.add_argument("--version", action="version", version=f"lwsm {__version__}")
    parser.add_argument(
        "--hidden",
        action="store_true",
        help="start in the tray with the window hidden, as at login",
    )
    # Parses sys.argv[1:] when argv is None. This replaces a `"--version" in
    # args` membership test, which had no --help and silently accepted every
    # option it did not recognise — a typo'd flag looked honoured and returned 0.
    args = parser.parse_args(argv)

    # Imported here, not at module scope, so `--version` and `--help` — which
    # argparse handles above — need no Qt widgets and so no display (INV-14).
    from PySide6.QtWidgets import QApplication

    # Qt permits one QApplication per process, and a test session already has
    # one, so reuse it rather than raising. Checked by type, because
    # `instance()` is typed as the `QCoreApplication` base (LWSM-1066).
    from lwsm.controls import Application

    existing = QApplication.instance()
    app = existing if isinstance(existing, QApplication) else Application([])
    # Before the scrub below removes them (LWSM-1548 INV-1). A program started
    # from inside another AppImage inherits that one's, which `install_kind` sees.
    from lwsm.update import install_kind

    launched_from = os.environ.get("APPIMAGE")
    kind = install_kind(
        getattr(sys, "frozen", False),
        launched_from,
        os.environ.get("APPDIR"),
        sys.executable,
    )
    appimage = launched_from if kind == "appimage" else None
    _forget_bundle_environment(app)
    # Before the first pool thread exists: a collection on one can freeze the
    # app for good (LWSM-1580).
    from lwsm.maincollect import MainThreadCollector

    MainThreadCollector(app)

    # Before logging is configured, so a second copy never opens `app.log` at
    # all: two `RotatingFileHandler`s on one file can discard a generation of
    # it, which is half of why only one copy runs (LWSM-1065).
    shown: list[MainWindow] = []
    # A second launch heard before the window exists: `build_window` can sit in
    # the restore dialog's nested loop with the socket already claimed. Kept
    # and acted on once the window is shown (LWSM-1533).
    early: list[str | None] = []

    def activated(received: str | None) -> None:
        if shown:
            _bring_to_front(shown[0], received)
        else:
            early.append(received)

    token = os.environ.get(ACTIVATION_VARIABLE)
    # `--hidden` asks a running copy to stay as it is: the login entry meeting
    # a copy already started must not raise its window (LWSM-1595).
    claim = claim_single_instance(
        instance_socket_path(),
        activated,
        token,
        quiet=args.hidden,
    )
    if not claim.primary:
        from lwsm.placement import on_wayland

        if args.hidden:
            print("Local Web Server Manager is already running.")
        elif token is None and on_wayland():
            # A terminal launch has no token, and without one the compositor
            # only marks the window for attention, so "showing" would be false.
            print(
                "Local Web Server Manager is already running. Its window cannot "
                "be brought forward from here; switch to it from the taskbar."
            )
        else:
            print("Local Web Server Manager is already running; showing its window.")
        return 0

    try:
        log_path = applog.configure_logging()
    except OSError as exc:
        # A log we cannot write is worth a warning, not a crash. The 2026-08-06
        # hardening deliberately refuses several hostile filesystem states, so
        # without this branch each of them would kill the app on startup.
        applog.configure_stderr_logging()
        applog.get_logger(__name__).warning(
            "no application log (%s) — continuing without one", exc
        )
        log_path = None
    else:
        applog.get_logger(__name__).info("lwsm %s started", __version__)

    # Printed before the window so a user who cannot see the window still
    # learns where to look.
    # Imported here, like every other import in `main`, so `--version` and
    # `--help` load as little of the package as they can (INV-14).
    from lwsm.configfile import quoted

    # `quoted`, because this reaches a terminal (LWSM-1271). The path is
    # derived from the environment, so a newline in it could forge a second
    # line of output, and `quoted` is already the project's answer for a value
    # from outside reaching a human.
    #
    # **Covered by no test, and that is a property of where it sits.** This line
    # is in `main()`, past the `build_window` seam and before the blocking
    # `app.exec()`, so an in-process test cannot reach it — which is DS01 /
    # LWSM-1056, `main()` being a shipped entry point with no test. Asserting it
    # via `quoted` directly would test `quoted`, which is already tested, and
    # would say nothing about this call site. Recorded rather than faked.
    print(
        f"Logging to {quoted(str(log_path))}" if log_path else "Not logging to a file."
    )

    if claim.problem is not None:
        applog.get_logger(__name__).warning(
            "no single-instance guard (%s) — a second copy could start",
            claim.problem,
        )
    else:
        # Before this session's first verb, and only while no other copy can
        # be part-way through a start: a drop-in found now was left by a
        # crash (LWSM-1593). Without the guard, another copy's could be live.
        from lwsm.service import sweep_drop_ins

        sweep_drop_ins()
        if appimage is not None:
            # And an update file a killed install left (LWSM-1615): only this
            # copy could be installing, and it has not started.
            from lwsm.update import sweep_leftovers

            sweep_leftovers(appimage)

    _identify(app)
    # No argument: resolving the default path is itself fallible, so it happens
    # inside build_window's RegistryError catch rather than out here (LWSM-1116).
    from lwsm.language import Translations

    window, controller = build_window(appimage=appimage, translations=Translations())
    shown.append(window)
    window.quit_requested.connect(app.quit)
    window.set_bring_forward(lambda: _bring_to_front(window))
    from lwsm.tray import Tray, install_tray

    trays: list[Tray] = []

    def try_tray() -> bool:
        """Install the tray if the desktop has one now, and say whether it did."""
        tray = install_tray(
            window,
            controller,
            app.windowIcon(),
            lambda: _bring_to_front(window),
            window.request_quit,
            window.stop_all,
            window.can_stop_all,
        )
        if tray is None:
            return False
        trays.append(tray)  # held for `main`'s lifetime, as the local once was
        # Closing hides the window now, so the last window closing is no
        # longer the end of the app; `quit_requested` is.
        app.setQuitOnLastWindowClosed(False)
        window.set_hides_to_tray(True)
        window.first_hidden_to_tray.connect(tray.say_still_running)
        controller.login_start_missed.connect(tray.say_login_missed)
        controller.stopped_on_its_own.connect(tray.say_stopped)
        # A tray that registered after the first poll missed the signal.
        if controller.login_missed:
            tray.say_login_missed(controller.login_missed)
        return True

    has_tray = try_tray()
    # LWSM-1585. Not on a first run, whose scan and question need the window,
    # nor when the project list could not be read: only the window says so.
    # With no tray yet, held hidden while `look_for_tray` waits for one, then
    # shown: a hidden window with no tray could not be reached (LWSM-1595).
    start_hidden = (
        args.hidden and not window.is_first_run() and not window.shows_load_error()
    )
    if start_hidden:
        window.start_in_tray()
        # A login launch starts what the user ticked (LWSM-1027). In time: the
        # first poll's answer waits for the event loop, which `exec` starts.
        controller.request_login_starts()
    # Queued, so the window is on screen before the first-run scan and its
    # dialog (LWSM-1008). A timer object rather than `singleShot`, so it can be
    # stopped below: one still pending when `main` returns must not fire later.
    from PySide6.QtCore import QTimer

    from lwsm import placement

    first_run = QTimer()
    first_run.setSingleShot(True)
    first_run.timeout.connect(lambda: start_first_run(window))
    # At login the app can start before the tray host registers, and asking
    # once left it trayless all session (LWSM-1595). Stopped below like
    # `first_run`.
    tray_poll = QTimer()
    tray_poll.setInterval(TRAY_POLL_MS)
    tray_asks_left = [TRAY_WAIT_MS // TRAY_POLL_MS]

    def look_for_tray() -> None:
        tray_asks_left[0] -= 1
        if try_tray():
            tray_poll.stop()
        elif tray_asks_left[0] <= 0:
            tray_poll.stop()
            if not window.isVisible():
                window.show()

    tray_poll.timeout.connect(look_for_tray)
    try:
        if not has_tray:
            tray_poll.start()
        if not start_hidden:
            window.show()
        # Qt reads the launch token inside the first show() and never unsets it
        # (measured 2026-11-30), so without this every server and browser this
        # copy starts inherits a spent token (LWSM-1577 row 01.2).
        os.environ.pop(ACTIVATION_VARIABLE, None)
        if early:
            # The latest token: an earlier one is spent or stale by now.
            _bring_to_front(window, early[-1])
        first_run.start(0)
        return app.exec()
    finally:
        first_run.stop()
        tray_poll.stop()
        # In a `finally`, so an exception out of show() or exec() cannot leave a
        # pool thread outliving its controller — the race INV-16 exists to
        # prevent.
        #
        # Guarded INDIVIDUALLY, because three statements in one `finally` buy
        # one statement's worth of cleanup: a raising `stop()` skipped the
        # other two, and the rescan pool then fell to `~QThreadPool`'s
        # unbounded join — the LWSM-1100/1139 hazard this block exists to
        # prevent, reached by the failure that makes it matter most
        # (LWSM-1211).
        #
        # `Exception`, not `BaseException`: a KeyboardInterrupt here is the
        # user asking a second time, and honouring it is right. Every failure
        # is logged with its traceback, so a step that could not run is never
        # indistinguishable from one that did.
        shutdown_steps = (
            # Stops the timer and begins every queued Stop, without waiting.
            ("stop the poll loop", controller.begin_quit),
            # The rescan worker is a second pool with the same hazard, so it
            # gets the same bounded wait rather than being left to
            # `~QThreadPool`, which joins with no timeout at all. Before the
            # socket goes, so a rescan has its bounded wait to finish before a
            # relaunch can start.
            ("wait for the rescan pool", window.shutdown),
            # Before the socket goes: from then on a relaunch may write
            # `started.json`, and a stop finishing here must not overwrite it.
            ("stop writing the started record", controller.freeze_started_record),
            # Closing removes the socket file, so the next launch finds no
            # leftover and needs no stale-socket recovery. Before the two steps
            # that wait for stops in flight, because a relaunch in that time did
            # nothing (LWSM-1447). The user accepted the overlap, 2026-11-05.
            ("release the single-instance socket", _release(claim)),
            # Bounded: each pool still at work is given up after its time.
            ("wait for the poll's work and the stops", controller.stop),
            # Placed seconds ago, its cleanup is still on a timer (LWSM-1654).
            ("unload the placement scripts", placement.drop_pending_scripts),
            # ADR-0003: the servers themselves are LEFT RUNNING, deliberately —
            # this releases our descriptors and threads and signals nothing.
            ("close the supervisor", controller.close_supervisor),
        )
        for description, step in shutdown_steps:
            try:
                step()
            except Exception:
                applog.get_logger(__name__).exception(
                    "could not %s while shutting down", description
                )


def _release(claim: InstanceClaim) -> Callable[[], None]:
    """The shutdown step closing the instance socket, or a no-op without one."""
    server = claim.server
    return server.close if server is not None else lambda: None


def _restore_launch_library_path() -> None:
    """Give the programs this app starts the library path it was launched with.

    Only in a frozen build, which is the AppImage (LWSM-1021). PyInstaller's
    bootloader points `LD_LIBRARY_PATH` at the bundle and keeps the launch
    value in `LD_LIBRARY_PATH_ORIG`. The browser, `xdg-open`, `systemctl`,
    `journalctl` and `dbus-send` inherit the whole environment, so they would
    otherwise load the bundle's libraries instead of the system's. Servers get
    no library path at all: `supervisor.build_child_env` passes only its
    allowlist (ADR-0003). The running app keeps its own: the loader reads the
    variable once, at process start, so changing it here reaches children only.
    """
    if not getattr(sys, "frozen", False):
        return
    original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
    if original:
        os.environ["LD_LIBRARY_PATH"] = original
    else:
        os.environ.pop("LD_LIBRARY_PATH", None)


def _keep_absolute_path_entries() -> None:
    """Drop the relative entries from the app's own PATH, before anything runs.

    The app runs `systemctl`, `journalctl`, `dbus-send` and the browser by
    bare name, looked up through this PATH. A relative entry names the folder
    the app was started from, which can be a project: `cd ~/projects/foo &&
    lwsm` then let a Rescan run a `systemctl` the project planted (LWSM-1609).
    An unset PATH stays unset: the lookup then uses the system default.
    """
    from lwsm.supervisor import absolute_path_entries

    if "PATH" in os.environ:
        os.environ["PATH"] = absolute_path_entries(os.environ["PATH"])


# Set by the AppImage runtime to describe this app. A child that reads them
# takes itself for this AppImage.
_APPIMAGE_VARIABLES = ("APPDIR", "APPIMAGE", "ARGV0", "OWD")
# Set by PySide6's PyInstaller runtime hook to the bundle's own Qt.
_BUNDLE_QT_VARIABLES = ("QT_PLUGIN_PATH", "QML2_IMPORT_PATH")


def _forget_bundle_environment(app: QApplication) -> None:
    """Keep the bundle's own variables out of every program this app starts.

    Only in a frozen build (LWSM-1021). A Qt child such as `kde-open`, which
    `xdg-open` runs on Plasma, would load the bundle's Qt plugins through
    `QT_PLUGIN_PATH` against its own Qt; the AppImage and `_PYI_*` variables
    describe this process, not the child. Measured 2026-11-10: a `systemctl`
    the app started inherited all of them.

    Called once `app` exists, because the app needs `QT_PLUGIN_PATH` to find its
    own plugins. Pinning the library paths Qt computed from it means a plugin
    loaded later, an image format say, still finds the bundle's copy. A Qt
    variable is removed only while it points into the bundle, so a value the
    user set survives.
    """
    if not getattr(sys, "frozen", False):
        return
    app.setLibraryPaths(app.libraryPaths())
    bundle = getattr(sys, "_MEIPASS", "")
    for name in _BUNDLE_QT_VARIABLES:
        if bundle and os.environ.get(name, "").startswith(bundle):
            del os.environ[name]
    for name in [
        *_APPIMAGE_VARIABLES,
        *(n for n in os.environ if n.startswith("_PYI_")),
    ]:
        os.environ.pop(name, None)


def _log_uncaught(
    before: Callable[..., object],
    kind: type[BaseException],
    exc: BaseException,
    trace: TracebackType | None,
) -> None:
    """A `sys.excepthook`: PySide6 hands it what a slot raised, which went to stderr
    alone, where nobody who started the app from a menu can see it. Then `before`."""
    applog.get_logger(__name__).error(
        "an exception was not caught", exc_info=(kind, exc, trace)
    )
    before(kind, exc, trace)


def run() -> int:
    """The shipped `lwsm` command: `main`, then a process exit that is bounded.

    Deliberately separate from `main`. `stop()` bounds only its own wait — a
    pool it gave up on is destroyed at interpreter shutdown, where
    `~QThreadPool` waits for the stuck probe with no timeout, so the app quit
    when the probe said so rather than when the user did (LWSM-1100).

    Ending the process cannot live inside `main`, because tests call `main()`
    in-process: with the exit there, one abandoned probe earlier in the session
    ended the pytest run at 40 % — with exit code 0 and a report that looked
    green, which is the failure this project keeps finding and is not about to
    ship on purpose.
    """
    from lwsm.controller import exit_without_waiting_for_abandoned_pools

    _restore_launch_library_path()
    _keep_absolute_path_entries()
    before = sys.excepthook
    sys.excepthook = partial(_log_uncaught, before)
    try:
        code = main()
    except SystemExit as exc:
        # argparse ends `--version`, `--help` and a mistyped option this way.
        # Not a crash, so no traceback (L6-M1); the bound still applies.
        status = exc.code
        exit_without_waiting_for_abandoned_pools(
            status if isinstance(status, int) else int(status is not None)
        )
        raise
    except BaseException:
        # The bound applies to an exception too (known-issue-008, LWSM-1323):
        # without it, `main()`'s own `finally` had already abandoned the pool,
        # and the propagating exception reached interpreter shutdown and waited
        # there — measured at 30 s. Logged first, because a bounded exit ends
        # the process before the interpreter would print it; with nothing
        # abandoned the bound returns and the exception propagates as usual.
        applog.get_logger(__name__).exception("the app ended on an exception")
        exit_without_waiting_for_abandoned_pools(1)
        raise
    finally:
        # Logged above already where it ends the app.
        sys.excepthook = before
    exit_without_waiting_for_abandoned_pools(code)
    return code


if __name__ == "__main__":
    raise SystemExit(run())
