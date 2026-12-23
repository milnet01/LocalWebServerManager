"""LWSM-1630 — reading, checking and keeping the user's own themes.

Core: no QtWidgets here, as the module it tests (`coding-overrides.md` § O1).
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path

import pytest

from core_translator import in_capitals
from lwsm import configfile, settings, themefile
from lwsm.configfile import ConfigFileError, ConfigFileNotDurable
from lwsm.message import shown, why
from lwsm.themefile import (
    MAX_STORED_THEMES,
    TOKENS,
    RefusedFile,
    Replaced,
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
        "empty.json": "typing mistake near line 1, often",
        "comma.json": "typing mistake near line 2, or the line above it, often",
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
        ({"colours": ["#112233"]}, "“colours” must hold the colours"),
        ({"colours": None}, "“colours” must hold the colours"),
    ],
    ids=repr,
)
def test_each_key_is_type_checked(changes: dict, fragment: str) -> None:
    """INV-2's type cases, and § 4.5's reasons."""
    reasons = refusal(harbour(**changes))

    assert len(reasons) == 1, reasons
    assert fragment in reasons[0]


@pytest.mark.parametrize("key", ["schema_version", "name", "is_dark", "colours"])
def test_a_missing_key_is_named(key: str) -> None:
    document = harbour()
    del document[key]

    assert refusal(document) == (f"“{key}” is missing.",)


@pytest.mark.parametrize(
    "document",
    [{}, [], 7, {"schema_version": 1, "projects": []}, {"schema_version": 2}],
    ids=repr,
)
def test_a_file_that_was_never_a_theme_says_so_plainly(document: object) -> None:
    """Every file of this app holds `schema_version`, so that key alone does not
    make a list of missing theme keys useful."""
    assert refusal(document) == ("This is not a theme file.",)


def test_the_other_spelling_of_colours_is_named() -> None:
    """With the mistakes inside it, so the file is fixed in one go."""
    document = recoloured(accent="gold")
    document["colors"] = document.pop("colours")

    reasons = refusal(document)

    assert len(reasons) == 2
    assert reasons[0] == "“colors” must be spelled “colours” here."
    assert "“accent” is 'gold'" in reasons[1]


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
    assert notes[-1] == "And 30 more ignored."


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


def test_a_hostile_name_is_refused_before_it_is_joined(monkeypatch) -> None:
    """Joining accents is slow on a long run of them in some Python versions. A
    name of the longest length whose accents are not yet joined still fits."""
    joined: list[int] = []
    real = themefile.unicodedata.normalize

    def recording(form: str, text: str) -> str:
        joined.append(len(text))
        return real(form, text)

    monkeypatch.setattr(themefile.unicodedata, "normalize", recording)
    accent = "\N{COMBINING ACUTE ACCENT}"

    reasons = refusal(harbour(name="e" + accent * 100_000))
    assert "longer than 40" in reasons[0]
    assert joined == []

    # The longest join there is: four characters into one.
    four = real(
        "NFD", "\N{GREEK SMALL LETTER ALPHA WITH PSILI AND VARIA AND YPOGEGRAMMENI}"
    )
    assert len(four) == 4
    assert len(theme_of(harbour(name=four * 40)).name) == 40
    assert "longer than 40" in refusal(harbour(name=four * 41))[0]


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


def test_a_file_the_bin_refuses_cannot_forge_a_log_line(monkeypatch, caplog) -> None:
    """LWSM-1672 (13.2). Its name comes from the folder, and may hold a newline."""

    class FullBin:
        def __init__(self, _name: str) -> None: ...

        def moveToTrash(self) -> bool:
            return False

        def errorString(self) -> str:
            return "no room"

    monkeypatch.setattr(themefile, "QFile", FullBin)

    with pytest.raises(ConfigFileError):
        themefile._move_to_bin(Path("/themes/a\nforged line.json"))

    assert "no room" in caplog.text
    assert "\nforged line" not in caplog.text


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
    assert (again.refused, again.not_read) == ((), ())
    assert [p.name for p in folder.iterdir()] == [f"{theme.theme_id}.json"]


def test_the_store_is_full_at_its_limit_but_a_stored_theme_is_replaced(
    tmp_path: Path,
) -> None:
    """INV-11. Dies on checking the limit before asking whether the theme is
    already there."""
    store = filled_store(tmp_path)

    one_more = theme_of(harbour(name="One more"))
    with pytest.raises(ConfigFileError, match=r"are 20\. Remove one first"):
        store.save(one_more)
    for name in ("x1.json", "x2.json"):
        write_json(tmp_path / name, harbour())
    with pytest.raises(ConfigFileError, match=r"are 22\. Remove 3 first"):
        store.save(one_more)
    for name in ("x1.json", "x2.json"):
        (tmp_path / name).unlink()
    changed = theme_of(harbour(name="Theme 0", is_dark=False))
    store.save(changed)

    assert len(store.themes) == MAX_STORED_THEMES
    assert ThemeStore(tmp_path).themes[changed.theme_id] == changed


def test_files_past_the_limit_are_named_not_read(tmp_path: Path) -> None:
    filled_store(tmp_path)
    for name in ("zz1.json", "zz2.json"):
        write_json(tmp_path / name, harbour())
    (tmp_path / "notes.txt").write_text("not a theme", encoding="utf-8")

    store = ThemeStore(tmp_path)

    assert len(store.themes) == MAX_STORED_THEMES
    assert [entry.file_name for entry in store.not_read] == ["zz1.json", "zz2.json"]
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

    def refuse(*_args, **_kwargs) -> None:
        raise PermissionError(13, "Permission denied")

    with monkeypatch.context() as patched:
        patched.setattr(Path, "unlink", refuse)
        with pytest.raises(ConfigFileError, match="Permission denied"):
            store.remove(f"{theme.theme_id}.json")
    assert store.themes == {theme.theme_id: theme}


def test_only_a_theme_the_app_wrote_is_deleted_for_good(
    tmp_path: Path, monkeypatch
) -> None:
    """INV-12. Dies on deleting whatever memory holds: the user may have edited
    the app's copy since it was read."""
    binned: list[str] = []

    def to_bin(path: Path) -> None:
        binned.append(path.name)
        path.unlink()

    monkeypatch.setattr(themefile, "_move_to_bin", to_bin)
    store = ThemeStore(tmp_path)
    as_written = theme_of(harbour())
    recoloured_since = theme_of(harbour(name="Recoloured"))
    broken_since = theme_of(harbour(name="Broken"))
    for theme in (as_written, recoloured_since, broken_since):
        store.save(theme)
    write_json(
        tmp_path / recoloured_since.file_name, harbour(name="Recoloured", is_dark=False)
    )
    (tmp_path / broken_since.file_name).write_text("{", encoding="utf-8")

    for theme in (as_written, recoloured_since, broken_since):
        assert store.may_be_only_copy(theme.file_name) is (theme is not as_written)
        store.remove(theme.file_name)

    assert binned == [recoloured_since.file_name, broken_since.file_name]
    assert store.themes == {}
    assert not store.may_be_only_copy("absent.json")


