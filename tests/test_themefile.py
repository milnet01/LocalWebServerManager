"""LWSM-1630 — reading, checking and keeping the user's own themes.

Core: no QtWidgets here, as the module it tests (`coding-overrides.md` § O1).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from lwsm import configfile, settings, themefile
from lwsm.configfile import ConfigFileError, ConfigFileNotDurable
from lwsm.themefile import (
    MAX_STORED_THEMES,
    TOKENS,
    RefusedFile,
    ThemeRefused,
    ThemeStore,
    parse_theme,
    read_theme,
    theme_payload,
    write_theme,
)
from theme_samples import fog, harbour, recoloured, theme_of, write_json

REPLACED = "\N{REPLACEMENT CHARACTER}"
REVERSER = "\N{RIGHT-TO-LEFT OVERRIDE}"


def refusal(document: object) -> tuple[str, ...]:
    with pytest.raises(ThemeRefused) as caught:
        parse_theme(document)
    return caught.value.reasons


# --- reading one file ---------------------------------------------------------


def test_a_theme_file_round_trips(tmp_path: Path) -> None:
    theme, notes = parse_theme(harbour())
    path = tmp_path / "harbour.json"

    write_theme(path, theme)

    assert notes == ()
    assert read_theme(path) == (theme, ())
    assert json.loads(path.read_text(encoding="utf-8")) == harbour()
    # In the order the guide shows, so a person can find a colour.
    assert list(theme_payload(theme)) == list(harbour())
    assert list(theme.colours) == list(TOKENS)
    assert path.stat().st_mode & 0o777 == 0o600


@pytest.mark.parametrize(
    "value",
    [
        "red",
        "#fff",
        "#1122334",
        "#12345g",
        "#112233;}",
        "#112233\n",
        "#" + "\N{FULLWIDTH DIGIT ONE}" * 6,
        "rgb(1,2,3)",
        112233,
        None,
    ],
    ids=ascii,
)
def test_only_a_six_digit_hex_colour_is_read(value: object) -> None:
    """INV-1. Dies on a pattern ending in `$`, which takes the trailing newline."""
    reasons = refusal(recoloured(accent=value))

    assert len(reasons) == 1, reasons
    assert "“accent”" in reasons[0]


def test_a_colour_is_kept_in_lower_case() -> None:
    assert theme_of(recoloured(accent="#D4AF37")).colours["accent"] == "#d4af37"


def nested(depth: int) -> str:
    return "[" * depth + "]" * depth


def test_no_file_escapes_as_anything_but_a_refusal(tmp_path: Path) -> None:
    """INV-2. Dies on `FileNotFoundError` let through; the pipe has no writer, so
    a blocking open would hang."""
    os.mkfifo(tmp_path / "pipe.json")
    big = tmp_path / "big.json"
    big.write_bytes(b" " * (configfile.MAX_FILE_BYTES + 1))
    contents = {
        "latin.json": b'{"name": "caf\xe9"}',
        "deep.json": nested(200_000).encode(),
        "nan.json": b'{"colours": NaN}',
        "huge.json": b'{"schema_version": ' + b"9" * 5000 + b"}",
        "list.json": b"[]",
        "empty.json": b"",
        "comma.json": b'{\n  "name": "a",\n}',
    }
    for name, raw in contents.items():
        (tmp_path / name).write_bytes(raw)
    expected = {
        "pipe.json": "not a regular file",
        "": "The file cannot be read",  # the folder itself
        "absent.json": "No such file",
        "a\0b.json": "The file cannot be read",
        "big.json": "too large",
        "latin.json": "not saved as UTF-8",
        "deep.json": "something no theme file needs",
        "nan.json": "something no theme file needs",
        "huge.json": "something no theme file needs",
        "list.json": "not a theme file",
        "empty.json": "typing mistake near line 1",
        "comma.json": "typing mistake near line 2",
    }

    for name, fragment in expected.items():
        with pytest.raises(ThemeRefused) as caught:
            read_theme(tmp_path / name)
        assert len(caught.value.reasons) == 1, name
        assert fragment in caught.value.reasons[0], (name, caught.value.reasons)


def test_a_repeated_key_refuses_the_file(tmp_path: Path) -> None:
    """INV-2, at both levels: either value could be the one meant."""
    text = json.dumps(harbour())
    text = text.replace('"accent": ', '"accent": "#000000", "accent": ')
    text = text.replace('"name": ', '"name": "Other", "name": ')
    path = tmp_path / "twice.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ThemeRefused) as caught:
        read_theme(path)

    assert sorted(caught.value.reasons) == [
        "“accent” is given twice.",
        "“name” is given twice.",
    ]


def test_a_deeply_nested_colour_is_refused_not_quoted() -> None:
    """INV-2. Dies on quoting any value: `repr` of this one raises."""
    value: object = []
    for _ in range(200_000):
        value = [value]
    with pytest.raises(RecursionError):
        repr(value)

    reasons = refusal(recoloured(accent=value))

    assert len(reasons) == 1
    assert "“accent”" in reasons[0]


@pytest.mark.parametrize(
    ("changes", "fragment"),
    [
        ({"schema_version": True}, "“schema_version” must be the number 1"),
        ({"schema_version": "1"}, "“schema_version” must be the number 1"),
        ({"schema_version": 0}, "“schema_version” must be the number 1"),
        ({"schema_version": 1.0}, "“schema_version” must be the number 1"),
        ({"schema_version": 2}, "made for a newer version of this app"),
        ({"is_dark": 1}, "“is_dark” must be true or false"),
        ({"is_dark": "true"}, "“is_dark” must be true or false"),
        ({"name": 7}, "“name” must be text"),
        ({"name": "  \t "}, "letter or digit"),
        ({"name": "!?"}, "letter or digit"),
        ({"name": "a" * 41}, "longer than 40"),
        ({"colours": ["#112233"]}, "not a theme file"),
        ({"colours": None}, "not a theme file"),
    ],
    ids=repr,
)
def test_each_key_is_type_checked(changes: dict, fragment: str) -> None:
    """INV-2's type cases, and § 4.5's reasons."""
    reasons = refusal(harbour(**changes))

    assert len(reasons) == 1, reasons
    assert fragment in reasons[0]


@pytest.mark.parametrize("key", ["schema_version", "name", "is_dark"])
def test_a_missing_key_is_named(key: str) -> None:
    document = harbour()
    del document[key]

    assert refusal(document) == (f"“{key}” is missing.",)


def test_every_problem_is_reported_at_once_and_the_list_is_bounded() -> None:
    """One per line in the dialog, so a file is fixed in one go."""
    document = recoloured(accent="gold", text=7)
    del document["colours"]["window"]
    del document["name"]

    reasons = refusal(document)

    assert len(reasons) == 4
    for named in ("“name”", "“window”", "“accent” is 'gold'", "“text” is not text"):
        assert any(named in reason for reason in reasons), named


def test_a_bounded_list_says_how_much_it_left_out() -> None:
    _theme, notes = parse_theme(harbour(**{f"extra{n}": n for n in range(50)}))

    assert len(notes) == themefile.MAX_REASONS + 1
    assert notes[-1] == "And 30 more were ignored."


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("  Deep   sea ", "Deep sea"),
        ("Cafe\N{COMBINING ACUTE ACCENT}", "Café"),  # NFC
        ("a\nb", f"a{REPLACED}b"),
        (f"a{chr(0xD800)}b", f"a{REPLACED}b"),
        (f"evil{REVERSER}txt", f"evil{REPLACED}txt"),
        ("海港", "海港"),
    ],
    ids=ascii,
)
def test_a_name_is_cleaned(raw: str, shown: str) -> None:
    theme = theme_of(harbour(name=raw))

    assert theme.name == shown
    # Cleaning a cleaned name changes nothing, or a saved theme would be
    # refused at the next start as renamed.
    assert theme_of(harbour(name=shown)) == theme


def test_the_id_is_the_name_in_any_case_and_fits_the_settings_file() -> None:
    ids = {theme_of(harbour(name=n)).theme_id for n in ("Harbour", "HARBOUR")}

    assert len(ids) == 1
    for name in ("Harbour", "海港", "x" * 40):
        theme_id = theme_of(harbour(name=name)).theme_id
        assert re.fullmatch(r"user-[0-9a-f]{16}", theme_id)
        assert settings.THEME_ID_CHARSET.match(theme_id)
        assert len(theme_id) <= settings.MAX_THEME_ID_CHARS


def test_an_unknown_key_is_ignored_and_named() -> None:
    """INV-5. Dies on checking an unknown colour's value."""
    document = recoloured(glow={"deep": ["x"]})
    document |= {"high_contrast": True, "author": {"name": "A"}}

    theme, notes = parse_theme(document)

    assert theme == theme_of(harbour())
    assert len(notes) == 3
    for key in ("“high_contrast”", "“author”", "“glow”"):
        assert any(key in note for note in notes), key


