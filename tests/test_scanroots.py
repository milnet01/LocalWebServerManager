"""LWSM-1562 — the scan-roots file reader's unreadable-file path."""

from __future__ import annotations

from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import scanroots
from lwsm.configfile import ConfigFileError
from lwsm.message import shown, why


def test_an_unreadable_scan_roots_file_is_logged_and_the_fallback_used(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """LWSM-1178's policy stands: an unreadable file never costs the window and
    scans the fallback. It must not be silent, though: a later save refuses
    with an error the user could tie to nothing seen before (04.6)."""
    config = tmp_path / "scan-roots"
    config.write_bytes(b"\xff\xfe not utf-8 \xff")

    with caplog.at_level("WARNING", logger="lwsm.scanroots"):
        roots = scanroots.default_scan_roots(config)

    assert roots == scanroots.scan_root_fallback()
    warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
    assert len(warnings) == 1, f"warnings: {warnings!r}"
    assert "scan-roots" in warnings[0]


def test_a_missing_scan_roots_file_is_not_a_warning(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """No file is the first run, and nothing is wrong."""
    with caplog.at_level("WARNING", logger="lwsm.scanroots"):
        roots = scanroots.default_scan_roots(tmp_path / "scan-roots")

    assert roots == scanroots.scan_root_fallback()
    assert not caplog.records


def test_a_line_naming_a_user_with_a_nul_is_skipped(tmp_path: Path) -> None:
    """LWSM-1638. The user lookup raises `ValueError` there, not the
    `RuntimeError` of a user nobody has, and it stopped the app opening."""
    config = tmp_path / "scan-roots"
    config.write_bytes(b"~a\x00b/sites\n/srv/sites\n")

    assert scanroots.default_scan_roots(config) == (Path("/srv/sites"),)


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
@pytest.mark.parametrize(
    ("root", "said"),
    [
        ("sites", "a scan root must be an absolute path"),
        ("/a\0b", "a scan root cannot hold a NUL or text that is not UTF-8"),
        (
            "/a ",
            "a scan root cannot start or end with whitespace, or contain a line break",
        ),
    ],
)
def test_a_refused_folder_is_translated(
    tmp_path: Path, qapp, root: str, said: str
) -> None:
    with pytest.raises(ConfigFileError) as caught:
        scanroots.save_scan_roots([Path(root)], tmp_path / "scan-roots")

    assert str(caught.value) == f"{Path(root)!r}: {said}"
    with in_capitals():
        assert shown(why(caught.value)) == f"{Path(root)!r}: {said.upper()}"


def test_a_line_that_is_not_a_full_path_is_said_in_the_log(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    """LWSM-1672. It was dropped unsaid, and the next save took it off the file."""
    config = tmp_path / "scan-roots"
    config.write_text("projects/web\n/srv/sites\n", encoding="utf-8")

    with caplog.at_level("WARNING", logger="lwsm.scanroots"):
        assert scanroots.default_scan_roots(config) == (Path("/srv/sites"),)

    assert "'projects/web'" in caplog.text
    assert "/srv/sites" not in caplog.text