def test_what_a_save_would_replace(tmp_path: Path) -> None:
    """§ 4.8 step 3: asked of the folder too, which memory may not know."""
    theme = theme_of(harbour(name="Sea"))
    path = tmp_path / theme.file_name
    store = ThemeStore(tmp_path)
    assert store.replaced_by(theme) is None

    store.save(theme)
    assert store.replaced_by(theme) is None
    # Named as the menu shows it, not as the new file spells it.
    changed = theme_of(harbour(name="SEA"))
    assert store.replaced_by(changed) == Replaced("Sea", is_theme=True)

    # Changed on disk since: another colour, a key a save would drop, a mistake.
    write_json(path, harbour(name="Sea", is_dark=False))
    assert store.replaced_by(theme) == Replaced("Sea", is_theme=True)
    write_json(path, harbour(name="Sea", author="me"))
    assert store.replaced_by(theme) == Replaced("Sea", is_theme=True)
    path.write_text("{", encoding="utf-8")
    assert store.replaced_by(theme) == Replaced(theme.file_name, is_theme=False)
    write_json(path, harbour(name="Another"))
    assert store.replaced_by(theme) == Replaced(theme.file_name, is_theme=False)

    # Unknown to memory: made after the folder was read.
    write_json(path, harbour(name="sea"))
    assert ThemeStore(tmp_path / "none").replaced_by(theme) is None
    late = ThemeStore(tmp_path)
    late.themes.clear()
    assert late.replaced_by(theme) == Replaced("sea", is_theme=True)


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

    assert (store.themes, store.refused, store.not_read) == ({}, (), ())
    with pytest.raises(ConfigFileError):
        store.save(theme_of(fog()))


