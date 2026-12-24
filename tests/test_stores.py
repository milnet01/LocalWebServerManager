"""LWSM-1562 — the two small stores: `trust.json` and `started.json`.

What each store holds is also exercised through the supervisor in
`test_supervisor.py`; this file holds the bounds and the file-format rules.
"""

from __future__ import annotations

import json
import os
import threading
import time
from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import boundedpath, settings
from lwsm.message import shown
from lwsm.stores import StartedEntry, StartedStore, TrustNotWithdrawn, TrustStore

FINGERPRINT = "a" * 64
OTHER = "b" * 64


def _entry(**changes: object) -> dict[str, object]:
    base: dict[str, object] = {
        "project": "/srv/a",
        "name": "a",
        "pid": 4242,
        "create_time": 1.5,
        "port": 8000,
    }
    base.update(changes)
    return base


def _started_file(tmp_path: Path, *entries: dict[str, object]) -> Path:
    path = tmp_path / "started.json"
    path.write_text(
        json.dumps({"schema_version": 1, "started": list(entries)}), encoding="utf-8"
    )
    return path


# --- 04.1: reasons are bounded -----------------------------------------------


def test_many_bad_trust_entries_leave_a_bounded_list_of_reasons(
    tmp_path: Path,
) -> None:
    """One reason per bad entry was unbounded: a 1 MiB `trust.json` held on the
    order of 10^5 of them, and all reached the window."""
    bad = {f"relative-{n}": FINGERPRINT for n in range(500)}
    path = tmp_path / "trust.json"
    path.write_text(
        json.dumps({"schema_version": 1, "confirmed": bad}), encoding="utf-8"
    )

    store = TrustStore(path)

    assert len(store.reasons) <= settings.MAX_REASONS + 1, (
        f"{len(store.reasons)} reasons held"
    )
    assert "480" in store.reasons[-1], f"no count of the dropped: {store.reasons[-1]!r}"


def test_repeated_failed_saves_add_one_reason(tmp_path: Path) -> None:
    """A directory that cannot be written failed every `confirm`, and each
    failure appended another reason for the whole session."""
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so nothing can be created beneath it")
    store = TrustStore(blocker / "trust.json")

    for n in range(5):
        store.confirm(tmp_path / f"p{n}", FINGERPRINT)

    unsaved = [r for r in store.reasons if r.startswith("not saved")]
    assert len(unsaved) == 1, f"reasons: {store.reasons!r}"


def test_withdrawing_trust_for_a_project_on_a_dead_mount_does_not_hang(
    tmp_path: Path, monkeypatch
) -> None:
    """LWSM-1589 (review row 14.2). `revoke` resolved the project's path, and
    the window calls it on the GUI thread, so a project on a hard-mounted share
    whose server is down froze the window. What is kept under the path as given
    is withdrawn. Whether that is the real path is not known, so it is not
    called a success.

    Dies on resolving the path inline."""
    kept = tmp_path / "trust.json"
    store = TrustStore(kept)
    project = Path("/mnt/dead/site")
    store.confirm(project, FINGERPRINT)
    store.confirm_command(project, OTHER)
    assert kept.read_text(encoding="utf-8").count(str(project)) == 2
    release = threading.Event()
    real = os.path.realpath

    def blocking(path, *args, **kwargs):
        if os.fspath(path).startswith("/mnt/dead"):
            release.wait(timeout=10)
        return real(path, *args, **kwargs)

    monkeypatch.setattr(os.path, "realpath", blocking)
    monkeypatch.setattr(boundedpath, "RESOLVE_SECONDS", 0.1)
    started = time.monotonic()
    try:
        with pytest.raises(TrustNotWithdrawn):
            store.revoke(project)
        assert time.monotonic() - started < 2
    finally:
        release.set()
    # The file itself: a store asked now cannot resolve the path either, and
    # answers no whatever the file holds.
    assert str(project) not in kept.read_text(encoding="utf-8")


def test_a_withdrawal_that_finds_nothing_to_withdraw_says_so(
    tmp_path: Path, monkeypatch
) -> None:
    """A yes is kept under the project's real path. Where the project is stored
    under a link and does not answer, that path is not known, so the yes stands
    and the user must not be told that it is gone."""
    project = tmp_path / "real"
    project.mkdir()
    (tmp_path / "link").symlink_to(project)
    store = TrustStore(tmp_path / "trust.json")
    store.confirm(tmp_path / "link", FINGERPRINT)
    monkeypatch.setattr(boundedpath, "resolve", lambda _path: None)

    with pytest.raises(TrustNotWithdrawn):
        store.revoke(tmp_path / "link")


def test_a_command_s_yes_that_was_not_saved_gives_the_reason(tmp_path: Path) -> None:
    """§ 6 of LWSM-1029: as `confirm` does for a launcher."""
    (tmp_path / "blocker").write_text("a file")
    store = TrustStore(tmp_path / "blocker" / "trust.json")

    assert store.confirm_command(Path("/srv/a"), FINGERPRINT)
    assert TrustStore().confirm_command(Path("/srv/a"), FINGERPRINT) is None