def test_an_unknown_keys_own_text_is_cleaned_and_cut() -> None:
    _theme, notes = parse_theme(harbour(**{f"a\nb{REVERSER}" + "x" * 5000: 1}))

    assert "\n" not in notes[0] and REVERSER not in notes[0]
    assert len(notes[0]) < 200


def test_a_colour_a_later_version_adds_takes_its_fallback(monkeypatch) -> None:
    """INV-4: a file made for this version keeps working in every later one."""
    monkeypatch.setattr(themefile, "TOKENS", (*TOKENS, "glow"))

    assert refusal(harbour()) == ("The colour “glow” is missing.",)

    monkeypatch.setattr(themefile, "FALLBACKS", {"glow": "accent"})
    theme, notes = parse_theme(harbour())

    assert theme.colours["glow"] == harbour()["colours"]["accent"]
    assert len(notes) == 1
    assert "“glow”" in notes[0] and "“accent”" in notes[0]


# --- the folder ---------------------------------------------------------------


def filled_store(folder: Path) -> ThemeStore:
    store = ThemeStore(folder)
    for number in range(MAX_STORED_THEMES):
        store.save(theme_of(harbour(name=f"Theme {number}")))
    return store


def test_a_saved_theme_is_there_at_the_next_start(tmp_path: Path) -> None:
    folder = tmp_path / "config" / "themes"
    store = ThemeStore(folder)
    assert store.themes == {}
    assert not folder.exists(), "reading made the folder"

    theme = theme_of(harbour())
    store.save(theme)

    assert store.themes == {theme.theme_id: theme}
    again = ThemeStore(folder)
    assert again.themes == {theme.theme_id: theme}
    assert (again.refused, again.not_read) == ((), 0)
    assert [p.name for p in folder.iterdir()] == [f"{theme.theme_id}.json"]