def test_the_folder_sits_beside_the_project_list(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path))

    assert themefile.default_themes_path() == (
        tmp_path / "localwebservermanager" / "themes"
    )


# --- LWSM-1478: what the window shows is translated -------------------------


@pytest.mark.gui
def test_every_problem_in_a_theme_file_is_translated(qapp) -> None:
    broken = {**harbour(), "is_dark": "yes"}
    broken["colours"] = {**harbour()["colours"], "window": "red", "text": 5}

    reasons = refusal(broken)

    assert reasons[0] == "“is_dark” must be true or false, without quote marks."
    with in_capitals():
        assert [shown(reason) for reason in reasons] == [
            "“IS_DARK” MUST BE TRUE OR FALSE, WITHOUT QUOTE MARKS.",
            "THE COLOUR “window” IS 'red'; WRITE IT AS # AND SIX DIGITS OR "
            'LETTERS A TO F, IN QUOTE MARKS, SUCH AS "#1B2A44".',
            "THE COLOUR “text” IS NOT TEXT; WRITE IT AS # AND SIX DIGITS OR "
            'LETTERS A TO F, IN QUOTE MARKS, SUCH AS "#1B2A44".',
        ]


@pytest.mark.gui
def test_a_note_names_the_ignored_key_cleaned_and_translated(qapp) -> None:
    _theme, [note] = parse_theme({**harbour(), "a\n%1": 1})

    assert note == f"“a{REPLACED}%1” is not part of a theme and was ignored."
    with in_capitals():
        assert shown(note) == (
            f"“a{REPLACED}%1” IS NOT PART OF A THEME AND WAS IGNORED."
        )


@pytest.mark.gui
@pytest.mark.parametrize(
    ("text", "said"),
    [
        ("{oops}", "THE FILE HAS A TYPING MISTAKE NEAR LINE 1, OFTEN A MISSING"),
        (
            '{"a": 1\n"b": 2}',
            "THE FILE HAS A TYPING MISTAKE NEAR LINE 2, OR THE LINE ABOVE IT, OFTEN",
        ),
    ],
)
def test_a_typing_mistake_is_one_whole_sentence(
    tmp_path: Path, qapp, text: str, said: str
) -> None:
    path = tmp_path / "t.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ThemeRefused) as caught:
        read_theme(path)

    with in_capitals():
        assert shown(caught.value.reasons[0]).startswith(said)


@pytest.mark.gui
@pytest.mark.parametrize(("extra", "how_many"), [(0, "one"), (2, "3")])
def test_a_full_themes_folder_says_how_many_to_remove(
    tmp_path: Path, qapp, extra: int, how_many: str
) -> None:
    for index in range(MAX_STORED_THEMES + extra):
        (tmp_path / f"{index}.json").write_text("{}", encoding="utf-8")

    with pytest.raises(ConfigFileError) as caught:
        ThemeStore(tmp_path).save(theme_of(harbour()))

    said = (
        f"The app keeps at most {MAX_STORED_THEMES} theme files, and there are "
        f"{MAX_STORED_THEMES + extra}. Remove {how_many} first, under Settings > "
        "Theme > Remove a theme."
    )
    assert str(caught.value) == said
    with in_capitals():
        assert shown(why(caught.value)) == said.upper()