def test_a_yes_that_was_not_saved_is_saved_when_asked_again(tmp_path: Path) -> None:
    """LWSM-1698. A login start is a new copy of the app, which reads the file."""
    blocker = tmp_path / "blocker"
    blocker.write_text("a file, so nothing can be created beneath it")
    path = blocker / "trust.json"
    store = TrustStore(path)
    project = tmp_path / "a"
    assert store.confirm(project, FINGERPRINT) is not None
    assert store.is_confirmed(project, FINGERPRINT)

    assert store.save_again(tmp_path / "b") is None, "that one owes nothing"
    assert store.save_again(project) is not None

    blocker.unlink()
    assert store.save_again(project) is None
    assert TrustStore(path).is_confirmed(project, FINGERPRINT)

    # Saved now, so asking again writes nothing.
    path.unlink()
    assert store.save_again(project) is None
    assert not path.exists()


# --- 04.4: a non-finite number never reaches the file -------------------------


def test_a_non_finite_create_time_is_dropped_on_load(tmp_path: Path) -> None:
    """`1e999` decodes to `inf`; `_save` then wrote a bare `Infinity`, which the
    shared reader refuses, so the next launch dropped the whole file."""
    path = _started_file(
        tmp_path, _entry(create_time=-1), _entry(project="/srv/b", name="b")
    )
    # `json.dumps` would write `Infinity`; the file holds the literal `1e999`.
    path.write_text(
        path.read_text(encoding="utf-8").replace("-1,", "1e999,", 1), encoding="utf-8"
    )

    store = StartedStore(path)

    assert [e.name for e in store.entries()] == ["b"]


def test_a_non_finite_entry_is_never_written(tmp_path: Path) -> None:
    path = tmp_path / "started.json"
    store = StartedStore(path)

    store.add(StartedEntry(Path("/srv/a"), "a", 4242, float("inf"), 8000))

    assert not path.exists() or "Infinity" not in path.read_text(encoding="utf-8")


# --- 04.5: a port is a port --------------------------------------------------


def test_a_port_outside_the_range_drops_the_entry(tmp_path: Path) -> None:
    path = _started_file(
        tmp_path,
        _entry(port=-5),
        _entry(project="/srv/b", name="b", port=70000),
        _entry(project="/srv/c", name="c", port=8000),
    )

    assert [e.name for e in StartedStore(path).entries()] == ["c"]


def test_a_path_with_a_nul_drops_the_entry(tmp_path: Path) -> None:
    """LWSM-1672. The path is asked about at start-up, and that raised."""
    path = _started_file(
        tmp_path,
        _entry(project="/srv/a\0"),
        _entry(project="/srv/b", name="b", port=None, socket="/run/b\0"),
        _entry(project="/srv/c", name="c"),
    )

    assert [e.name for e in StartedStore(path).entries()] == ["c"]


# --- LWSM-1029 INV-10: confirmed commands, under _load's discipline -----------


def _trust_file(tmp_path: Path, commands: object, confirmed: object = None) -> Path:
    path = tmp_path / "trust.json"
    document: dict[str, object] = {
        "schema_version": 1,
        "confirmed": {"/srv/a": FINGERPRINT} if confirmed is None else confirmed,
    }
    if commands is not None:
        document["commands"] = commands
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_a_confirmed_command_is_read_back(tmp_path: Path) -> None:
    """INV-10 of LWSM-1029: written by one store, read by the next."""
    path = tmp_path / "trust.json"
    TrustStore(path).confirm_command(Path("/srv/a"), FINGERPRINT)

    reread = TrustStore(path)

    assert reread.is_command_confirmed(Path("/srv/a"), FINGERPRINT)
    assert not reread.is_command_confirmed(Path("/srv/a"), OTHER)
    assert not reread.is_command_confirmed(Path("/srv/b"), FINGERPRINT)


def test_malformed_command_entries_confirm_nothing(tmp_path: Path) -> None:
    """INV-10 of LWSM-1029: non-hex, short and non-string fingerprints, a
    relative path and a non-list value are each dropped with a reason."""
    path = _trust_file(
        tmp_path,
        {
            "/srv/a": ["z" * 64, "a" * 63, 7, OTHER],
            "relative": [FINGERPRINT],
            "/srv/c": FINGERPRINT,
        },
    )

    store = TrustStore(path)

    assert store.is_command_confirmed(Path("/srv/a"), OTHER)
    for bad in ("z" * 64, "a" * 63):
        assert not store.is_command_confirmed(Path("/srv/a"), bad)
    assert not store.is_command_confirmed(Path("/srv/c"), FINGERPRINT)
    assert store.reasons == [
        *["'/srv/a': not a command fingerprint; dropped"] * 3,
        "'relative': not an absolute path; commands dropped",
        "'/srv/c': commands are not a list; dropped",
    ]