def test_the_store_is_full_at_its_limit_but_a_stored_theme_is_replaced(
    tmp_path: Path,
) -> None:
    """INV-11. Dies on checking the limit before asking whether the theme is
    already there."""
    store = filled_store(tmp_path)

    with pytest.raises(ConfigFileError, match="already 20"):
        store.save(theme_of(harbour(name="One more")))
    changed = theme_of(harbour(name="Theme 0", is_dark=False))
    store.save(changed)

    assert len(store.themes) == MAX_STORED_THEMES
    assert ThemeStore(tmp_path).themes[changed.theme_id] == changed


def test_files_past_the_limit_are_counted_not_read(tmp_path: Path) -> None:
    filled_store(tmp_path)
    for name in ("zz1.json", "zz2.json"):
        write_json(tmp_path / name, harbour())
    (tmp_path / "notes.txt").write_text("not a theme", encoding="utf-8")

    store = ThemeStore(tmp_path)

    assert len(store.themes) == MAX_STORED_THEMES
    assert store.not_read == 2
    assert store.refused == ()


def test_a_theme_is_used_only_under_its_own_file_name(tmp_path: Path) -> None:
    """INV-11: two files holding one name would be one theme."""
    write_json(tmp_path / "copied.json", harbour())
    (tmp_path / "broken.json").write_text("{", encoding="utf-8")

    store = ThemeStore(tmp_path)

    assert store.themes == {}
    assert [entry.file_name for entry in store.refused] == [
        "broken.json",
        "copied.json",
    ]
    assert "typing mistake" in store.refused[0].reason
    assert "use Import a theme" in store.refused[1].reason

    store.remove("broken.json")
    assert store.refused == (RefusedFile("copied.json", store.refused[0].reason),)
    assert not (tmp_path / "broken.json").exists()