def test_a_commands_value_that_is_not_an_object_keeps_the_launchers(
    tmp_path: Path,
) -> None:
    """INV-10: a bad `commands` key costs commands, never launchers."""
    store = TrustStore(_trust_file(tmp_path, ["not", "an", "object"]))

    assert store.is_confirmed(Path("/srv/a"), FINGERPRINT)
    assert store.reasons


def test_writing_commands_keeps_every_launcher_confirmation(tmp_path: Path) -> None:
    """INV-10 of LWSM-1029: a save by this build keeps `confirmed` unchanged."""
    confirmed = {"/srv/a": FINGERPRINT, "/srv/b": OTHER}
    path = _trust_file(tmp_path, None, confirmed)

    TrustStore(path).confirm_command(Path("/srv/c"), FINGERPRINT)

    assert json.loads(path.read_text(encoding="utf-8"))["confirmed"] == confirmed


def test_a_file_with_no_commands_key_still_loads(tmp_path: Path) -> None:
    """An older build's file: launchers kept, no reason given."""
    store = TrustStore(_trust_file(tmp_path, None))

    assert store.is_confirmed(Path("/srv/a"), FINGERPRINT)
    assert store.reasons == []


def test_at_most_64_commands_per_project_oldest_dropped(tmp_path: Path) -> None:
    """§ 4.7: the oldest fingerprint goes first."""
    store = TrustStore(tmp_path / "trust.json")
    prints = [f"{n:064x}" for n in range(65)]
    for fingerprint in prints:
        store.confirm_command(Path("/srv/a"), fingerprint)

    assert not store.is_command_confirmed(Path("/srv/a"), prints[0])
    written = json.loads((tmp_path / "trust.json").read_text(encoding="utf-8"))
    assert written["commands"] == {"/srv/a": prints[1:]}


def test_a_file_with_more_than_64_commands_keeps_the_newest(tmp_path: Path) -> None:
    """§ 4.7 again, for a file this store did not write."""
    prints = [f"{n:064x}" for n in range(65)]

    store = TrustStore(_trust_file(tmp_path, {"/srv/a": prints}))

    assert not store.is_command_confirmed(Path("/srv/a"), prints[0])
    assert all(store.is_command_confirmed(Path("/srv/a"), p) for p in prints[1:])


def test_forgetting_trust_clears_commands_too(tmp_path: Path) -> None:
    """§ 4.7: *Forget trust* clears both keys for the project."""
    store = TrustStore(_trust_file(tmp_path, {"/srv/a": [OTHER]}))

    store.revoke(Path("/srv/a"))

    assert not store.is_confirmed(Path("/srv/a"), FINGERPRINT)
    assert not store.is_command_confirmed(Path("/srv/a"), OTHER)
    assert not TrustStore(tmp_path / "trust.json").is_command_confirmed(
        Path("/srv/a"), OTHER
    )


# --- LWSM-1638: a number JSON can hold and a float cannot --------------------


@pytest.mark.parametrize("field", ["create_time", "since_boot"])
def test_a_number_past_a_float_s_range_drops_its_entry(
    tmp_path: Path, field: str
) -> None:
    """INV-4 of LWSM-1428: a malformed record raises nothing. This one raised
    `OverflowError`, and the app did not open until the file was removed."""
    damaged = _entry(**{"since_boot": 1.0, "boot_id": "b", field: 10**400})
    path = _started_file(tmp_path, damaged, _entry(project="/srv/b", name="b"))

    store = StartedStore(path)

    assert [entry.name for entry in store.entries()] == ["b"]


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_why_a_trust_file_is_not_used_is_translated(tmp_path: Path, qapp) -> None:
    path = tmp_path / "trust.json"
    path.write_text('{"schema_version": 9}', encoding="utf-8")

    [reason] = TrustStore(path).reasons

    assert reason == (f"'{path}': schema_version 9 is not 1; trusting nothing in it")
    with in_capitals():
        assert shown(reason) == (
            f"'{path}': SCHEMA_VERSION 9 IS NOT 1; TRUSTING NOTHING IN IT"
        )


@pytest.mark.gui
def test_why_a_yes_was_not_saved_is_translated(tmp_path: Path, qapp) -> None:
    path = tmp_path / "trust.json"
    path.mkdir()
    store = TrustStore()
    store._path = path

    failed = store.confirm(tmp_path, FINGERPRINT)

    said = f"'{path}': is not a regular file; refusing to replace it"
    assert failed == said
    assert store.reasons[-1] == (
        f"not saved, so this lasts until the app closes: {said}"
    )
    with in_capitals():
        assert shown(failed) == (
            f"'{path}': IS NOT A REGULAR FILE; REFUSING TO REPLACE IT"
        )
        assert shown(store.reasons[-1]) == (
            f"NOT SAVED, SO THIS LASTS UNTIL THE APP CLOSES: {shown(failed)}"
        )