def test_a_symlinks_target_is_never_written_or_removed(tmp_path: Path) -> None:
    """INV-11."""
    theme = theme_of(harbour())
    target = write_json(tmp_path / "elsewhere" / "mine.json", harbour())
    before = target.read_bytes()
    folder = tmp_path / "themes"
    folder.mkdir()
    link = folder / f"{theme.theme_id}.json"
    link.symlink_to(target)
    store = ThemeStore(folder)

    with pytest.raises(ConfigFileError, match="symlink"):
        store.save(theme_of(harbour(is_dark=False)))
    assert store.themes == {theme.theme_id: theme}
    assert target.read_bytes() == before

    store.remove(link.name)
    assert not link.is_symlink()
    assert target.read_bytes() == before
    assert store.themes == {}


def test_a_theme_written_but_not_made_durable_is_kept(
    tmp_path: Path, monkeypatch
) -> None:
    """INV-11's last clause: the file is there, so the theme is too."""

    def written(path: Path, data: bytes, **_kwargs) -> None:
        path.write_bytes(data)
        raise ConfigFileNotDurable("the disk may not have it yet")

    monkeypatch.setattr(themefile, "write_atomically", written)
    store = ThemeStore(tmp_path)
    theme = theme_of(harbour())

    with pytest.raises(ConfigFileNotDurable):
        store.save(theme)

    assert store.themes == {theme.theme_id: theme}


def test_a_removal_that_fails_keeps_the_theme(tmp_path: Path, monkeypatch) -> None:
    store = ThemeStore(tmp_path)
    theme = theme_of(harbour())
    store.save(theme)

    def refuse(_path) -> None:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patched:
        patched.setattr(os, "unlink", refuse)
        with pytest.raises(ConfigFileError, match="Permission denied"):
            store.remove(f"{theme.theme_id}.json")
    assert store.themes == {theme.theme_id: theme}


def test_a_file_already_gone_counts_as_removed(tmp_path: Path) -> None:
    store = ThemeStore(tmp_path)
    theme = theme_of(harbour())
    store.save(theme)
    (tmp_path / f"{theme.theme_id}.json").unlink()

    store.remove(f"{theme.theme_id}.json")

    assert store.themes == {}


def test_removing_never_leaves_the_folder(tmp_path: Path) -> None:
    outside = write_json(tmp_path / "keep.json", harbour())
    store = ThemeStore(tmp_path / "themes")

    for name in ("../keep.json", str(outside)):
        with pytest.raises(ConfigFileError):
            store.remove(name)
    assert outside.exists()


def test_a_folder_that_cannot_be_read_does_not_stop_the_app(tmp_path: Path) -> None:
    """The store is made before the window exists."""
    blocker = tmp_path / "themes"
    blocker.write_text("a file, not a folder", encoding="utf-8")

    store = ThemeStore(blocker)

    assert (store.themes, store.refused, store.not_read) == ({}, (), 0)
    with pytest.raises(ConfigFileError):
        store.save(theme_of(fog()))


def test_the_folder_sits_beside_the_project_list(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    assert themefile.default_themes_path() == (
        tmp_path / "localwebservermanager" / "themes"
    )
